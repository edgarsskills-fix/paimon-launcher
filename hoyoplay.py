"""Оформление и новости официального лаунчера HoYoPlay.

  * fetch() спрашивает у API фоны (картинка, видео, слой с логотипом и названием
    версии, кнопка «Обзор версии»), баннеры, новости и соцсети;
  * последний удачный ответ и сами файлы лежат в ~/.cache/paimon-launcher, поэтому
    без сети лаунчер показывает то, что уже скачано;
  * файлы называются так же, как на сервере, а имя начинается с md5 содержимого —
    по нему проверяется загрузка.
"""

import hashlib
import json
import os
import re
import sys
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import sophon

LANGUAGE = "ru-ru"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "paimon-launcher"
FEED_FILE = CACHE_DIR / "feed.json"
_locks = {}
_locks_guard = threading.Lock()


@dataclass(frozen=True)
class Background:
    id: str
    image: str          # статичный фон, название версии уже нарисовано на нём
    video: str = ""     # видео без надписей
    theme: str = ""     # прозрачный слой с логотипом и названием версии поверх видео
    button: str = ""
    button_hover: str = ""
    link: str = ""


@dataclass(frozen=True)
class Banner:
    image: str
    link: str


@dataclass(frozen=True)
class Post:
    kind: str
    title: str
    date: str
    link: str


@dataclass(frozen=True)
class Social:
    icon: str
    link: str
    links: tuple = ()   # ((название, ссылка), …)
    qr: str = ""


@dataclass
class Feed:
    backgrounds: list = field(default_factory=list)
    banners: list = field(default_factory=list)
    posts: list = field(default_factory=list)
    social: list = field(default_factory=list)

    def urls(self):
        for b in self.backgrounds:
            yield from (b.image, b.video, b.theme, b.button, b.button_hover)
        for b in self.banners:
            yield b.image
        for s in self.social:
            yield from (s.icon, s.qr)


# ---------------------------------------------------------------- API


def _https(url):
    """Только https: ссылки приходят из сети, а открываются в браузере."""
    return url if isinstance(url, str) and url.startswith("https://") else ""


def _url(node, key="url"):
    return _https((node or {}).get(key))


def parse(raw):
    feed = Feed()
    for b in raw.get("backgrounds") or []:
        image = _url(b.get("background"))
        if image:
            icon = b.get("icon")
            feed.backgrounds.append(Background(
                id=b.get("id") or image, image=image, video=_url(b.get("video")), theme=_url(b.get("theme")),
                button=_url(icon), button_hover=_url(icon, "hover_url"), link=_url(icon, "link")))
    content = raw.get("content") or {}
    for b in content.get("banners") or []:
        if _url(b.get("image")):
            feed.banners.append(Banner(_url(b["image"]), _url(b["image"], "link")))
    for p in content.get("posts") or []:
        if p.get("title") and _https(p.get("link")):
            feed.posts.append(Post(p.get("type") or "", p["title"].strip(), p.get("date") or "", p["link"]))
    for s in content.get("social_media_list") or []:
        links = tuple((x.get("title") or "", x["link"]) for x in s.get("links") or [] if _https(x.get("link")))
        link = _url(s.get("icon"), "link")
        if _url(s.get("icon")) and (link or links):
            feed.social.append(Social(_url(s["icon"]), link, links, _url(s.get("qr_image"))))
    return feed


def _request():
    query = f"launcher_id={sophon.LAUNCHER_ID}&language={LANGUAGE}&game_id={sophon.GAME_ID}"
    info = sophon.HTTP.json(f"{sophon.HYP_API}/getAllGameBasicInfo?{query}")
    raw = {"backgrounds": [], "content": {}}
    for g in info.get("game_info_list") or []:
        if g["game"]["biz"] == sophon.GAME_BIZ:
            raw["backgrounds"] = g.get("backgrounds") or []
    try:
        raw["content"] = sophon.HTTP.json(f"{sophon.HYP_API}/getGameContent?{query}").get("content") or {}
    except Exception as e:  # без новостей фон всё равно нужен
        print(f"news: {e}", file=sys.stderr)
        raw["content"] = _read_raw().get("content") or {}
    return raw


def _read_raw():
    try:
        raw = json.loads(FEED_FILE.read_text())
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def cached():
    """Последний сохранённый ответ (пустой Feed, если его ещё нет)."""
    try:
        return parse(_read_raw())
    except (AttributeError, KeyError, TypeError) as e:
        print(f"feed cache: {e}", file=sys.stderr)
        return Feed()


def fetch():
    """Свежий ответ API; сохраняет его и убирает из кэша файлы, которых в нём больше нет."""
    raw = _request()
    feed = parse(raw)
    if not feed.backgrounds:
        raise sophon.SophonError("в ответе HoYoPlay нет фонов")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = FEED_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(raw, ensure_ascii=False))
    tmp.replace(FEED_FILE)
    keep = {_name(u) for u in feed.urls() if u}
    for f in CACHE_DIR.iterdir():
        name = f.name.removeprefix("part-")
        if re.match(r"[0-9a-f]{32}_", name) and name not in keep:
            f.unlink(missing_ok=True)
    return feed


# ---------------------------------------------------------------- файлы


def _name(url):
    name = Path(urllib.parse.urlsplit(url).path).name
    if re.fullmatch(r"[0-9a-f]{32}_[\w.-]+", name):
        return name
    return f"{hashlib.md5(url.encode()).hexdigest()}_url{Path(name).suffix[:8]}"


def local(url):
    """Путь к уже скачанному файлу или None."""
    path = CACHE_DIR / _name(url) if url else None
    return path if path and path.is_file() else None


def download(url):
    """Путь к файлу в кэше; скачивает, если его ещё нет. Вызывать не из главного потока."""
    name = _name(url)
    with _locks_guard:
        lock = _locks.setdefault(name, threading.Lock())
    with lock:
        path = CACHE_DIR / name
        if path.is_file():
            return path
        data = sophon.HTTP.request(url)
        if not name.startswith(hashlib.md5(data).hexdigest()) and "_url" not in name:
            raise sophon.SophonError(f"файл повреждён при загрузке: {url}")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"part-{name}")
        tmp.write_bytes(data)
        tmp.replace(path)
        return path


def prefetch(feed, video=True):
    """Заранее скачать все фоны версии, чтобы их смена была мгновенной. Вызывать не из главного потока."""
    for b in feed.backgrounds:
        for url in (b.image, b.theme, b.button, b.button_hover, b.video if video else ""):
            if url:
                try:
                    download(url)
                except Exception as e:
                    print(f"prefetch: {e}", file=sys.stderr)
                    return
