# Nikon Z50 II 水印工具

面向 Windows 10/11 的离线桌面水印工具。应用使用 FastAPI 处理图片，并在
pywebview 独立窗口中显示界面；如果 WebView2 不可用，会自动退回默认浏览器。

## 主要功能

- 批量处理 JPG、JPEG、PNG。
- 可选支持 Nikon NEF：提取相机内嵌 JPEG，不进行 RAW 显影，默认关闭。
- 使用 ExifTool 读取相机、镜头、焦距、光圈、快门、ISO 和拍摄时间。
- 可选保留原始 EXIF、ICC、XMP、IPTC 和 DPI，默认关闭并提示 GPS 隐私风险。
- 圆角、阴影、配色、自定义文字和高质量 JPEG 输出。
- 指定目录、原图同目录和按拍摄信息重命名三种输出模式。
- 原生文件/目录选择、实时预览、批处理进度和输出目录快捷打开。
- 完全离线的前端资源，不依赖 Google Fonts 或公网 CDN。

## Windows 开发环境

项目要求 x64 CPython 3.12。不要复用 WSL/Linux 创建的虚拟环境；Windows 开发与
构建统一使用可随时重建的 `.venv-win/`。

```powershell
winget install --exact --id Python.Python.3.12 --scope user

& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv-win
.\.venv-win\Scripts\python.exe -m pip install -r requirements-dev.lock

# 下载并验证 ExifTool 13.59 x64 及完整 companion runtime
powershell -ExecutionPolicy Bypass -File .\tools\fetch_exiftool.ps1

# 独立桌面窗口
.\.venv-win\Scripts\python.exe app.py

# 强制使用默认浏览器，适合调试
.\.venv-win\Scripts\python.exe app.py --browser
```

应用只监听 `127.0.0.1`。固定端口 15060 被占用时会自动选择空闲端口。

## 测试

```powershell
.\.venv-win\Scripts\python.exe -m pytest -q
```

测试覆盖 EXIF JSON、Unicode、超时、元数据命令、渲染、方向、阴影、小图、
跨盘输出、文件碰撞、原子写入、FastAPI、SSE、多进程和桌面服务生命周期。

## 构建 Windows exe

```powershell
# 运行锁定依赖安装、ExifTool 校验、测试、PyInstaller 和便携 ZIP
.\build.bat

# 同时生成 Inno Setup 安装器（需要 Inno Setup 6）
.\build.bat -BuildInstaller
```

完整的环境要求、产物说明和发布验收清单见 [BUILD_README.md](BUILD_README.md)。

PyInstaller 必须在 Windows 上执行。首要发布形式是稳定的 onedir 应用：

```text
dist/NikonWatermark/
├── NikonWatermark.exe
├── README.md
├── LICENSE
├── THIRD_PARTY_NOTICES.md
└── _internal/
    ├── exiftool/
    │   ├── exiftool.exe
    │   └── exiftool_files/
    ├── fonts/
    ├── logos/
    ├── static/
    └── templates/
```

`artifacts/` 会生成便携 ZIP、SHA-256 文件，以及可选的单个安装器 `.exe`。

## 运行时目录

只读资源位于 PyInstaller `_internal`；应用不向安装目录写数据：

- 默认输出：`%USERPROFILE%\Pictures\NikonWatermark`
- 配置、日志和缓存：`%LOCALAPPDATA%\NikonWatermark`
- 日志：`%LOCALAPPDATA%\NikonWatermark\logs\nikon-watermark.log`

选择“与原文件同目录”时，程序会写到原图旁边，但绝不会覆盖原图。目标文件已
存在时会生成确定性的数字后缀。

## 项目结构

```text
app.py                    FastAPI API、状态与桌面入口
desktop.py                pywebview、原生对话框、单实例和浏览器回退
config.py                 打包资源与用户可写目录
exif_reader.py            ExifTool JSON、诊断、NEF 提取与元数据复制
watermark_renderer.py     Pillow 水印渲染
file_processor.py         扫描、输出规划、原子写入和多进程批处理
templates/index.html      单页界面
static/                   离线前端资源
tools/                    ExifTool 和 Windows 构建脚本
installer/                Inno Setup 安装器配置
tests/                    自动化测试
```

## 格式与元数据约定

- 所有输出均为 JPEG。
- PNG 透明区域会使用当前背景色合成。
- 图片像素已按 EXIF Orientation 转正，因此保留元数据时 Orientation 会重置为 1。
- NEF 只提取最佳可用内嵌 JPEG；没有内嵌 JPEG 时会明确失败。
- “保留原始元数据”关闭时不会主动复制 EXIF/GPS/ICC/XMP/IPTC/DPI。

## 许可和商标

项目代码采用 [MIT License](LICENSE)。第三方组件与资源见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。Nikon 名称和 Logo 属于 Nikon
Corporation 的商标；公开再分发前应确认相应商标授权。
