import os
import socket
import sys
import threading

from werkzeug.serving import WSGIRequestHandler, make_server

from services.paths import APP_DISPLAY_NAME, ensure_cli_path, get_data_dir, is_frozen

# Ensure GUI launches on macOS/Linux can locate pg_dump, psql, mysqldump, mysql.
ensure_cli_path()

from adapters.pool import global_pool  # noqa: E402
from app import app  # noqa: E402

# Matches header.glass-panel composited over body background in templates/base.html
THEME_COLORS = {
    'dark': {
        'bg': '#0d1427',
        'backdrop_bg': '#0a1020',
        'fg': '#f1f5f9',
        'backdrop_fg': '#94a3b8',
        'border': 'rgba(255, 255, 255, 0.06)',
        'btn': '#cbd5e1',
        'btn_hover_bg': 'rgba(148, 163, 184, 0.16)',
        'btn_hover_fg': '#ffffff',
        'close_hover_bg': 'rgba(239, 68, 68, 0.85)',
        'close_hover_fg': '#ffffff',
        'rgb': (13 / 255.0, 20 / 255.0, 39 / 255.0),
    },
    'light': {
        'bg': '#fdfefe',
        'backdrop_bg': '#f1f5f9',
        'fg': '#0f172a',
        'backdrop_fg': '#64748b',
        'border': '#cbd5e1',
        'btn': '#475569',
        'btn_hover_bg': 'rgba(15, 23, 42, 0.08)',
        'btn_hover_fg': '#0f172a',
        'close_hover_bg': 'rgba(239, 68, 68, 0.90)',
        'close_hover_fg': '#ffffff',
        'rgb': (253 / 255.0, 254 / 255.0, 254 / 255.0),
    },
}


def _theme_state_path():
    return os.path.join(get_data_dir(), 'theme')


def load_saved_theme():
    try:
        with open(_theme_state_path(), encoding='utf-8') as handle:
            mode = handle.read().strip().lower()
            if mode in THEME_COLORS:
                return mode
    except OSError:
        pass
    return 'dark'


def save_theme(mode):
    try:
        os.makedirs(get_data_dir(), exist_ok=True)
        with open(_theme_state_path(), 'w', encoding='utf-8') as handle:
            handle.write(mode)
    except OSError:
        pass


def _gtk_titlebar_css(mode):
    c = THEME_COLORS[mode]
    return f"""
headerbar.dbv-titlebar {{
    background-color: {c['bg']};
    background-image: none;
    color: {c['fg']};
    border-top: none;
    border-left: none;
    border-right: none;
    border-bottom: 1px solid {c['border']};
    box-shadow: none;
    text-shadow: none;
    min-height: 38px;
}}
headerbar.dbv-titlebar:backdrop {{
    background-color: {c['backdrop_bg']};
    background-image: none;
    color: {c['backdrop_fg']};
}}
headerbar.dbv-titlebar .title,
headerbar.dbv-titlebar label {{
    color: {c['fg']};
    font-weight: 600;
    text-shadow: none;
}}
headerbar.dbv-titlebar:backdrop .title,
headerbar.dbv-titlebar:backdrop label {{
    color: {c['backdrop_fg']};
}}
headerbar.dbv-titlebar button.titlebutton,
headerbar.dbv-titlebar button.titlebutton image {{
    color: {c['btn']};
    background-color: transparent;
    background-image: none;
    border-color: transparent;
    box-shadow: none;
    text-shadow: none;
    -gtk-icon-shadow: none;
}}
headerbar.dbv-titlebar button.titlebutton:backdrop,
headerbar.dbv-titlebar button.titlebutton:backdrop image {{
    color: {c['backdrop_fg']};
}}
headerbar.dbv-titlebar button.titlebutton:hover {{
    background-color: {c['btn_hover_bg']};
    background-image: none;
    color: {c['btn_hover_fg']};
}}
headerbar.dbv-titlebar button.titlebutton:hover image {{
    color: {c['btn_hover_fg']};
}}
headerbar.dbv-titlebar button.titlebutton.close:hover {{
    background-color: {c['close_hover_bg']};
    background-image: none;
    color: {c['close_hover_fg']};
}}
headerbar.dbv-titlebar button.titlebutton.close:hover image {{
    color: {c['close_hover_fg']};
}}
""".encode('utf-8')


