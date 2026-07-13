"""Application configuration and path management.

Read-only resources are resolved from the source tree or the PyInstaller
bundle. User-writable files deliberately live outside the executable
directory so an installed build also works from ``Program Files``.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


APP_NAME = 'NikonWatermark'
APP_VERSION = '1.1.0'


def _get_executable_dir() -> Path:
    """Return the directory containing the executable or source entrypoint."""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _get_bundle_dir() -> Path:
    """Return the read-only resource root for source and frozen builds."""
    if getattr(sys, 'frozen', False):
        return Path(getattr(sys, '_MEIPASS', Path(sys.executable).parent)).resolve()
    return Path(__file__).resolve().parent


def _get_local_app_data() -> Path:
    """Return a per-user writable application data directory."""
    if sys.platform == 'win32':
        root = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local'))
    else:
        root = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local' / 'share'))
    return root / APP_NAME


def _get_default_output_dir() -> Path:
    """Return a user-facing default output directory."""
    pictures = Path.home() / 'Pictures'
    return pictures / APP_NAME


# ==================== 路径配置 ====================
# EXECUTABLE_DIR: launcher location; never assumed writable.
# BUNDLE_DIR: read-only resources bundled by PyInstaller.
# BASE_DIR: compatibility alias for the per-user writable data directory.
EXECUTABLE_DIR = _get_executable_dir()
BUNDLE_DIR = _get_bundle_dir()
APP_DATA_DIR = _get_local_app_data()
BASE_DIR = APP_DATA_DIR

FONTS_DIR = BUNDLE_DIR / 'fonts'
LOGOS_DIR = BUNDLE_DIR / 'logos'
TEMPLATES_DIR = BUNDLE_DIR / 'templates'
STATIC_DIR = BUNDLE_DIR / 'static'
EXIFTOOL_DIR = BUNDLE_DIR / 'exiftool'
CONFIG_DIR = APP_DATA_DIR / 'config'
LOG_DIR = APP_DATA_DIR / 'logs'
CACHE_DIR = APP_DATA_DIR / 'cache'
OUTPUT_DIR = _get_default_output_dir()

# 字体文件
FONT_BOLD = FONTS_DIR / 'AlibabaPuHuiTi-2-85-Bold.otf'
FONT_LIGHT = FONTS_DIR / 'AlibabaPuHuiTi-2-45-Light.otf'

# Logo 文件
NIKON_LOGO_PATH = LOGOS_DIR / 'nikon.png'

# ==================== 服务器配置 ====================
HOST = '127.0.0.1'
PORT = 15060
DEBUG = False  # 打包后默认关闭调试模式

# ==================== 图片处理配置 ====================
DEFAULT_QUALITY = 100         # JPEG 输出质量 (0-100, 100=最高质量)
DEFAULT_SUBSAMPLING = 0       # JPEG 色度子采样 (0=4:4:4 无损, 1=4:2:2, 2=4:2:0)
MAX_WORKERS = 4               # 进程池最大工作进程数

# 支持的文件格式
SUPPORTED_SUFFIXES = {'.jpg', '.jpeg', '.png'}
NEF_SUFFIXES = {'.nef'}
DEFAULT_PRESERVE_METADATA = False
DEFAULT_ENABLE_NEF = False

# ==================== 水印样式配置 ====================
DEFAULT_MARGIN_HEIGHT = 200   # 底部边距高度 (px)
DEFAULT_BORDER_RADIUS = 20    # 圆角半径 (px)
DEFAULT_SHADOW_ENABLED = True # 是否启用阴影
DEFAULT_SHADOW_RADIUS = 10    # 阴影模糊半径 (px)
DEFAULT_BG_COLOR = '#FFFFFF'  # 水印背景色
DEFAULT_TEXT_COLOR = '#1A1A1A' # 主文字颜色（相机型号）
DEFAULT_SUBTEXT_COLOR = '#666666' # 次要文字颜色（参数、时间）
DEFAULT_CUSTOM_TEXT = 'FIRE WALK WITH ME'  # 用户自定义文字（最多20字符）

# 字体缩放基准：图片宽度 2000px 时的字体大小
FONT_SCALE_BASE_WIDTH = 2000
FONT_SIZE_MODEL = 34          # 相机型号字体大小（基准）
FONT_SIZE_PARAMS = 34         # 拍摄参数字体大小（基准）
FONT_SIZE_TIME = 34           # 拍摄时间字体大小（基准）
LOGO_HEIGHT = 90              # Logo 高度（基准）

# ==================== 重命名模板 ====================
# {date} = 拍摄时间, {model} = 相机型号, {seq} = 序号
RENAME_TEMPLATE = '{date}_{model}_{seq}'


def ensure_user_directories() -> None:
    """Create writable runtime directories without touching bundled assets."""
    for directory in (APP_DATA_DIR, CONFIG_DIR, LOG_DIR, CACHE_DIR, OUTPUT_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def validate_bundled_resources() -> list[str]:
    """Return human-readable errors for required packaged resources."""
    required = (FONT_BOLD, FONT_LIGHT, NIKON_LOGO_PATH, TEMPLATES_DIR / 'index.html')
    return [f'缺少资源: {path}' for path in required if not path.exists()]
