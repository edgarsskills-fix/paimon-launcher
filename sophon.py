"""Скачивание, обновление и проверка Genshin Impact через официальный API HoYoPlay (Sophon).

Как это устроено у HoYo:
  * getGameBranches — актуальная версия (main) и предзагрузка (pre_download);
  * getBuild — манифест полной сборки: каждый файл собирается из zstd-чанков;
  * getPatchBuild — манифест патчей: для каждого изменённого файла есть HDiff-патч
    от каждой из предыдущих версий (diff_tags), плюс списки удалённых файлов.

Для каждого файла выбирается самый дешёвый путь: ничего (файл уже актуален) →
патч от того, что лежит на диске → сборка из чанков. Каждый результат сверяется
с md5 из манифеста до того, как заменить файл. Прерванная работа продолжается
с того же места: уже готовые файлы просто пропускаются.
"""

import hashlib
import http.client
import json
import mmap
import os
import shutil
import threading
import time
import urllib.parse
from compression import zstd
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

import hpatch

HYP_API = "https://sg-hyp-api.hoyoverse.com/hyp/hyp-connect/api"
SOPHON_API = "https://sg-public-api.hoyoverse.com/downloader/sophon_chunk/api"
LAUNCHER_ID = "VYTpXlbWo8"
GAME_ID = "gopR6Cufr3"
GAME_BIZ = "hk4e_global"

VOICES = {"zh-cn": "Chinese", "en-us": "English(US)", "ja-jp": "Japanese", "ko-kr": "Korean"}
VOICE_DIR = "GenshinImpact_Data/StreamingAssets/AudioAssets"

TMP_DIR = ".paimon-tmp"
PRELOAD_DIR = ".paimon-preload"
WORKERS = 8
PATCH_SLOTS = threading.Semaphore(2)  # патч целиком в памяти — не больше двух сразу


class SophonError(Exception):
    pass


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- HTTP


