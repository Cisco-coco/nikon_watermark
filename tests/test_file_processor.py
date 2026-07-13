from __future__ import annotations

from pathlib import Path

from PIL import Image

import file_processor
from exif_reader import ExifToolResult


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


def _image(path: Path, *, color=(30, 60, 90)) -> Path:
    Image.new('RGB', (160, 100), color).save(path, 'JPEG')
    return path


def test_scan_files_is_stable_and_nef_is_opt_in(tmp_path: Path) -> None:
    (tmp_path / 'b').mkdir()
    (tmp_path / 'a').mkdir()
    _image(tmp_path / 'b' / 'same.jpg')
    _image(tmp_path / 'a' / 'same.jpg')
    (tmp_path / 'a' / 'raw.nef').write_bytes(b'fake-nef')

    regular = file_processor.scan_files(str(tmp_path))
    with_nef = file_processor.scan_files(str(tmp_path), enable_nef=True)

    assert [Path(path).relative_to(tmp_path).as_posix() for path in regular] == [
        'a/same.jpg',
        'b/same.jpg',
    ]
    assert [Path(path).relative_to(tmp_path).as_posix() for path in with_nef] == [
        'a/raw.nef',
        'a/same.jpg',
        'b/same.jpg',
    ]


def test_scan_files_excludes_output_tree(tmp_path: Path) -> None:
    _image(tmp_path / 'source.jpg')
    output = tmp_path / 'generated'
    output.mkdir()
    _image(output / 'already-watermarked.jpg')

    result = file_processor.scan_files(
        str(tmp_path), exclude_directories=(output,),
    )

    assert [Path(path).name for path in result] == ['source.jpg']


def test_cross_root_output_is_a_path_not_a_string_error(tmp_path: Path) -> None:
    source = _image(tmp_path / 'photo.jpg')
    unrelated_root = 'C:\\unrelated' if source.drive.upper() != 'C:' else 'D:\\unrelated'

    output = Path(file_processor.compute_output_path(
        str(source), unrelated_root, str(tmp_path / 'out'), EXIF, 'folder', 1,
    ))

    assert output.name == 'photo.jpg'
    assert output.parent.parent == (tmp_path / 'out').resolve()


def test_rename_is_windows_safe(tmp_path: Path) -> None:
    source = _image(tmp_path / 'photo.jpg')
    exif = {**EXIF, 'model': 'Nikon: Z/50* II?'}

    output = Path(file_processor.compute_output_path(
        str(source), str(tmp_path), str(tmp_path / 'out'), exif, 'rename', 7,
    ))

    assert output.name == '20260510_1830_NikonZ50II_007.jpg'
    assert not any(character in output.name for character in '<>:"/\\|?*')


def test_source_is_never_selected_as_destination(tmp_path: Path) -> None:
    source = _image(tmp_path / 'photo.jpg')
    reserved: set[str] = set()

    destination = file_processor._reserve_destination(
        source, source, reserved, overwrite=True,
    )

    assert destination == tmp_path / 'photo_watermarked.jpg'


def test_existing_destination_gets_deterministic_suffix(tmp_path: Path) -> None:
    source = _image(tmp_path / 'source.jpg')
    requested = _image(tmp_path / 'target.jpg')

    destination = file_processor._reserve_destination(
        requested, source, set(), overwrite=False,
    )

    assert destination == tmp_path / 'target_2.jpg'


def test_atomic_render_removes_partial_file_when_metadata_copy_fails(
    tmp_path: Path, monkeypatch,
) -> None:
    source = _image(tmp_path / 'source.jpg')
    destination = tmp_path / 'out' / 'rendered.jpg'
    monkeypatch.setattr(
        file_processor,
        'copy_metadata_to_jpeg',
        lambda *args, **kwargs: ExifToolResult((), 'error', error='metadata failed'),
    )
    task = file_processor.ProcessTask(
        str(source), str(destination), EXIF, 90, 0, 80, 5, False, 10,
        '#FFFFFF', '#1A1A1A', '#666666', '', True, False,
    )

    result = file_processor._atomic_render(task)

    assert result['success'] is False
    assert 'metadata failed' in result['error']
    assert not destination.exists()
    assert not list(destination.parent.glob('*.tmp.jpg'))


def test_process_batch_protects_source_and_writes_output(
    tmp_path: Path, monkeypatch,
) -> None:
    source = _image(tmp_path / 'photo.jpg')
    original = source.read_bytes()
    monkeypatch.setattr(file_processor, 'get_exif_summary', lambda _: EXIF)

    result = file_processor.process_batch(
        [str(source)],
        input_folder=str(tmp_path),
        output_folder=str(tmp_path),
        output_mode='folder',
        max_workers=1,
        margin_height=40,
    )

    assert result['success'] == 1
    assert result['failure'] == 0
    assert source.read_bytes() == original
    output = Path(result['outputs'][0])
    assert output.name == 'photo_watermarked.jpg'
    assert output.exists()


def test_nef_is_skipped_when_option_is_disabled(tmp_path: Path) -> None:
    source = tmp_path / 'raw.nef'
    source.write_bytes(b'fake-nef')

    result = file_processor.process_batch(
        [str(source)],
        input_folder=str(tmp_path),
        output_folder=str(tmp_path / 'out'),
        enable_nef=False,
    )

    assert result['total'] == 1
    assert result['skipped'] == 1
    assert result['success'] == 0
