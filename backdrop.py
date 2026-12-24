"""Живой фон окна: видео версии по кругу, под ним — статичная картинка.

Видео играет GStreamer прямо в сцену GTK (gtk4paintablesink), декодирует видеокарта,
которая рисует рабочий стол. Если чего-то не хватает — плагинов, видео, сети, —
остаётся статичный фон. Пока окна не видно или идёт игра, видео не декодируется.
"""

import shutil
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, GObject, Graphene, Gtk  # noqa: E402

import hoyoplay  # noqa: E402

Gst = None              # подключается в check_support()
FADE_IN = 600           # мс: картинка → видео
SEAM_FADE = 900         # мс: конец ролика → начало, если они не совпадают
SEAM_LEAD = 0.12        # с: за сколько до конца начинать
SEAM_THRESHOLD = 14     # средняя разница кадров (0–255), после которой стык заметен


# Что нужно видео и в каком пакете Arch / CachyOS это лежит.
ELEMENTS = {"playbin3": "gst-plugins-base", "gtk4paintablesink": "gst-plugin-gtk4", "matroskademux": "gst-plugins-good"}
VA_PACKAGE = "gst-plugin-va"  # декодирование видеокартой; без него видео играет, но грузит процессор

supported = None        # None — ещё проверяем
missing = []            # пакеты, которых не хватает


def check_support():
    """Есть ли GStreamer и нужные плагины. Окружение не меняем: его наследует игра.

    Вызывать не из главного потока: после обновления системы GStreamer заново
    просматривает все плагины, это несколько секунд.
    """
    global Gst, supported, missing
    try:
        if Gst is None:
            gi.require_version("Gst", "1.0")
            from gi.repository import Gst as module
            module.init(None)
            Gst = module
        else:
            Gst.update_registry()
        absent = [package for name, package in ELEMENTS.items() if not Gst.ElementFactory.find(name)]
        extra = [] if Gst.Registry.get().find_plugin("va") else [VA_PACKAGE]
    except (ImportError, ValueError, GLib.Error) as e:
        print(f"gstreamer: {e}", file=sys.stderr)
        absent, extra = list(ELEMENTS.values()), [VA_PACKAGE]
    missing = absent + extra
    supported = not absent


def can_install():
    return bool(shutil.which("pacman") and shutil.which("pkexec"))


