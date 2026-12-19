"""Safety properties for OCR, Feishu, multi-agent installs and window locking."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / "windows-chat-cli"
sys.path[:0] = [str(SKILL / "scripts"), str(SKILL), str(REPO / "tools")]
import chat
import corporate
import feishu_uia as fs
import install
import package_skill
import shared_entry
import wechat_restore as win
from test_wechat_history import View, run, frame
from test_corporate import line, sidebar


class OcrGuardTests(unittest.TestCase):
    def test_title_guard_rejects_before_wheel(self):
        for app in ("wxwork", "wechat", "dingtalk"):
            view = View()
            result = run(view, app=app, expected="wrong")
            self.assertFalse(result["ok"])
            self.assertEqual(result["stop"], "title_mismatch")
            self.assertTrue(result["position_restored"])
            self.assertEqual(view.wheels, [])
            self.assertNotIn("title", result)
            self.assertNotIn("lines", result)

    def test_changed_ocr_title_in_strict_mode_stops_and_does_not_scroll_back(self):
        view = View()
        result = run(view, expected="标题1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["stop"], "title_mismatch")
        self.assertFalse(result["position_restored"])
        self.assertEqual(view.wheels, [360])
        self.assertNotIn("lines", result)

    def test_malformed_page_is_discarded(self):
        view = View()
        good = view.read()
        with patch.object(view, "read", side_effect=[good, {"title": "B", "lines": [None]}]):
            result = run(view)
        self.assertEqual(result["stop"], "backend_error")
        self.assertFalse(result["ok"])
        self.assertNotIn("lines", result)
        self.assertEqual(view.wheels, [360])

    def test_partial_wheel_failure_never_chases_untrusted_position(self):
        view = View()
        view.wheel = Mock(side_effect=RuntimeError("test error"))
        result = run(view)
        self.assertFalse(result["ok"] or result["position_restored"])
        view.wheel.assert_called_once()
        self.assertNotIn("test error", str(result))

    def test_ocr_list_accepts_blank_header_but_read_refuses(self):
        for app in ("wxwork", "dingtalk"):
            entries = sidebar(app)
            self.assertIsNone(corporate.extract(app, entries, "list")["title"])
            for op in ("check", "read", "history-frame", "sidebar"):
                with self.assertRaisesRegex(Exception, "title_unconfirmed"):
                    corporate.extract(app, entries, op)

    def test_mask_body_for_list(self):
        w, h = 1823, 1440
        marker = bytes((0x12, 0x34, 0x56, 0x78))
        with patch.object(corporate, "recognize", return_value=sidebar("dingtalk")) as recognize:
            data = corporate.interpret("dingtalk", (w, h), marker * (w * h), "list")
        self.assertIsNone(data["title"])
        width, _, pixels = recognize.call_args.args
        self.assertEqual(len(pixels), width * h * 4)
        self.assertEqual(pixels[(200 * width + 900) * 4:][:4], b"\xff" * 4)
        self.assertEqual(pixels[(200 * width + 530) * 4:][:4], marker)

    def test_changed_window_during_sidebar_capture_stops_before_ocr(self):
        w = Mock(app="wxwork", was_hidden=False, was_minimized=False)
        w.opened.return_value = nullcontext()
        rect = (0, 0, 2566, 1534)
        view = Mock(rect=rect)
        view._rect.side_effect = [rect, (20, 0, 2566, 1534)]
        with patch.object(corporate, "ChatView", return_value=view), \
             patch.object(corporate, "capture", return_value=b""), \
             patch.object(corporate, "interpret") as ocr, self.assertRaisesRegex(Exception, "window_changed"):
            corporate.list_only(w, False)
        ocr.assert_not_called()

    def test_dingtalk_clipped_right_edge_without_wider_tolerance(self):
        self.assertTrue(win.supported_size("dingtalk", 1823, 1440))
        for width, height in ((1822, 1440), (1835, 1440), (1829, 1434)):
            self.assertFalse(win.supported_size("dingtalk", width, height))
        self.assertFalse(win.supported_size("wechat", 1336, 971))

    def test_status_never_reveals_or_captures(self):
        w = Mock(initial_state="hidden")
        w.report.return_value = dict(window_before="hidden", window_after="hidden",
                                     temporarily_restored=False)
        with patch.object(win, "WeChatWindow", return_value=w), \
             patch.object(win, "reserve_window", return_value=nullcontext()), \
             patch.object(corporate, "capture") as capture:
            for app in ("wechat", "wxwork", "dingtalk"):
                data, code = chat.execute([app, "status"], None)
                self.assertEqual(code, 0)
                self.assertTrue(data["requires_restore"])
                self.assertFalse(data["body_checked"])
                with self.assertRaises(chat.Usage):
                    chat.parse([app, "status", "--restore"])
        capture.assert_not_called()
        w.opened.assert_not_called()


def feishu_view():
    v = Mock(before="background", items={1: "A", 2: "B"})
    v.title.return_value = "A"
    v.previous_controls = frozenset({-1})
    v.control_ids.side_effect = lambda nodes: tuple(nodes)
    v.open_target.return_value = False
    v.page.return_value = ([Mock(), Mock()], ["first", "second"])
    return v


def request(op, name=None, expect=None, pages=2):
    return SimpleNamespace(command=op, name=name, expect=expect, pages=pages)


@patch.object(fs.time, "sleep", new=lambda _: None)
class FeishuGuards(unittest.TestCase):
    def test_external_switch_is_checked_twice_even_without_click(self):
        for op in ("check", "read", "history", "latest", "switch"):
            v = feishu_view()
            v.page.side_effect = [([1], ["old"]), ([1], ["new"])]
            with self.assertRaisesRegex(fs.FeishuError, "pane_changed"):
                fs.read_view(v, request(op, name="A" if op == "switch" else None))
            self.assertEqual(v.captures, 2)
            v.scroll.assert_not_called()

    def test_expect_rejects_before_body_or_scroll(self):
        v = feishu_view()
        with self.assertRaisesRegex(fs.FeishuError, "title_mismatch"):
            fs.read_view(v, request("history", expect="B"))
        v.page.assert_not_called()
        v.open_target.assert_not_called()
        v.scroll.assert_not_called()

    def test_new_duplicate_before_scroll_is_not_resolved_by_guessing(self):
        v = feishu_view()
        v.items[3] = "A"
        with self.assertRaisesRegex(fs.FeishuError, "ambiguous_title"):
            fs.read_view(v, request("history"))
        v.page.assert_not_called()

    def test_scroll_verifies_prefix_and_records_stop(self):
        v = feishu_view()
        v.page.side_effect = [([1, 2], ["A", "B"])] * 2 + [([3, 4], ["C", "A", "B"]),
                              ([5, 6], ["C", "A", "B"])]
        data = fs.read_view(v, request("history"))
        self.assertEqual(data["parts"], ["C", "A", "B"])
        self.assertEqual(data["pages_read"], 3)
        self.assertEqual(data["added"], [1, 0])
        self.assertEqual(data["stop"], "no_new_text")

    def test_no_overlap_throws(self):
        v = feishu_view()
        v.page.side_effect = [([1, 2], ["A", "B"])] * 2 + [([3, 4], ["C", "A"])]
        with self.assertRaisesRegex(fs.FeishuError, "no_overlap"):
            fs.read_view(v, request("history"))

    def test_latest_only_moves_to_last_loaded_element(self):
        v = feishu_view()
        info = fs.read_view(v, request("latest"))
        self.assertIs(info["bottom_verified"], False)
        self.assertEqual(v.scroll.call_count, 1)

    def test_switch_does_not_expose_text(self):
        v = feishu_view()
        self.assertEqual(fs.read_view(v, request("switch", name="A")),
                         {"title": "A", "switched": False, "verified": True})
        v.open_target.return_value = True
        v.page.side_effect = [([1], ["old"]), ([2], ["new"])]
        with patch.object(fs.time, "sleep"), self.assertRaisesRegex(fs.FeishuError, "pane_changed"):
            fs.read_view(v, request("read", name="A"))

    def test_reused_text_in_new_feishu_pane_is_rejected_without_scrolling(self):
        v = feishu_view()
        v.open_target.return_value = True
        v.page.return_value = ([-1, 23], ["previous", "new"])
        with self.assertRaisesRegex(fs.FeishuError, "content_unconfirmed"):
            fs.read_view(v, request("history", name="A"))
        v.scroll.assert_not_called()
        v.open_target.assert_called_once()

    def test_feishu_switch_needs_same_new_text_controls_in_both_samples(self):
        v = feishu_view()
        v.open_target.return_value = True
        v.page.side_effect = [([8], ["same"]), ([9], ["same"])]
        with patch.object(fs.time, "sleep"), self.assertRaisesRegex(fs.FeishuError, "pane_changed"):
            fs.read_view(v, request("read", name="A"))
        v.page.side_effect = [([9], ["same"]), ([9], ["same"])]
        with patch.object(fs.time, "sleep"):
            self.assertTrue(fs.read_view(v, request("switch", name="A"))["verified"])

    def test_feishu_prior_controls_never_request_cached_text(self):
        v = fs.Feed.__new__(fs.Feed)
        v.panes, v.texts = [Mock()], Mock()
        items = v.panes[0].FindAll.return_value
        items.Length = 1
        items.GetElement.return_value.GetRuntimeId.return_value = (42, 4)
        self.assertEqual(v.prior_controls(), frozenset(((42, 4),)))
        v.panes[0].FindAllBuildCache.assert_not_called()
        items.Length = 12001
        with self.assertRaisesRegex(fs.FeishuError, "tree_limit"):
            v.prior_controls()

    def test_action_failure_preserves_click_diagnostics_and_never_retries(self):
        for source in ("feishu_uia", "feishu_msaa"):
            for delivered, after in ((False, "background"), (True, "background"), (True, "hidden")):
                v = feishu_view()
                def attempt(name):
                    v.click_attempted = True
                    v.clicked = delivered
                    raise RuntimeError("PRIVATE")
                v.open_target.side_effect = attempt
                with patch.object(fs, "reserve_window", return_value=nullcontext()), \
                     patch.object(fs, "state", return_value=after):
                    result = fs.transaction(v, request("switch", name="B"), None, source)
                self.assertFalse(result["ok"])
                self.assertTrue(result["click_attempted"])
                self.assertIs(result["clicked"], delivered)
                self.assertNotIn("PRIVATE", str(result))
                self.assertEqual(result["window_after"], after)
                self.assertEqual(result["error"], "window_state_changed" if after == "hidden"
                                 else "click_unconfirmed")
                v.open_target.assert_called_once_with("B")

    def test_status_without_opened_chat(self):
        v = feishu_view()
        v.title.return_value = None
        self.assertEqual(fs.read_view(v, request("status")),
                         dict(header_detected=False, requires_restore=False))
        v.page.assert_not_called()
        v.scroll.assert_not_called()


class InstallTests(unittest.TestCase):
    def test_portable_and_shared_allowlists_match(self):
        self.assertEqual(set(install.FILES), set(package_skill.SOURCES))
        self.assertNotIn("_user_meta.json", install.FILES)

    def test_two_hosts_use_one_active_build_and_rollback(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve() / "用户 目录"
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
            first, second = home / "host 1", home / "host 2"
            cmd = [sys.executable, "-B", "-E", "-s", "-X", "utf8"]
            for target in (first, second):
                subprocess.run([*cmd, SKILL / "install.py", target, "--shared"],
                               capture_output=True, check=True, env=env, timeout=30)
            root = home / ".local/share/chatbridge"
            name = (root / "active.txt").read_text("ascii").strip()
            self.assertTrue(shared_entry.resolve_entry(root).exists())
            files = install.sources()
            files["VERSION"] = b"99.98.97\n"
            new = install.stage_build(files, root)
            install.activate(new, root)
            for target in (first, second):
                result = subprocess.run([*cmd, target / "windows-chat-cli/scripts/chat.py", "--version"],
                                        capture_output=True, env=env, check=True, timeout=15)
                data = json.loads(result.stdout)
                self.assertEqual(data["version"], "99.98.97")
                self.assertTrue(data["shared"])
                self.assertEqual(data["build"], new)
            cmd.extend([SKILL / "install.py"])
            listing = subprocess.check_output([*cmd, "--list-builds"], env=env, timeout=15)
            self.assertEqual(json.loads(listing)["active"], new)
            self.assertTrue(all(b["verified"] for b in json.loads(listing)["builds"]))
            subprocess.run([*cmd, "--select-build", name], env=env, capture_output=True,
                           check=True, timeout=15)
            self.assertIn(name, shared_entry.resolve_entry(root).parts)
            cmd.pop()
            marker = first / "windows-chat-cli/SHARED"
            before = marker.read_bytes()
            result = subprocess.run([*cmd, SKILL / "install.py", first, "--shared"],
                                    capture_output=True, env=env, timeout=30)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(marker.read_bytes(), before)

    def test_malformed_selectors_and_modified_staged_build(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            marker = root / "active.txt"
            for bad in ("..", "../outside", "not-a-version", "1.2.3-0123456789abcdef/../x"):
                marker.write_text(bad, "ascii")
                with self.assertRaises(ValueError):
                    shared_entry.resolve_entry(root)
            files = install.sources()
            name = install.stage_build(files, root)
            entry = root / "releases" / name / "windows-chat-cli/scripts/chat.py"
            entry.write_text("changed", "utf8")
            with self.assertRaisesRegex(ValueError, "modified"):
                install.stage_build(files, root)

    def test_shared_selection_checks_every_file_and_keeps_current_on_error(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            files = install.sources()
            first = install.stage_build(files, root)
            install.activate(first, root)
            files["VERSION"] = b"98.98.99\n"
            other = install.stage_build(files, root)
            (install.checked_build(other, root) / "scripts/chat.py").write_text("modified", "utf8")
            self.assertFalse(next(b["verified"] for b in install.list_builds(root)["builds"]
                                  if b["build"] == other))
            for bad in (other, "..", "", "./" + other):
                with self.assertRaises(ValueError):
                    install.activate(bad, root)
                self.assertEqual(install.list_builds(root)["active"], first)

    def test_installer_excludes_concurrent_writer_and_unlocks_on_error(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            with self.assertRaisesRegex(RuntimeError, "cleanup"), install.installation_lock(home):
                with self.assertRaisesRegex(ValueError, "Another shared"), install.installation_lock(home):
                    self.fail("overlap")
                raise RuntimeError("cleanup")
            with install.installation_lock(home):
                self.assertFalse((home / "active.txt").exists())

    def test_shared_activation_failure_rolls_back(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            files = install.sources()
            first = install.stage_build(files, root)
            install.activate(first, root)
            before = shared_entry.resolve_entry(root)
            files["VERSION"] = b"98.98.98\n"
            second = install.stage_build(files, root)
            with patch.object(install, "resolve_entry", side_effect=[before, ValueError("failure")]), \
                 self.assertRaisesRegex(ValueError, "failure"):
                install.activate(second, root)
            self.assertEqual(shared_entry.resolve_entry(root), before)


class LockTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows kernel object")
    def test_another_process_refuses_same_synthetic_window(self):
        key = 2 ** 48 + os.getpid()
        cmd = [sys.executable, "-B", "-c",
               "from wechat_restore import reserve_window\ntry:\n"
               f" with reserve_window({key}): print('free')\n"
               "except ValueError: print('busy')"]
        def probe():
            return subprocess.check_output(cmd, cwd=SKILL / "scripts", timeout=10).strip()
        with win.reserve_window(key):
            self.assertEqual(probe(), b"busy")
            with win.reserve_window(key + 1):
                pass
        self.assertEqual(probe(), b"free")

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel object")
    def test_controller_reserved_across_clients_and_released_after_exception(self):
        import agentmouse_client as mouse
        cmd = [sys.executable, "-B", "-c",
               "from agentmouse_client import reserve_controller, MouseError\ntry:\n"
               " with reserve_controller(): print('free')\n"
               "except MouseError as e: print(str(e))"]
        def probe():
            return subprocess.check_output(cmd, cwd=SKILL / "scripts", timeout=10).strip()
        with self.assertRaisesRegex(RuntimeError, "cleanup"), mouse.reserve_controller():
            self.assertEqual(probe(), b"agentmouse_busy")
            with patch.object(mouse, "AgentMouse") as helper, self.assertRaises(mouse.MouseError):
                with mouse.connected("node"):
                    self.fail("double controller")
            helper.assert_not_called()
            raise RuntimeError("cleanup")
        self.assertEqual(probe(), b"free")

    def test_wechat_switch_independent_focus_guard(self):
        import wechat_actions as actions
        from test_wechat_actions import fake_view
        row = dict(name="示例群", x=220, y=153)
        data = dict(observationId="fresh", inputAllowed=True)
        client = Mock()
        client.call.return_value = dict(inputDelivered=True, buttonReleased=True)
        v = fake_view("old")
        with patch("corporate.active_focus", side_effect=[(1, 2), (1, 3)]), \
             patch.object(actions, "header_title", return_value="原会话"), \
             patch.object(actions, "sidebar", return_value=([row], data)), \
             patch.object(actions.time, "sleep"), self.assertRaisesRegex(actions.MouseError, "foreground_changed"):
            actions.operate(client, v, "示例群")
        self.assertTrue(v.window.clicked and v.window.click_attempted)
        client.call.assert_called_once()