class ThemeController:
    """Keeps the native desktop window titlebar synced with the app's light/dark theme."""

    def __init__(self, initial_mode):
        self.mode = initial_mode if initial_mode in THEME_COLORS else 'dark'
        self._applied_mode = None
        self._window = None
        self._gtk_provider = None

    def attach(self, window):
        self._window = window
        if sys.platform.startswith('linux'):
            self._setup_gtk()
        elif sys.platform == 'darwin':
            self._apply_macos(self.mode)
        self._applied_mode = self.mode

    def set_theme(self, mode):
        mode = 'dark' if str(mode).lower() == 'dark' else 'light'
        save_theme(mode)
        self.mode = mode
        if self._window is None or getattr(self._window, 'native', None) is None:
            return {'mode': mode}
        if mode == self._applied_mode:
            return {'mode': mode}
        if sys.platform.startswith('linux'):
            self._apply_gtk(mode)
        elif sys.platform == 'darwin':
            self._apply_macos(mode)
        self._applied_mode = mode
        return {'mode': mode}

    def _setup_gtk(self):
        gtk_window = getattr(self._window, 'native', None)
        if gtk_window is None:
            return
        try:
            import gi
            gi.require_version('Gtk', '3.0')
            from gi.repository import Gdk, Gtk
        except Exception:
            return

        header_bar = Gtk.HeaderBar()
        header_bar.set_show_close_button(True)
        header_bar.set_title(APP_DISPLAY_NAME)
        header_bar.get_style_context().add_class('titlebar')
        header_bar.get_style_context().add_class('dbv-titlebar')
        gtk_window.set_titlebar(header_bar)

        provider = Gtk.CssProvider()
        provider.load_from_data(_gtk_titlebar_css(self.mode))
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER
            )
        self._gtk_provider = provider
        self._set_gtk_prefer_dark(Gtk, self.mode == 'dark')
        self._configure_webkit_gtk()

    def _configure_webkit_gtk(self):
        """Inject fast-render class and tune WebKit2GTK settings for snappy interaction."""
        try:
            import gi
            gi.require_version('WebKit2', '4.1')
            from gi.repository import WebKit2
            from webview.platforms.gtk import BrowserView
        except Exception:
            try:
                import gi
                gi.require_version('WebKit2', '4.0')
                from gi.repository import WebKit2
                from webview.platforms.gtk import BrowserView
            except Exception:
                return

        view = BrowserView.instances.get(self._window.uid)
        wv = getattr(view, 'webview', None)
        if wv is None:
            return

        try:
            settings = wv.get_settings()
            settings.set_enable_page_cache(True)
            settings.set_enable_write_console_messages_to_stdout(False)
            if is_frozen():
                settings.set_enable_developer_extras(False)
        except Exception:
            pass

        try:
            ucm = wv.get_user_content_manager()
            script = WebKit2.UserScript(
                "document.documentElement.classList.add('is-linux-desktop');",
                WebKit2.UserContentInjectedFrames.TOP_FRAME,
                WebKit2.UserScriptInjectionTime.START,
                None,
                None,
            )
            ucm.add_script(script)
        except Exception:
            pass

    def _apply_gtk(self, mode):
        try:
            from gi.repository import GLib, Gtk
        except Exception:
            return

        def update():
            if self._gtk_provider is not None:
                self._gtk_provider.load_from_data(_gtk_titlebar_css(mode))
            self._set_gtk_prefer_dark(Gtk, mode == 'dark')
            return False

        GLib.idle_add(update)

    @staticmethod
    def _set_gtk_prefer_dark(Gtk, is_dark):
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property('gtk-application-prefer-dark-theme', bool(is_dark))

    def _apply_macos(self, mode):
        ns_window = getattr(self._window, 'native', None)
        if ns_window is None:
            return
        try:
            from AppKit import NSAppearance, NSColor
            from PyObjCTools import AppHelper
        except Exception:
            return

        r, g, b = THEME_COLORS[mode]['rgb']
        appearance_name = 'NSAppearanceNameDarkAqua' if mode == 'dark' else 'NSAppearanceNameAqua'

        def update():
            ns_window.setTitlebarAppearsTransparent_(True)
            ns_window.setBackgroundColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 1.0))
            if ns_window.respondsToSelector_('setTitlebarSeparatorStyle:'):
                # NSWindowTitlebarSeparatorStyleNone = 2 (macOS 11+)
                ns_window.setTitlebarSeparatorStyle_(2)
            appearance = NSAppearance.appearanceNamed_(appearance_name)
            if appearance is not None:
                ns_window.setAppearance_(appearance)

        AppHelper.callAfter(update)


class QuietRequestHandler(WSGIRequestHandler):
    """Suppress per-request stderr logging in packaged desktop builds."""

    def log_message(self, format, *args):
        if not is_frozen() or os.environ.get('DB_VIEWER_VERBOSE'):
            super().log_message(format, *args)
class DesktopAPI:
    def __init__(self, theme_controller):
        self._theme = theme_controller

    def set_theme(self, mode):
        return self._theme.set_theme(mode)


def find_free_port():
    override = os.environ.get('DB_VIEWER_PORT')
    if override:
        return int(override)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    import logging
    import webview

    if is_frozen() and not os.environ.get('DB_VIEWER_VERBOSE'):
        logging.getLogger('werkzeug').setLevel(logging.ERROR)

    initial_theme = load_saved_theme()
    theme_controller = ThemeController(initial_theme)
    api = DesktopAPI(theme_controller)

    port = find_free_port()
    server = make_server(
        '127.0.0.1',
        port,
        app,
        threaded=True,
        request_handler=QuietRequestHandler,
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    storage_dir = os.path.join(get_data_dir(), 'webview')
    os.makedirs(storage_dir, exist_ok=True)

    webview.settings['ALLOW_DOWNLOADS'] = True
    window = webview.create_window(
        APP_DISPLAY_NAME,
        f'http://127.0.0.1:{port}',
        width=1280,
        height=820,
        min_size=(900, 600),
        background_color=THEME_COLORS[initial_theme]['bg'],
        js_api=api,
    )
    window.events.before_show += lambda: theme_controller.attach(window)

    try:
        webview.start(private_mode=False, storage_path=storage_dir)
    finally:
        server.shutdown()
        global_pool.clear()


if __name__ == '__main__':
    main()
