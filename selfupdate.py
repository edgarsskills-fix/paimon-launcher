"""Обновление самого лаунчера из релизов GitHub.

Как это устроено:
  * latest_release() спрашивает у GitHub последний опубликованный релиз репозитория
    (черновики и пре-релизы GitHub не считает «последним»);
  * номер версии берётся из тега релиза (v0.3.2 → 0.3.2) и сравнивается с VERSION;
  * install() скачивает исходный архив этого релиза, сверяет модули лаунчера с
    SNAPSHOT.sha256 из того же архива, проверяет, что они компилируются, сохраняет
    текущие модули в .backup/ и заменяет их новыми.

Обновляются только Python-модули лаунчера, перечисленные в SNAPSHOT.sha256.
Игра, настройки, префикс и ярлык не затрагиваются. Суммы из того же архива
защищают от обрыва и порчи загрузки; подлинность обеспечивает HTTPS до GitHub.
"""

import hashlib
import io
import json
import re
import shutil
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

REPO = "edgarsskills-fix/paimon-launcher"
RELEASES_URL = f"https://github.com/{REPO}/releases"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
APP_DIR = Path(__file__).resolve().parent
BACKUP_DIR = ".backup"
TIMEOUT = 30
MAX_ARCHIVE = 50 * 1024 * 1024


class UpdateError(Exception):
    pass


def parse_version(text):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else None


def _get(url, accept=None):
    headers = {"User-Agent": "paimon-launcher"}
    if accept:
        headers["Accept"] = accept
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT) as resp:
            data = resp.read(MAX_ARCHIVE + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("релизы не найдены (репозиторий недоступен или релизов ещё нет)") from e
        if e.code == 403:
            raise UpdateError("GitHub временно ограничил запросы, попробуйте позже") from e
        raise UpdateError(f"GitHub ответил HTTP {e.code}") from e
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"нет связи с GitHub: {getattr(e, 'reason', e)}") from e
    if len(data) > MAX_ARCHIVE:
        raise UpdateError("ответ GitHub слишком большой")
    return data


def latest_release():
    try:
        data = json.loads(_get(LATEST_API, "application/vnd.github+json"))
        tag, tarball = data["tag_name"], data["tarball_url"]
    except (ValueError, KeyError, TypeError) as e:
        raise UpdateError("непонятный ответ GitHub") from e
    version = parse_version(tag)
    if not version:
        raise UpdateError(f"в теге релиза нет номера версии: {tag}")
    return {
        "tag": tag,
        "version": version,
        "label": ".".join(map(str, version)),
        "notes": (data.get("body") or "").strip(),
        "tarball": tarball,
    }


def check(current):
    """Новый релиз (dict) или None, если установлена последняя версия."""
    release = latest_release()
    return release if release["version"] > (parse_version(current) or (0, 0, 0)) else None


def _parse_sums(text):
    sums = {}
    for line in text.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            sums[parts[1].lstrip("*").strip()] = parts[0]
    return sums


def _extract_modules(blob):
    """Модули лаунчера из архива релиза → {имя: байты}, сверенные с SNAPSHOT.sha256."""
    try:
        tar = tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz")
    except tarfile.TarError as e:
        raise UpdateError("архив релиза повреждён") from e
    with tar:
        files = {}
        for member in tar.getmembers():
            top, _, rel = member.name.partition("/")
            if member.isfile() and rel:
                files[rel] = member

        def read(name):
            if name not in files:
                raise UpdateError(f"в архиве релиза нет {name}")
            return tar.extractfile(files[name]).read()

        sums = _parse_sums(read("SNAPSHOT.sha256").decode())
        names = sorted(n for n in sums if "/" not in n and n.endswith(".py"))
        if "paimon_launcher.py" not in names:
            raise UpdateError("в SNAPSHOT.sha256 релиза нет paimon_launcher.py")
        modules = {}
        for name in names:
            data = read(name)
            if hashlib.sha256(data).hexdigest() != sums[name]:
                raise UpdateError(f"{name}: контрольная сумма не совпала")
            try:
                compile(data, name, "exec")
            except SyntaxError as e:
                raise UpdateError(f"{name}: ошибка синтаксиса в релизе") from e
            modules[name] = data
    return modules


def install(release, app_dir=APP_DIR):
    """Скачивает релиз и заменяет модули лаунчера в app_dir. Возвращает список имён файлов."""
    app_dir = Path(app_dir)
    if (app_dir / ".git").exists():
        raise UpdateError("лаунчер запущен из git-копии — обновите её через git pull")
    modules = _extract_modules(_get(release["tarball"]))

    backup = app_dir / BACKUP_DIR
    staged, replaced = [], []
    try:
        if backup.exists():
            shutil.rmtree(backup)
        backup.mkdir()
        for old in app_dir.glob("*.py"):
            shutil.copy2(old, backup / old.name)
        for name, data in modules.items():
            tmp = app_dir / f".{name}.new"
            tmp.write_bytes(data)
            staged.append((tmp, app_dir / name))
        for tmp, dst in staged:
            tmp.replace(dst)
            replaced.append(dst)
    except OSError as e:
        # Не оставляем смесь старых и новых модулей: откатываем уже заменённые.
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        for dst in replaced:
            try:
                if (backup / dst.name).is_file():
                    shutil.copy2(backup / dst.name, dst)
                else:
                    dst.unlink(missing_ok=True)
            except OSError:
                pass
        raise UpdateError(f"не удалось записать файлы в {app_dir}: {e.strerror or e}") from e
    return sorted(modules)
