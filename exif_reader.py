"""ExifTool integration for reading and preserving image metadata.

The three original public helpers (``get_exif_raw``, ``get_exif_summary`` and
``get_file_info``) intentionally keep their return shapes.  New helpers expose
diagnostics, NEF preview extraction and opt-in metadata copying without making
ExifTool failures fatal to the image-processing pipeline.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import config


DEFAULT_EXIFTOOL_TIMEOUT = 20.0
_DIAGNOSTIC_TIMEOUT = 5.0
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S%z"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class ExifToolResult:
    """Result of a single ExifTool invocation.

    ``status`` is one of ``ok``, ``skipped``, ``missing``, ``timeout`` or
    ``error``.  Callers that need details can inspect this object, while the
    legacy read helpers continue to return an empty dictionary on failure.
    """

    command: tuple[str, ...]
    status: str
    returncode: int | None = None
    stdout: str | bytes = ""
    stderr: str = ""
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in {"ok", "skipped"}


def _resource_roots() -> list[Path]:
    """Return resource roots in packaged/project priority order."""

    roots: list[Path] = []
    for value in (
        getattr(config, "BUNDLE_DIR", None),
        Path(__file__).resolve().parent,
        getattr(config, "BASE_DIR", None),
    ):
        if value is None:
            continue
        root = Path(value).resolve()
        if root not in roots:
            roots.append(root)
    return roots


def get_exiftool_candidates() -> list[str]:
    """List bundled/project candidates, followed by any executable on PATH."""

    candidates: list[Path] = []
    # The official ``exiftool(-k).exe`` must be renamed before use: ``-k``
    # pauses on exit and would make non-interactive subprocess calls hang.
    names = ("exiftool.exe", "exiftool")
    for root in _resource_roots():
        for directory in (root / "exiftool", root):
            for name in names:
                candidate = directory / name
                if candidate not in candidates:
                    candidates.append(candidate)

    configured_dir = getattr(config, "EXIFTOOL_DIR", None)
    if configured_dir is not None:
        directory = Path(configured_dir).resolve()
        for name in names:
            candidate = directory / name
            if candidate not in candidates:
                candidates.append(candidate)

    result = [str(candidate) for candidate in candidates]
    for name in ("exiftool", "exiftool.exe"):
        system_path = shutil.which(name)
        if system_path and system_path not in result:
            result.append(system_path)
    return result


def find_exiftool() -> str | None:
    """Resolve ExifTool, preferring packaged/project resources over PATH."""

    for candidate in get_exiftool_candidates():
        path = Path(candidate)
        if path.is_file():
            return str(path)
    return None


# Kept as a string for compatibility with existing imports and debug output.
EXIFTOOL_PATH = find_exiftool() or "exiftool"


def refresh_exiftool_path() -> str:
    """Re-run ExifTool discovery and update the compatibility constant."""

    global EXIFTOOL_PATH
    EXIFTOOL_PATH = find_exiftool() or "exiftool"
    return EXIFTOOL_PATH


def _decode_process_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _serialize_exiftool_argfile(arguments: Sequence[str]) -> str:
    """Serialize arguments using ExifTool's one-argument-per-line format.

    Windows' native command-line argv cannot reliably carry Unicode filenames
    to the Perl-based ExifTool executable.  ExifTool explicitly supports UTF-8
    argument files, and ``-@ -`` lets us provide one over stdin without first
    having to create a temporary file whose own path might contain Unicode.
    """

    for argument in arguments:
        if "\r" in argument or "\n" in argument:
            raise ValueError("ExifTool arguments must not contain line breaks")
    return "".join(f"{argument}\n" for argument in arguments)


def run_exiftool(
    arguments: Sequence[str | os.PathLike[str]],
    *,
    timeout: float = DEFAULT_EXIFTOOL_TIMEOUT,
    binary_output: bool = False,
) -> ExifToolResult:
    """Run ExifTool with UTF-8 I/O, a timeout and no Windows console window."""

    normalized_arguments = tuple(str(argument) for argument in arguments)
    command = (EXIFTOOL_PATH, *normalized_arguments)
    process_command = command
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "check": False,
        "timeout": timeout,
    }
    if sys.platform == "win32":
        # Keep every user-controlled filename out of argv.  ExifTool reads the
        # UTF-8 argument file from stdin; only ASCII control options remain on
        # the Windows command line.
        process_command = (
            EXIFTOOL_PATH,
            "-charset",
            "filename=UTF8",
            "-@",
            "-",
        )
        serialized = _serialize_exiftool_argfile(normalized_arguments)
        kwargs["input"] = serialized.encode("utf-8") if binary_output else serialized
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    if not binary_output:
        kwargs.update(text=True, encoding="utf-8", errors="replace")

    try:
        completed = subprocess.run(list(process_command), **kwargs)
    except FileNotFoundError as exc:
        return ExifToolResult(
            command=command,
            status="missing",
            error=f"ExifTool executable was not found: {EXIFTOOL_PATH}",
            stderr=str(exc),
        )
    except subprocess.TimeoutExpired as exc:
        return ExifToolResult(
            command=command,
            status="timeout",
            stdout=exc.stdout or (b"" if binary_output else ""),
            stderr=_decode_process_text(exc.stderr),
            error=f"ExifTool timed out after {timeout:g} seconds",
        )
    except OSError as exc:
        return ExifToolResult(
            command=command,
            status="error",
            error=f"ExifTool could not be started: {exc}",
            stderr=str(exc),
        )

    stdout: str | bytes
    if binary_output:
        raw_stdout = completed.stdout
        stdout = raw_stdout if isinstance(raw_stdout, bytes) else str(raw_stdout).encode("utf-8")
    else:
        stdout = _decode_process_text(completed.stdout)
    stderr = _decode_process_text(completed.stderr)
    returncode = int(completed.returncode)
    if returncode == 0:
        return ExifToolResult(command, "ok", returncode, stdout, stderr)

    message = stderr.strip() or f"ExifTool exited with code {returncode}"
    return ExifToolResult(command, "error", returncode, stdout, stderr, message)


def _exiftool_source(path: str) -> str:
    candidate = Path(path)
    if candidate.is_file():
        resolved = candidate.resolve()
        for root in _resource_roots():
            try:
                resolved.relative_to(root)
                return "bundled"
            except ValueError:
                continue
        return "filesystem"
    return "path" if shutil.which(path) else "unresolved"


def get_exiftool_diagnostics(
    *, refresh: bool = False, timeout: float = _DIAGNOSTIC_TIMEOUT
) -> dict[str, Any]:
    """Return reusable, JSON-serialisable ExifTool availability details."""

    if refresh:
        refresh_exiftool_path()
    result = run_exiftool(["-ver"], timeout=timeout)
    version = ""
    if isinstance(result.stdout, str) and result.stdout.strip():
        version = result.stdout.strip().splitlines()[0]

    executable = Path(EXIFTOOL_PATH)
    companion_dir = executable.parent / "exiftool_files" if executable.is_file() else None
    error = result.error or (result.stderr.strip() if result.stderr else None)
    return {
        "available": result.ok and bool(version),
        "path": EXIFTOOL_PATH,
        "source": _exiftool_source(EXIFTOOL_PATH),
        "version": version or None,
        "status": result.status,
        "returncode": result.returncode,
        "error": error,
        "companion_dir": str(companion_dir) if companion_dir else None,
        "companion_dir_exists": companion_dir.is_dir() if companion_dir else None,
        "searched": get_exiftool_candidates(),
    }


def is_exiftool_available(*, timeout: float = _DIAGNOSTIC_TIMEOUT) -> bool:
    """Return whether ExifTool can be executed successfully."""

    return bool(get_exiftool_diagnostics(timeout=timeout)["available"])


def _json_value_as_legacy_text(value: Any) -> str:
    """Preserve the legacy ``dict[str, str]`` contract for JSON tag values."""

    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def get_exif_raw(path: str) -> dict:
    """Read all available metadata as the legacy flat string dictionary."""

    result = run_exiftool(
        ["-j", "-d", _DATE_FORMAT, path]
    )
    if not result.stdout:
        detail = result.error or result.stderr.strip() or "no output"
        print(f"[exif_reader] ExifTool read failed for {path}: {detail}", file=sys.stderr)
        return {}

    try:
        records = json.loads(_decode_process_text(result.stdout))
        record = records[0] if isinstance(records, list) and records else None
        if not isinstance(record, dict):
            raise ValueError("ExifTool JSON root did not contain an object")
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        print(f"[exif_reader] Invalid ExifTool JSON for {path}: {exc}", file=sys.stderr)
        return {}

    exif_dict: dict[str, str] = {}
    for raw_key, value in record.items():
        if value is None:
            continue
        key = re.sub(r"\s+|/", "", str(raw_key))
        if key:
            exif_dict[key] = _json_value_as_legacy_text(value)

    # ExifTool can emit useful JSON together with warnings/non-zero status.
    if not result.ok:
        detail = result.error or result.stderr.strip()
        if detail:
            print(f"[exif_reader] ExifTool warning for {path}: {detail}", file=sys.stderr)
    return exif_dict


def _first_text(raw: dict, *keys: str) -> str:
    for key in keys:
        value = raw.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _integer_tag(raw: dict, *keys: str) -> int:
    value = _first_text(raw, *keys)
    if not value:
        return 0
    try:
        return int(float(value))
    except (TypeError, ValueError):
        match = re.search(r"\d+", value)
        return int(match.group()) if match else 0


def get_exif_summary(path: str) -> dict:
    """Return the structured metadata summary used by the renderer and UI."""

    raw = get_exif_raw(path)
    unknown = "未知"

    model = _first_text(raw, "Model", "CameraModelName")
    focal_35mm = _first_text(raw, "FocalLengthIn35mmFormat")
    if focal_35mm:
        focal_35mm = focal_35mm.replace(" ", "")
    else:
        focal = _first_text(raw, "FocalLength")
        match = re.search(r"[\d.]+", focal)
        if match:
            try:
                focal_35mm = f"{int(float(match.group()) * 1.5)}mm"
            except ValueError:
                focal_35mm = unknown
        else:
            focal_35mm = unknown

    aperture_value = _first_text(raw, "FNumber", "ApertureValue")
    aperture = f"f/{aperture_value}" if aperture_value else unknown
    shutter_value = _first_text(raw, "ShutterSpeed", "ShutterSpeedValue")
    shutter = f"{shutter_value}s" if shutter_value else unknown
    iso = _first_text(raw, "ISO") or unknown

    datetime_str = _first_text(raw, "DateTimeOriginal", "CreateDate", "DateTime")
    datetime_str = datetime_str[:16].strip() if datetime_str else unknown

    return {
        "make": _first_text(raw, "Make") or "NIKON",
        "model": model or unknown,
        "lens": _first_text(raw, "LensModel", "Lens") or unknown,
        "focal_length": focal_35mm,
        "aperture": aperture,
        "shutter": shutter,
        "iso": iso,
        "datetime": datetime_str,
        "width": _integer_tag(raw, "ImageWidth", "ExifImageWidth"),
        "height": _integer_tag(raw, "ImageHeight", "ExifImageHeight"),
    }


def extract_nef_preview(
    source_path: str | os.PathLike[str],
    destination_path: str | os.PathLike[str] | None = None,
    *,
    timeout: float = DEFAULT_EXIFTOOL_TIMEOUT,
) -> Path | None:
    """Extract the best available embedded JPEG from a Nikon NEF file.

    This does not develop RAW sensor data.  It tries ``JpgFromRaw`` first and
    then smaller embedded previews.  ``None`` means that no JPEG was available
    or ExifTool failed.  The destination is replaced atomically on success.
    """

    source = Path(source_path)
    destination = (
        Path(destination_path)
        if destination_path is not None
        else source.with_name(f"{source.stem}.preview.jpg")
    )
    if source.resolve() == destination.resolve():
        raise ValueError("NEF preview destination must not replace the source file")
    if destination.suffix.lower() not in {".jpg", ".jpeg"}:
        raise ValueError("NEF preview destination must be a JPEG file")

    jpeg_data: bytes | None = None
    for tag in ("JpgFromRaw", "PreviewImage", "OtherImage"):
        result = run_exiftool(
            ["-b", f"-{tag}", str(source)],
            timeout=timeout,
            binary_output=True,
        )
        data = result.stdout if isinstance(result.stdout, bytes) else b""
        if data.startswith(b"\xff\xd8"):
            jpeg_data = data
            break
        if result.status in {"missing", "timeout"}:
            break

    if jpeg_data is None:
        return None

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(jpeg_data)
            temporary_name = temporary.name
        os.replace(temporary_name, destination)
    finally:
        if temporary_name:
            try:
                Path(temporary_name).unlink(missing_ok=True)
            except OSError:
                pass
    return destination


def copy_metadata_to_jpeg(
    source_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    *,
    copy_exif: bool = False,
    copy_icc: bool = False,
    copy_xmp: bool = False,
    copy_iptc: bool = False,
    copy_dpi: bool = False,
    timeout: float = DEFAULT_EXIFTOOL_TIMEOUT,
) -> ExifToolResult:
    """Copy selected metadata to a rendered JPEG (all options default off).

    Stale embedded thumbnails and structural dimensions are never copied.
    When EXIF is selected, Orientation is written as 1 because rendered output
    pixels are already upright.  DPI can be selected independently from EXIF.
    """

    source = str(source_path)
    output = str(output_path)
    selected = copy_exif or copy_icc or copy_xmp or copy_iptc or copy_dpi
    if not selected:
        return ExifToolResult(
            command=(),
            status="skipped",
            error="Metadata preservation is disabled",
        )
    if Path(output).suffix.lower() not in {".jpg", ".jpeg"}:
        return ExifToolResult(
            command=(),
            status="error",
            error="Metadata destination must be a JPEG file",
        )

    arguments: list[str] = ["-overwrite_original", "-TagsFromFile", source]
    if copy_exif:
        arguments.append("-EXIF:all")
    if copy_icc:
        arguments.append("-ICC_Profile")
    if copy_xmp:
        arguments.append("-XMP:all")
    if copy_iptc:
        arguments.append("-IPTC:all")

    if copy_dpi:
        # JFIF and EXIF resolution tags are both seen in JPEGs in the wild.
        arguments.extend(
            [
                "-EXIF:XResolution",
                "-EXIF:YResolution",
                "-EXIF:ResolutionUnit",
                "-JFIF:XResolution",
                "-JFIF:YResolution",
                "-JFIF:ResolutionUnit",
            ]
        )
    elif copy_exif:
        arguments.extend(
            [
                "--EXIF:XResolution",
                "--EXIF:YResolution",
                "--EXIF:ResolutionUnit",
            ]
        )

    if copy_exif:
        arguments.extend(
            [
                "--EXIF:ImageWidth",
                "--EXIF:ImageHeight",
                "--EXIF:ExifImageWidth",
                "--EXIF:ExifImageHeight",
                "--EXIF:PixelXDimension",
                "--EXIF:PixelYDimension",
                "--EXIF:ThumbnailImage",
                "--EXIF:PreviewImage",
                "--EXIF:Orientation",
                "-EXIF:Orientation#=1",
            ]
        )
    if copy_xmp:
        arguments.extend(
            [
                "--XMP-exif:PixelXDimension",
                "--XMP-exif:PixelYDimension",
                "--XMP-tiff:ImageWidth",
                "--XMP-tiff:ImageLength",
                "--XMP-tiff:Orientation",
            ]
        )

    arguments.append(output)
    return run_exiftool(arguments, timeout=timeout)


def get_file_info(path: str, read_exif: bool = False) -> dict:
    """Return file-list information, optionally including capture time."""

    file_path = Path(path)
    size_bytes = file_path.stat().st_size
    if size_bytes < 1024:
        size_str = f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        size_str = f"{size_bytes / 1024:.1f} KB"
    else:
        size_str = f"{size_bytes / (1024 * 1024):.1f} MB"

    datetime_str = "未知"
    if read_exif:
        try:
            datetime_str = get_exif_summary(path).get("datetime", "未知")
        except Exception:
            pass

    return {
        "name": file_path.name,
        "size": size_str,
        "size_bytes": size_bytes,
        "datetime": datetime_str,
        "path": str(file_path.resolve()),
    }
