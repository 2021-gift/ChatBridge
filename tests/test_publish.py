"""No network or desktop access; release checks use temporary files and fake Git responses."""
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import package_skill as package
import publish


class PublishTests(unittest.TestCase):
    def test_strict_version_increases(self):
        publish.check_version("0.2.9", "0.2.10")
        for value in ("0.2.9", "0.2.8", "0.3.01", "1.2", "1.0.0\nother", "0.4.0;exit"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                publish.check_version("0.2.9", value)

    def test_only_current_release_in_notes(self):
        body = publish.notes("1.0.0", "## 1.0.0\n\n- 新版\n## 0.9.0\n- 旧版")
        self.assertIn("新版", body)
        self.assertIn("/v1.0.0/", body)
        self.assertNotIn("- 旧版", body)
        with self.assertRaises(ValueError):
            publish.notes("1.1.0", "## 1.0.0\n- 旧版")

    def test_version_matches_changelog(self):
        value = package.version((package.ROOT / "VERSION").read_text("utf-8"))
        self.assertIn("windows-chat-cli.zip", publish.notes(
            value, (package.ROOT / "CHANGELOG.md").read_text("utf-8")))

    def test_only_approved_paths_and_no_private_content(self):
        for path in ("chat.json", "exports/notes.md", "windows-chat-cli/scripts/debug.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                publish.audit([path])
        with tempfile.TemporaryDirectory() as folder, patch.object(publish, "ROOT", Path(folder)):
            (Path(folder) / "README.md").write_text("C:" + "/Users/" + "example/test", "utf-8")
            with self.assertRaises(ValueError):
                publish.audit(["README.md"])

    def test_wrong_branch_remote_or_preexisting_index(self):
        remote = f"https://github.com/{publish.REPO}.git"
        for fields in (["feature"], ["main", "wrong"], ["main", remote, "wrong"],
                       ["main", remote, remote, "other.py"]):
            with self.subTest(fields=fields), patch.object(publish, "git", side_effect=fields):
                with self.assertRaises(ValueError):
                    publish.check_target()

    def test_unexpected_wheel_rejected(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            package.dependencies(b"invalid wheel")

    def test_reproducible_archive_only_contains_skill(self):
        files = package.skill_files(package.ROOT)
        raw = package.archive(files)
        self.assertEqual(raw, package.archive(dict(reversed(list(files.items())))))
        with ZipFile(BytesIO(raw)) as bundle:
            self.assertEqual(set(bundle.namelist()), {
                f if f == "LICENSE" else package.PREFIX + f for f in package.SOURCES})
            self.assertEqual(bundle.read("LICENSE"),
                             (package.ROOT / "LICENSE").read_bytes().replace(b"\r\n", b"\n"))
            self.assertTrue(all(not p.endswith((".zip", ".exe", ".log", ".png")) for p in bundle.namelist()))
            self.assertTrue(set(bundle.namelist()) <= publish.APPROVED | {package.PREFIX + "VERSION"})
            self.assertEqual(bundle.read(package.PREFIX + "VERSION").decode("utf8").strip(),
                             (package.ROOT / "VERSION").read_text("utf8").strip())

    def test_documented_cli_examples_still_parse(self):
        import json
        import re
        import shlex
        sys.path.insert(0, str(package.ROOT / package.PREFIX / "scripts"))
        import chat
        for path in ("README.md", package.PREFIX + "SKILL.md"):
            doc = (package.ROOT / path).read_text("utf8")
            examples = re.findall(r"^python (?:\$cli|scripts/chat\.py) (.+)$", doc, re.M)
            self.assertGreater(len(examples), 6)
            for example in examples:
                args = shlex.split(example)
                if args[0] == "doctor":
                    self.assertEqual(args, ["doctor"])
                    continue
                if args[0] in ("--version", "capabilities", "schema"):
                    self.assertTrue(chat.execute(args, None)[0]["ok"])
                    continue
                req = chat.parse(args)
                if req.command in chat.OPERATIONS:
                    self.assertIn(req.app, chat.COMMANDS)
                else:
                    self.assertIn(req.command, chat.COMMANDS[req.app])
            for block in re.findall(r"~~~json\n(.*?)\n~~~", doc, re.S):
                self.assertIsInstance(json.loads(block), dict)

    def test_documented_host_policy_and_mcp_example(self):
        import json
        import os
        import re
        import shlex
        sys.path.insert(0, str(package.ROOT / package.PREFIX / "scripts"))
        import chat
        doc = (package.ROOT / "README.md").read_text("utf-8")
        examples = [json.loads(v) for v in re.findall(r"~~~json\n(.*?)\n~~~", doc, re.S)]
        policy, = [v for v in examples if "agent" in v]
        config, = [v["mcpServers"]["chatbridge"] for v in examples if "mcpServers" in v]
        self.assertIn("CHATBRIDGE_POLICY", config["env"])
        self.assertTrue(config["args"][-1].endswith("mcp_server.py"))
        for example in re.findall(r"^\.\\ChatBridge\.cmd (.+)$", doc, re.M):
            args = shlex.split(example)
            if args[0] not in ("--version", "doctor", "capabilities"):
                chat.parse(args)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "example.json"
            path.write_text(json.dumps(policy), encoding="utf-8")
            with patch.dict(os.environ, CHATBRIDGE_POLICY=str(path)):
                loaded = chat.load_policy()
                self.assertTrue(loaded.restricted)
                target = ["records", "qq", "--expect", "示例项目组"]
                loaded.reader(chat.parse([*target, "--query", "版本"]))
                with self.assertRaises(chat.ReaderError):
                    loaded.reader(chat.parse([*target, "--text"]))

    def test_failed_preflight_never_commits(self):
        with patch.object(sys, "argv", ["publish.py", "99999.0.1", "Demo"]), \
             patch.object(publish, "check_target"), patch.object(publish, "changed_files", return_value=set()), \
             patch.object(publish, "git", side_effect=["", "a", "b"]) as git, \
             patch.object(publish, "run_checks") as tests, patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "remote commits"):
                publish.main()
            tests.assert_not_called()
            self.assertFalse(any(c.args[0] in {"add", "push", "commit"} for c in git.call_args_list))

    def test_prepared_release_requires_both_files_and_prior_history(self):
        changed = {"VERSION", "CHANGELOG.md"}
        with tempfile.TemporaryDirectory() as folder, patch.object(publish, "ROOT", Path(folder)):
            (Path(folder) / "VERSION").write_text("1.2.3\n", "utf8")
            notes = Path(folder) / "CHANGELOG.md"
            notes.write_text("## 1.2.3\n\n- Update\n", "utf8")
            with self.assertRaisesRegex(ValueError, "prepared release"):
                publish.prepared({"VERSION"})
            with patch.object(publish, "git", side_effect=["1.2.2", "## 1.2.2\n- Original"]):
                with self.assertRaisesRegex(ValueError, "Preserve"):
                    publish.prepared(changed)
            notes.write_text("## 1.2.3\n- New\n\n## 1.2.2\n- Original\n", "utf8")
            with patch.object(publish, "git", side_effect=["1.2.2", "## 1.2.2\n- Original"]):
                self.assertEqual(publish.prepared(changed)[0], "1.2.3")
