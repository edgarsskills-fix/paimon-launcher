"""Элементы официального лаунчера поверх фона: баннеры и новости, соцсети, «Обзор версии»."""

import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

import hoyoplay  # noqa: E402

BANNER_SECONDS = 5
POSTS_PER_TAB = 3
TABS = (("POST_TYPE_ACTIVITY", "События"), ("POST_TYPE_ANNOUNCE", "Объявления"), ("POST_TYPE_INFO", "Новости"))
# Адреса поддержки в API нет — это «Центр помощи» HoYoverse для Genshin Impact.
SUPPORT_URL = ("https://cs.hoyoverse.com/static/hoyoverse-new-csc-service-hall-fe/index.html"
               "?page_id=1&game_biz=hk4e_global&lang=ru-ru")
# Названий соцсетей API не присылает; узнаём их по md5 значка из имени файла.
SOCIAL_NAMES = {
    "a1b226ceebccd56768c5272f306f380e": "HoYoLAB",
    "89ec27eb47f5c647b68b223ad633a2e1": "ВКонтакте",
    "f84097b1e74ab85066c116b47d2306cc": "Telegram",
    "17106a7bbb7c1bcae00b7f3e1612fc3b": "Discord",
    "de382e69cb1a7afc46486c95207db733": "YouTube",
    "63dcf03a26d6cdd1ef4f23222fa4ca43": "WhatsApp",
}

CSS = """
.news-card { border-radius: 12px; background-color: rgba(20, 24, 44, 0.72); }
.banner { padding: 0; border: none; border-radius: 0; background: none; box-shadow: none; }
.banner-dots { margin: 8px; padding: 2px 4px; border-radius: 99px; background-color: rgba(0, 0, 0, 0.35); }
.dot { min-width: 7px; min-height: 7px; padding: 5px; background: none; box-shadow: none; border: none; }
.dot > box { min-width: 7px; min-height: 7px; border-radius: 99px; background-color: rgba(255, 255, 255, 0.5);
  transition: background-color 200ms ease-out; }
.dot:hover > box { background-color: rgba(255, 255, 255, 0.8); }
.dot.current > box { background-color: #ffdb29; }

.news-tab { padding: 4px 0 5px; margin-right: 20px; border: none; border-radius: 0; background: none; box-shadow: none;
  color: rgba(255, 255, 255, 0.55); font-size: 13px; font-weight: 700; transition: color 150ms ease-out; }
.news-tab:hover { color: rgba(255, 255, 255, 0.85); }
.news-tab:checked { color: white; background-image: linear-gradient(#ffdb29, #ffdb29); background-size: 14px 2px;
  background-position: center bottom; background-repeat: no-repeat; }
.news-row { min-height: 26px; padding: 0; border: none; background: none; box-shadow: none;
  color: rgba(255, 255, 255, 0.82); font-size: 13px; font-weight: 400; transition: color 150ms ease-out; }
.news-row:hover { color: #ffdb29; }

.social > button, button.social { min-width: 40px; min-height: 40px; padding: 0; border: none; border-radius: 99px;
  background: none; box-shadow: none; color: white; opacity: 0.85;
  transition: opacity 150ms ease-out, background-color 150ms ease-out; }
.social > button:hover, button.social:hover { opacity: 1; background-color: rgba(20, 24, 44, 0.45); }
.social image { filter: drop-shadow(0 1px 3px rgba(0, 0, 0, 0.45)); }

.review { padding: 0; min-height: 0; min-width: 0; border: none; background: none; box-shadow: none; }
"""