def install_missing():
    """Ставит недостающие пакеты через pacman; пароль спрашивает система. Возвращает текст ошибки или None.

    Базу пакетов не обновляем (-Sy без полного обновления может сломать систему).
    """
    run = subprocess.run(["pkexec", "pacman", "-S", "--needed", "--noconfirm", *missing],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if run.returncode == 0:
        return None
    if run.returncode in (126, 127):  # окно пароля закрыли или пароль не подошёл
        return "Установка отменена: система не получила пароль."
    print(run.stdout + run.stderr, file=sys.stderr)
    lines = [x for x in run.stderr.strip().splitlines() if x.strip()]
    return ("\n".join(lines[-3:]) or f"pacman завершился с кодом {run.returncode}") + \
        "\n\nЕсли пакет не найден на сервере, обновите систему и попробуйте снова."


class Player:
    """Видео без звука, повтор — сегментными переходами: на стыке нет паузы и перезапуска декодера."""

    def __init__(self, path, on_ready, on_error):
        self.on_ready, self.on_error = on_ready, on_error
        self.ready = False
        self.playing = True
        sink = Gst.ElementFactory.make("gtk4paintablesink")
        self.paintable = sink.props.paintable
        self.pipeline = Gst.ElementFactory.make("playbin3")
        self.pipeline.props.uri = Gst.filename_to_uri(str(path))
        self.pipeline.props.video_sink = self.with_srgb_curve(sink)
        self.pipeline.props.flags = 0x41  # только видео, без лишних преобразований
        self.bus = self.pipeline.get_bus()
        self.bus.add_signal_watch()
        self.handler = self.bus.connect("message", self.on_message)
        self.pipeline.set_state(Gst.State.PAUSED)

    @staticmethod
    def with_srgb_curve(sink):
        """Ролики нарисованы под sRGB, а помечены BT.709 (или никак): GTK высветлил бы тени.

        Меняем только пометку в caps, сами кадры остаются в памяти видеокарты.
        """
        setter = Gst.ElementFactory.make("capssetter")
        if not setter:
            return sink
        setter.props.join = False
        setter.props.replace = False
        setter.props.caps = Gst.Caps.from_string("video/x-raw(ANY),colorimetry=(string)2:3:7:1")
        # capssetter принимает что угодно, и декодер выбрал бы копирование через обычную
        # память. Перечисляем ему форматы самого GTK: там первым идёт DMABuf, без копий.
        sink.set_state(Gst.State.READY)
        formats = Gst.ElementFactory.make("capsfilter")
        formats.props.caps = sink.get_static_pad("sink").query_caps(None)
        box = Gst.Bin()
        for element in (formats, setter, sink):
            box.add(element)
        formats.link(setter)
        setter.link(sink)
        box.add_pad(Gst.GhostPad.new("sink", formats.get_static_pad("sink")))
        return box

    def rewind(self, flags=0):
        self.pipeline.seek(1.0, Gst.Format.TIME, Gst.SeekFlags.SEGMENT | flags,
                           Gst.SeekType.SET, 0, Gst.SeekType.NONE, -1)

    def on_message(self, _bus, msg):
        if msg.type == Gst.MessageType.ASYNC_DONE and not self.ready:
            self.ready = True
            self.rewind(Gst.SeekFlags.FLUSH)
            self.set_playing(self.playing)
            self.on_ready()
        elif msg.type == Gst.MessageType.SEGMENT_DONE:
            self.rewind()
        elif msg.type == Gst.MessageType.EOS:
            self.rewind(Gst.SeekFlags.FLUSH)
        elif msg.type == Gst.MessageType.ERROR:
            error, debug = msg.parse_error()
            print(f"video: {error.message} ({debug})", file=sys.stderr)
            self.on_error()

    def set_playing(self, playing):
        self.playing = playing
        if self.ready:
            self.pipeline.set_state(Gst.State.PLAYING if playing else Gst.State.PAUSED)

    def remaining(self):
        """Секунды до конца круга по тому, что сейчас на экране, или None."""
        ok1, pos = self.pipeline.query_position(Gst.Format.TIME)
        ok2, dur = self.pipeline.query_duration(Gst.Format.TIME)
        return (dur - pos) / Gst.SECOND if ok1 and ok2 and dur > 0 else None

    def close(self):
        self.bus.disconnect(self.handler)
        self.bus.remove_signal_watch()
        self.pipeline.set_state(Gst.State.NULL)


def picture(paintable=None):
    return Gtk.Picture(paintable=paintable, content_fit=Gtk.ContentFit.COVER, can_shrink=True, can_target=False)


class Scene(Gtk.Overlay):
    """Один фон: картинка, над ней видео, кадр для мягкого стыка и слой с названием версии."""

    def __init__(self, image, on_change):
        super().__init__()
        self.on_change = on_change
        self.image = picture(image)
        self.set_child(self.image)
        self.layer = Gtk.Overlay(opacity=0, visible=False, can_target=False)
        self.video = picture()
        self.frozen = picture()
        self.frozen.set_visible(False)
        self.theme = picture()
        self.layer.set_child(self.video)
        self.layer.add_overlay(self.frozen)
        self.layer.add_overlay(self.theme)
        self.add_overlay(self.layer)
        self.player = None
        self.first_frame = None  # уменьшенный первый кадр ролика
        self.seam_timer = 0
        self.fades = {}

    # ---- видео

    def start(self, path, theme, playing):
        self.stop(animate=False)
        self.theme.set_paintable(theme)
        self.player = Player(path, self.on_ready, self.stop)
        self.player.set_playing(playing)
        self.video.set_paintable(self.player.paintable)

    def on_ready(self):
        self.layer.set_visible(True)
        self.fade(self.layer, 1, FADE_IN, lambda: self.image.set_child_visible(False))
        self.schedule_seam()
        self.on_change()

    def set_playing(self, playing):
        if self.player and self.player.playing != playing:
            self.player.set_playing(playing)
            self.schedule_seam()

    def stop(self, animate=True):
        """Вернуть картинку и отпустить декодер."""
        self.cancel_seam()
        if not self.player:
            return
        self.player.close()  # последний кадр остаётся на экране до конца перехода
        self.player = None
        self.first_frame = None
        self.on_change()
        self.image.set_child_visible(True)
        if animate and self.get_mapped():
            self.fade(self.layer, 0, FADE_IN, self.clear_video)
        else:
            self.cancel_fade(self.layer)
            self.layer.set_opacity(0)
            self.clear_video()

    def clear_video(self):
        self.layer.set_visible(False)
        self.cancel_fade(self.frozen)
        self.frozen.set_visible(False)
        self.frozen.set_paintable(None)
        self.video.set_paintable(None)

    # ---- стык: ролик-трейлер кончается не тем кадром, с которого начинается

    def cancel_seam(self):
        if self.seam_timer:
            GLib.source_remove(self.seam_timer)
            self.seam_timer = 0

    def schedule_seam(self):
        self.cancel_seam()
        if not self.player or not self.player.playing:
            return
        left = self.player.remaining()
        delay = 0.25 if left is None else left - SEAM_LEAD
        # Дальше секунды от конца не загадываем: проверим положение ещё раз ближе к делу.
        delay = delay - 0.5 if delay > 1 else max(delay, 0.01)
        self.seam_timer = GLib.timeout_add(int(delay * 1000), self.on_seam_timer)

    def on_seam_timer(self):
        self.seam_timer = 0
        if not self.player:
            return GLib.SOURCE_REMOVE
        if self.first_frame is None:
            left = self.player.remaining()
            if left is not None:
                self.first_frame = self.thumbnail()
        left = self.player.remaining()
        if left is None or left > SEAM_LEAD + 0.03:
            self.schedule_seam()
            return GLib.SOURCE_REMOVE
        self.soften_seam()
        self.seam_timer = GLib.timeout_add(1000, self.on_seam_rearm)
        return GLib.SOURCE_REMOVE

    def on_seam_rearm(self):
        self.seam_timer = 0
        self.schedule_seam()
        return GLib.SOURCE_REMOVE

    def render(self, width, height):
        native = self.get_native()
        renderer = native.get_renderer() if native else None
        if not renderer or not self.player or width < 1 or height < 1:
            return None
        snapshot = Gtk.Snapshot()
        self.player.paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        rect = Graphene.Rect().init(0, 0, width, height)
        return renderer.render_texture(node, rect) if node else None

    def thumbnail(self):
        texture = self.render(64, 36)
        if not texture:
            return None
        downloader = Gdk.TextureDownloader.new(texture)
        downloader.set_format(Gdk.MemoryFormat.R8G8B8)
        data, stride = downloader.download_bytes()
        data = data.get_data()
        return b"".join(data[y * stride:y * stride + 64 * 3] for y in range(36))

    def soften_seam(self):
        now, first = self.thumbnail(), self.first_frame
        if not now or not first:
            return
        if sum(abs(a - b) for a, b in zip(now, first)) / len(now) < SEAM_THRESHOLD:
            return  # ролик и сам замкнут — не трогаем
        size = self.player.paintable
        texture = self.render(size.get_intrinsic_width(), size.get_intrinsic_height())
        if texture:
            self.frozen.set_paintable(texture)
            self.frozen.set_opacity(1)
            self.frozen.set_visible(True)
            self.fade(self.frozen, 0, SEAM_FADE, self.hide_frozen)

    def hide_frozen(self):
        self.frozen.set_visible(False)
        self.frozen.set_paintable(None)

    # ---- плавные переходы

    def cancel_fade(self, widget):
        animation = self.fades.pop(widget, None)
        if animation:
            animation.pause()

    def fade(self, widget, to, duration, done):
        self.cancel_fade(widget)
        animation = Adw.TimedAnimation.new(widget, widget.get_opacity(), to, duration,
                                           Adw.PropertyAnimationTarget.new(widget, "opacity"))
        animation.set_easing(Adw.Easing.EASE_IN_OUT_SINE)

        def finished(_):
            if self.fades.get(widget) is animation:
                del self.fades[widget]
                done()

        animation.connect("done", finished)
        self.fades[widget] = animation
        animation.play()


class Backdrop(Gtk.Stack):
    """Фон окна целиком; смена фона — перекрёстное растворение."""

    __gsignals__ = {"video-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
                    "support-checked": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self):
        super().__init__(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=500,
                         hexpand=True, vexpand=True)
        self.background = None
        self.scene = None
        self.video_enabled = True
        self.blocked = False     # идёт игра: видеокарта нужна ей
        self.paused = False      # остановлено кнопкой
        self.suspended = False   # окно свёрнуто, закрыто другим или на другом столе
        self.connect("notify::transition-running", self.on_transition)
        self.check_support()

    def check_support(self):
        def work():
            check_support()
            GLib.idle_add(done)

        def done():
            self.update()
            self.emit("support-checked")

        threading.Thread(target=work, daemon=True).start()

    def show_background(self, background):
        if background == self.background:
            return
        self.background = background

        def work():
            try:
                texture = Gdk.Texture.new_from_filename(str(hoyoplay.download(background.image)))
            except Exception as e:
                print(f"background: {e}", file=sys.stderr)
                texture = None
            GLib.idle_add(done, texture)

        def done(texture):
            if self.background != background:
                return
            if texture is None:
                self.background = None  # попробуем снова при следующем обновлении
                return
            if self.scene:
                self.scene.stop(animate=False)
            self.scene = Scene(texture, lambda: self.emit("video-changed"))
            self.add_child(self.scene)
            self.set_visible_child(self.scene)
            self.paused = False
            self.emit("video-changed")
            self.load_video()

        threading.Thread(target=work, daemon=True).start()

    def on_transition(self, *_):
        if not self.get_transition_running():
            for scene in [c for c in self if c is not self.scene]:
                self.remove(scene)

    # ---- когда играть

    def wants_video(self):
        animations = Gtk.Settings.get_default().props.gtk_enable_animations
        return bool(self.video_enabled and not self.blocked and animations
                    and self.background and self.background.video and supported)

    def load_video(self):
        scene, background = self.scene, self.background
        if not scene or scene.player or not self.wants_video():
            return

        def work():
            try:
                path = hoyoplay.download(background.video)
                theme = background.theme and Gdk.Texture.new_from_filename(str(hoyoplay.download(background.theme)))
            except Exception as e:
                print(f"video: {e}", file=sys.stderr)
                return
            GLib.idle_add(done, path, theme or None)

        def done(path, theme):
            if self.scene is scene and not scene.player and self.wants_video():
                scene.start(path, theme, self.should_play())

        threading.Thread(target=work, daemon=True).start()

    def update(self):
        if self.scene:
            if self.wants_video():
                self.scene.set_playing(self.should_play())
                self.load_video()
            else:
                self.scene.stop()

    def set_video_enabled(self, enabled):
        self.video_enabled = enabled
        self.update()

    def set_blocked(self, blocked):
        if self.blocked != blocked:
            self.blocked = blocked
            self.update()

    def set_suspended(self, suspended):
        if self.suspended != suspended:
            self.suspended = suspended
            self.update()

    def set_paused(self, paused):
        self.paused = paused
        self.update()
        self.emit("video-changed")

    def should_play(self):
        return not self.suspended and not self.paused

    def has_video(self):
        return bool(self.scene and self.scene.player and self.scene.player.ready)
