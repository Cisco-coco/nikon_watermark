# ExifTool runtime

Windows builds expect the official ExifTool runtime in this directory:

```text
exiftool/
├── exiftool.exe
├── exiftool_files/
│   └── ... complete companion runtime ...
└── README.md
```

The reproducible build pins ExifTool 13.59 x64 and its official SHA-256. Run
`powershell -ExecutionPolicy Bypass -File tools/fetch_exiftool.ps1` to download,
verify and extract it. For a manual installation, download the Windows package
from the [official ExifTool site](https://exiftool.org/), rename
`exiftool(-k).exe` to `exiftool.exe`, and copy the **entire** `exiftool_files`
directory beside it. Do not copy only the executable: current official Windows
packages depend on the companion runtime.

For reproducible releases, pin the ExifTool version in the release/build
manifest and record the downloaded archive's SHA-256 before packaging. The
binary and its companion directory must both be included in the PyInstaller
`onedir` output and installer.

At runtime the application searches packaged/project resources first, then
falls back to `exiftool` on `PATH`. Run `get_exiftool_diagnostics()` from
`exif_reader.py` to see the selected executable, version, status and companion
directory state.
