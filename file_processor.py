"""File discovery, deterministic output planning and batch processing."""
from __future__ import annotations

import os
import re
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from config import (
    MAX_WORKERS,
    NEF_SUFFIXES,
    RENAME_TEMPLATE,
    SUPPORTED_SUFFIXES,
)
from exif_reader import copy_metadata_to_jpeg, extract_nef_preview, get_exif_summary
from watermark_renderer import save_watermark


_WINDOWS_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
}


def _normalise_path_key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.normpath(str(Path(path).resolve())))


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def scan_files(
    path: str,
    suffixes: set[str] | None = None,
    *,
    enable_nef: bool = False,
    exclude_directories: Iterable[str | os.PathLike[str]] = (),
) -> list[str]:
    """Recursively find supported images with stable, path-based ordering."""
    allowed = set(suffixes or SUPPORTED_SUFFIXES)
    if enable_nef:
        allowed.update(NEF_SUFFIXES)

    source = Path(path).expanduser().resolve()
    excluded = [Path(value).expanduser().resolve() for value in exclude_directories]

    def accepted(candidate: Path) -> bool:
        if not candidate.is_file() or candidate.name.startswith('.'):
            return False
        if candidate.suffix.lower() not in allowed:
            return False
        return not any(_is_relative_to(candidate.resolve(), directory) for directory in excluded)

    if source.is_file():
        return [str(source)] if accepted(source) else []
    if not source.is_dir():
        return []

    result = [candidate.resolve() for candidate in source.rglob('*') if accepted(candidate)]
    result.sort(key=lambda item: os.path.normcase(str(item.relative_to(source))))
    return [str(item) for item in result]


def _safe_filename_component(
    value: object,
    fallback: str = 'unknown',
    *,
    compact: bool = False,
) -> str:
    """Sanitise a generated filename component for Windows."""
    text = str(value or '').strip()
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', text)
    text = re.sub(r'\s+', '' if compact else ' ', text).rstrip(' .')
    if not text:
        text = fallback
    if text.upper() in _WINDOWS_RESERVED_NAMES:
        text = f'_{text}'
    return text[:80]


def compute_output_path(
    input_path: str,
    input_folder: str,
    output_folder: str,
    exif_info: dict,
    output_mode: str = 'folder',
    seq_number: int = 0,
) -> str:
    """Compute an initial output path; collision handling happens separately."""
    source = Path(input_path).resolve()
    destination_root = Path(output_folder).expanduser().resolve()
    stem = _safe_filename_component(source.stem, 'image')

    if output_mode == 'same_dir':
        return str(source.parent / f'{stem}_watermarked.jpg')

    if output_mode == 'rename':
        digits = re.sub(r'\D', '', str(exif_info.get('datetime', '')))[:12]
        date = f'{digits[:8]}_{digits[8:12]}' if len(digits) >= 12 else 'unknown'
        model = _safe_filename_component(exif_info.get('model'), 'unknown', compact=True)
        filename = RENAME_TEMPLATE.format(
            date=date,
            model=model,
            seq=f'{max(0, seq_number):03d}',
        )
        filename = _safe_filename_component(filename, f'image_{seq_number:03d}', compact=True)
        return str(destination_root / f'{filename}.jpg')

    if output_mode != 'folder':
        raise ValueError(f'未知输出模式: {output_mode}')

    relative: Path
    try:
        relative = source.relative_to(Path(input_folder).expanduser().resolve())
    except (ValueError, OSError):
        # Cross-drive and unrelated-root inputs are flattened safely.
        drive = _safe_filename_component(source.drive.replace(':', ''), 'drive')
        relative = Path(drive) / source.name if source.drive else Path(source.name)
    return str(destination_root / relative.parent / f'{stem}.jpg')


