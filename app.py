"""FastAPI backend and Windows desktop application entrypoint."""
from __future__ import annotations

# PyInstaller's multiprocessing dispatcher must run before heavy imports.
if __name__ == '__main__':
    import multiprocessing

    multiprocessing.freeze_support()

import asyncio
import hashlib
import json
import logging
import os
import queue
import sys
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

import config
from exif_reader import (
    extract_nef_preview,
    get_exif_summary,
    get_exiftool_diagnostics,
    get_file_info,
    run_exiftool,
)
from file_processor import process_batch, scan_files
from watermark_renderer import render_preview_base64


LOGGER = logging.getLogger('nikon_watermark')
HEX_COLOR_PATTERN = r'^#[0-9A-Fa-f]{6}$'
HexColor = Annotated[str, Field(pattern=HEX_COLOR_PATTERN)]


class AddFilesRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    files: list[str] = Field(default_factory=list, max_length=10_000)
    file_path: str | None = None
    folder_path: str | None = None
    enable_nef: bool = config.DEFAULT_ENABLE_NEF


class ProcessRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    output_mode: Literal['folder', 'same_dir', 'rename'] = 'folder'
    output_folder: str = str(config.OUTPUT_DIR)
    quality: int = Field(config.DEFAULT_QUALITY, ge=1, le=100)
    subsampling: int = Field(config.DEFAULT_SUBSAMPLING, ge=0, le=2)
    margin_height: int = Field(config.DEFAULT_MARGIN_HEIGHT, ge=0, le=4000)
    border_radius: int = Field(config.DEFAULT_BORDER_RADIUS, ge=0, le=4000)
    shadow_enabled: bool = config.DEFAULT_SHADOW_ENABLED
    shadow_radius: int = Field(config.DEFAULT_SHADOW_RADIUS, ge=0, le=1000)
    bg_color: HexColor = config.DEFAULT_BG_COLOR
    text_color: HexColor = config.DEFAULT_TEXT_COLOR
    subtext_color: HexColor = config.DEFAULT_SUBTEXT_COLOR
    custom_text: str = Field(config.DEFAULT_CUSTOM_TEXT, max_length=20)
    preserve_metadata: bool = config.DEFAULT_PRESERVE_METADATA
    enable_nef: bool = config.DEFAULT_ENABLE_NEF


class FileStore:
    """Thread-safe, ordered collection of user-authorised input paths."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._paths: list[str] = []
        self._keys: set[str] = set()

    @staticmethod
    def _normalise(path: str | os.PathLike[str]) -> tuple[str, str]:
        resolved = str(Path(path).expanduser().resolve())
        key = os.path.normcase(os.path.normpath(resolved))
        return resolved, key

    @staticmethod
    def file_id(path: str) -> str:
        key = os.path.normcase(os.path.normpath(path)).encode('utf-8', errors='surrogatepass')
        return hashlib.sha256(key).hexdigest()[:16]

    def add(self, path: str) -> str | None:
        resolved, key = self._normalise(path)
        with self._lock:
            if key in self._keys:
                return None
            self._keys.add(key)
            self._paths.append(resolved)
        return resolved

    def contains(self, path: str | os.PathLike[str]) -> bool:
        _, key = self._normalise(path)
        with self._lock:
            return key in self._keys

    def snapshot(self) -> list[str]:
        with self._lock:
            return list(self._paths)

    def clear(self) -> None:
        with self._lock:
            self._paths.clear()
            self._keys.clear()

    def remove(self, index: int) -> str | None:
        with self._lock:
            if not 0 <= index < len(self._paths):
                return None
            removed = self._paths.pop(index)
            _, key = self._normalise(removed)
            self._keys.discard(key)
            return removed


class BatchCoordinator:
    """Prevent overlapping batches and expose orderly shutdown semantics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def acquire(self) -> bool:
        return self._lock.acquire(blocking=False)

    def attach(self, thread: threading.Thread) -> None:
        with self._state_lock:
            self._thread = thread

    def release(self) -> None:
        with self._state_lock:
            self._thread = None
        if self._lock.locked():
            self._lock.release()

    def wait(self, timeout: float = 15.0) -> None:
        with self._state_lock:
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)


file_store = FileStore()
batch_coordinator = BatchCoordinator()


def _file_payload(path: str, *, read_exif: bool = False) -> dict:
    info = get_file_info(path, read_exif=read_exif)
    info['id'] = FileStore.file_id(info['path'])
    info['is_nef'] = Path(path).suffix.lower() in config.NEF_SUFFIXES
    return info


