import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import exif_reader


class ExifReaderTests(unittest.TestCase):
    def completed(self, stdout="", stderr="", returncode=0):
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)

    def invoked_arguments(self, mocked_run):
        """Return the process argv and ExifTool's logical arguments."""

        process_command = list(mocked_run.call_args.args[0])
        if "-@" not in process_command:
            return process_command, process_command[1:]
        payload = mocked_run.call_args.kwargs["input"]
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8")
        return process_command, payload.splitlines()

    def test_reads_json_and_preserves_unicode(self):
        payload = json.dumps(
            [
                {
                    "SourceFile": "D:/照片/夏天.nef",
                    "Make": "NIKON CORPORATION",
                    "Model": "尼康 Z 50 II",
                    "ISO": 400,
                    "ImageWidth": 5568,
                }
            ],
            ensure_ascii=False,
        )
        with patch.object(
            exif_reader.subprocess,
            "run",
            return_value=self.completed(stdout=payload),
        ) as mocked_run:
            raw = exif_reader.get_exif_raw("D:/照片/夏天.nef")

        self.assertEqual(raw["Model"], "尼康 Z 50 II")
        self.assertEqual(raw["ISO"], "400")
        command, arguments = self.invoked_arguments(mocked_run)
        kwargs = mocked_run.call_args.kwargs
        self.assertIn("-j", arguments)
        self.assertIn("D:/照片/夏天.nef", arguments)
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["timeout"], exif_reader.DEFAULT_EXIFTOOL_TIMEOUT)
        if os.name == "nt":
            self.assertEqual(command[-2:], ["-@", "-"])
            self.assertIn("filename=UTF8", command)
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_windows_uses_utf8_stdin_argfile_for_unicode_paths(self):
        with (
            patch.object(exif_reader.sys, "platform", "win32"),
            patch.object(
                exif_reader.subprocess,
                "run",
                return_value=self.completed(stdout="[]"),
            ) as mocked_run,
        ):
            exif_reader.run_exiftool(["-j", "D:/照片/夏天.nef"])

        command, arguments = self.invoked_arguments(mocked_run)
        self.assertEqual(command[-2:], ["-@", "-"])
        self.assertIn("filename=UTF8", command)
        self.assertEqual(arguments, ["-j", "D:/照片/夏天.nef"])

    def test_summary_keeps_legacy_shape_with_json_values(self):
        payload = json.dumps(
            [
                {
                    "Make": "NIKON",
                    "Model": "Nikon Z 50 II",
                    "LensModel": "NIKKOR Z DX 16-50mm",
                    "FocalLengthIn35mmFormat": "36 mm",
                    "FNumber": 5.6,
                    "ShutterSpeed": "1/125",
                    "ISO": 400,
                    "DateTimeOriginal": "2026-05-10 18:30:00+08:00",
                    "ImageWidth": 5568,
                    "ImageHeight": 3712,
                }
            ]
        )
        with patch.object(
            exif_reader.subprocess,
            "run",
            return_value=self.completed(stdout=payload),
        ):
            summary = exif_reader.get_exif_summary("photo.jpg")

        self.assertEqual(summary["focal_length"], "36mm")
        self.assertEqual(summary["aperture"], "f/5.6")
        self.assertEqual(summary["shutter"], "1/125s")
        self.assertEqual(summary["iso"], "400")
        self.assertEqual(summary["datetime"], "2026-05-10 18:30")
        self.assertEqual((summary["width"], summary["height"]), (5568, 3712))

    def test_missing_exiftool_has_explicit_diagnostics(self):
        with patch.object(
            exif_reader.subprocess,
            "run",
            side_effect=FileNotFoundError("missing"),
        ):
            self.assertEqual(exif_reader.get_exif_raw("photo.jpg"), {})
            diagnostics = exif_reader.get_exiftool_diagnostics()

        self.assertFalse(diagnostics["available"])
        self.assertEqual(diagnostics["status"], "missing")
        self.assertIsNone(diagnostics["returncode"])
        self.assertIn("not found", diagnostics["error"])

    def test_timeout_has_explicit_status(self):
        timeout = subprocess.TimeoutExpired(["exiftool"], 0.25, stderr=b"too slow")
        with patch.object(exif_reader.subprocess, "run", side_effect=timeout):
            result = exif_reader.run_exiftool(["-j", "photo.jpg"], timeout=0.25)
            raw = exif_reader.get_exif_raw("photo.jpg")

        self.assertEqual(result.status, "timeout")
        self.assertIn("0.25", result.error)
        self.assertEqual(result.stderr, "too slow")
        self.assertEqual(raw, {})

    def test_nonzero_return_code_has_explicit_error_status(self):
        with patch.object(
            exif_reader.subprocess,
            "run",
            return_value=self.completed(stderr="unsupported file", returncode=2),
        ):
            result = exif_reader.run_exiftool(["-j", "bad.bin"])

        self.assertFalse(result.ok)
        self.assertEqual(result.status, "error")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.error, "unsupported file")

    def test_bundled_binary_is_preferred_over_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundled = root / "exiftool" / "exiftool.exe"
            bundled.parent.mkdir()
            bundled.touch()
            with (
                patch.object(exif_reader.config, "BUNDLE_DIR", root),
                patch.object(exif_reader.config, "BASE_DIR", root / "other"),
                patch.object(exif_reader.config, "EXIFTOOL_DIR", root / "third"),
                patch.object(exif_reader.shutil, "which", return_value="C:/tools/exiftool.exe"),
            ):
                discovered = exif_reader.find_exiftool()
                self.assertIsNotNone(discovered)
                self.assertTrue(Path(discovered).samefile(bundled))

    def test_extracts_nef_embedded_jpeg_with_mocked_subprocess(self):
        jpeg = b"\xff\xd8embedded-preview\xff\xd9"
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "preview.jpg"
            with patch.object(
                exif_reader.subprocess,
                "run",
                return_value=self.completed(stdout=jpeg),
            ) as mocked_run:
                result = exif_reader.extract_nef_preview(
                    "D:/照片/input.nef", destination
                )

            self.assertEqual(result, destination)
            self.assertEqual(destination.read_bytes(), jpeg)
            _command, arguments = self.invoked_arguments(mocked_run)
            self.assertIn("-b", arguments)
            self.assertIn("-JpgFromRaw", arguments)
            self.assertNotIn("text", mocked_run.call_args.kwargs)
            if os.name == "nt":
                self.assertIsInstance(mocked_run.call_args.kwargs["input"], bytes)

    def test_metadata_copy_command_is_opt_in_and_safe(self):
        with patch.object(
            exif_reader.subprocess,
            "run",
            return_value=self.completed(stdout="1 image files updated\n"),
        ) as mocked_run:
            skipped = exif_reader.copy_metadata_to_jpeg("source.nef", "output.jpg")
            result = exif_reader.copy_metadata_to_jpeg(
                "D:/照片/source.nef",
                "D:/输出/result.jpg",
                copy_exif=True,
                copy_icc=True,
                copy_xmp=True,
                copy_iptc=True,
                copy_dpi=False,
            )

        self.assertEqual(skipped.status, "skipped")
        self.assertTrue(result.ok)
        self.assertEqual(mocked_run.call_count, 1)
        _command, arguments = self.invoked_arguments(mocked_run)
        self.assertIn("-TagsFromFile", arguments)
        self.assertIn("-EXIF:all", arguments)
        self.assertIn("-ICC_Profile", arguments)
        self.assertIn("-XMP:all", arguments)
        self.assertIn("-IPTC:all", arguments)
        self.assertIn("--EXIF:ExifImageWidth", arguments)
        self.assertIn("--EXIF:ExifImageHeight", arguments)
        self.assertIn("--EXIF:Orientation", arguments)
        self.assertIn("-EXIF:Orientation#=1", arguments)
        self.assertIn("--EXIF:XResolution", arguments)
        self.assertEqual(arguments[-1], "D:/输出/result.jpg")

    def test_dpi_can_be_copied_without_all_exif(self):
        with patch.object(
            exif_reader.subprocess,
            "run",
            return_value=self.completed(),
        ) as mocked_run:
            exif_reader.copy_metadata_to_jpeg(
                "source.jpg", "output.jpeg", copy_dpi=True
            )

        _command, arguments = self.invoked_arguments(mocked_run)
        self.assertIn("-EXIF:XResolution", arguments)
        self.assertIn("-JFIF:XResolution", arguments)
        self.assertNotIn("-EXIF:all", arguments)


if __name__ == "__main__":
    unittest.main()