def open_link(widget, url):
    def done(launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error as e:
            print(f"open {url}: {e.message}", file=sys.stderr)

    Gtk.UriLauncher.new(url).launch(widget.get_root(), None, done)


def load_textures(urls, done):
    """Скачать и декодировать картинки в фоне; done({url: текстура}) — в главном потоке."""
    def work():
        textures = {}
        for url in urls:
            try:
                textures[url] = Gdk.Texture.new_from_filename(str(hoyoplay.download(url)))
            except Exception as e:
                print(f"image: {e}", file=sys.stderr)
        GLib.idle_add(done, textures)

    threading.Thread(target=work, daemon=True).start()


class Dots(Gtk.Box):
    """Точки-переключатели."""

    def __init__(self, on_pick, tooltip):
        super().__init__(visible=False)
        self.on_pick, self.tooltip = on_pick, tooltip
        self.buttons = []

    def set_count(self, count):
        for b in self.buttons:
            self.remove(b)
        self.buttons = []
        for i in range(count):
            button = Gtk.Button(child=Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER),
                                tooltip_text=f"{self.tooltip} {i + 1} из {count}")
            button.add_css_class("dot")
            button.connect("clicked", lambda _b, i=i: self.on_pick(i))
            self.append(button)
            self.buttons.append(button)
        self.set_visible(count > 1)

    def set_current(self, index):
        for i, b in enumerate(self.buttons):
            (b.add_css_class if i == index else b.remove_css_class)("current")