def _reserve_destination(
    requested: Path,
    source: Path,
    reserved: set[str],
    *,
    overwrite: bool,
) -> Path:
    """Return a destination that cannot overwrite a source or sibling task."""
    candidate = requested
    source_key = _normalise_path_key(source)
    sequence = 2
    source_conflict = _normalise_path_key(requested) == source_key
    while True:
        key = _normalise_path_key(candidate)
        conflicts = key == source_key or key in reserved or (candidate.exists() and not overwrite)
        if not conflicts:
            reserved.add(key)
            return candidate
        if candidate == requested and source_conflict:
            suffix = '_watermarked'
        else:
            suffix = f'_{sequence}'
            sequence += 1
        candidate = requested.with_name(f'{requested.stem}{suffix}{requested.suffix}')


@dataclass(frozen=True)
class ProcessTask:
    input_path: str
    output_path: str
    exif_info: dict
    quality: int
    subsampling: int
    margin_height: int
    border_radius: int
    shadow_enabled: bool
    shadow_radius: int
    bg_color: str
    text_color: str
    subtext_color: str
    custom_text: str
    preserve_metadata: bool
    enable_nef: bool


def _atomic_render(task: ProcessTask) -> dict:
    source = Path(task.input_path)
    destination = Path(task.output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    temporary_path: Path | None = None

    try:
        with tempfile.TemporaryDirectory(prefix='nikon-watermark-') as temporary_dir:
            render_source = source
            if source.suffix.lower() in NEF_SUFFIXES:
                if not task.enable_nef:
                    raise ValueError('NEF 支持未启用')
                preview = extract_nef_preview(source, Path(temporary_dir) / 'preview.jpg')
                if preview is None:
                    raise RuntimeError('NEF 中没有可用的内嵌 JPEG 预览')
                render_source = preview

            with tempfile.NamedTemporaryFile(
                dir=destination.parent,
                prefix=f'.{destination.stem}.',
                suffix='.tmp.jpg',
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)

            save_watermark(
                image_path=str(render_source),
                output_path=str(temporary_path),
                exif_info=task.exif_info,
                quality=task.quality,
                subsampling=task.subsampling,
                margin_height=task.margin_height,
                border_radius=task.border_radius,
                shadow_enabled=task.shadow_enabled,
                shadow_radius=task.shadow_radius,
                bg_color=task.bg_color,
                text_color=task.text_color,
                subtext_color=task.subtext_color,
                custom_text=task.custom_text,
            )

            if task.preserve_metadata:
                metadata_result = copy_metadata_to_jpeg(
                    source,
                    temporary_path,
                    copy_exif=True,
                    copy_icc=True,
                    copy_xmp=True,
                    copy_iptc=True,
                    copy_dpi=True,
                )
                if not metadata_result.ok:
                    raise RuntimeError(metadata_result.error or '保留元数据失败')

            os.replace(temporary_path, destination)
            temporary_path = None

        return {
            'success': True,
            'input': str(source),
            'output': str(destination),
            'error': None,
            'duration': time.monotonic() - started,
        }
    except Exception as exc:
        return {
            'success': False,
            'input': str(source),
            'output': str(destination),
            'error': str(exc),
            'duration': time.monotonic() - started,
        }
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def process_single_file(args: tuple | ProcessTask) -> dict:
    """Compatibility worker entrypoint; accepts old tuples or ProcessTask."""
    if isinstance(args, ProcessTask):
        return _atomic_render(args)

    (
        input_path, output_path, quality, subsampling, margin_height,
        border_radius, shadow_enabled, shadow_radius, bg_color,
        text_color, subtext_color, custom_text,
    ) = args
    return _atomic_render(ProcessTask(
        input_path=input_path,
        output_path=output_path,
        exif_info=get_exif_summary(input_path),
        quality=quality,
        subsampling=subsampling,
        margin_height=margin_height,
        border_radius=border_radius,
        shadow_enabled=shadow_enabled,
        shadow_radius=shadow_radius,
        bg_color=bg_color,
        text_color=text_color,
        subtext_color=subtext_color,
        custom_text=custom_text,
        preserve_metadata=False,
        enable_nef=False,
    ))


def _adaptive_worker_count(tasks: list[ProcessTask], requested: int) -> int:
    requested = max(1, min(requested, len(tasks)))
    max_pixels = max(
        (
            int(task.exif_info.get('width') or 0)
            * int(task.exif_info.get('height') or 0)
            for task in tasks
        ),
        default=0,
    )
    if max_pixels >= 35_000_000:
        return 1
    if max_pixels >= 20_000_000:
        return min(requested, 2)
    return requested


def process_batch(
    file_list: list[str],
    input_folder: str,
    output_folder: str,
    output_mode: str = 'folder',
    quality: int = 95,
    subsampling: int = 2,
    margin_height: int = 80,
    border_radius: int = 5,
    shadow_enabled: bool = False,
    shadow_radius: int = 15,
    bg_color: str = '#FFFFFF',
    text_color: str = '#1A1A1A',
    subtext_color: str = '#666666',
    custom_text: str = '',
    max_workers: int = MAX_WORKERS,
    progress_callback: Optional[Callable] = None,
    preserve_metadata: bool = False,
    enable_nef: bool = False,
    overwrite: bool = False,
) -> dict:
    """Process files in a Windows-safe spawn pool with deterministic outputs."""
    started = time.monotonic()
    if not file_list:
        return {
            'total': 0, 'success': 0, 'failure': 0, 'skipped': 0,
            'errors': [], 'outputs': [], 'duration': 0,
        }

    resolved_files: list[str] = []
    seen: set[str] = set()
    for value in file_list:
        source = Path(value).expanduser().resolve()
        key = _normalise_path_key(source)
        if key not in seen:
            seen.add(key)
            resolved_files.append(str(source))

    reserved: set[str] = set()
    tasks: list[ProcessTask] = []
    for index, input_path in enumerate(resolved_files, start=1):
        source = Path(input_path)
        if source.suffix.lower() in NEF_SUFFIXES and not enable_nef:
            continue
        exif_info = get_exif_summary(input_path)
        requested = Path(compute_output_path(
            input_path=input_path,
            input_folder=input_folder,
            output_folder=output_folder,
            exif_info=exif_info,
            output_mode=output_mode,
            seq_number=index,
        ))
        destination = _reserve_destination(
            requested, source, reserved, overwrite=overwrite,
        )
        tasks.append(ProcessTask(
            input_path=input_path,
            output_path=str(destination),
            exif_info=exif_info,
            quality=quality,
            subsampling=subsampling,
            margin_height=margin_height,
            border_radius=border_radius,
            shadow_enabled=shadow_enabled,
            shadow_radius=shadow_radius,
            bg_color=bg_color,
            text_color=text_color,
            subtext_color=subtext_color,
            custom_text=custom_text,
            preserve_metadata=preserve_metadata,
            enable_nef=enable_nef,
        ))

    skipped = len(resolved_files) - len(tasks)
    results = {
        'total': len(resolved_files),
        'success': 0,
        'failure': 0,
        'skipped': skipped,
        'errors': [],
        'outputs': [],
    }
    processed = skipped

    if skipped and progress_callback:
        progress_callback(
            processed=processed,
            total=len(resolved_files),
            success=0,
            failure=0,
            current_file='NEF（未启用）',
            status='skipped',
        )

    if tasks:
        worker_count = _adaptive_worker_count(tasks, max_workers)
        with ProcessPoolExecutor(max_workers=worker_count) as executor:
            futures = {executor.submit(_atomic_render, task): task for task in tasks}
            for future in as_completed(futures):
                task = futures[future]
                processed += 1
                try:
                    result = future.result()
                except Exception as exc:
                    result = {
                        'success': False,
                        'input': task.input_path,
                        'output': task.output_path,
                        'error': str(exc),
                    }

                if result['success']:
                    results['success'] += 1
                    results['outputs'].append(result['output'])
                    status = 'success'
                else:
                    results['failure'] += 1
                    results['errors'].append({
                        'file': result['input'],
                        'error': result['error'],
                    })
                    status = 'failure'

                if progress_callback:
                    progress_callback(
                        processed=processed,
                        total=len(resolved_files),
                        success=results['success'],
                        failure=results['failure'],
                        current_file=Path(result['input']).name,
                        status=status,
                    )

    results['duration'] = time.monotonic() - started
    return results
