# Windows 构建说明

## 前置条件

- Windows 10/11 x64
- CPython 3.12 x64
- 网络连接仅用于首次安装 Python 依赖和下载 ExifTool
- 可选：Inno Setup 6，用于生成单个安装器 `.exe`

不要复用 WSL/Linux 创建的虚拟环境，其中的 `.so` 无法在 Windows 运行。构建脚本
只使用可随时重建的 `.venv-win/`。

## 标准构建

```powershell
.\build.bat
```

脚本按顺序执行：

1. 安装 `requirements-dev.lock` 中的锁定依赖。
2. 下载 ExifTool 13.59 x64，核对官方 SHA-256，并安装完整 `exiftool_files/`。
3. 运行全部 pytest。
4. 使用 PyInstaller 6 生成无控制台 onedir 应用。
5. 校验模板、静态资源和 ExifTool 均已进入冻结目录。
6. 生成便携 ZIP 和 SHA-256。

调试控制台构建：

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\build_windows.ps1 -Console
```

同时生成安装器：

```powershell
.\build.bat -BuildInstaller
```

## 构建产物

- `dist\NikonWatermark\NikonWatermark.exe`：应用主程序。
- `artifacts\NikonWatermark-1.1.0-win64-portable.zip`：完整便携包。
- `artifacts\NikonWatermark-1.1.0-Setup.exe`：可选安装器。

PyInstaller 6 将资源放入 `_internal`，这是预期布局。不要单独复制主 exe；
`_internal` 中包含 Python、WebView 桥、字体、模板和 ExifTool companion runtime。

## 发布前验收

- 在未安装 Python 的干净 Windows 10/11 x64 虚拟机运行。
- 断网启动，确认样式和字体正常。
- 测试中文、空格、跨盘、长路径和只读安装目录。
- 处理单张和多张 JPG/PNG，并测试启用/关闭元数据复制。
- 用真实 NEF 测试内嵌 JPEG 可用与不可用两种情况。
- 检查 `%LOCALAPPDATA%\NikonWatermark\logs` 中没有异常。
- 公开分发时签名主程序和安装器，并发布 SHA-256。