class NewsCard(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, visible=False, overflow=Gtk.Overflow.HIDDEN)
        self.add_css_class("news-card")
        self.active = True
        self.hovered = False
        self.banners = None
        self.posts = None
        self.index = 0
        self.timer = 0

        self.banner_box = Gtk.Overlay(visible=False)
        self.stack = Gtk.Stack(transition_duration=450)
        self.banner_box.set_child(self.stack)
        self.dots = Dots(self.go, "Баннер")
        self.dots.add_css_class("banner-dots")
        self.dots.set_halign(Gtk.Align.END)
        self.dots.set_valign(Gtk.Align.END)
        self.banner_box.add_overlay(self.dots)
        self.append(self.banner_box)

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_: self.set_hovered(True))
        motion.connect("leave", lambda *_: self.set_hovered(False))
        self.banner_box.add_controller(motion)

        self.news_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False,
                                margin_start=14, margin_end=14, margin_top=8, margin_bottom=10)
        self.tabs = Gtk.Box()
        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=180)
        self.news_box.append(self.tabs)
        self.news_box.append(self.pages)
        self.append(self.news_box)

    def set_feed(self, feed):
        if feed.posts != self.posts:
            self.posts = feed.posts
            self.fill_posts()
        if feed.banners != self.banners:
            self.banners = feed.banners
            banners = feed.banners

            def done(textures):
                if self.banners is banners:
                    self.fill_banners([(b, textures[b.image]) for b in banners if b.image in textures])
                    if len(textures) < len({b.image for b in banners}):
                        self.banners = None  # не всё скачалось — повторим при следующем обновлении

            load_textures(list(dict.fromkeys(b.image for b in banners)), done)

    def update_visible(self):
        self.set_visible(self.banner_box.get_visible() or self.news_box.get_visible())

    # ---- баннеры

    def fill_banners(self, items):
        while child := self.stack.get_first_child():
            self.stack.remove(child)
        for i, (banner, texture) in enumerate(items):
            button = Gtk.Button(child=Gtk.Picture(paintable=texture, can_shrink=True))
            button.add_css_class("banner")
            if banner.link:
                button.set_cursor(Gdk.Cursor.new_from_name("pointer"))
                button.connect("clicked", lambda b, url=banner.link: open_link(b, url))
            self.stack.add_named(button, str(i))
        self.dots.set_count(len(items))
        self.index = 0
        self.dots.set_current(0)
        self.banner_box.set_visible(bool(items))
        self.update_visible()
        self.restart_timer()

    def go(self, index):
        count = len(self.dots.buttons)
        if count < 2 or index % count == self.index:
            return
        forward = index > self.index
        self.index = index % count
        self.stack.set_transition_type(
            Gtk.StackTransitionType.SLIDE_LEFT if forward else Gtk.StackTransitionType.SLIDE_RIGHT)
        self.stack.set_visible_child_name(str(self.index))
        self.dots.set_current(self.index)
        self.restart_timer()

    def restart_timer(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        if self.active and not self.hovered and len(self.dots.buttons) > 1:
            self.timer = GLib.timeout_add_seconds(BANNER_SECONDS, self.on_timer)

    def on_timer(self):
        self.timer = 0
        self.go(self.index + 1)
        return GLib.SOURCE_REMOVE

    def set_hovered(self, hovered):
        self.hovered = hovered
        self.restart_timer()

    def set_active(self, active):
        """Не листать, пока окна не видно или идёт игра."""
        if self.active != active:
            self.active = active
            self.restart_timer()

    # ---- новости

    def fill_posts(self):
        for box in (self.tabs, self.pages):
            while child := box.get_first_child():
                box.remove(child)
        first = None
        for kind, title in TABS:
            posts = [p for p in self.posts if p.kind == kind][:POSTS_PER_TAB]
            if not posts:
                continue
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            for post in posts:
                row = Gtk.Box(spacing=12)
                row.append(Gtk.Label(label=post.title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
                row.append(Gtk.Label(label=post.date))
                button = Gtk.Button(child=row, tooltip_text=post.title)
                button.add_css_class("news-row")
                button.connect("clicked", lambda b, url=post.link: open_link(b, url))
                page.append(button)
            self.pages.add_named(page, kind)
            tab = Gtk.ToggleButton(label=title, group=first)
            tab.add_css_class("news-tab")
            tab.connect("toggled", lambda t, kind=kind: t.get_active() and self.pages.set_visible_child_name(kind))
            self.tabs.append(tab)
            if first is None:
                first = tab
                tab.set_active(True)
        self.news_box.set_visible(first is not None)
        self.update_visible()


class SocialBar(Gtk.Box):
    """Колонка справа: соцсети из API и поддержка."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        self.items = None

    def set_feed(self, feed):
        if feed.social == self.items:
            return
        self.items = items = feed.social

        def done(textures):
            if self.items is not items:
                return
            while child := self.get_first_child():
                self.remove(child)
            for item in items:
                if item.icon in textures:
                    self.append(self.make_button(item, textures))
                else:
                    self.items = None
            support = Gtk.Button(child=Gtk.Image(icon_name="audio-headset-symbolic", pixel_size=24),
                                 tooltip_text="Поддержка")
            support.add_css_class("social")
            support.connect("clicked", lambda b: open_link(b, SUPPORT_URL))
            self.append(support)
            self.set_visible(bool(items))

        load_textures([u for s in items for u in (s.icon, s.qr) if u], done)

    def make_button(self, item, textures):
        name = next((n for md5, n in SOCIAL_NAMES.items() if md5 in item.icon), "Соцсети")
        image = Gtk.Image(paintable=textures[item.icon], pixel_size=32)
        if not item.links:
            button = Gtk.Button(child=image, tooltip_text=name)
            button.connect("clicked", lambda b: open_link(b, item.link))
        else:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            popover = Gtk.Popover(child=box)
            if item.qr in textures:
                box.append(Gtk.Image(paintable=textures[item.qr], pixel_size=132, margin_top=4, margin_bottom=6))
            for title, url in item.links:
                link = Gtk.Button(label=title)
                link.add_css_class("flat")
                link.connect("clicked", lambda b, url=url: (popover.popdown(), open_link(b, url)))
                box.append(link)
            button = Gtk.MenuButton(child=image, popover=popover, tooltip_text=name,
                                    direction=Gtk.ArrowType.LEFT)
        button.add_css_class("social")
        return button


class ReviewButton(Gtk.Button):
    """«Обзор версии»: готовая картинка с надписью, отдельная — для наведения."""

    def __init__(self):
        super().__init__(visible=False)
        self.add_css_class("review")
        self.picture = Gtk.Picture(can_shrink=True)
        self.set_child(self.picture)
        self.background = None
        self.normal = self.hover = None
        self.connect("clicked", lambda b: open_link(b, self.background.link))
        self.connect("state-flags-changed", lambda *_: self.update_picture())

    def set_background(self, background):
        if background == self.background:
            return
        self.background = background
        if not background.button or not background.link:
            self.set_visible(False)
            return

        def done(textures):
            if self.background is not background:
                return
            self.normal = textures.get(background.button)
            self.hover = textures.get(background.button_hover) or self.normal
            self.update_picture()
            self.set_visible(self.normal is not None)
            if not self.normal:
                self.background = None

        load_textures([u for u in (background.button, background.button_hover) if u], done)

    def update_picture(self):
        hovered = self.get_state_flags() & Gtk.StateFlags.PRELIGHT
        self.picture.set_paintable(self.hover if hovered else self.normal)
