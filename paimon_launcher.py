#!/usr/bin/env python3
"""Paimon — маленький прозрачный лаунчер Genshin Impact для Linux.

Запускает игру через Proton из Steam (compatibilitytools.d или steamapps/common)
внутри Steam Linux Runtime — так же, как это делает Steam. Устанавливает, обновляет
и проверяет игру через официальный API HoYoPlay (см. sophon.py). В сеть ходит
к серверам HoYoverse, к Valve (только за Steam Linux Runtime, если нет Steam) и
к GitHub (только за обновлениями самого лаунчера, см. selfupdate.py).
Никаких патчей файлов игры.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

import backdrop  # noqa: E402
import hoyoplay  # noqa: E402
import news  # noqa: E402
import selfupdate  # noqa: E402
import sophon  # noqa: E402

APP_ID = "io.github.paimon.Launcher"
APP_NAME = "Genshin Impact"
VERSION = "0.4.2"
GAME_EXE = "GenshinImpact.exe"

HOME = Path.home()
CONFIG_DIR = Path(GLib.get_user_config_dir()) / "paimon-launcher"
DATA_DIR = Path(GLib.get_user_data_dir()) / "paimon-launcher"
STATE_DIR = Path(GLib.get_user_state_dir()) / "paimon-launcher"
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_FILE = STATE_DIR / "game.log"
OLD_BACKGROUND_FILE = DATA_DIR / "background"  # до 0.4.0; теперь всё в ~/.cache/paimon-launcher
RUNTIME_DIR = DATA_DIR / "runtimes"
# Steam appid рантайма → (каталог на repo.steampowered.com, имя архива/папки)
RUNTIMES = {"4183110": ("steamrt4", "SteamLinuxRuntime_4"), "1628350": ("steamrt3", "SteamLinuxRuntime_sniper")}
TWINTAIL_DB = Path(GLib.get_user_data_dir()) / "twintaillauncher" / "storage.db"
STEAM_ROOTS = [HOME / ".local/share/Steam", HOME / ".steam/root", HOME / ".steam/steam"]

DEFAULTS = {
    "game_dir": "",
    "game_version": "",
    "proton": "",
    "use_runtime": True,
    "prefix": str(DATA_DIR / "prefix"),
    "gamemode": True,
    "mangohud": False,
    "gamescope": False,
    "gamescope_args": "",
    "env": "",
    "pre_launch": "",
    "launch_args": "",
    "total_playtime": 0,
    "voices": [],
    "live_background": True,
    "show_news": True,
    "rotate_background": True,
    "background_id": "",     # выбран вручную, когда смена фона выключена
    "last_background": "",   # показан последним, когда она включена
    "video_packages_asked": False,
}

# То же, что Twintail выставляет для hk4e_global (см. их game-manifests).
GAME_ENV = {
    "PROTONFIXES_DISABLE": "1",
    "PROTON_USE_XALIA": "0",
    "WINEDLLOVERRIDES": "lsteamclient=d;jsproxy=n,b",
}


class LaunchError(Exception):
    def __init__(self, heading, body):
        super().__init__(heading)
        self.heading = heading
        self.body = body


class RuntimeMissing(Exception):
    def __init__(self, appid):
        super().__init__(appid)
        self.appid = appid


# ---------------------------------------------------------------- config


def migrate_from_anemo():
    """Лаунчер раньше назывался Anemo Launcher — переносим его папки (с префиксом) на новые места."""
    moved = False
    for new in (CONFIG_DIR, DATA_DIR, STATE_DIR):
        old = new.with_name("anemo-launcher")
        if old.is_dir() and not new.exists():
            old.rename(new)
            moved = True
    if moved and CONFIG_FILE.is_file():
        CONFIG_FILE.write_text(CONFIG_FILE.read_text().replace("/anemo-launcher/", "/paimon-launcher/"))


def load_config():
    migrate_from_anemo()
    if CONFIG_FILE.is_file():
        try:
            cfg = {**DEFAULTS, **json.loads(CONFIG_FILE.read_text())}
            if isinstance(cfg["gamescope"], str):  # параметры, записанные вручную вместо флага
                cfg["gamescope_args"] = cfg["gamescope_args"] or cfg["gamescope"]
                cfg["gamescope"] = bool(cfg["gamescope"].strip())
            return cfg
        except (OSError, ValueError) as e:
            print(f"config: {e}", file=sys.stderr)
    return first_run_config()


def save_config(cfg):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    tmp.replace(CONFIG_FILE)


def first_run_config():
    cfg = dict(DEFAULTS)
    tw = twintail_install()
    if tw:
        cfg.update(
            game_dir=tw["directory"],
            game_version=tw["version"] or "",
            env=tw["env_vars"] or "",
            pre_launch=tw["pre_launch_command"] or "",
            launch_args=tw["launch_args"] or "",
            gamemode=bool(tw["use_gamemode"]),
            mangohud=bool(tw["use_mangohud"]),
            total_playtime=tw["total_playtime"] or 0,
        )
    if not cfg["game_dir"]:
        for d in (HOME / "Games/GenshinImpact", HOME / "Games/Genshin Impact"):
            if (d / GAME_EXE).is_file():
                cfg["game_dir"] = str(d)
                break
    cfg["proton"] = default_proton(find_protons())
    save_config(cfg)
    return cfg


def twintail_install():
    """Установка Геншина из базы TwintailLauncher (только чтение) или None."""
    if not TWINTAIL_DB.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{TWINTAIL_DB}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT * FROM install").fetchall()
        con.close()
    except sqlite3.Error as e:
        print(f"twintail: {e}", file=sys.stderr)
        return None
    for row in rows:
        if (Path(row["directory"]) / GAME_EXE).is_file():
            return dict(row)
    return None


def game_version(cfg):
    if not game_installed(cfg):
        return ""
    return cfg["game_version"] or sophon.read_installed_version(cfg["game_dir"])


def game_installed(cfg):
    return bool(cfg["game_dir"]) and (Path(cfg["game_dir"]) / GAME_EXE).is_file()


# ---------------------------------------------------------------- steam / proton


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def steam_libraries():
    libs = []
    for root in STEAM_ROOTS:
        if not (root / "steamapps").is_dir():
            continue
        root = root.resolve()
        if root not in libs:
            libs.append(root)
        vdf = root / "steamapps/libraryfolders.vdf"
        try:
            for p in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text()):
                p = Path(p).resolve()
                if p not in libs and (p / "steamapps").is_dir():
                    libs.append(p)
        except OSError:
            pass
    return libs


def steam_root():
    libs = steam_libraries()
    return libs[0] if libs else None


def find_protons():
    """{имя: путь} для всех Proton, которые видит Steam."""
    dirs = [Path("/usr/share/steam/compatibilitytools.d")]
    root = steam_root()
    if root:
        dirs.append(root / "compatibilitytools.d")
    dirs += [lib / "steamapps/common" for lib in steam_libraries()]
    found = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if (p / "proton").is_file():
                found.setdefault(p.name, p)
    return dict(sorted(found.items(), key=lambda kv: natural_key(kv[0])))


def default_proton(protons):
    names = list(protons)
    for tag in ("cachyos", "ge-proton"):
        match = [n for n in names if tag in n.lower()]
        if match:
            return match[-1]
    return names[-1] if names else ""


def required_runtime(proton):
    """(appid, путь) нужного Steam Linux Runtime; (None, None) если не нужен."""
    try:
        manifest = (proton / "toolmanifest.vdf").read_text()
    except OSError:
        return None, None
    m = re.search(r'"require_tool_appid"\s+"(\d+)"', manifest)
    if not m:
        return None, None
    appid = m.group(1)
    for lib in steam_libraries():
        acf = lib / f"steamapps/appmanifest_{appid}.acf"
        try:
            d = re.search(r'"installdir"\s+"([^"]+)"', acf.read_text())
        except OSError:
            continue
        path = lib / "steamapps/common" / d.group(1) if d else None
        if path and (path / "_v2-entry-point").is_file():
            return appid, path
    if appid in RUNTIMES:
        path = RUNTIME_DIR / RUNTIMES[appid][1]
        if (path / "_v2-entry-point").is_file():
            return appid, path
    return appid, None


def download_runtime(appid):
    """Скачивает Steam Linux Runtime с серверов Valve (для систем без Steam), сверяя sha256."""
    repo, name = RUNTIMES[appid]
    # Ссылки latest-* на CDN кешируются вразнобой с SHA256SUMS — берём каталог конкретной версии.
    images = f"https://repo.steampowered.com/{repo}/images"
    version = sophon.HTTP.request(f"{images}/latest-container-runtime-depot/VERSION.txt").decode().strip()
    base = f"{images}/{version}"
    sums = sophon.HTTP.request(f"{base}/SHA256SUMS").decode()
    m = re.search(rf"^([0-9a-f]{{64}}) \*?{name}\.tar\.xz$", sums, re.M)
    if not m:
        raise LaunchError("Не удалось скачать Steam Linux Runtime", "На сервере Valve нет контрольной суммы архива.")
    data = sophon.HTTP.request(f"{base}/{name}.tar.xz")
    if hashlib.sha256(data).hexdigest() != m.group(1):
        raise LaunchError("Не удалось скачать Steam Linux Runtime", "Контрольная сумма архива не совпала.")
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    tmp = RUNTIME_DIR / f".{name}.extract"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    subprocess.run(["tar", "-xJf", "-", "-C", str(tmp)], input=data, check=True)
    shutil.rmtree(RUNTIME_DIR / name, ignore_errors=True)
    (tmp / name).rename(RUNTIME_DIR / name)
    shutil.rmtree(tmp, ignore_errors=True)


def parse_env(text):
    env = {}
    for item in text.replace("\n", ";").split(";"):
        key, sep, value = item.strip().partition("=")
        if sep and key.strip():
            env[key.strip()] = value.strip()
    return env


def gamescope_argv(args, screen):
    """Параметры gamescope: свои из настроек, недостающие — по монитору (весь экран, его разрешение и частота)."""
    args = shlex.split(args)
    have = set(args)
    extra = []
    if screen:
        width, height, refresh = screen
        if not have & {"-W", "--output-width"} and not have & {"-H", "--output-height"}:
            extra += ["-W", str(width), "-H", str(height)]
        if refresh and not have & {"-r", "--nested-refresh"}:
            extra += ["-r", str(refresh)]
    if not have & {"-f", "--fullscreen", "-b", "--borderless"}:
        extra.append("-f")
    return ["gamescope", *extra, *args, "--"]


def build_launch(cfg, screen=None):
    game_dir = Path(cfg["game_dir"]).expanduser()
    exe = game_dir / GAME_EXE
    if not exe.is_file():
        raise LaunchError("Игра не найдена", f"Нет файла {GAME_EXE} в папке:\n{game_dir}\n\nУкажите папку игры в настройках.")

    protons = find_protons()
    if cfg["proton"] not in protons:
        cfg["proton"] = default_proton(protons)  # выбранный Proton пропал или ещё не был выбран
    proton = protons.get(cfg["proton"])
    if not proton:
        raise LaunchError("Proton не найден", "Выберите версию Proton в настройках. Новые версии ставятся через ProtonUp-Qt.")

    argv = [str(proton / "proton"), "waitforexitandrun", str(exe), *shlex.split(cfg["launch_args"])]
    tool_paths = [str(proton)]
    if cfg["use_runtime"]:
        appid, runtime = required_runtime(proton)
        if appid and not runtime:
            if appid in RUNTIMES:
                raise RuntimeMissing(appid)
            raise LaunchError(
                "Нет Steam Linux Runtime",
                f"{proton.name} требует runtime (Steam appid {appid}). Установите его через Steam "
                "(запустите любую игру с этим Proton) или отключите runtime в настройках.",
            )
        if runtime:
            argv = [str(runtime / "_v2-entry-point"), "--verb=waitforexitandrun", "--", *argv]
            tool_paths.append(str(runtime))
    if cfg["gamescope"]:
        if not shutil.which("gamescope"):
            raise LaunchError("Gamescope не установлен",
                              "Установите его (sudo pacman -S gamescope) или выключите Gamescope в настройках.")
        try:
            argv = [*gamescope_argv(cfg["gamescope_args"], screen), *argv]
        except ValueError as e:
            raise LaunchError("Ошибка в параметрах gamescope", f"{e}\n\nПроверьте поле «Параметры gamescope» в настройках.")
    if cfg["gamemode"] and shutil.which("gamemoderun"):
        argv.insert(0, "gamemoderun")

    prefix = Path(cfg["prefix"]).expanduser()
    prefix.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(
        STEAM_COMPAT_DATA_PATH=str(prefix),
        STEAM_COMPAT_CLIENT_INSTALL_PATH=str(steam_root() or ""),
        STEAM_COMPAT_INSTALL_PATH=str(game_dir),
        STEAM_COMPAT_LIBRARY_PATHS=str(game_dir),
        STEAM_COMPAT_TOOL_PATHS=":".join(tool_paths),
        STEAM_COMPAT_SHADER_PATH=str(prefix / "shadercache"),
        STEAM_COMPAT_APP_ID="0",
        SteamAppId="0",
        SteamGameId="0",
        **GAME_ENV,
    )
    if cfg["mangohud"]:
        env["MANGOHUD"] = "1"
    env.update(parse_env(cfg["env"]))
    return argv, env, game_dir


def screen_mode(widget):
    """(ширина, высота, частота) монитора с окном лаунчера в физических пикселях или None."""
    display = widget.get_display()
    surface = widget.get_surface()
    monitor = display.get_monitor_at_surface(surface) if surface else None
    if monitor is None:
        monitors = display.get_monitors()
        monitor = monitors.get_item(0) if monitors.get_n_items() else None
    if monitor is None:
        return None
    geo = monitor.get_geometry()
    scale = monitor.get_scale() if hasattr(monitor, "get_scale") else monitor.get_scale_factor()
    refresh = round(monitor.get_refresh_rate() / 1000) or None
    return round(geo.width * scale), round(geo.height * scale), refresh


def format_playtime(seconds):
    h, m = divmod(int(seconds) // 60, 60)
    return f"{h} ч {m} мин" if h else f"{m} мин"


def format_size(n):
    if n >= 1e9:
        return f"{n / 1e9:.1f} ГБ".replace(".", ",")
    return f"{n / 1e6:.0f} МБ"


def format_eta(seconds):
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600} ч {seconds % 3600 // 60} мин"
    if seconds >= 60:
        return f"{seconds // 60} мин"
    return "меньше минуты"


def open_path(path):
    Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(str(path)).get_uri(), None)


# ---------------------------------------------------------------- UI


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, win):
        super().__init__(title="Настройки")
        self.win = win
        self.cfg = win.cfg
        self.connect("closed", lambda *_: win.on_settings_changed())

        game = Adw.PreferencesPage(title="Игра", icon_name="input-gaming-symbolic")
        self.add(game)

        group = Adw.PreferencesGroup(title="Установка")
        game.add(group)
        self.dir_row = Adw.ActionRow(title="Папка игры", subtitle=self.cfg["game_dir"] or "не выбрана")
        self.dir_row.add_css_class("property")
        pick = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Выбрать")
        pick.add_css_class("flat")
        pick.connect("clicked", self.pick_game_dir)
        self.dir_row.add_suffix(pick)
        self.dir_row.set_activatable_widget(pick)
        group.add(self.dir_row)
        group.add(self.entry_row("launch_args", "Аргументы запуска"))

        group = Adw.PreferencesGroup(title="Производительность")
        game.add(group)
        has_gamemode = shutil.which("gamemoderun") is not None
        row = self.switch_row("gamemode", "GameMode", "Feral GameMode на время игры" if has_gamemode else "gamemode не установлен")
        row.set_sensitive(has_gamemode)
        group.add(row)
        group.add(self.switch_row("mangohud", "MangoHud", "Оверлей FPS и нагрузки"))
        has_gamescope = shutil.which("gamescope") is not None
        row = self.switch_row("gamescope", "Gamescope",
                              "Запуск игры внутри композитора gamescope" if has_gamescope else "gamescope не установлен")
        row.set_sensitive(has_gamescope or self.cfg["gamescope"])
        group.add(row)
        args_row = self.entry_row("gamescope_args", "Параметры gamescope (пусто — весь экран, как у монитора)")
        row.bind_property("active", args_row, "sensitive", GObject.BindingFlags.SYNC_CREATE)
        group.add(args_row)

        group = Adw.PreferencesGroup(title="Оформление", description="Как в официальном лаунчере, с серверов HoYoverse.")
        game.add(group)
        has_video = backdrop.supported is not False
        row = self.switch_row("live_background", "Живой фон", "Видео текущей версии; на время игры останавливается"
                              if has_video else "Нужны дополнительные пакеты")
        row.set_sensitive(has_video)
        group.add(row)
        group.add(self.switch_row("rotate_background", "Менять фон при запуске",
                                  "Фоны текущей версии по очереди; если выключить, останется тот, что сейчас"))
        if backdrop.missing:
            packages = Adw.ActionRow(title="Пакеты для видео", subtitle=", ".join(backdrop.missing))
            if backdrop.can_install():
                button = Gtk.Button(label="Установить", valign=Gtk.Align.CENTER, sensitive=not win.installing_packages)
                button.connect("clicked", lambda *_: (self.close(), win.install_video_packages()))
                packages.add_suffix(button)
            group.add(packages)
        group.add(self.switch_row("show_news", "Новости и соцсети", "Баннеры, события и ссылки поверх фона"))

        compat = Adw.PreferencesPage(title="Совместимость", icon_name="applications-system-symbolic")
        self.add(compat)

        group = Adw.PreferencesGroup(title="Proton", description="Используются те же Proton, что и в Steam.")
        compat.add(group)
        self.protons = list(find_protons())
        proton_row = Adw.ComboRow(title="Версия", model=Gtk.StringList.new(self.protons))
        if self.cfg["proton"] in self.protons:
            proton_row.set_selected(self.protons.index(self.cfg["proton"]))
        proton_row.connect("notify::selected", self.on_proton_selected)
        group.add(proton_row)
        group.add(self.switch_row("use_runtime", "Steam Linux Runtime", "Запуск в контейнере, как в Steam (рекомендуется)"))

        group = Adw.PreferencesGroup(title="Префикс Wine")
        compat.add(group)
        prefix_row = Adw.ActionRow(title="Папка префикса", subtitle=self.cfg["prefix"])
        prefix_row.add_css_class("property")
        open_btn = Gtk.Button(icon_name="folder-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Открыть")
        open_btn.add_css_class("flat")
        open_btn.connect("clicked", lambda *_: open_path(self.cfg["prefix"]) if Path(self.cfg["prefix"]).exists() else None)
        prefix_row.add_suffix(open_btn)
        group.add(prefix_row)

        group = Adw.PreferencesGroup(title="Дополнительно")
        compat.add(group)
        group.add(self.entry_row("env", "Переменные окружения (VAR=1; VAR2=2)"))
        group.add(self.entry_row("pre_launch", "Команда перед запуском"))

    def switch_row(self, key, title, subtitle):
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=self.cfg[key])
        row.connect("notify::active", lambda r, _: self.cfg.__setitem__(key, r.get_active()))
        return row

    def entry_row(self, key, title):
        row = Adw.EntryRow(title=title, text=self.cfg[key])
        row.connect("changed", lambda r: self.cfg.__setitem__(key, r.get_text()))
        return row

    def on_proton_selected(self, row, _):
        if self.protons:
            self.cfg["proton"] = self.protons[row.get_selected()]

    def pick_game_dir(self, *_):
        dialog = Gtk.FileDialog(title="Папка Genshin Impact")
        if self.cfg["game_dir"]:
            dialog.set_initial_folder(Gio.File.new_for_path(self.cfg["game_dir"]))
        dialog.select_folder(self.win, None, self.on_game_dir_picked)

    def on_game_dir_picked(self, dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = folder.get_path()
        if not (Path(path) / GAME_EXE).is_file():
            self.add_toast(Adw.Toast(title=f"В этой папке нет {GAME_EXE}"))
            return
        if path != self.cfg["game_dir"]:
            self.cfg["game_version"] = ""  # перечитаем из config.ini
        self.cfg["game_dir"] = path
        self.dir_row.set_subtitle(path)


CSS = """
window.paimon { background: linear-gradient(160deg, #1d2a52, #0d0e1a 70%); }
headerbar.transparent { background: none; box-shadow: none; color: white; }
headerbar.transparent windowcontrols button { color: white; }

.bottom-shade {
  min-height: 220px;
  background-image: linear-gradient(to top, rgba(8, 9, 20, 0.72) 0%, rgba(8, 9, 20, 0.35) 50%, rgba(8, 9, 20, 0) 100%);
}
.status-title { color: white; font-size: 17px; font-weight: 800; text-shadow: 0 1px 6px rgba(8, 9, 20, 0.8); }
.status-sub { color: rgba(255, 255, 255, 0.85); font-size: 13px; text-shadow: 0 1px 5px rgba(8, 9, 20, 0.9); }
.status-sub.error { color: #ff8f8f; }

.action-button {
  min-width: 216px; min-height: 52px; padding: 0 28px 0 11px; border-radius: 99px;
  font-size: 17px; font-weight: 700; color: #1d1a10;
  background: #ffdb29; box-shadow: 0 6px 20px rgba(0, 0, 0, 0.28);
  transition: background-color 120ms ease-out;
}
.action-button:hover { background: #ffe45c; }
.action-button:active { background: #efc91a; }
.action-button:disabled { color: rgba(29, 26, 16, 0.55); background: rgba(240, 208, 60, 0.75); }
.action-button.secondary { color: white; background: rgba(28, 30, 48, 0.88); }
.action-button.secondary:hover { background: rgba(48, 51, 76, 0.92); }
.action-icon { min-width: 32px; min-height: 32px; border-radius: 99px; color: #ffdb29; background-color: #1d1a10; }
.action-button.secondary .action-icon { color: #1d1a10; background-color: #ffdb29; }

.round > button, button.round {
  padding: 0; border-radius: 99px; color: white; background: rgba(28, 30, 48, 0.82); box-shadow: none;
  transition: background-color 120ms ease-out;
}
.round > button:hover, button.round:hover { background: rgba(48, 51, 76, 0.92); }
.dock-icon > button { min-width: 52px; min-height: 52px; }
button.video-toggle { min-width: 38px; min-height: 38px; }

.preload-button {
  min-height: 36px; padding: 0 16px; border-radius: 11px; color: #f6d77a; font-weight: 600;
  background-color: rgba(14, 15, 30, 0.62); box-shadow: inset 0 0 0 1px rgba(246, 215, 122, 0.35);
}
.preload-button:hover { background-color: rgba(30, 31, 50, 0.75); }
.preload-button:disabled { color: rgba(255, 224, 138, 0.7); }

.dl-progress trough { min-height: 8px; border-radius: 4px; background-color: rgba(255, 255, 255, 0.14); }
.dl-progress progress { min-height: 8px; border-radius: 4px; background-image: linear-gradient(90deg, #f2bd38, #ffe590); }
""" + news.CSS

JOB_TITLES = {"update": "Обновление", "preload": "Предзагрузка", "verify": "Проверка файлов", "install": "Установка"}


class LauncherWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME, default_width=1180, default_height=664)
        self.set_size_request(880, 500)
        self.add_css_class("paimon")
        self.cfg = load_config()
        self.process = None
        self.started_at = 0.0
        self.job = None
        self.paused_mode = None
        self.update_info = None
        self.update_error = None
        self.checking = False
        self.launcher_release = None    # новый релиз лаунчера на GitHub
        self.launcher_installed = None  # релиз уже установлен, ждёт перезапуска
        self.launcher_busy = False

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView(extend_content_to_top_edge=True)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        header = Adw.HeaderBar(title_widget=Gtk.Box())
        header.add_css_class("transparent")
        settings_btn = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="Настройки",
                                  action_name="app.preferences")
        header.pack_end(settings_btn)
        view.add_top_bar(header)

        overlay = Gtk.Overlay()
        view.set_content(overlay)
        self.feed = hoyoplay.Feed()
        self.shown_background = ""
        self.rotating = self.cfg["rotate_background"]
        self.installing_packages = False
        self.backdrop = backdrop.Backdrop()
        self.backdrop.connect("support-checked", lambda *_: self.offer_video_packages())
        self.backdrop.set_video_enabled(self.cfg["live_background"])
        overlay.set_child(self.backdrop)
        shade = Gtk.Box(valign=Gtk.Align.END, can_target=False)
        shade.add_css_class("bottom-shade")
        overlay.add_overlay(shade)

        # Кнопки под названием версии: оно нарисовано на фоне, поэтому и место считаем от фона.
        self.review_btn = news.ReviewButton()
        overlay.add_overlay(self.review_btn)
        self.version_row = Gtk.Box(spacing=14)
        self.video_btn = Gtk.Button(valign=Gtk.Align.CENTER, visible=False)
        self.video_btn.add_css_class("round")
        self.video_btn.add_css_class("video-toggle")
        self.video_btn.connect("clicked", lambda *_: self.backdrop.set_paused(not self.backdrop.paused))
        self.version_row.append(self.video_btn)
        self.background_dots = news.Dots(self.pick_background, "Фон")
        self.background_dots.add_css_class("banner-dots")
        self.background_dots.set_valign(Gtk.Align.CENTER)
        self.version_row.append(self.background_dots)
        overlay.add_overlay(self.version_row)
        self.backdrop.connect("video-changed", lambda *_: self.refresh_video_button())

        self.news_card = news.NewsCard()
        overlay.add_overlay(self.news_card)
        overlay.connect("get-child-position", self.place_child)

        self.social = news.SocialBar()
        self.social.set_halign(Gtk.Align.END)
        self.social.set_valign(Gtk.Align.START)
        self.social.set_margin_top(58)
        self.social.set_margin_end(12)
        overlay.add_overlay(self.social)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.END,
                         valign=Gtk.Align.END, margin_end=64, margin_bottom=40)
        overlay.add_overlay(bottom)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, width_request=330)
        bottom.append(info)
        self.preload_btn = Gtk.Button(halign=Gtk.Align.END, visible=False, margin_bottom=8)
        self.preload_btn.add_css_class("preload-button")
        self.preload_btn.connect("clicked", lambda *_: self.start_job("preload"))
        info.append(self.preload_btn)
        self.status_title = Gtk.Label(xalign=1, ellipsize=Pango.EllipsizeMode.END)
        self.status_title.add_css_class("status-title")
        info.append(self.status_title)
        self.progress = Gtk.ProgressBar(visible=False, margin_top=5, margin_bottom=4)
        self.progress.add_css_class("dl-progress")
        info.append(self.progress)
        self.status_sub = Gtk.Label(xalign=1, justify=Gtk.Justification.RIGHT, wrap=True, lines=2,
                                    ellipsize=Pango.EllipsizeMode.END, max_width_chars=44)
        self.status_sub.add_css_class("status-sub")
        info.append(self.status_sub)

        menu = Gio.Menu()
        menu.append("Настройки", "app.preferences")
        menu.append("Проверить файлы игры", "app.verify")
        section = Gio.Menu()
        section.append("Открыть папку игры", "app.open-game-dir")
        section.append("Открыть снимки экрана", "app.open-screenshots")
        section.append("Открыть лог игры", "app.open-log")
        menu.append_section(None, section)
        self.launcher_section = Gio.Menu()
        self.launcher_section.append("Проверить обновления лаунчера", "app.update-launcher")
        self.launcher_section.append("О программе", "app.about")
        menu.append_section(None, self.launcher_section)
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, valign=Gtk.Align.CENTER,
                                  tooltip_text="Меню", direction=Gtk.ArrowType.UP)
        menu_btn.add_css_class("dock-icon")
        menu_btn.add_css_class("round")
        dock = Gtk.Box(spacing=10, halign=Gtk.Align.END)
        bottom.append(dock)

        self.action_icon = Gtk.Image(pixel_size=16, valign=Gtk.Align.CENTER)
        self.action_icon.add_css_class("action-icon")
        self.action_label = Gtk.Label(hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        content = Gtk.Box(spacing=10)
        content.append(self.action_icon)
        content.append(self.action_label)
        self.action_btn = Gtk.Button(child=content)
        self.action_btn.add_css_class("action-button")
        self.action_btn.connect("clicked", self.on_action)
        dock.append(self.action_btn)
        dock.append(menu_btn)

        low = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-height: 625px"))
        low.add_setter(self.news_card.stack, "visible", False)  # в низком окне остаются только новости
        low.add_setter(self.news_card.dots, "opacity", 0)
        low.add_setter(self.social, "spacing", 0)
        self.add_breakpoint(low)

        self.connect("close-request", self.on_close_request)
        self.connect("notify::suspended", lambda *_: self.update_activity())
        self.load_feed()
        self.refresh()
        self.check_updates()
        self.check_launcher_update()
        GLib.timeout_add_seconds(3 * 3600, lambda: self.check_updates() or self.check_launcher_update() or self.load_feed() or True)

    # ---- состояние

    def state(self):
        if self.process:
            return "running"
        if self.job:
            return "job"
        if self.paused_mode:
            return "paused"
        if not game_installed(self.cfg):
            return "missing"
        if self.update_info and self.update_info.update_available:
            return "update"
        return "ready"

    def refresh(self):
        state = self.state()
        version = game_version(self.cfg)
        playtime = self.cfg["total_playtime"]
        sub = f"Наиграно {format_playtime(playtime)}" if playtime else ""
        sub_error = False
        label, primary, sensitive = "Играть", True, True

        if state == "running":
            title = "Игра запущена"
            label, primary = "Остановить", False
        elif state == "job":
            title = f"{JOB_TITLES[self.job.mode]}{' до ' + self.job.target if self.job.target else ''}"
            label, primary = "Пауза", False
            sub = "Подготовка…"
        elif state == "paused":
            title = f"{JOB_TITLES[self.paused_mode]} на паузе"
            sub = "Можно продолжить с того же места"
            label = "Продолжить"
        elif state == "missing":
            title = "Игра не установлена"
            sub = "Выберите папку для установки или укажите уже установленную игру в настройках"
            label = "Установить"
        elif state == "update":
            info = self.update_info
            title = f"Доступно обновление {info.latest}"
            sub = f"Версия {info.installed} · загрузка ~{format_size(info.download_size)}"
            label = "Обновить"
        else:
            title = f"Версия {version}" if version else "Genshin Impact"
            if self.checking:
                sub = " · ".join(filter(None, [sub, "проверка обновлений…"]))
            elif self.update_error:
                sub, sub_error = f"Не удалось проверить обновления: {self.update_error}", True

        self.status_title.set_label(title)
        self.status_sub.set_label(sub)
        if sub_error:
            self.status_sub.add_css_class("error")
        else:
            self.status_sub.remove_css_class("error")
        self.progress.set_visible(state in ("job", "paused"))
        self.set_action(label, {"running": "media-playback-stop-symbolic", "job": "media-playback-pause-symbolic",
                                "missing": "folder-download-symbolic", "update": "folder-download-symbolic",
                                }.get(state, "media-playback-start-symbolic"))
        self.action_btn.set_sensitive(sensitive)
        self.update_activity()
        if primary:
            self.action_btn.remove_css_class("secondary")
        else:
            self.action_btn.add_css_class("secondary")

        info = self.update_info
        show_preload = bool(info and info.preload_tag) and state in ("ready", "update")
        self.preload_btn.set_visible(show_preload)
        if show_preload:
            if info.preload_done:
                self.preload_btn.set_label(f"Предзагрузка {info.preload_tag} готова")
                self.preload_btn.set_sensitive(False)
            else:
                self.preload_btn.set_label(f"Предзагрузка {info.preload_tag} · {format_size(info.preload_size)}")
                self.preload_btn.set_sensitive(True)

    def set_action(self, label, icon=None):
        self.action_label.set_label(label)
        if icon:
            self.action_icon.set_from_icon_name(icon)

    def on_action(self, *_):
        state = self.state()
        if state == "running":
            self.stop_game()
        elif state == "job":
            self.job.stop()
            self.action_btn.set_sensitive(False)
        elif state == "paused":
            self.start_job(self.paused_mode)
        elif state == "missing":
            self.choose_install_dir()
        elif state == "update":
            self.start_job("update")
        else:
            self.on_play()

    def on_settings_changed(self):
        if self.rotating and not self.cfg["rotate_background"]:
            self.remember_background(self.shown_background)
        self.rotating = self.cfg["rotate_background"]
        save_config(self.cfg)
        self.backdrop.set_video_enabled(self.cfg["live_background"])
        self.apply_feed()
        self.refresh()
        self.check_updates()

    def show_error(self, heading, body):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("ok", "Понятно")
        dialog.present(self)

    def open_screenshots(self):
        folder = Path(self.cfg["game_dir"]) / "ScreenShot"
        if self.cfg["game_dir"] and folder.is_dir():
            open_path(folder)
        else:
            self.toast("Снимков экрана пока нет")

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text))

    # ---- фон, баннеры и новости

    def load_feed(self):
        """Сразу показать сохранённое, затем спросить у сервера свежее."""
        if not self.feed.backgrounds:
            self.feed = hoyoplay.cached()
            self.apply_feed()

        def work():
            try:
                feed = hoyoplay.fetch()
            except Exception as e:
                print(f"hoyoplay: {e}", file=sys.stderr)
                return
            GLib.idle_add(done, feed)
            if self.cfg["rotate_background"]:
                hoyoplay.prefetch(feed, video=self.cfg["live_background"])

        def done(feed):
            self.feed = feed
            self.apply_feed()
            OLD_BACKGROUND_FILE.unlink(missing_ok=True)

        threading.Thread(target=work, daemon=True).start()

    def background_index(self):
        ids = [b.id for b in self.feed.backgrounds]
        if not self.cfg["rotate_background"]:
            return ids.index(self.cfg["background_id"]) if self.cfg["background_id"] in ids else 0
        if self.shown_background in ids:
            return ids.index(self.shown_background)  # до закрытия лаунчера фон сам не меняется
        if self.cfg["last_background"] not in ids:
            return 0  # новая версия игры — начинаем с главного
        start = ids.index(self.cfg["last_background"]) + 1
        order = [i % len(ids) for i in range(start, start + len(ids))]
        # Сначала уже скачанные: они появятся сразу и без сети.
        return next((i for i in order if hoyoplay.local(self.feed.backgrounds[i].image)), order[0])

    def apply_feed(self):
        feed, show = self.feed, self.cfg["show_news"]
        if feed.backgrounds:
            index = self.background_index()
            self.shown_background = feed.backgrounds[index].id
            if self.cfg["rotate_background"] and self.cfg["last_background"] != self.shown_background:
                self.cfg["last_background"] = self.shown_background
                save_config(self.cfg)
            self.backdrop.show_background(feed.backgrounds[index])
            self.review_btn.set_background(feed.backgrounds[index])
            if len(self.background_dots.buttons) != len(feed.backgrounds):
                self.background_dots.set_count(len(feed.backgrounds))
            self.background_dots.set_current(index)
        self.news_card.set_feed(feed if show else hoyoplay.Feed())
        self.social.set_feed(feed)
        self.social.set_opacity(1 if show else 0)
        self.social.set_can_target(show)

    def remember_background(self, background_id):
        # Первый фон — главный: не запоминаем его, чтобы с новой версией показать новый.
        main = self.feed.backgrounds[0].id if self.feed.backgrounds else ""
        self.cfg["background_id"] = "" if background_id == main else background_id

    def pick_background(self, index):
        self.shown_background = self.feed.backgrounds[index].id
        if not self.cfg["rotate_background"]:
            self.remember_background(self.shown_background)
            save_config(self.cfg)
        self.apply_feed()

    def refresh_video_button(self):
        paused = self.backdrop.paused
        self.video_btn.set_visible(self.backdrop.has_video())
        self.video_btn.set_icon_name("media-playback-start-symbolic" if paused else "media-playback-pause-symbolic")
        self.video_btn.set_tooltip_text("Включить видео" if paused else "Остановить видео")

    def offer_video_packages(self):
        """После обновления или на новом компьютере: один раз предложить поставить пакеты для видео."""
        if (not backdrop.missing or not backdrop.can_install() or self.installing_packages
                or self.cfg["video_packages_asked"] or not self.cfg["live_background"]):
            return
        dialog = Adw.AlertDialog(
            heading="Включить живой фон?",
            body=("Для видео на фоне нужны пакеты из репозитория системы:\n" + ", ".join(backdrop.missing)
                  + "\n\nЛаунчер установит их сам, система попросит пароль."))
        dialog.add_response("later", "Не сейчас")
        dialog.add_response("install", "Установить")
        dialog.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("install")
        dialog.set_close_response("later")

        def on_response(d, result):
            answer = d.choose_finish(result)
            self.cfg["video_packages_asked"] = True  # дальше — кнопкой в настройках
            save_config(self.cfg)
            if answer == "install":
                self.install_video_packages()

        dialog.choose(self, None, on_response)

    def install_video_packages(self):
        if self.installing_packages:
            return
        self.installing_packages = True
        progress = Adw.Toast(title="Устанавливаю пакеты для видео…", timeout=0)
        self.toasts.add_toast(progress)

        def work():
            try:
                error = backdrop.install_missing()
            except OSError as e:
                error = str(e)
            GLib.idle_add(done, error)

        def done(error):
            self.installing_packages = False
            progress.dismiss()
            if error:
                self.show_error("Не удалось установить пакеты", error)
                return
            self.toast("Пакеты установлены, включаю живой фон")
            self.backdrop.check_support()

        threading.Thread(target=work, daemon=True).start()

    def update_activity(self):
        """Во время игры и пока окна не видно, фон и баннеры ничего не тратят."""
        self.backdrop.set_blocked(self.process is not None)
        self.backdrop.set_suspended(self.is_suspended())
        self.news_card.set_active(self.process is None and not self.is_suspended())

    def place_child(self, overlay, child, rect):
        """Положение кнопок и карточки относительно рисунка фона 2560×1440, вписанного с обрезкой."""
        width, height = overlay.get_width(), overlay.get_height()
        scale = max(width / 2560, height / 1440)
        left = max(round((width - 2560 * scale) / 2 + 256 * scale), 24)
        review_width, review_height = round(228 * scale), round(80 * scale)
        top = round((height - 1440 * scale) / 2 + 598 * scale)
        if child is self.review_btn:
            rect.x, rect.y, rect.width, rect.height = left, top, review_width, review_height
            return True
        if child is self.version_row:
            rect.width = child.measure(Gtk.Orientation.HORIZONTAL, -1).natural
            rect.height = child.measure(Gtk.Orientation.VERTICAL, -1).natural
            rect.x = left + (review_width + 14 if self.review_btn.get_visible() else 0)
            rect.y = top + (review_height - rect.height) // 2
            return True
        if child is self.news_card:
            rect.width = min(max(round(768 * scale), 340), 460)
            rect.height = child.measure(Gtk.Orientation.VERTICAL, rect.width).natural
            rect.x, rect.y = left, height - 40 - rect.height
            return True
        return False

    # ---- обновления

    def check_updates(self):
        if self.checking or self.job or not game_installed(self.cfg):
            return
        self.checking = True
        self.refresh()
        game_dir, installed = self.cfg["game_dir"], game_version(self.cfg)

        def work():
            try:
                info, error = sophon.check_updates(game_dir, installed), None
            except Exception as e:
                info, error = None, str(e)
            GLib.idle_add(done, info, error)

        def done(info, error):
            self.checking = False
            self.update_error = error
            if info:
                self.update_info = info
            self.refresh()

        threading.Thread(target=work, daemon=True).start()

    # ---- обновление самого лаунчера

    def set_launcher_menu_label(self, label):
        self.launcher_section.remove(0)
        self.launcher_section.insert(0, label, "app.update-launcher")

    def check_launcher_update(self, manual=False):
        if self.launcher_busy or self.launcher_installed:
            return
        self.launcher_busy = True

        def work():
            try:
                release, error = selfupdate.check(VERSION), None
            except Exception as e:
                release, error = None, str(e)
            GLib.idle_add(done, release, error)

        def done(release, error):
            self.launcher_busy = False
            if error:
                print(f"launcher update: {error}", file=sys.stderr)
                if manual:
                    self.show_error("Не удалось проверить обновления лаунчера", error)
                return
            known = self.launcher_release
            self.launcher_release = release
            self.set_launcher_menu_label(
                f"Обновить лаунчер до {release['label']}" if release else "Проверить обновления лаунчера")
            if manual:
                if release:
                    self.ask_launcher_update()
                else:
                    self.toast(f"Установлена последняя версия лаунчера ({VERSION})")
            elif release and (not known or known["version"] != release["version"]):
                self.toasts.add_toast(Adw.Toast(
                    title=f"Доступна новая версия лаунчера {release['label']}",
                    button_label="Обновить", action_name="app.update-launcher", timeout=0))

        threading.Thread(target=work, daemon=True).start()

    def on_update_launcher(self):
        if self.launcher_busy:
            return
        if self.launcher_installed:
            self.ask_launcher_restart()
        elif self.launcher_release:
            self.ask_launcher_update()
        else:
            self.check_launcher_update(manual=True)

    def launcher_restart_blocked(self):
        if self.process or self.job:
            self.show_error("Сейчас нельзя", "После обновления лаунчер перезапускается. Закройте игру "
                            "и дождитесь окончания загрузки или поставьте её на паузу.")
            return True
        return False

    def ask_launcher_update(self):
        release = self.launcher_release
        if self.launcher_restart_blocked():
            return
        notes = release["notes"]
        if len(notes) > 600:
            notes = notes[:600].rstrip() + "…"
        body = (f"Установлена версия {VERSION}, доступна {release['label']}. Обновятся только файлы "
                "лаунчера: игра, настройки и префикс останутся как есть. Если вы правили код лаунчера "
                "вручную, эти правки будут заменены (прежние файлы сохранятся в .backup).")
        dialog = Adw.AlertDialog(heading="Обновить лаунчер?", body=body + (f"\n\n{notes}" if notes else ""))
        dialog.add_response("cancel", "Не сейчас")
        dialog.add_response("update", "Обновить")
        dialog.set_response_appearance("update", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("update")
        dialog.set_close_response("cancel")
        dialog.choose(self, None, lambda d, r: d.choose_finish(r) == "update" and self.install_launcher_update(release))

    def install_launcher_update(self, release):
        if self.launcher_busy or self.launcher_restart_blocked():
            return
        self.launcher_busy = True
        self.set_launcher_menu_label("Обновление лаунчера…")

        def work():
            try:
                selfupdate.install(release)
                error = None
            except Exception as e:
                error = str(e)
            GLib.idle_add(done, error)

        def done(error):
            self.launcher_busy = False
            if error:
                self.set_launcher_menu_label(f"Обновить лаунчер до {release['label']}")
                self.show_error("Не удалось обновить лаунчер", error)
                return
            self.launcher_installed = release
            self.set_launcher_menu_label(f"Перезапустить лаунчер ({release['label']})")
            self.ask_launcher_restart()

        threading.Thread(target=work, daemon=True).start()

    def ask_launcher_restart(self):
        release = self.launcher_installed
        dialog = Adw.AlertDialog(heading=f"Лаунчер обновлён до {release['label']}",
                                 body="Новая версия заработает после перезапуска лаунчера.")
        dialog.add_response("later", "Позже")
        dialog.add_response("restart", "Перезапустить")
        dialog.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("restart")
        dialog.set_close_response("later")

        def on_response(d, result):
            if d.choose_finish(result) == "restart" and not self.launcher_restart_blocked():
                self.get_application().restart()

        dialog.choose(self, None, on_response)

    def start_job(self, mode):
        if self.process:
            self.show_error("Игра запущена", "Закройте игру перед обновлением.")
            return
        voices = self.cfg["voices"] or sophon.installed_voices(self.cfg["game_dir"]) or ["en-us"]
        self.job = sophon.Job(mode, self.cfg["game_dir"], game_version(self.cfg), STATE_DIR, voices)
        self.paused_mode = None
        self.job.start()
        self.get_application().hold()
        self.refresh()
        GLib.timeout_add(500, self.poll_job)

    def poll_job(self):
        job = self.job
        s = job.snapshot()
        if not s["finished"]:
            self.status_title.set_label(f"{JOB_TITLES[job.mode]}{' до ' + s['target'] if s['target'] else ''}")
            if s["total"]:
                self.progress.set_fraction(min(s["done"] / s["total"], 1))
                parts = [s["phase_label"], f"{format_size(s['done'])} из {format_size(s['total'])}"]
                if s["phase"] == "download" and s["speed"] > 0:
                    parts.append(f"{format_size(s['speed'])}/с")
                    parts.append(f"осталось {format_eta((s['total'] - s['done']) / s['speed'])}")
                elif s["phase"] == "scan":
                    parts.append(f"файлов {s['files_done']} из {s['files_total']}")
                self.status_sub.set_label(" · ".join(parts))
            else:
                self.progress.pulse()
                self.status_sub.set_label(f"{s['phase_label']}…")
            return True

        self.job = None
        self.get_application().release()
        if s["error"]:
            self.paused_mode = job.mode
            self.show_error(f"{JOB_TITLES[job.mode]}: ошибка", s["error"])
        elif s["cancelled"]:
            self.paused_mode = job.mode
        else:
            if job.mode != "preload":
                self.cfg["game_version"] = s["target"]
                save_config(self.cfg)
            self.toast({"update": f"Игра обновлена до {s['target']}", "preload": "Предзагрузка завершена",
                        "verify": "Файлы игры проверены и исправлены", "install": "Игра установлена"}[job.mode])
            self.update_info = None
        if not self.get_visible():
            self.close()
            return False
        self.refresh()
        self.check_updates()
        return False

    def choose_install_dir(self):
        dialog = Gtk.FileDialog(title="Куда установить Genshin Impact")
        if (HOME / "Games").is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(HOME / "Games")))

        def on_picked(d, result):
            try:
                folder = Path(d.select_folder_finish(result).get_path())
            except GLib.Error:
                return
            if (folder / GAME_EXE).is_file():
                self.cfg["game_dir"] = str(folder)
                self.cfg["game_version"] = ""
                self.on_settings_changed()
                self.toast("Найдена установленная игра")
                return
            if any(folder.iterdir()):
                folder = folder / "GenshinImpact"
            self.cfg["game_dir"] = str(folder)
            self.cfg["game_version"] = ""
            self.cfg["voices"] = self.cfg["voices"] or ["en-us"]
            save_config(self.cfg)
            self.start_job("install")

        dialog.select_folder(self, None, on_picked)

    # ---- запуск игры

    def on_play(self, *_):
        prefix = Path(self.cfg["prefix"]).expanduser()
        tw = twintail_install()
        tw_prefix = Path(tw["runner_prefix_path"]) if tw and tw.get("runner_prefix_path") else None
        if not (prefix / "pfx").is_dir() and tw_prefix and (tw_prefix / "pfx").is_dir():
            self.ask_prefix_import(tw_prefix)
        else:
            self.launch()

    def ask_prefix_import(self, tw_prefix):
        dialog = Adw.AlertDialog(
            heading="Префикс ещё не создан",
            body="Можно перенести префикс из TwintailLauncher: сохранятся вход в аккаунт и настройки графики. "
            "Или создать новый, чистый префикс.",
        )
        dialog.add_response("cancel", "Отмена")
        dialog.add_response("fresh", "Создать новый")
        dialog.add_response("import", "Перенести")
        dialog.set_response_appearance("import", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("import")
        dialog.set_close_response("cancel")

        def on_response(d, result):
            answer = d.choose_finish(result)
            if answer == "import":
                self.import_prefix(tw_prefix)
            elif answer == "fresh":
                self.launch()

        dialog.choose(self, None, on_response)

    def import_prefix(self, src):
        dst = Path(self.cfg["prefix"]).expanduser()
        self.action_btn.set_sensitive(False)
        self.set_action("Копирование…")

        def work():
            dst.mkdir(parents=True, exist_ok=True)
            res = subprocess.run(["cp", "-a", "--reflink=auto", f"{src}/.", str(dst)], capture_output=True, text=True)
            GLib.idle_add(done, res)

        def done(res):
            if res.returncode != 0:
                self.refresh()
                self.show_error("Не удалось скопировать префикс", res.stderr.strip())
            else:
                self.launch()

        threading.Thread(target=work, daemon=True).start()

    def launch(self):
        try:
            argv, env, cwd = build_launch(self.cfg, screen_mode(self))
        except RuntimeMissing as e:
            self.fetch_runtime(e.appid)
            return
        except LaunchError as e:
            self.refresh()
            self.show_error(e.heading, e.body)
            return

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        log = open(LOG_FILE, "w")
        log.write(f"# {time.strftime('%F %T')}\n# {shlex.join(argv)}\n\n")
        log.flush()

        if self.cfg["pre_launch"].strip():
            try:
                subprocess.run(self.cfg["pre_launch"], shell=True, cwd=cwd, env=env, stdout=log, stderr=log, timeout=60)
            except subprocess.TimeoutExpired:
                log.write("# pre-launch command timed out\n")

        try:
            self.process = subprocess.Popen(argv, env=env, cwd=cwd, stdout=log, stderr=log, start_new_session=True)
        except OSError as e:
            log.close()
            self.refresh()
            self.show_error("Не удалось запустить", str(e))
            return
        log.close()
        self.started_at = time.monotonic()
        self.get_application().hold()
        self.refresh()
        threading.Thread(target=self.wait_game, args=(self.process,), daemon=True).start()

    def fetch_runtime(self, appid):
        """Steam не установлен — один раз скачиваем рантайм сами и запускаем игру."""
        self.action_btn.set_sensitive(False)
        self.set_action("Подготовка…")
        self.status_sub.set_label("Скачивание Steam Linux Runtime с серверов Valve (~170 МБ, один раз)")

        def work():
            try:
                download_runtime(appid)
                error = None
            except LaunchError as e:
                error = (e.heading, e.body)
            except Exception as e:
                error = ("Не удалось скачать Steam Linux Runtime", str(e))
            GLib.idle_add(done, error)

        def done(error):
            if error:
                self.refresh()
                self.show_error(*error)
            else:
                self.launch()

        threading.Thread(target=work, daemon=True).start()

    def wait_game(self, proc):
        code = proc.wait()
        GLib.idle_add(self.on_game_exit, code)

    def on_game_exit(self, code):
        played = time.monotonic() - self.started_at
        self.process = None
        self.cfg["total_playtime"] += int(played)
        save_config(self.cfg)
        self.get_application().release()
        if not self.get_visible():
            self.close()
            return
        self.refresh()
        if code != 0 and played < 20:
            self.show_error("Игра закрылась с ошибкой", f"Код выхода {code}. Подробности — в логе:\n{LOG_FILE}")

    def stop_game(self):
        if self.process:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            self.action_btn.set_sensitive(False)

    def on_close_request(self, *_):
        if self.process or self.job:
            # Игра или загрузка идёт — прячемся и работаем в фоне.
            self.set_visible(False)
            return True
        return False


class LauncherApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        GLib.set_application_name(APP_NAME)
        self.window = None
        self.restart_requested = False

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        display = Gdk.Display.get_default()
        Gtk.IconTheme.get_for_display(display).add_search_path(str(Path(__file__).resolve().parent / "data/icons"))
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        for name, callback, accels in (
            ("preferences", self.on_preferences, ["<Ctrl>comma"]),
            ("verify", self.on_verify, []),
            ("open-game-dir", lambda *_: self.window.cfg["game_dir"] and open_path(self.window.cfg["game_dir"]), []),
            ("open-screenshots", lambda *_: self.window.open_screenshots(), []),
            ("open-log", lambda *_: LOG_FILE.is_file() and open_path(LOG_FILE), []),
            ("update-launcher", lambda *_: self.window.on_update_launcher(), []),
            ("about", self.on_about, []),
            ("quit", lambda *_: self.window.close(), ["<Ctrl>q"]),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)

    def do_activate(self):
        if not self.window:
            self.window = LauncherWindow(self)
        self.window.present()

    def restart(self):
        """Выйти и сразу запустить лаунчер заново (уже с новыми модулями)."""
        self.restart_requested = True
        self.quit()

    def on_preferences(self, *_):
        PreferencesDialog(self.window).present(self.window)

    def on_verify(self, *_):
        win = self.window
        if win.state() not in ("ready", "update", "paused"):
            return
        dialog = Adw.AlertDialog(
            heading="Проверить файлы игры?",
            body="Лаунчер пересчитает контрольные суммы всех файлов (~140 ГБ, несколько минут) "
            "и скачает заново только повреждённые или устаревшие.",
        )
        dialog.add_response("cancel", "Отмена")
        dialog.add_response("verify", "Проверить")
        dialog.set_response_appearance("verify", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")
        dialog.choose(win, None, lambda d, r: d.choose_finish(r) == "verify" and win.start_job("verify"))

    def on_about(self, *_):
        Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=VERSION,
            comments="Paimon — прозрачный лаунчер Genshin Impact для Linux.\n"
            "Установка и обновления — через официальный API HoYoPlay, запуск — через Proton и Steam Linux Runtime.",
            license_type=Gtk.License.MIT_X11,
            website=f"https://github.com/{selfupdate.REPO}",
        ).present(self.window)


if __name__ == "__main__":
    app = LauncherApp()
    code = app.run(sys.argv)
    if app.restart_requested:
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
    sys.exit(code)
