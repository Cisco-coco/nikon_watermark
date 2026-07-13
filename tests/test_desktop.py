from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import webview

import app
import desktop


class FakeWindow:
    def __init__(self, selections):
        self.selections = list(selections)
        self.calls = []

    def create_file_dialog(self, dialog_type, **kwargs):
        self.calls.append((dialog_type, kwargs))
        return self.selections.pop(0)


def test_desktop_api_file_and_folder_selection(tmp_path: Path) -> None:
    photo = tmp_path / 'photo.jpg'
    folder = tmp_path / 'folder'
    photo.write_bytes(b'jpeg')
    folder.mkdir()
    window = FakeWindow([(str(photo),), (str(folder),), None])
    api = desktop.DesktopApi()
    api._bind_window(window)

    assert api.select_files() == [str(photo.resolve())]
    assert api.select_folder() == str(folder.resolve())
    assert api.select_output_folder() is None
    assert window.calls[0][0] == webview.OPEN_DIALOG
    assert window.calls[0][1]['allow_multiple'] is True
    assert window.calls[1][0] == webview.FOLDER_DIALOG
    assert not hasattr(api, 'window')


def test_single_instance_guard_is_exclusive() -> None:
    first = desktop.SingleInstance()
    second = desktop.SingleInstance()
    try:
        assert first.acquire() is True
        assert second.acquire() is False
    finally:
        second.release()
        first.release()


def test_local_server_starts_on_loopback_and_stops() -> None:
    port = desktop._find_available_port('127.0.0.1', 0)
    server = desktop.LocalServer(app.app, '127.0.0.1', port)
    assert server.server.config.log_config is None
    try:
        server.start()
        with urllib.request.urlopen(f'{server.url}/health', timeout=2) as response:
            payload = json.load(response)
        assert payload['status'] == 'ok'
    finally:
        server.stop()
    assert not server.thread.is_alive()