def _authorised_path(path: str) -> Path:
    candidate = Path(path).expanduser().resolve()
    if not file_store.contains(candidate) or not candidate.is_file():
        raise HTTPException(status_code=404, detail='文件不存在或未获当前会话授权')
    return candidate


def _validate_local_request(request: Request) -> None:
    client_host = request.client.host if request.client else ''
    if client_host not in {'127.0.0.1', '::1', 'localhost', 'testclient'}:
        raise HTTPException(status_code=403, detail='仅允许本机访问')

    origin = request.headers.get('origin')
    if origin:
        hostname = urlparse(origin).hostname
        if hostname not in {'127.0.0.1', '::1', 'localhost', 'testserver'}:
            raise HTTPException(status_code=403, detail='拒绝非本机来源请求')


@asynccontextmanager
async def _lifespan(_: FastAPI):
    config.ensure_user_directories()
    for error in config.validate_bundled_resources():
        LOGGER.error(error)
    yield
    batch_coordinator.wait()


def create_app() -> FastAPI:
    application = FastAPI(
        title='Nikon Z50 II 水印工具',
        version=config.APP_VERSION,
        lifespan=_lifespan,
    )
    templates = Jinja2Templates(directory=str(config.TEMPLATES_DIR))
    if config.STATIC_DIR.exists():
        application.mount('/static', StaticFiles(directory=str(config.STATIC_DIR)), name='static')

    @application.middleware('http')
    async def local_request_guard(request: Request, call_next):
        try:
            _validate_local_request(request)
        except HTTPException as exc:
            return JSONResponse({'detail': exc.detail}, status_code=exc.status_code)
        return await call_next(request)

    @application.get('/health')
    async def health() -> dict:
        return {'status': 'ok', 'version': config.APP_VERSION}

    @application.get('/', response_class=HTMLResponse)
    async def index(request: Request):
        return templates.TemplateResponse(
            request=request,
            name='index.html',
            context={'title': 'Nikon Z50 II 水印工具'},
        )

    @application.get('/api/config')
    async def api_config() -> dict:
        diagnostics = await asyncio.to_thread(get_exiftool_diagnostics, timeout=2.0)
        return {
            'version': config.APP_VERSION,
            'quality': config.DEFAULT_QUALITY,
            'subsampling': config.DEFAULT_SUBSAMPLING,
            'margin_height': config.DEFAULT_MARGIN_HEIGHT,
            'border_radius': config.DEFAULT_BORDER_RADIUS,
            'shadow_enabled': config.DEFAULT_SHADOW_ENABLED,
            'shadow_radius': config.DEFAULT_SHADOW_RADIUS,
            'bg_color': config.DEFAULT_BG_COLOR,
            'text_color': config.DEFAULT_TEXT_COLOR,
            'subtext_color': config.DEFAULT_SUBTEXT_COLOR,
            'output_folder': str(config.OUTPUT_DIR),
            'supported_suffixes': sorted(config.SUPPORTED_SUFFIXES),
            'optional_suffixes': sorted(config.NEF_SUFFIXES),
            'preserve_metadata': config.DEFAULT_PRESERVE_METADATA,
            'enable_nef': config.DEFAULT_ENABLE_NEF,
            'exiftool': diagnostics,
        }

    @application.post('/api/files')
    async def add_files(payload: AddFilesRequest) -> dict:
        allowed = set(config.SUPPORTED_SUFFIXES)
        if payload.enable_nef:
            allowed.update(config.NEF_SUFFIXES)

        candidates: list[str] = []
        candidates.extend(payload.files)
        if payload.file_path:
            candidates.append(payload.file_path)
        if payload.folder_path:
            folder = Path(payload.folder_path).expanduser().resolve()
            if not folder.is_dir():
                raise HTTPException(status_code=400, detail=f'文件夹不存在: {payload.folder_path}')
            candidates.extend(await asyncio.to_thread(
                scan_files,
                str(folder),
                allowed,
                enable_nef=payload.enable_nef,
                exclude_directories=(config.OUTPUT_DIR,),
            ))

        if not candidates:
            raise HTTPException(status_code=400, detail='没有提供文件或文件夹')

        added: list[str] = []
        unsupported: list[str] = []
        missing: list[str] = []
        for value in candidates:
            candidate = Path(value).expanduser().resolve()
            if not candidate.is_file():
                missing.append(str(value))
                continue
            if candidate.suffix.lower() not in allowed:
                unsupported.append(str(candidate))
                continue
            stored = file_store.add(str(candidate))
            if stored:
                added.append(stored)

        if not added and (missing or unsupported):
            detail = '；'.join(filter(None, (
                f'不存在: {missing[0]}' if missing else '',
                f'不支持的格式: {Path(unsupported[0]).suffix}' if unsupported else '',
            )))
            raise HTTPException(status_code=400, detail=detail)

        return {
            'added': len(added),
            'total': len(file_store.snapshot()),
            'files': [_file_payload(path) for path in added],
            'ignored_missing': len(missing),
            'ignored_unsupported': len(unsupported),
        }

    @application.get('/api/files')
    async def list_files() -> dict:
        files: list[dict] = []
        for path in file_store.snapshot():
            try:
                files.append(_file_payload(path))
            except OSError:
                files.append({
                    'id': FileStore.file_id(path),
                    'name': Path(path).name,
                    'size': '不可访问',
                    'size_bytes': 0,
                    'datetime': '未知',
                    'path': path,
                    'is_nef': Path(path).suffix.lower() in config.NEF_SUFFIXES,
                })
        return {'files': files, 'total': len(files)}

    @application.delete('/api/files')
    async def clear_files() -> dict:
        file_store.clear()
        return {'message': '已清空文件列表', 'total': 0}

    @application.delete('/api/files/{index}')
    async def remove_file(index: int) -> dict:
        removed = file_store.remove(index)
        if removed is None:
            raise HTTPException(status_code=400, detail='索引超出范围')
        return {'message': f'已移除: {Path(removed).name}', 'total': len(file_store.snapshot())}

    @application.get('/api/preview')
    async def preview_image(
        path: str = Query(...),
        margin_height: int = Query(config.DEFAULT_MARGIN_HEIGHT, ge=0, le=4000),
        border_radius: int = Query(config.DEFAULT_BORDER_RADIUS, ge=0, le=4000),
        shadow_enabled: bool = Query(config.DEFAULT_SHADOW_ENABLED),
        shadow_radius: int = Query(config.DEFAULT_SHADOW_RADIUS, ge=0, le=1000),
        bg_color: str = Query(config.DEFAULT_BG_COLOR, pattern=HEX_COLOR_PATTERN),
        text_color: str = Query(config.DEFAULT_TEXT_COLOR, pattern=HEX_COLOR_PATTERN),
        subtext_color: str = Query(config.DEFAULT_SUBTEXT_COLOR, pattern=HEX_COLOR_PATTERN),
        custom_text: str = Query('', max_length=20),
        enable_nef: bool = Query(config.DEFAULT_ENABLE_NEF),
    ) -> dict:
        source = _authorised_path(path)

        def render() -> tuple[str, dict]:
            exif_info = get_exif_summary(str(source))
            render_source = source
            with tempfile.TemporaryDirectory(prefix='nikon-preview-') as temporary_dir:
                if source.suffix.lower() in config.NEF_SUFFIXES:
                    if not enable_nef:
                        raise ValueError('请先启用 Nikon NEF 支持')
                    extracted = extract_nef_preview(source, Path(temporary_dir) / 'preview.jpg')
                    if extracted is None:
                        raise RuntimeError('NEF 中没有可用的内嵌 JPEG 预览')
                    render_source = extracted
                encoded = render_preview_base64(
                    image_path=str(render_source),
                    exif_info=exif_info,
                    margin_height=margin_height,
                    border_radius=border_radius,
                    shadow_enabled=shadow_enabled,
                    shadow_radius=shadow_radius,
                    bg_color=bg_color,
                    text_color=text_color,
                    subtext_color=subtext_color,
                    custom_text=custom_text,
                )
                return encoded, exif_info

        try:
            encoded, exif_info = await asyncio.to_thread(render)
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {'image': f'data:image/jpeg;base64,{encoded}', 'exif': exif_info}

    @application.get('/api/file-info')
    async def file_info(path: str = Query(...)) -> dict:
        source = _authorised_path(path)

        def load() -> dict:
            info = _file_payload(str(source))
            summary = get_exif_summary(str(source))
            info['datetime'] = summary.get('datetime', '未知')
            info['exif'] = summary
            return info

        return await asyncio.to_thread(load)

    @application.get('/api/image')
    async def get_image(path: str = Query(...)):
        source = _authorised_path(path)
        if source.suffix.lower() in config.NEF_SUFFIXES:
            raise HTTPException(status_code=415, detail='NEF 原始文件不能直接在浏览器中显示')
        return FileResponse(str(source))

    @application.post('/api/process')
    async def start_process(payload: ProcessRequest, request: Request):
        files = file_store.snapshot()
        if not files:
            raise HTTPException(status_code=400, detail='没有待处理的文件')
        if not batch_coordinator.acquire():
            raise HTTPException(status_code=409, detail='已有批处理任务正在运行')

        output_folder = Path(payload.output_folder).expanduser().resolve()
        if payload.output_mode != 'same_dir':
            try:
                output_folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                batch_coordinator.release()
                raise HTTPException(status_code=400, detail=f'无法创建输出目录: {exc}') from exc

        parents = [Path(path).parent for path in files]
        try:
            input_folder = str(Path(os.path.commonpath(parents)))
        except ValueError:
            # Multiple Windows drive letters have no common filesystem root.
            input_folder = ''

        events: queue.Queue[dict] = queue.Queue()

        def progress_callback(processed, total, success, failure, current_file, status):
            events.put({
                'type': 'progress',
                'processed': processed,
                'total': total,
                'success': success,
                'failure': failure,
                'current': current_file,
                'status': status,
                'percent': round(processed / total * 100) if total else 0,
            })

        def run_batch() -> None:
            try:
                result = process_batch(
                    file_list=files,
                    input_folder=input_folder,
                    output_folder=str(output_folder),
                    output_mode=payload.output_mode,
                    quality=payload.quality,
                    subsampling=payload.subsampling,
                    margin_height=payload.margin_height,
                    border_radius=payload.border_radius,
                    shadow_enabled=payload.shadow_enabled,
                    shadow_radius=payload.shadow_radius,
                    bg_color=payload.bg_color,
                    text_color=payload.text_color,
                    subtext_color=payload.subtext_color,
                    custom_text=payload.custom_text,
                    preserve_metadata=payload.preserve_metadata,
                    enable_nef=payload.enable_nef,
                    progress_callback=progress_callback,
                )
                result['output_folder'] = (
                    str(Path(files[0]).parent)
                    if payload.output_mode == 'same_dir'
                    else str(output_folder)
                )
                events.put({'type': 'complete', 'result': result})
            except Exception as exc:
                LOGGER.exception('Batch processing failed')
                events.put({'type': 'error', 'error': str(exc)})
            finally:
                batch_coordinator.release()

        worker = threading.Thread(target=run_batch, name='nikon-watermark-batch', daemon=False)
        batch_coordinator.attach(worker)
        worker.start()

        async def stream_events():
            yield f"event: start\ndata: {json.dumps({'total': len(files)})}\n\n"
            while True:
                try:
                    event = await asyncio.to_thread(events.get, True, 1.0)
                except queue.Empty:
                    if not worker.is_alive():
                        break
                    if await request.is_disconnected():
                        # Processing intentionally continues; the result remains on disk.
                        LOGGER.info('Progress client disconnected while batch continues')
                    continue

                event_type = event['type']
                if event_type == 'progress':
                    data = json.dumps(event, ensure_ascii=False)
                elif event_type == 'complete':
                    data = json.dumps(event['result'], ensure_ascii=False)
                else:
                    data = json.dumps({'error': event['error']}, ensure_ascii=False)
                yield f'event: {event_type}\ndata: {data}\n\n'
                if event_type in {'complete', 'error'}:
                    break

        return StreamingResponse(
            stream_events(),
            media_type='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )

    if config.DEBUG:
        @application.get('/api/debug/exif')
        async def debug_exif(path: str = Query(...)) -> dict:
            source = _authorised_path(path)
            result = await asyncio.to_thread(run_exiftool, ['-j', str(source)])
            return {
                'command': list(result.command),
                'status': result.status,
                'returncode': result.returncode,
                'stderr': result.stderr[:1000],
                'stdout': str(result.stdout)[:5000],
            }

    return application


app = create_app()


def _configure_logging() -> None:
    config.ensure_user_directories()
    log_path = config.LOG_DIR / 'nikon-watermark.log'
    handlers: list[logging.Handler] = [
        logging.FileHandler(log_path, encoding='utf-8'),
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.DEBUG if config.DEBUG else logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
        handlers=handlers,
        force=True,
    )


def main() -> int:
    _configure_logging()
    LOGGER.info('Starting Nikon Watermark %s', config.APP_VERSION)
    diagnostics = get_exiftool_diagnostics(refresh=True, timeout=3.0)
    if diagnostics['available']:
        LOGGER.info('ExifTool %s: %s', diagnostics['version'], diagnostics['path'])
    else:
        LOGGER.warning('ExifTool unavailable: %s', diagnostics.get('error') or diagnostics['path'])

    from desktop import run

    force_browser = '--browser' in sys.argv
    smoke_test = '--smoke-test' in sys.argv
    return run(app, force_browser=force_browser, smoke_test=smoke_test)


if __name__ == '__main__':
    raise SystemExit(main())
