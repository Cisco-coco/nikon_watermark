from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app as app_module
import file_processor


EXIF = {
    'make': 'NIKON',
    'model': 'Nikon Z 50 II',
    'lens': 'NIKKOR Z DX 16-50mm',
    'focal_length': '35mm',
    'aperture': 'f/5.6',
    'shutter': '1/125s',
    'iso': '400',
    'datetime': '2026-05-10 18:30',
    'width': 160,
    'height': 100,
}


@pytest.fixture
def client():
    app_module.file_store.clear()
    with TestClient(app_module.app) as value:
        yield value
    app_module.file_store.clear()


@pytest.fixture
def photo(tmp_path: Path) -> Path:
    path = tmp_path / '测试 photo.jpg'
    Image.new('RGB', (160, 100), (80, 110, 140)).save(path, 'JPEG')
    return path


def test_root_and_static_assets_are_offline(client: TestClient) -> None:
    health = client.get('/health')
    root = client.get('/')
    tailwind = client.get('/static/vendor/tailwindcss.js')

    assert health.status_code == 200
    assert root.status_code == 200
    assert '/static/vendor/tailwindcss.js' in root.text
    assert 'fonts.googleapis.com' not in root.text
    assert tailwind.status_code == 200
    assert len(tailwind.content) > 300_000


def test_preview_layout_reserves_space_and_scrolls_settings(client: TestClient) -> None:
    root = client.get('/')

    assert root.status_code == 200
    assert '.preview-card { flex: 0 0 clamp(360px, 48vh, 560px); }' in root.text
    assert '.settings-card { flex: 1 1 0; min-height: 0; overflow: hidden; }' in root.text
    assert '.settings-fields { flex: 1 1 auto; min-height: 0; overflow-y: auto; }' in root.text
    assert 'class="preview-card ' in root.text
    assert 'class="settings-fields ' in root.text


def test_non_local_origin_is_rejected(client: TestClient) -> None:
    response = client.get('/', headers={'Origin': 'https://evil.example'})
    assert response.status_code == 403


def test_add_list_remove_and_clear_file(client: TestClient, photo: Path) -> None:
    added = client.post('/api/files', json={'files': [str(photo)]})
    listed = client.get('/api/files')

    assert added.status_code == 200
    assert added.json()['added'] == 1
    assert listed.json()['files'][0]['name'] == photo.name
    assert len(listed.json()['files'][0]['id']) == 16

    removed = client.delete('/api/files/0')
    assert removed.status_code == 200
    assert client.get('/api/files').json()['total'] == 0


def test_nef_is_opt_in_when_adding_files(client: TestClient, tmp_path: Path) -> None:
    nef = tmp_path / 'sample.nef'
    nef.write_bytes(b'fake-nef')

    disabled = client.post('/api/files', json={'files': [str(nef)]})
    enabled = client.post('/api/files', json={'files': [str(nef)], 'enable_nef': True})

    assert disabled.status_code == 400
    assert enabled.status_code == 200
    assert enabled.json()['files'][0]['is_nef'] is True


def test_preview_requires_authorised_path(client: TestClient, photo: Path) -> None:
    response = client.get('/api/preview', params={'path': str(photo)})
    assert response.status_code == 404


def test_preview_returns_jpeg_data_url(
    client: TestClient, photo: Path, monkeypatch,
) -> None:
    client.post('/api/files', json={'files': [str(photo)]})
    monkeypatch.setattr(app_module, 'get_exif_summary', lambda _: EXIF)

    response = client.get('/api/preview', params={
        'path': str(photo),
        'margin_height': 40,
        'custom_text': '测试',
    })

    assert response.status_code == 200
    assert response.json()['image'].startswith('data:image/jpeg;base64,')
    assert response.json()['exif']['model'] == 'Nikon Z 50 II'


def test_file_info_reads_exif_once(
    client: TestClient, photo: Path, monkeypatch,
) -> None:
    client.post('/api/files', json={'files': [str(photo)]})
    calls = 0

    def load_exif(_path: str) -> dict:
        nonlocal calls
        calls += 1
        return EXIF

    monkeypatch.setattr(app_module, 'get_exif_summary', load_exif)
    response = client.get('/api/file-info', params={'path': str(photo)})

    assert response.status_code == 200
    assert response.json()['datetime'] == EXIF['datetime']
    assert response.json()['exif'] == EXIF
    assert calls == 1


def test_process_validation_rejects_invalid_colour(client: TestClient, photo: Path) -> None:
    client.post('/api/files', json={'files': [str(photo)]})
    response = client.post('/api/process', json={'bg_color': 'red'})
    assert response.status_code == 422


def test_process_stream_writes_output(
    client: TestClient, photo: Path, tmp_path: Path, monkeypatch,
) -> None:
    output = tmp_path / 'rendered'
    client.post('/api/files', json={'files': [str(photo)]})
    monkeypatch.setattr(file_processor, 'get_exif_summary', lambda _: EXIF)

    with client.stream('POST', '/api/process', json={
        'output_folder': str(output),
        'margin_height': 40,
        'custom_text': '',
    }) as response:
        body = ''.join(response.iter_text())

    assert response.status_code == 200
    assert 'event: start' in body
    assert 'event: complete' in body
    assert '"success": 1' in body
    assert (output / photo.name).exists()


def test_release_build_does_not_expose_debug_route(client: TestClient) -> None:
    response = client.get('/api/debug/exif', params={'path': 'anything'})
    assert response.status_code == 404
