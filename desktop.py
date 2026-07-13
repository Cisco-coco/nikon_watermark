"""Windows desktop shell with a browser fallback.

The FastAPI application remains the single backend.  pywebview provides a
native window and file dialogs while the browser fallback keeps development
and recovery straightforward.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import uvicorn

import config


def _find_available_port(host: str, preferred: int) -> int:
    """Use the preferred port when possible, otherwise ask Windows for one."""
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return int(sock.getsockname()[1])
    raise RuntimeError('无法分配本地服务端口')


class LocalServer:
    """Run Uvicorn in a managed background thread."""

    def __init__(self, application: Any, host: str, port: int) -> None:
        self.host = host
        self.port = port
        uvicorn_config = uvicorn.Config(
            application,
            host=host,
            port=port,
            loop='asyncio',
            http='h11',
            ws='none',
            lifespan='on',
            # A PyInstaller windowed executable has no sys.stderr.  Uvicorn's
            # default dictConfig binds its handlers to that stream and aborts
            # before the local server starts.  Reuse the application's file
            # logging configuration instead.
            log_config=None,
            log_level='info',
            access_log=False,
        )
        self.server = uvicorn.Server(uvicorn_config)
        self.thread = threading.Thread(
            target=self.server.run,
            name='nikon-watermark-server',
            daemon=True,
        )

    @property
    def url(self) -> str:
        return f'http://{self.host}:{self.port}'

    def start(self, timeout: float = 15.0) -> None:
        self.thread.start()
        deadline = time.monotonic() + timeout
        health_url = f'{self.url}/health'
        while time.monotonic() < deadline:
            if not self.thread.is_alive():
                raise RuntimeError('本地服务启动失败')
            try:
                with urllib.request.urlopen(health_url, timeout=0.5) as response:
                    if response.status == 200:
                        return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError('本地服务启动超时')

    def stop(self, timeout: float = 10.0) -> None:
        self.server.should_exit = True
        if self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=timeout)


class DesktopApi:
    """Small, deliberately scoped bridge exposed to the local frontend."""

    def __init__(self) -> None:
        # pywebview recursively exposes public js_api attributes.  Keeping the
        # native Window private prevents it from walking WinForms/WebView2 COM
        # objects from a worker thread (and keeps the JS bridge intentionally
        # limited to the dialog/open-folder methods below).
        self._window: Any | None = None

    def _bind_window(self, window: Any) -> None:
        self._window = window

    def _require_window(self) -> Any:
        if self._window is None:
            raise RuntimeError('桌面窗口尚未就绪')
        return self._window

    def select_files(self) -> list[str]:
        import webview

        selected = self._require_window().create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=True,
            file_types=(
                '支持的照片 (*.jpg;*.jpeg;*.png;*.nef)',
                'JPEG 图片 (*.jpg;*.jpeg)',
                'PNG 图片 (*.png)',
                'Nikon RAW (*.nef)',
            ),
        )
        return [str(Path(path).resolve()) for path in (selected or ())]

    def select_folder(self) -> str | None:
        import webview

        selected = self._require_window().create_file_dialog(webview.FOLDER_DIALOG)
        return str(Path(selected[0]).resolve()) if selected else None

    def select_output_folder(self) -> str | None:
        return self.select_folder()

    def open_folder(self, path: str) -> bool:
        target = Path(path).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == 'win32':
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', str(target)])
        else:
            subprocess.Popen(['xdg-open', str(target)])
        return True


class SingleInstance:
    """Best-effort per-user single-instance guard for the desktop launcher."""

    def __init__(self) -> None:
        self._handle: int | None = None
        self._lock_file: Any | None = None

    def acquire(self) -> bool:
        config.APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
        if sys.platform == 'win32':
            import ctypes

            handle = ctypes.windll.kernel32.CreateMutexW(None, False, f'Local\\{config.APP_NAME}')
            if not handle:
                return False
            if ctypes.windll.kernel32.GetLastError() == 183:
                ctypes.windll.kernel32.CloseHandle(handle)
                return False
            self._handle = int(handle)
            return True

        lock_path = config.APP_DATA_DIR / 'app.lock'
        self._lock_file = lock_path.open('a+', encoding='utf-8')
        try:
            import fcntl

            fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (ImportError, OSError):
            return False

    def release(self) -> None:
        if self._handle is not None and sys.platform == 'win32':
            import ctypes

            ctypes.windll.kernel32.ReleaseMutex(self._handle)
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None


def _write_runtime_info(server: LocalServer) -> None:
    path = config.APP_DATA_DIR / 'runtime.json'
    path.write_text(
        json.dumps({'url': server.url, 'pid': os.getpid()}, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )


def _remove_runtime_info() -> None:
    try:
        (config.APP_DATA_DIR / 'runtime.json').unlink(missing_ok=True)
    except OSError:
        pass


def _open_existing_instance() -> bool:
    try:
        data = json.loads((config.APP_DATA_DIR / 'runtime.json').read_text(encoding='utf-8'))
        url = str(data['url'])
        with urllib.request.urlopen(f'{url}/health', timeout=1.0) as response:
            if response.status == 200:
                webbrowser.open(url)
                return True
    except (OSError, KeyError, ValueError):
        pass
    return False


def run(
    application: Any,
    *,
    force_browser: bool = False,
    smoke_test: bool = False,
) -> int:
    """Run the application in a native window, or only verify startup."""
    instance: SingleInstance | None = None
    if not smoke_test:
        instance = SingleInstance()
        if not instance.acquire():
            _open_existing_instance()
            return 0

    port = _find_available_port(config.HOST, config.PORT)
    server = LocalServer(application, config.HOST, port)
    try:
        server.start()
        if smoke_test:
            return 0
        _write_runtime_info(server)

        use_browser = force_browser or os.environ.get('NIKON_WATERMARK_UI', '').lower() == 'browser'
        if not use_browser:
            try:
                import webview

                api = DesktopApi()
                window = webview.create_window(
                    'Nikon Z50 II 水印工具',
                    server.url,
                    js_api=api,
                    width=1360,
                    height=900,
                    min_size=(960, 640),
                    background_color='#111827',
                    text_select=True,
                )
                api._bind_window(window)
                window.events.closed += lambda: server.stop()
                webview.start(
                    debug=config.DEBUG,
                    private_mode=False,
                    storage_path=str(config.APP_DATA_DIR / 'webview'),
                )
                return 0
            except Exception:
                # A missing/broken WebView2 runtime must not make the app unusable.
                use_browser = True

        if use_browser:
            webbrowser.open(server.url)
            while server.thread.is_alive():
                server.thread.join(timeout=0.5)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        server.stop()
        if instance is not None:
            _remove_runtime_info()
            instance.release()
