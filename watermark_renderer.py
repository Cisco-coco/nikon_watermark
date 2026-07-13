"""Watermark rendering utilities.

The public functions in this module are intentionally kept compatible with the
original WSL implementation.  Images returned from file-loading helpers are
fully detached from their source files, which is important on Windows where an
open image handle prevents a file from being renamed or removed.
"""

from __future__ import annotations

import base64
import io
import math
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Optional

from PIL import (
    Image,
    ImageChops,
    ImageColor,
    ImageDraw,
    ImageFilter,
    ImageFont,
    ImageOps,
)

from config import (
    DEFAULT_BG_COLOR,
    DEFAULT_BORDER_RADIUS,
    DEFAULT_MARGIN_HEIGHT,
    DEFAULT_SHADOW_RADIUS,
    DEFAULT_SUBTEXT_COLOR,
    DEFAULT_TEXT_COLOR,
    FONT_BOLD,
    FONT_LIGHT,
    FONT_SCALE_BASE_WIDTH,
    FONT_SIZE_MODEL,
    FONT_SIZE_PARAMS,
    FONT_SIZE_TIME,
    LOGO_HEIGHT,
    NIKON_LOGO_PATH,
)


_MAX_RADIUS = 4096


def _validate_int(
    value: int,
    name: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    """Validate an integer option without accepting booleans as integers."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must not exceed {maximum}")
    return value


def _normalize_color(value: object, name: str) -> tuple[int, int, int, int]:
    """Return a Pillow-compatible color as an RGBA tuple."""
    if isinstance(value, str):
        try:
            return ImageColor.getcolor(value, "RGBA")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} is not a valid color: {value!r}") from exc

    if isinstance(value, (tuple, list)) and len(value) in (3, 4):
        channels = list(value)
        if len(channels) == 3:
            channels.append(255)
        if any(
            isinstance(channel, bool)
            or not isinstance(channel, int)
            or not 0 <= channel <= 255
            for channel in channels
        ):
            raise ValueError(f"{name} channels must be integers from 0 to 255")
        return tuple(channels)  # type: ignore[return-value]

    raise TypeError(f"{name} must be a color string or an RGB/RGBA sequence")


def _as_text(value: object, fallback: str = "未知") -> str:
    """Convert EXIF values to drawable text and handle missing values."""
    if value is None or value == "":
        return fallback
    return str(value)


# ==================== Font loading ====================


@lru_cache(maxsize=64)
def _load_font_cached(
    candidate_paths: tuple[str, ...], size: int
) -> ImageFont.ImageFont:
    for font_path in candidate_paths:
        try:
            return ImageFont.truetype(font_path, size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default()


def load_font(font_path: Path, size: int) -> ImageFont.ImageFont:
    """Load and cache a font, falling back to the bundled alternatives."""
    size = _validate_int(size, "size", minimum=1)
    try:
        requested = str(Path(font_path))
    except TypeError as exc:
        raise TypeError("font_path must be path-like") from exc

    # dict preserves order and removes duplicate fallback entries.
    candidates = tuple(
        dict.fromkeys((requested, str(FONT_LIGHT), str(FONT_BOLD)))
    )
    return _load_font_cached(candidates, size)


# ==================== Image helpers ====================


def open_and_orient(path: str) -> Image.Image:
    """Open an image, apply all EXIF orientations, and detach it from the file."""
    with Image.open(path) as source:
        # Loading inside the context guarantees lazy decoders cannot retain the
        # file descriptor after this function returns.
        source.load()
        oriented = ImageOps.exif_transpose(source)
        try:
            oriented.load()
            if oriented.mode == "RGBA":
                return oriented.copy()
            return oriented.convert("RGBA")
        finally:
            if oriented is not source:
                oriented.close()


def calculate_scale(image_width: int) -> float:
    """Calculate layout scale from the original image width."""
    image_width = _validate_int(image_width, "image_width", minimum=1)
    return max(0.6, image_width / FONT_SCALE_BASE_WIDTH * 1.2)


# ==================== Rounded corners ====================


def apply_rounded_corners(img: Image.Image, radius: int) -> Image.Image:
    """Return ``img`` with rounded corners while preserving its source alpha."""
    radius = _validate_int(radius, "radius", maximum=_MAX_RADIUS)
    if radius == 0:
        return img

    width, height = img.size
    effective_radius = min(radius, max(1, min(width, height) // 2))
    output = img.copy() if img.mode == "RGBA" else img.convert("RGBA")

    mask = Image.new("L", (width, height), 0)
    try:
        draw = ImageDraw.Draw(mask)
        draw.rounded_rectangle(
            (0, 0, width - 1, height - 1),
            radius=effective_radius,
            fill=255,
        )
        combined_alpha = ImageChops.multiply(output.getchannel("A"), mask)
        try:
            output.putalpha(combined_alpha)
        finally:
            combined_alpha.close()
    finally:
        mask.close()
    return output


# ==================== Shadows ====================


@lru_cache(maxsize=32)
def _alpha_gamma_lut(gamma: float) -> tuple[int, ...]:
    values: list[int] = []
    for alpha in range(256):
        normalized = (alpha / 255.0) ** gamma
        values.append(0 if normalized < 0.01 else min(255, int(normalized * 255)))
    return tuple(values)


@lru_cache(maxsize=256)
def _alpha_scale_lut(scale: int) -> tuple[int, ...]:
    return tuple((alpha * scale + 127) // 255 for alpha in range(256))


def _apply_alpha_falloff(img: Image.Image, gamma: float) -> Image.Image:
    """Apply gamma falloff to an image alpha channel using a Pillow LUT."""
    if isinstance(gamma, bool) or not isinstance(gamma, (int, float)):
        raise TypeError("gamma must be a positive number")
    gamma = float(gamma)
    if not math.isfinite(gamma) or gamma <= 0:
        raise ValueError("gamma must be a finite number greater than zero")

    output = img.copy() if img.mode == "RGBA" else img.convert("RGBA")
    alpha = output.getchannel("A")
    try:
        adjusted = alpha.point(_alpha_gamma_lut(gamma))
        try:
            output.putalpha(adjusted)
        finally:
            adjusted.close()
    finally:
        alpha.close()
    return output


def apply_shadow(
    img: Image.Image,
    radius: int = 15,
    color=(0, 0, 0, 100),
) -> Image.Image:
    """Add a centered blurred shadow, respecting both color and image alpha."""
    radius = _validate_int(radius, "radius", maximum=_MAX_RADIUS)
    shadow_color = _normalize_color(color, "color")
    if radius == 0:
        return img

    source = img.copy() if img.mode == "RGBA" else img.convert("RGBA")
    width, height = source.size
    padding = max(1, math.ceil(radius * 2.5))
    full_size = (width + padding * 2, height + padding * 2)

    background = Image.new("RGBA", full_size, (0, 0, 0, 0))
    shadow_layer = Image.new("RGBA", source.size, shadow_color[:3] + (0,))
    source_alpha = source.getchannel("A")
    try:
        # The previous implementation replaced the requested color alpha with
        # source alpha.  Multiplication preserves both values.
        shadow_alpha = source_alpha.point(_alpha_scale_lut(shadow_color[3]))
        try:
            shadow_layer.putalpha(shadow_alpha)
        finally:
            shadow_alpha.close()
    finally:
        source_alpha.close()

    try:
        background.alpha_composite(shadow_layer, (padding, padding))
        blurred = background.filter(ImageFilter.GaussianBlur(radius))
        fallen_off = _apply_alpha_falloff(blurred, gamma=2.0)
        try:
            fallen_off.alpha_composite(source, (padding, padding))
            return fallen_off
        except Exception:
            fallen_off.close()
            raise
        finally:
            blurred.close()
    finally:
        source.close()
        shadow_layer.close()
        background.close()


# ==================== Logo loading ====================


@lru_cache(maxsize=32)
def _load_logo_cached(
    path: str,
    target_height: int,
    modified_ns: int,
    file_size: int,
) -> Optional[Image.Image]:
    # modified_ns and file_size deliberately participate in the cache key.
    del modified_ns, file_size
    try:
        with Image.open(path) as source:
            source.load()
            logo = source.copy() if source.mode == "RGBA" else source.convert("RGBA")
    except (OSError, ValueError):
        return None

    try:
        new_width = max(1, round(target_height * logo.width / logo.height))
        resized = logo.resize(
            (new_width, target_height),
            Image.Resampling.LANCZOS,
        )
    except Exception:
        logo.close()
        raise
    logo.close()
    return resized


def load_logo(target_height: int) -> Optional[Image.Image]:
    """Load a resized logo from the bundle and return a safe mutable copy."""
    target_height = _validate_int(target_height, "target_height", minimum=1)
    try:
        stat = NIKON_LOGO_PATH.stat()
    except OSError:
        return None

    cached = _load_logo_cached(
        str(NIKON_LOGO_PATH),
        target_height,
        stat.st_mtime_ns,
        stat.st_size,
    )
    return cached.copy() if cached is not None else None


# ==================== Text rendering ====================


def _text_size(font: ImageFont.ImageFont, text: str) -> tuple[int, int]:
    bbox = font.getbbox(text)
    return max(0, bbox[2] - bbox[0]), max(0, bbox[3] - bbox[1])


def _fit_text(
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> tuple[str, int]:
    """Fit text into a non-negative width without creating invalid geometry."""
    if not text or max_width <= 0:
        return "", 0

    text_width, _ = _text_size(font, text)
    if text_width <= max_width:
        return text, text_width

    ellipsis = "..."
    ellipsis_width, _ = _text_size(font, ellipsis)
    if ellipsis_width > max_width:
        visible_dots = ""
        for dot in ellipsis:
            candidate = visible_dots + dot
            candidate_width, _ = _text_size(font, candidate)
            if candidate_width > max_width:
                break
            visible_dots = candidate
        width, _ = _text_size(font, visible_dots)
        return visible_dots, width

    available = max_width - ellipsis_width
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        prefix_width, _ = _text_size(font, text[:middle])
        if prefix_width <= available:
            low = middle
        else:
            high = middle - 1
    fitted = text[:low] + ellipsis
    fitted_width, _ = _text_size(font, fitted)
    return fitted, min(fitted_width, max_width)


def _render_text_segment(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    color: str | tuple[int, int, int, int],
    x: int,
    y: int,
    max_width: int,
) -> int:
    """Draw a text segment, truncating it when necessary."""
    fitted, width = _fit_text(str(text), font, max(0, int(max_width)))
    if fitted:
        draw.text((max(0, int(x)), max(0, int(y))), fitted, font=font, fill=color)
    return width


# ==================== Core rendering ====================


def render_watermark(
    image_path: str,
    exif_info: dict,
    margin_height: int = DEFAULT_MARGIN_HEIGHT,
    border_radius: int = DEFAULT_BORDER_RADIUS,
    shadow_enabled: bool = False,
    shadow_radius: int = DEFAULT_SHADOW_RADIUS,
    bg_color: str = DEFAULT_BG_COLOR,
    text_color: str = DEFAULT_TEXT_COLOR,
    subtext_color: str = DEFAULT_SUBTEXT_COLOR,
    custom_text: str = "",
) -> Image.Image:
    """Render a watermark margin below an oriented source image."""
    margin_height = _validate_int(margin_height, "margin_height")
    border_radius = _validate_int(
        border_radius, "border_radius", maximum=_MAX_RADIUS
    )
    shadow_radius = _validate_int(
        shadow_radius, "shadow_radius", maximum=_MAX_RADIUS
    )
    if not isinstance(shadow_enabled, bool):
        raise TypeError("shadow_enabled must be a boolean")
    if not isinstance(exif_info, Mapping):
        raise TypeError("exif_info must be a mapping")

    background_color = _normalize_color(bg_color, "bg_color")
    primary_color = _normalize_color(text_color, "text_color")
    secondary_color = _normalize_color(subtext_color, "subtext_color")

    image = open_and_orient(image_path)
    logo: Image.Image | None = None
    canvas: Image.Image | None = None
    try:
        original_width, original_height = image.size
        scale = calculate_scale(original_width)

        actual_margin = int(margin_height * scale)
        actual_border_radius = int(border_radius * scale) if border_radius else 0
        actual_shadow_radius = int(shadow_radius * scale) if shadow_radius else 0

        if actual_border_radius:
            rounded = apply_rounded_corners(image, actual_border_radius)
            if rounded is not image:
                image.close()
            image = rounded

        if shadow_enabled and actual_shadow_radius:
            # A blur larger than half the narrowest image side offers no useful
            # visual benefit and can allocate an enormous canvas for tiny input.
            useful_limit = max(1, min(original_width, original_height) // 2)
            actual_shadow_radius = min(actual_shadow_radius, useful_limit)
            shadowed = apply_shadow(image, actual_shadow_radius)
            if shadowed is not image:
                image.close()
            image = shadowed

        image_width, image_height = image.size
        canvas = Image.new(
            "RGBA",
            (image_width, image_height + actual_margin),
            background_color,
        )
        canvas.alpha_composite(image, (0, 0))

        # Zero or sub-pixel margins intentionally produce the oriented image
        # only; no text should be drawn into a non-existent region.
        if actual_margin <= 0:
            return canvas

        draw = ImageDraw.Draw(canvas)
        margin_top = image_height
        padding_x = min(int(30 * scale), image_width // 10)
        line_spacing = max(0, int(18 * scale))
        logo_text_spacing = max(0, int(40 * scale))
        custom_text_spacing = max(0, int(15 * scale))

        font_model = load_font(
            FONT_BOLD, max(14, int(FONT_SIZE_MODEL * scale))
        )
        font_params = load_font(
            FONT_LIGHT, max(14, int(FONT_SIZE_PARAMS * scale))
        )
        font_time = load_font(
            FONT_LIGHT, max(14, int(FONT_SIZE_TIME * scale))
        )

        left_line1 = _as_text(exif_info.get("model"))
        left_line2 = _as_text(exif_info.get("lens"))
        focal = _as_text(exif_info.get("focal_length"))
        aperture = _as_text(exif_info.get("aperture"))
        shutter = _as_text(exif_info.get("shutter"))
        iso = _as_text(exif_info.get("iso"))
        iso_display = f"ISO{iso}" if iso != "未知" else "未知"
        right_line1 = f"{focal}  {aperture}  {shutter}  {iso_display}"
        right_line2 = _as_text(exif_info.get("datetime"), fallback="")

        left_l1_h = _text_size(font_model, left_line1)[1]
        left_l2_h = _text_size(font_params, left_line2)[1]
        left_total_h = left_l1_h + line_spacing + left_l2_h

        right_l1_h = _text_size(font_model, right_line1)[1]
        right_l2_h = _text_size(font_time, right_line2)[1] if right_line2 else 0
        right_total_h = right_l1_h
        if right_line2:
            right_total_h += line_spacing + right_l2_h

        custom_text_clean = str(custom_text).strip()[:20] if custom_text else ""
        font_custom = font_model
        custom_width = custom_height = 0
        if custom_text_clean:
            custom_width, custom_height = _text_size(font_custom, custom_text_clean)

        logo_height = min(
            max(1, int(LOGO_HEIGHT * scale)),
            max(1, actual_margin - 2),
        )
        logo = load_logo(logo_height)
        left_half_width = image_width // 2
        if logo is not None:
            available_for_logo = max(0, left_half_width - padding_x * 2)
            if logo.width + logo_text_spacing >= available_for_logo:
                logo.close()
                logo = None

        info_block_height = max(left_total_h, right_total_h)
        if logo is not None:
            info_block_height = max(info_block_height, logo.height)

        total_content_height = info_block_height
        if custom_text_clean:
            total_content_height += custom_height + custom_text_spacing
        content_y = margin_top + max(
            0, (actual_margin - total_content_height) // 2
        )

        if custom_text_clean:
            custom_available = max(0, image_width - padding_x * 2)
            if custom_width <= custom_available:
                custom_x = max(padding_x, (image_width - custom_width) // 2)
                draw.text(
                    (custom_x, content_y),
                    custom_text_clean,
                    font=font_custom,
                    fill=primary_color,
                )
            else:
                _render_text_segment(
                    draw,
                    custom_text_clean,
                    font_custom,
                    primary_color,
                    padding_x,
                    content_y,
                    custom_available,
                )
            content_y += custom_height + custom_text_spacing

        logo_width = 0
        left_text_y = content_y + max(0, (info_block_height - left_total_h) // 2)
        if logo is not None:
            logo_y = content_y + max(0, (info_block_height - logo.height) // 2)
            if padding_x < image_width and logo_y < canvas.height:
                canvas.alpha_composite(logo, (padding_x, logo_y))
            logo_width = logo.width + logo_text_spacing

        left_text_x = min(image_width, padding_x + logo_width)
        left_max_width = max(0, left_half_width - left_text_x)
        _render_text_segment(
            draw,
            left_line1,
            font_model,
            primary_color,
            left_text_x,
            left_text_y,
            left_max_width,
        )
        left_text_y += left_l1_h + line_spacing
        _render_text_segment(
            draw,
            left_line2,
            font_params,
            secondary_color,
            left_text_x,
            left_text_y,
            left_max_width,
        )

        right_max_width = max(0, image_width // 2 - padding_x)
        right_text_y = content_y + max(
            0, (info_block_height - right_total_h) // 2
        )
        right_line1_width = _text_size(font_model, right_line1)[0]
        right_line1_x = max(
            0,
            image_width
            - padding_x
            - min(right_line1_width, right_max_width),
        )
        _render_text_segment(
            draw,
            right_line1,
            font_model,
            primary_color,
            right_line1_x,
            right_text_y,
            right_max_width,
        )

        if right_line2:
            right_text_y += right_l1_h + line_spacing
            right_line2_width = _text_size(font_time, right_line2)[0]
            right_line2_x = max(
                0,
                image_width
                - padding_x
                - min(right_line2_width, right_max_width),
            )
            _render_text_segment(
                draw,
                right_line2,
                font_time,
                secondary_color,
                right_line2_x,
                right_text_y,
                right_max_width,
            )

        return canvas
    except Exception:
        if canvas is not None:
            canvas.close()
        raise
    finally:
        if logo is not None:
            logo.close()
        image.close()


def _rgba_to_rgb(img: Image.Image, bg_color: str = "#FFFFFF") -> Image.Image:
    """Composite transparency over ``bg_color`` and return an RGB image."""
    background_color = _normalize_color(bg_color, "bg_color")
    if img.mode == "RGB":
        return img

    converted = img.convert("RGBA")
    background = Image.new("RGB", converted.size, background_color[:3])
    alpha = converted.getchannel("A")
    try:
        background.paste(converted, (0, 0), alpha)
    finally:
        alpha.close()
        converted.close()
    return background


def render_preview_base64(
    image_path: str,
    exif_info: dict,
    max_preview_size: int = 1200,
    **kwargs,
) -> str:
    """Render a preview and return base64-encoded JPEG bytes."""
    max_preview_size = _validate_int(
        max_preview_size, "max_preview_size", minimum=1
    )
    result = render_watermark(image_path, exif_info, **kwargs)
    preview = result
    rgb: Image.Image | None = None
    try:
        width, height = result.size
        if max(width, height) > max_preview_size:
            ratio = max_preview_size / max(width, height)
            preview = result.resize(
                (max(1, int(width * ratio)), max(1, int(height * ratio))),
                Image.Resampling.LANCZOS,
            )

        rgb = _rgba_to_rgb(
            preview, kwargs.get("bg_color", DEFAULT_BG_COLOR)
        )
        with io.BytesIO() as buffer:
            rgb.save(buffer, format="JPEG", quality=85)
            return base64.b64encode(buffer.getvalue()).decode("ascii")
    finally:
        if rgb is not None and rgb is not preview:
            rgb.close()
        if preview is not result:
            preview.close()
        result.close()


def save_watermark(
    image_path: str,
    output_path: str,
    exif_info: dict,
    quality: int = 100,
    subsampling: int = 0,
    **kwargs,
) -> str:
    """Render and save a progressive JPEG, preserving the original API."""
    quality = _validate_int(quality, "quality", minimum=1, maximum=100)
    subsampling = _validate_int(subsampling, "subsampling", maximum=2)

    result = render_watermark(image_path, exif_info, **kwargs)
    rgb: Image.Image | None = None
    try:
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        rgb = _rgba_to_rgb(result, kwargs.get("bg_color", DEFAULT_BG_COLOR))
        rgb.save(
            output,
            format="JPEG",
            quality=quality,
            subsampling=subsampling,
            optimize=True,
            progressive=True,
        )
        return output_path
    finally:
        if rgb is not None and rgb is not result:
            rgb.close()
        result.close()
