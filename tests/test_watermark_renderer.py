from __future__ import annotations

import base64
import io
from pathlib import Path

import pytest
from PIL import Image

import watermark_renderer as renderer


EXIF_INFO = {
    "model": "NIKON Z 8",
    "lens": "NIKKOR Z 24-120mm f/4 S",
    "focal_length": "50mm",
    "aperture": "f/4",
    "shutter": "1/250s",
    "iso": "100",
    "datetime": "2026-07-10 12:34:56",
}


def _save_image(
    path: Path,
    *,
    size: tuple[int, int] = (80, 50),
    mode: str = "RGB",
    color=(30, 80, 150),
) -> Path:
    image = Image.new(mode, size, color)
    try:
        image.save(path)
    finally:
        image.close()
    return path


def _max_shadow_alpha(image: Image.Image, source_box: tuple[int, int, int, int]) -> int:
    left, top, right, bottom = source_box
    values = [
        alpha
        for y in range(image.height)
        for x in range(image.width)
        if not (left <= x < right and top <= y < bottom)
        for alpha in (image.getpixel((x, y))[3],)
    ]
    return max(values)


def test_open_and_orient_applies_all_exif_orientation_and_releases_file(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "oriented.jpg"
    source = Image.new("RGB", (6, 3), (20, 40, 60))
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 degrees clockwise.
    try:
        source.save(source_path, exif=exif)
    finally:
        source.close()

    oriented = renderer.open_and_orient(str(source_path))
    try:
        assert oriented.mode == "RGBA"
        assert oriented.size == (3, 6)

        # This fails on Windows when the lazy decoder still owns the file.
        renamed_path = source_path.with_name("renamed.jpg")
        source_path.rename(renamed_path)
        assert renamed_path.exists()
        assert oriented.getpixel((0, 0))[3] == 255
    finally:
        oriented.close()


def test_shadow_respects_requested_color_alpha() -> None:
    source = Image.new("RGBA", (15, 15), (255, 255, 255, 255))
    translucent = renderer.apply_shadow(source, radius=2, color=(255, 0, 0, 64))
    opaque = renderer.apply_shadow(source, radius=2, color=(255, 0, 0, 255))
    try:
        padding = 5
        source_box = (padding, padding, padding + source.width, padding + source.height)
        translucent_alpha = _max_shadow_alpha(translucent, source_box)
        opaque_alpha = _max_shadow_alpha(opaque, source_box)

        assert 0 < translucent_alpha < opaque_alpha
        shadow_pixels = [
            translucent.getpixel((x, y))
            for y in range(translucent.height)
            for x in range(translucent.width)
            if not (
                source_box[0] <= x < source_box[2]
                and source_box[1] <= y < source_box[3]
            )
            and translucent.getpixel((x, y))[3] > 0
        ]
        assert shadow_pixels
        assert max(pixel[0] for pixel in shadow_pixels) > max(
            pixel[1] for pixel in shadow_pixels
        )
    finally:
        translucent.close()
        opaque.close()
        source.close()


def test_alpha_falloff_uses_gamma_without_numpy() -> None:
    source = Image.new("RGBA", (3, 1), (10, 20, 30, 0))
    alpha = source.getchannel("A")
    alpha.putdata([0, 128, 255])
    source.putalpha(alpha)
    alpha.close()

    result = renderer._apply_alpha_falloff(source, 2.0)
    try:
        result_alpha = result.getchannel("A")
        source_alpha = source.getchannel("A")
        try:
            assert [result_alpha.getpixel((x, 0)) for x in range(3)] == [0, 64, 255]
            assert [source_alpha.getpixel((x, 0)) for x in range(3)] == [0, 128, 255]
        finally:
            result_alpha.close()
            source_alpha.close()
    finally:
        result.close()
        source.close()


@pytest.mark.parametrize("size", [(1, 1), (2, 40), (40, 2)])
def test_tiny_and_narrow_images_do_not_create_invalid_layout(
    tmp_path: Path,
    size: tuple[int, int],
) -> None:
    source_path = _save_image(tmp_path / f"tiny-{size[0]}-{size[1]}.png", size=size)
    result = renderer.render_watermark(
        str(source_path),
        EXIF_INFO,
        margin_height=10,
        border_radius=100,
        shadow_enabled=True,
        shadow_radius=100,
        custom_text="A very long custom watermark",
    )
    try:
        assert result.mode == "RGBA"
        assert result.width > 0
        assert result.height > 0
    finally:
        result.close()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"margin_height": -1},
        {"border_radius": -1},
        {"shadow_radius": -1},
        {"bg_color": "definitely-not-a-color"},
        {"text_color": (0, 0, 300)},
        {"subtext_color": object()},
    ],
)
def test_render_rejects_invalid_dimensions_and_colors(
    tmp_path: Path,
    kwargs: dict,
) -> None:
    source_path = _save_image(tmp_path / "source.png")
    with pytest.raises((TypeError, ValueError)):
        renderer.render_watermark(str(source_path), EXIF_INFO, **kwargs)


def test_rgba_input_returns_rgba_output(tmp_path: Path) -> None:
    source_path = _save_image(
        tmp_path / "transparent.png",
        size=(20, 10),
        mode="RGBA",
        color=(255, 0, 0, 80),
    )
    result = renderer.render_watermark(
        str(source_path),
        EXIF_INFO,
        margin_height=20,
        border_radius=0,
        shadow_enabled=False,
        bg_color="#112233",
    )
    try:
        assert result.mode == "RGBA"
        assert result.size == (20, 22)
        assert result.getpixel((0, 0))[3] == 255
    finally:
        result.close()


def test_save_and_preview_keep_jpeg_output_behavior(tmp_path: Path) -> None:
    source_path = _save_image(tmp_path / "source.png")
    output_path = tmp_path / "watermarked.any-extension"

    returned = renderer.save_watermark(
        str(source_path),
        str(output_path),
        EXIF_INFO,
        quality=90,
    )
    assert returned == str(output_path)
    with Image.open(output_path) as saved:
        saved.load()
        assert saved.format == "JPEG"
        assert saved.mode == "RGB"

    encoded = renderer.render_preview_base64(
        str(source_path), EXIF_INFO, max_preview_size=64
    )
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as preview:
        preview.load()
        assert preview.format == "JPEG"
        assert preview.mode == "RGB"
        assert max(preview.size) <= 64


def test_logo_is_cached_and_does_not_hold_source_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logo_path = _save_image(
        tmp_path / "logo.png",
        size=(12, 6),
        mode="RGBA",
        color=(255, 220, 0, 255),
    )
    monkeypatch.setattr(renderer, "NIKON_LOGO_PATH", logo_path)
    renderer._load_logo_cached.cache_clear()

    calls = 0
    original_open = renderer.Image.open

    def counting_open(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original_open(*args, **kwargs)

    monkeypatch.setattr(renderer.Image, "open", counting_open)
    first = renderer.load_logo(30)
    second = renderer.load_logo(30)
    try:
        assert first is not None and second is not None
        assert first is not second
        assert first.size == second.size == (60, 30)
        assert calls == 1

        renamed = logo_path.with_name("logo-renamed.png")
        logo_path.rename(renamed)
        assert renamed.exists()
    finally:
        if first is not None:
            first.close()
        if second is not None:
            second.close()
        renderer._load_logo_cached.cache_clear()


def test_font_objects_are_cached() -> None:
    renderer._load_font_cached.cache_clear()
    first = renderer.load_font(renderer.FONT_BOLD, 18)
    second = renderer.load_font(renderer.FONT_BOLD, 18)
    assert first is second
