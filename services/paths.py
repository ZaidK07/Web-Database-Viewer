import os
import sys

APP_ID = 'web-database-viewer'
APP_DISPLAY_NAME = 'Web Database Viewer'


def is_frozen():
    return bool(getattr(sys, 'frozen', False))


def get_resource_dir():
    """Return the root folder containing read-only assets (templates, static)."""
    if is_frozen() and hasattr(sys, '_MEIPASS'):
        return sys._MEIPASS
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_desktop_data_dir(create=True):
    """Return the OS user data folder used by packaged desktop builds."""
    override = os.environ.get('DB_VIEWER_DATA_DIR')
    if override:
        data_dir = override
    elif sys.platform == 'darwin':
        data_dir = os.path.join(os.path.expanduser('~/Library/Application Support'), APP_DISPLAY_NAME)
    elif sys.platform == 'win32':
        base = os.environ.get('APPDATA') or os.path.expanduser('~/AppData/Roaming')
        data_dir = os.path.join(base, APP_DISPLAY_NAME)
    else:
        base = os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share')
        data_dir = os.path.join(base, APP_ID)

    if create:
        os.makedirs(data_dir, exist_ok=True)
    return data_dir


def get_data_dir():
    """Return a writable folder for profiles.db, uploads/, and webview storage.

    When running from source, keeps using the repo root so existing local data
    stays untouched. When running as a packaged desktop app, uses the OS user
    data directory. Override anytime with DB_VIEWER_DATA_DIR.
    """
    override = os.environ.get('DB_VIEWER_DATA_DIR')
    if override:
        os.makedirs(override, exist_ok=True)
        return override

    if not is_frozen():
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    return get_desktop_data_dir(create=True)


def ensure_cli_path():
    """Ensure common CLI tool paths are in PATH for GUI-launched desktop apps."""
    extra_dirs = ['/usr/local/bin']
    if sys.platform == 'darwin':
        extra_dirs = [
            '/opt/homebrew/bin',
            '/opt/homebrew/sbin',
            '/usr/local/bin',
            '/Applications/Postgres.app/Contents/Versions/latest/bin',
        ]
    current = os.environ.get('PATH', '')
    parts = [p for p in current.split(os.pathsep) if p]
    for directory in extra_dirs:
        if os.path.isdir(directory) and directory not in parts:
            parts.append(directory)
    os.environ['PATH'] = os.pathsep.join(parts)