class Http:
    """Keep-alive соединения на поток; повторы при сетевых сбоях."""

    def __init__(self):
        self.local = threading.local()

    def _conn(self, host):
        conns = self.local.__dict__.setdefault("conns", {})
        if host not in conns:
            conns[host] = http.client.HTTPSConnection(host, timeout=30)
        return conns[host]

    def request(self, url, method="GET", start=None, length=None):
        u = urllib.parse.urlsplit(url)
        path = u.path + (f"?{u.query}" if u.query else "")
        headers = {"User-Agent": "paimon-launcher"}
        if start is not None:
            headers["Range"] = f"bytes={start}-{start + length - 1}"
        error = None
        for attempt in range(6):
            conn = self._conn(u.netloc)
            try:
                conn.request(method, path, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                if resp.status in (200, 206):
                    if length is not None and len(data) != length:
                        raise SophonError(f"обрыв данных: {len(data)} из {length}")
                    return data
                error = SophonError(f"HTTP {resp.status}: {url}")
                if resp.status in (403, 404):
                    break
            except (OSError, http.client.HTTPException, SophonError) as e:
                error = e
                conn.close()
                self.local.conns.pop(u.netloc, None)
            time.sleep(min(2**attempt, 20))
        raise error

    def json(self, url, method="GET"):
        data = json.loads(self.request(url, method))
        if data.get("retcode") != 0:
            raise SophonError(f"API: {data.get('message')}")
        return data["data"]


HTTP = Http()


# ---------------------------------------------------------------- API


def get_branch():
    """{'main': {...}, 'pre_download': {...}|None} для Геншина."""
    data = HTTP.json(f"{HYP_API}/getGameBranches?launcher_id={LAUNCHER_ID}")
    for b in data["game_branches"]:
        if b["game"]["biz"] == GAME_BIZ:
            return b
    raise SophonError("Genshin Impact не найден в ответе API")


def get_background(language="ru-ru"):
    data = HTTP.json(f"{HYP_API}/getAllGameBasicInfo?launcher_id={LAUNCHER_ID}&language={language}&game_id={GAME_ID}")
    for g in data["game_info_list"]:
        if g["game"]["biz"] == GAME_BIZ and g["backgrounds"]:
            return g["backgrounds"][0]["background"]["url"]
    return None


def _pkg_query(pkg, tag=None):
    q = f"branch={pkg['branch']}&package_id={pkg['package_id']}&password={pkg['password']}&plat_app={GAME_ID}"
    return q + (f"&tag={tag}" if tag else "")


def get_build(pkg, tag=None):
    data = HTTP.json(f"{SOPHON_API}/getBuild?{_pkg_query(pkg, tag)}")
    return data["tag"], {m["matching_field"]: m for m in data["manifests"]}


def get_patch_build(pkg):
    data = HTTP.json(f"{SOPHON_API}/getPatchBuild?{_pkg_query(pkg)}", method="POST")
    return {m["matching_field"]: m for m in data["manifests"]}


# ---------------------------------------------------------------- protobuf


def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def _fields(b):
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(b, i)
        elif wire == 2:
            ln, i = _varint(b, i)
            v = b[i:i + ln]
            i += ln
        elif wire == 1:
            v, i = b[i:i + 8], i + 8
        elif wire == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise SophonError(f"protobuf: тип {wire}")
        yield num, v


def _msg(b):
    """Сообщение без повторяющихся полей → dict (строки декодируются, вложенные остаются байтами)."""
    out = {}
    for num, v in _fields(b):
        if isinstance(v, memoryview):
            try:
                v = bytes(v).decode()
            except UnicodeDecodeError:
                pass
        out[num] = v
    return out


@dataclass
class Chunk:
    name: str
    md5: str
    offset: int
    csize: int
    size: int


@dataclass
class Asset:
    name: str
    size: int
    md5: str
    chunks: list = field(default_factory=list)


@dataclass
class PatchRef:
    tag: str
    container: str
    offset: int
    length: int
    orig_name: str
    orig_size: int
    orig_md5: str


@dataclass
class Category:
    name: str
    assets: dict
    chunk_url: str
    patches: dict = field(default_factory=dict)   # имя файла → [PatchRef]
    deletes: dict = field(default_factory=dict)   # тег → [имена]
    diff_url: str = ""


def _download_manifest(entry):
    url = f"{entry['manifest_download']['url_prefix']}/{entry['manifest']['id']}"
    data = HTTP.request(url)
    if entry["manifest_download"]["compression"] == 1:
        data = zstd.decompress(data)
    if hashlib.md5(data).hexdigest() != entry["manifest"]["checksum"]:
        raise SophonError("контрольная сумма манифеста не совпала")
    return memoryview(data)


def load_category(name, build_entry, patch_entry=None):
    assets = {}
    for num, raw in _fields(_download_manifest(build_entry)):
        if num != 1:
            continue
        a = Asset("", 0, "")
        for f, v in _fields(raw):
            if f == 1:
                a.name = bytes(v).decode()
            elif f == 4:
                a.size = v
            elif f == 5:
                a.md5 = bytes(v).decode()
            elif f == 2:
                c = _msg(v)
                a.chunks.append(Chunk(c[1], c[2], c.get(3, 0), c.get(4, 0), c.get(5, 0)))
        assets[a.name] = a
    cat = Category(name, assets, build_entry["chunk_download"]["url_prefix"])

    if patch_entry:
        cat.diff_url = patch_entry["diff_download"]["url_prefix"]
        for num, raw in _fields(_download_manifest(patch_entry)):
            if num == 1:
                fname, refs = None, []
                for f, v in _fields(raw):
                    if f == 1:
                        fname = bytes(v).decode()
                    elif f == 4:
                        info = _msg(v)
                        # _msg мог принять вложенное сообщение за UTF-8 строку — вернуть байты
                        nested = info[2]
                        p = _msg(memoryview(nested.encode()) if isinstance(nested, str) else nested)
                        refs.append(PatchRef(info[1], p[1], p.get(6, 0), p.get(7, 0),
                                             p.get(8, ""), p.get(9, 0), p.get(10, "")))
                if refs:
                    cat.patches[fname] = refs
            elif num == 2:
                info = {}
                names = []
                for f, v in _fields(raw):
                    if f == 1:
                        info["tag"] = bytes(v).decode()
                    elif f == 2:
                        names += [_msg(x)[1] for n, x in _fields(v) if n == 1]
                cat.deletes[info.get("tag", "")] = names
    return cat


# ---------------------------------------------------------------- состояние на диске


def installed_voices(game_dir):
    game_dir = Path(game_dir)
    return [code for code, d in VOICES.items()
            if (game_dir / f"Audio_{d}_pkg_version").is_file() or (game_dir / VOICE_DIR / d).is_dir()]


def read_installed_version(game_dir):
    try:
        for line in (Path(game_dir) / "config.ini").read_text().splitlines():
            if line.startswith("game_version="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def write_installed_version(game_dir, tag):
    ini = Path(game_dir) / "config.ini"
    try:
        lines = ini.read_text().splitlines()
    except OSError:
        lines = ["[General]", "channel=1", "cps=mihoyo", "sub_channel=0"]
    lines = [l for l in lines if not l.startswith("game_version=")]
    lines.insert(1 if lines and lines[0].startswith("[") else 0, f"game_version={tag}")
    ini.write_text("\n".join(lines) + "\n")


class HashCache:
    """md5 файлов с запоминанием по (размер, mtime), чтобы не пересчитывать 140 ГБ."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def md5(self, file, key, cancel=None):
        st = file.stat()
        with self.lock:
            hit = self.data.get(key)
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            return hit[2]
        h = hashlib.md5()
        with open(file, "rb") as f:
            while block := f.read(8 << 20):
                h.update(block)
                if cancel and cancel.is_set():
                    raise Cancelled
        digest = h.hexdigest()
        self.remember(file, key, digest)
        return digest

    def remember(self, file, key, digest):
        st = file.stat()
        with self.lock:
            self.data[key] = [st.st_size, st.st_mtime_ns, digest]

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            text = json.dumps(self.data)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(self.path)


# ---------------------------------------------------------------- проверка обновлений


@dataclass
class UpdateInfo:
    installed: str
    latest: str
    download_size: int          # оценка, байт
    preload_tag: str = ""
    preload_size: int = 0
    preload_done: bool = False

    @property
    def update_available(self):
        return bool(self.installed) and self.installed != self.latest


def _estimate(pkg, from_tag, voices):
    """Оценка объёма скачивания по статистике сервера (без загрузки манифестов)."""
    cats = ["game", *voices]
    if from_tag in pkg.get("diff_tags", []):
        patch = get_patch_build(pkg)
        return sum(int(patch[c]["stats"][from_tag]["compressed_size"])
                   for c in cats if c in patch and from_tag in patch[c].get("stats", {}))
    _, build = get_build(pkg)
    return sum(int(build[c]["stats"]["compressed_size"]) for c in cats if c in build)


def check_updates(game_dir, installed):
    branch = get_branch()
    voices = installed_voices(game_dir)
    main = branch["main"]
    info = UpdateInfo(installed, main["tag"], 0)
    if info.update_available:
        info.download_size = _estimate(main, installed, voices)
    pre = branch.get("pre_download")
    if pre and pre.get("tag") and pre["tag"] != installed:
        info.preload_tag = pre["tag"]
        info.preload_size = _estimate(pre, installed or main["tag"], voices)
        info.preload_done = (Path(game_dir) / PRELOAD_DIR / pre["tag"] / ".complete").is_file()
    return info


# ---------------------------------------------------------------- выполнение


@dataclass
class Action:
    kind: str            # "patch" | "chunks"
    cat: Category
    asset: Asset
    ref: PatchRef = None

    @property
    def download(self):
        return self.ref.length if self.kind == "patch" else sum(c.csize for c in self.asset.chunks)


class Job:
    """Обновление / предзагрузка / проверка / установка. Запускается в отдельном потоке.

    mode:
      "update"  — довести игру до версии main (по патчам, где можно);
      "preload" — скачать всё для pre_download заранее, ничего не меняя в игре;
      "verify"  — пересчитать md5 всех файлов и исправить расхождения;
      "install" — то же, что verify, но в пустую папку.
    """

    PHASES = {"prepare": "Подготовка", "scan": "Проверка файлов", "download": "Загрузка",
              "cleanup": "Завершение"}

    def __init__(self, mode, game_dir, installed, state_dir, voices=None):
        self.mode = mode
        self.game_dir = Path(game_dir)
        self.installed = installed
        self.voices = voices if voices is not None else installed_voices(game_dir)
        self.hashes = HashCache(Path(state_dir) / "hashes.json")
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.phase = "prepare"
        self.target = ""
        self.total = 0           # байт к скачиванию (или к проверке на фазе scan)
        self.done = 0
        self.files_total = 0
        self.files_done = 0
        self.error = None
        self.finished = False
        self.started = time.monotonic()
        self._speed = [(time.monotonic(), 0)]
        self.cache_dir = None
        self.store = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    # -- публичное

    def start(self):
        self.thread.start()

    def stop(self):
        self.cancel.set()

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            self._speed.append((now, self.done))
            self._speed = [s for s in self._speed if now - s[0] <= 5]
            t0, d0 = self._speed[0]
            speed = (self.done - d0) / (now - t0) if now > t0 else 0
            return {
                "phase": self.phase, "phase_label": self.PHASES[self.phase], "target": self.target,
                "done": self.done, "total": self.total, "files_done": self.files_done,
                "files_total": self.files_total, "speed": speed, "error": self.error,
                "finished": self.finished, "cancelled": self.cancel.is_set(),
            }

    # -- внутреннее

    def _add(self, n=0, files=0):
        with self.lock:
            self.done += n
            self.files_done += files

    def _check(self):
        if self.cancel.is_set():
            raise Cancelled

    def _run(self):
        try:
            self._work()
        except Cancelled:
            pass
        except Exception as e:  # показываем пользователю любую причину
            self.error = str(e) or e.__class__.__name__
        finally:
            try:
                self.hashes.save()
            except OSError:
                pass
            shutil.rmtree(self.game_dir / TMP_DIR, ignore_errors=True)
            self.finished = True

    def _work(self):
        branch = get_branch()
        pkg = branch["main"]
        if self.mode == "preload":
            pkg = branch.get("pre_download")
            if not pkg:
                raise SophonError("Предзагрузка сейчас недоступна")
        tag, build = get_build(pkg)
        self.target = tag
        patch = get_patch_build(pkg) if self.mode != "install" else {}

        preload_dir = self.game_dir / PRELOAD_DIR / tag
        if self.mode == "preload":
            self.cache_dir, self.store = preload_dir, True
        elif preload_dir.is_dir():
            self.cache_dir = preload_dir

        cats = []
        for name in ["game", *self.voices]:
            self._check()
            if name in build:
                cats.append(load_category(name, build[name], patch.get(name)))

        actions = self._plan(cats)
        self._free_space_check(actions)

        self.phase = "download"
        with self.lock:
            self.total = sum(a.download for a in actions)
            self.done = 0
            self.files_total = len(actions)
            self.files_done = 0
            self._speed = [(time.monotonic(), 0)]
        (self.game_dir / TMP_DIR).mkdir(parents=True, exist_ok=True)
        self._parallel(actions, self._execute)
        self._check()

        self.phase = "cleanup"
        if self.mode == "preload":
            (preload_dir / ".complete").write_text(tag)
            return
        if self.mode == "update":
            for cat in cats:
                for name in cat.deletes.get(self.installed, []):
                    if name not in cat.assets:
                        (self.game_dir / name).unlink(missing_ok=True)
        write_installed_version(self.game_dir, tag)
        shutil.rmtree(self.game_dir / PRELOAD_DIR, ignore_errors=True)

    def _parallel(self, items, fn):
        with ThreadPoolExecutor(WORKERS) as pool:
            futures = [pool.submit(fn, x) for x in items]
            try:
                for fut in as_completed(futures):
                    fut.result()
            except BaseException:
                self.cancel.set()
                for fut in futures:
                    fut.cancel()
                raise

    # -- планирование

    def _plan(self, cats):
        """Решает для каждого файла, что с ним делать. Хеширует только то, что нужно."""
        verify_all = self.mode in ("verify", "install")
        todo, to_hash = [], []
        for cat in cats:
            for a in cat.assets.values():
                path = self.game_dir / a.name
                size = path.stat().st_size if path.is_file() else None
                refs = cat.patches.get(a.name, [])
                if size == a.size and (verify_all or refs):
                    to_hash.append((cat, a))
                elif size != a.size:
                    todo.append((cat, a, size))

        self.phase = "scan"
        with self.lock:
            self.total = sum(a.size for _, a in to_hash)
            self.files_total = len(to_hash)
        local_md5 = {}

        def hash_one(item):
            cat, a = item
            self._check()
            digest = self.hashes.md5(self.game_dir / a.name, a.name, self.cancel)
            local_md5[a.name] = digest
            self._add(a.size, 1)

        self._parallel(to_hash, hash_one)
        todo += [(cat, a, a.size) for cat, a in to_hash if local_md5[a.name] != a.md5]

        actions = []
        for cat, a, size in todo:
            ref = self._pick_patch(cat, a, local_md5.get(a.name))
            actions.append(Action("patch", cat, a, ref) if ref else Action("chunks", cat, a))
        # крупные файлы первыми — лучше загружается канал
        actions.sort(key=lambda x: -x.download)
        return actions

    def _pick_patch(self, cat, asset, local_md5):
        refs = cat.patches.get(asset.name, [])
        prefer = sorted(refs, key=lambda r: r.tag != self.installed)
        for r in prefer:
            if not r.orig_name:
                return r  # новый файл: патч содержит файл целиком
            orig = self.game_dir / r.orig_name
            if not orig.is_file() or orig.stat().st_size != r.orig_size:
                continue
            if r.orig_name == asset.name and local_md5 and local_md5 != r.orig_md5:
                continue
            return r
        return None

    def _free_space_check(self, actions):
        if self.mode == "preload":
            need = sum(a.download for a in actions)
        else:
            growth = 0
            for a in actions:
                p = self.game_dir / a.asset.name
                growth += a.asset.size - (p.stat().st_size if p.is_file() else 0)
            biggest = max((a.asset.size for a in actions), default=0)
            need = max(growth, 0) + biggest * WORKERS
        self.game_dir.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.game_dir).free
        if free < need + (1 << 30):
            raise SophonError(f"Не хватает места на диске: нужно ~{need / 1e9:.1f} ГБ, свободно {free / 1e9:.1f} ГБ")

    # -- загрузка

    def _fetch(self, url, start=None, length=None):
        cached = None
        if self.cache_dir:
            key = hashlib.md5(f"{url}|{start}|{length}".encode()).hexdigest()
            cached = self.cache_dir / key[:2] / key
            if cached.is_file():
                data = cached.read_bytes()
                self._add(len(data))
                return data
        data = HTTP.request(url, start=start, length=length)
        if self.store:
            cached.parent.mkdir(parents=True, exist_ok=True)
            tmp = cached.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(cached)
        self._add(len(data))
        return data

    def _execute(self, action):
        self._check()
        if action.kind == "patch":
            try:
                self._apply_patch(action)
            except (hpatch.PatchError, SophonError):
                if self.store:
                    raise
                # патч не подошёл — собираем файл заново из чанков
                with self.lock:
                    self.total += sum(c.csize for c in action.asset.chunks)
                self._build_from_chunks(action)
        else:
            self._build_from_chunks(action)
        self._add(files=1)

    def _apply_patch(self, action):
        ref, asset = action.ref, action.asset
        blob = self._fetch(f"{action.cat.diff_url}/{ref.container}", ref.offset, ref.length)
        if self.store:
            return
        tmp = self.game_dir / TMP_DIR / f"{asset.md5}-{hashlib.md5(asset.name.encode()).hexdigest()[:12]}.patched"
        if not ref.orig_name:
            tmp.write_bytes(blob)
        else:
            with PATCH_SLOTS, open(self.game_dir / ref.orig_name, "rb") as f:
                old = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) if ref.orig_size else b""
                try:
                    hpatch.apply(old, blob, tmp)
                finally:
                    if ref.orig_size:
                        old.close()
        self._commit(tmp, asset)

    def _build_from_chunks(self, action):
        asset = action.asset
        tmp = self.game_dir / TMP_DIR / f"{asset.md5}-{hashlib.md5(asset.name.encode()).hexdigest()[:12]}.chunks"
        fd = None if self.store else os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            if fd is not None:
                os.ftruncate(fd, asset.size)
            for c in asset.chunks:
                self._check()
                data = self._fetch(f"{action.cat.chunk_url}/{c.name}")
                if self.store:
                    continue
                data = zstd.decompress(data)
                if hashlib.md5(data).hexdigest() != c.md5:
                    raise SophonError(f"повреждённый чанк {c.name}")
                os.pwrite(fd, data, c.offset)
        finally:
            if fd is not None:
                os.close(fd)
        if not self.store:
            self._commit(tmp, asset)

    def _commit(self, tmp, asset):
        h = hashlib.md5()
        with open(tmp, "rb") as f:
            while block := f.read(8 << 20):
                h.update(block)
        if h.hexdigest() != asset.md5:
            tmp.unlink(missing_ok=True)
            raise SophonError(f"md5 не совпал: {asset.name}")
        dst = self.game_dir / asset.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dst)
        self.hashes.remember(dst, asset.name, asset.md5)
