import os
import socket
import threading

from werkzeug.serving import make_server

from services.paths import APP_DISPLAY_NAME, ensure_cli_path, get_data_dir

# Ensure GUI launches on macOS/Linux can locate pg_dump, psql, mysqldump, mysql.
ensure_cli_path()

from adapters.pool import global_pool  # noqa: E402
from app import app  # noqa: E402


def find_free_port():
    override = os.environ.get('DB_VIEWER_PORT')
    if override:
        return int(override)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    import webview

    port = find_free_port()
    server = make_server('127.0.0.1', port, app, threaded=True)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    storage_dir = os.path.join(get_data_dir(), 'webview')
    os.makedirs(storage_dir, exist_ok=True)

    webview.settings['ALLOW_DOWNLOADS'] = True
    webview.create_window(
        APP_DISPLAY_NAME,
        f'http://127.0.0.1:{port}',
        width=1280,
        height=820,
        min_size=(900, 600),
    )

    try:
        webview.start(private_mode=False, storage_path=storage_dir)
    finally:
        server.shutdown()
        global_pool.clear()


if __name__ == '__main__':
    main()
