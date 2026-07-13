from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

import exif_reader


pytestmark = pytest.mark.skipif(
    not exif_reader.is_exiftool_available(),
    reason='verified ExifTool runtime is not installed',
)


def test_real_exiftool_read_and_metadata_copy(tmp_path: Path) -> None:
    source = tmp_path / '来源 测试.jpg'
    output = tmp_path / '输出 测试.jpg'
    exif = Image.Exif()
    exif[271] = 'NIKON CORPORATION'  # Make
    exif[272] = 'NIKON Z 50 II'      # Model
    exif[274] = 6                    # Orientation, intentionally non-upright
    exif[36867] = '2026:05:10 18:30:00'  # DateTimeOriginal
    Image.new('RGB', (80, 50), (10, 30, 60)).save(source, 'JPEG', exif=exif)
    Image.new('RGB', (100, 70), (60, 30, 10)).save(output, 'JPEG')

    summary = exif_reader.get_exif_summary(str(source))
    result = exif_reader.copy_metadata_to_jpeg(
        source,
        output,
        copy_exif=True,
        copy_icc=True,
        copy_xmp=True,
        copy_iptc=True,
        copy_dpi=True,
    )
    copied = exif_reader.get_exif_raw(str(output))

    assert summary['model'] == 'NIKON Z 50 II'
    assert summary['datetime'] == '2026-05-10 18:30'
    assert result.ok, result.error
    assert copied['Model'] == 'NIKON Z 50 II'
    assert copied['Orientation'] in {'1', 'Horizontal (normal)'}
    assert copied['ImageWidth'] == '100'
    assert copied['ImageHeight'] == '70'
