"""Installer and updater tests use temporary directories and synthetic GitHub responses."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import desktop_manager as d
import package_windows as w


class DesktopTests(unittest.TestCase):
    def test_bad_paths(self):
        for name in ("", "a/../b", "/windows/test", "C:/test", "x:alt", "a/.", "a\\x", "NUL", "a//b"):
            with self.assertRaises(ValueError):
                d.safe(name)
        self.assertTrue(d.payload("runtime/node.exe"))
        self.assertFalse(d.payload("private/data"))

    def test_rollback_on_validation_error(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "a"
            path.write_bytes(b"old")
            other = path.with_name("b")
            with self.assertRaises(ZeroDivisionError):
                d.transaction([(path, b"old", b"new"), (other, None, b"foo")], lambda: 1/0)
            self.assertEqual(path.read_bytes(), b"old")
            self.assertFalse(other.exists())
            with self.assertRaises(ValueError):
                d.write(path, b"new", b"changed")

    def test_selective_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp).resolve() / "demo"
            (folder / "runtime").mkdir(parents=True)
            files = {"runtime/owned": b"a", "runtime/changed": b"b", "runtime/extra": b"c"}
            for file, value in files.items():
                (folder / file).write_bytes(value)
            with patch("builtins.print"):
                d.clean_release(folder, {"runtime/owned": d.digest(b"a"), "runtime/changed": d.digest(b"x")})
            self.assertFalse((folder / "runtime/owned").exists())
            for key in ["runtime/changed", "runtime/extra"]:
                self.assertEqual((folder / key).read_bytes(), files[key])

    def meta(self):
        url = f"https://github.com/{d.REPO}/releases/download/v0.4.1/{d.ASSET}"
        return dict(draft=False, prerelease=False, tag_name="v0.4.1",
                    assets=[dict(name=d.ASSET, digest="sha256:" + "a"*64, browser_download_url=url)])

    def test_pinned_release(self):
        self.assertEqual(d.release_info(self.meta())[0], (0, 4, 1))
        for key, value in (("draft", True), ("prerelease", True), ("tag_name", "v4.0"), ("assets", [])):
            with self.assertRaises(ValueError):
                d.release_info(dict(self.meta(), **{key: value}))
        for key in ("browser_download_url", "digest", "name"):
            obj = self.meta()
            obj["assets"][0][key] = "changed"
            with self.assertRaises(ValueError):
                d.release_info(obj)

    def test_bad_download_never_activated(self):
        build = "0.4.0-" + "0"*16
        with patch.object(d, "receipt", return_value=(b"{}", {"build": build})), \
             patch.object(d, "read", return_value=build.encode()), \
             patch.object(d, "fetch", side_effect=[json.dumps(self.meta()), b"bad"]), \
             patch.object(d.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                d.update()
            run.assert_not_called()

    def test_wrong_runtime_not_bundled(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "node.exe").write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                w.pinned("node.exe", Path(tmp))

    def test_receipt_paths_restricted(self):
        with patch.object(d, "read", return_value=b'{"files":{"other":"x"},"releases":{}}'):
            with self.assertRaises(ValueError):
                d.receipt()
