"""Simulated replies, synthetic text, and non-interactive CLI entry points only."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock

SCRIPTS = Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"
sys.path.insert(0, str(SCRIPTS))
import chat
from bridge_contract import DESKTOP, OCR, FIELDS, VERSION, finish


def payload(app, title="群 A", lines=("旧公告", "ＡＢＣ 作 业", "新通知")):
    body = [[s] for s in lines] if app == "qq" else list(lines)
    return dict(ok=True, title=title, window_before="hidden", window_after="hidden",
                **{FIELDS[app]: body})


def invoke(args, desktop=None):
    buf = StringIO()
    with redirect_stdout(buf):
        code = chat.main(args, desktop=desktop)
    return code, json.loads(buf.getvalue())


class ResultTests(unittest.TestCase):
    def test_keyword_casefold_nfkc_spaces_and_block_boundaries(self):
        for app in DESKTOP:
            raw = payload(app)
            before = json.dumps(raw)
            result = finish(app, "search", raw, keyword="a bc作业")
            self.assertTrue(result["found"])
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["scanned_count"], 3)
            self.assertNotIn("旧公告", str(result))
            self.assertNotIn("新通知", str(result))
            self.assertEqual(result["stop"], "loaded_only")
            self.assertFalse(finish(app, "search", raw, keyword="告a")["found"])
            self.assertEqual(json.dumps(raw), before)
        result = finish("qq", "search", dict(payload("qq"), blocks=[["截", " 止"]]), keyword="截止")
        self.assertTrue(result["found"])

    def test_counts_only_all_apps_and_sidebar(self):
        for app in DESKTOP + OCR:
            for op in ("list", "read"):
                raw = dict(payload(app), items=["群 A"], current="群 A", unknown="private")
                result = finish(app, op, raw, count_only=True)
                self.assertTrue(result["ok"] and result["count_only"])
                self.assertEqual(result["count"], 1 if op == "list" else 3)
                for secret in ("群 A", "公告", "通知", "private"):
                    self.assertNotIn(secret, str(result))

    def test_no_message_content_on_failed_reply_or_backend_exception(self):
        raw = dict(ok=False, code="title_mismatch", title="SECRET", items=["SECRET"],
                   lines=["SECRET"], blocks=[["SECRET"]], parts=["SECRET"], error="SECRET",
                   details={"debug": "SECRET"}, current="SECRET", stop="SECRET",
                   source="SECRET", window_before="SECRET", pages_read=True,
                   next_action="SECRET", restore_error="SECRET", foreground_changed="SECRET")
        for app in DESKTOP + OCR:
            result = finish(app, "read", raw)
            self.assertFalse(result["ok"])
            self.assertNotIn("SECRET", str(result))
            self.assertNotIn("pages_read", result)
        status, result = invoke(["qq", "read"], Mock(side_effect=RuntimeError("SECRET")))
        self.assertEqual(status, 4)
        self.assertNotIn("SECRET", str(result))

    def test_invalid_result_never_claims_success(self):
        for result in (None, [], {"ok": 1}, {"ok": True}, dict(payload("qq"), blocks=[]),
                       dict(payload("qq"), blocks=["unstructured"]),
                       dict(payload("qq"), blocks=[["  "]]), dict(payload("qq"), title=""),
                       dict(payload("qq"), count=0), dict(payload("qq"), app="wechat"),
                       dict(payload("qq"), window_before="unknown", window_after="unknown"),
                       dict(payload("qq"), window_after="foreground"),
                       dict(payload("qq"), restore_error="restore_stalled")):
            outcome = finish("qq", "read", result)
            self.assertFalse(outcome["ok"])
            self.assertNotIn("blocks", outcome)

    def test_titles_are_literal_for_expect(self):
        for app in DESKTOP + OCR:
            result = finish(app, "read", payload(app), expected="群A")
            self.assertEqual(result["code"], "title_mismatch")
            self.assertNotIn("title", result)
            result = finish(app, "read", payload(app), expected="群 A", count_only=True)
            self.assertTrue(result["expected_verified"])
            self.assertNotIn("群 A", str(result))

    def test_sidebar_privacy_without_open_chat(self):
        for app in DESKTOP + OCR:
            raw = dict(ok=True, items={1: "A", 2: "B"}, current=None, body="secret")
            result = finish(app, "list", raw)
            self.assertIsNone(result["current"])
            self.assertIs(result["current_verified"], False)
            self.assertEqual(result["count"], 2)
            self.assertNotIn("secret", str(result))

    def test_current_requires_unique_matching_sidebar_even_when_worker_says_true(self):
        for app in DESKTOP + OCR:
            for names, current, flag, expected in (
                (["群 A"], "群 A", True, True), (["群 A"], "群 A", False, False),
                (["群 A"], "群 A", 1, False), (["群 A"], None, True, False),
                (["群 A", "群 A"], "群 A", True, False), (["B"], "A", True, False),
                (["群 A"], "群A（20）", True, app in OCR),
                (["群A", "群 A"], "群A（20）", True, False)):
                for items in (names, dict(enumerate(names))):
                    raw = dict(ok=True, items=items, current=current, current_verified=flag)
                    result = finish(app, "list", raw)
                    self.assertIs(result["current_verified"], expected, (app, raw))
                    self.assertEqual(result["current"], current if expected else None)
                    counts = finish(app, "list", raw, count_only=True)
                    self.assertNotIn("current", counts)
                    self.assertIs(counts["current_verified"], expected)

    def test_wechat_list_uses_masked_local_frame_without_input_controller(self):
        with patch("corporate.run", return_value=dict(ok=True, items=["A"])) as listing, \
             patch.object(chat, "node_path", side_effect=AssertionError):
            for restore in (False, True):
                req = chat.parse(["wechat", "list"] + (["--restore"] if restore else []))
                self.assertTrue(chat.ocr(req)["ok"])
                listing.assert_called_with("wechat", "list", None, restore)

    def test_search_does_not_make_temporal_promises(self):
        for app in DESKTOP:
            result = finish(app, "search", payload(app), keyword="找不到")
            self.assertTrue(result["ok"])
            self.assertFalse(result["found"])
            self.assertFalse(result["coverage"]["time_range_verified"])
            self.assertFalse(result["coverage"]["complete"])
            self.assertEqual(result["coverage"]["views"], 1)
            self.assertEqual(result["coverage"]["scanned"], 3)

    def test_limited_history_uses_distinct_page_units(self):
        for app in DESKTOP + OCR:
            raw = dict(payload(app), pages_read=2, initial_count=2, added=[1], stop="page_limit",
                       position_restored=True if app in OCR else None)
            pages = 2 if app in OCR else 1
            result = finish(app, "history", raw, pages=pages, count_only=True)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["coverage"]["limit"], pages)
            self.assertEqual(result["coverage"]["views"], 2)
            self.assertEqual(result["coverage"]["limit_unit"],
                             "views" if app in OCR else "scroll_batches")
            self.assertNotIn("群 A", str(result))
            for changes in (dict(pages_read=3), dict(initial_count=4), dict(stop="unknown"),
                            dict(added=[True]), dict(added=[0]), dict(pages_requested=8)):
                self.assertFalse(finish(app, "history", dict(raw, **changes), pages=pages)["ok"])
            self.assertFalse(finish(app, "history", raw, pages=pages + 1)["ok"])

    def test_ocr_no_hit_count_only_and_restore_error(self):
        raw = dict(payload("wechat", lines=[]), count=0, scanned_count=8, pages_read=2,
                   initial_count=5, added=[3], found=False, position_restored=True, stop="page_limit")
        result = finish("wechat", "search", raw, pages=2, keyword="作业", count_only=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["coverage"]["scanned"], 8)
        self.assertFalse(result["found"])
        for changes in (dict(position_restored=False), dict(scanned_count=None),
                        dict(found=True), dict(stop="match_found"), dict(lines=["其他"], count=1)):
            data = finish("wechat", "search", dict(raw, **changes), pages=2, keyword="作业")
            self.assertFalse(data["ok"])
            self.assertNotIn("lines", data)

    def test_worker_raw_result_goes_through_parent(self):
        for fields, code in (({}, 0), (dict(title="wrong"), 4), (dict(window_after="foreground"), 4)):
            raw = dict(payload("qq"), diagnostic="SECRET", **fields)
            with patch.object(chat, "desktop_process", return_value=(raw, 0)):
                status, result = invoke(["qq", "read", "--expect", "群 A", "--count-only"])
            self.assertEqual(status, code)
            self.assertFalse({"blocks", "diagnostic", "title"} & result.keys())

    def test_request_timeout_is_one_json_failure(self):
        with patch.object(chat, "desktop_process",
                          side_effect=subprocess.TimeoutExpired("not shown", 1, output=b"secret")):
            status, result = invoke(["qq", "switch", "A"])
        self.assertEqual(status, 4)
        self.assertEqual(result["code"], "backend_timeout")
        self.assertNotIn("secret", str(result))

    def test_mismatch_and_unverified_ocr_switch(self):
        for app in OCR:
            for title, verified, status in (("指定群（18）", True, 0), ("其他群", True, 4),
                                            ("指定群", False, 4)):
                with patch.object(chat, "ocr", return_value=dict(ok=True, title=title, verified=verified)):
                    code, response = invoke([app, "switch", "指定群"])
                self.assertEqual(status, code)
                if status:
                    self.assertNotIn("title", response)

    def test_failure_after_click_keeps_only_recovery_diagnostics(self):
        data = finish("qq", "switch", dict(ok=False, clicked=True, click_attempted=True,
                                         code="switch_unconfirmed", title="A", current="B"))
        self.assertEqual(data["next_action"], "check_current_before_retry")
        self.assertTrue(data["clicked"])
        self.assertFalse({"current", "title"} & data.keys())


class EntryTests(unittest.TestCase):
    def test_invalid_options_before_backend(self):
        with patch.object(chat, "ocr") as ocr, patch.object(chat, "desktop_process") as desktop:
            for args in (["qq", "read", "A", "--expect", "B"], ["qq", "history", "--pages", "01"],
                         ["qq", "search", "--count-only"], ["qq", "switch", " "],
                         ["qq", "switch", "A", "--count-only"], ["qq", "search", "A", "--all"],
                         ["qq", "history", "A", "--expect", "A"], ["qq", "list", "--expect", "A"],
                         ["qq", "search", "x", "--pages", "1"], ["qq", "minimize", "--restore"],
                         ["wechat", "read", "--expect", " "], ["feishu", "latest", "A"],
                         ["feishu", "history", "--pages", "11"], ["feishu", "search", "A", "B"],
                         ["dingtalk", "list", "--count-only", "--count-only"],
                         ["wechat", "history", "--expect", "A", "--expect", "A"],
                         ["wxwork", "search", "x", "--expect", "--restore"],
                         ["qq", "read", "--expect", "a\nb"], ["qq", "send", "A"]):
                with self.subTest(op=args):
                    status, data = invoke(args)
                    self.assertEqual(status, 2)
                    self.assertFalse(data["ok"])
            ocr.assert_not_called()
            desktop.assert_not_called()

    def test_capabilities_no_desktop(self):
        status, data = invoke(["--json", "capabilities"])
        self.assertEqual(status, 0)
        self.assertEqual(set(data["apps"]), set(DESKTOP + OCR))
        self.assertIn("minimize", data["apps"]["qq"]["commands"])
        self.assertEqual(data["apps"]["feishu"]["search"], "loaded")
        self.assertEqual(data["apps"]["dingtalk"]["search"], "ocr_views")
        self.assertEqual(invoke(["--version"])[1]["version"], VERSION)
        self.assertIn("wechat history", invoke(["--help", "--json"])[1]["help"])
        self.assertEqual(invoke(["capabilities", "bad"])[0], 2)

    def test_parameter_forwarding(self):
        for app in DESKTOP:
            fake = Mock(return_value=payload(app))
            status, result = invoke([app, "search", "作业", "--expect", "群 A", "--count-only"], fake)
            self.assertEqual(status, 0)
            req = fake.call_args.args[0]
            self.assertEqual(req.command, "read")
            self.assertIsNone(req.name)
            self.assertEqual(req.expect, "群 A")
            self.assertEqual(result["count"], 1)

    def test_unicode_and_shell_metacharacters_use_stdin(self):
        args = ["qq", "read", "--expect", "研发 & 测试组 %PATH% | 课程", "--count-only"]
        self.assertEqual(chat.stdin_args(BytesIO(json.dumps(args, ensure_ascii=False).encode("utf-8-sig"))), args)
        result = subprocess.run([sys.executable, "-B", SCRIPTS / "chat.py", "--stdin-json"],
                                input=b'["capabilities", "qq"]', capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(list(json.loads(result.stdout)["apps"]), ["qq"])
        for flags in (["--stdin-json", "--json"], ["--json", "--stdin-json"]):
            result = subprocess.run([sys.executable, "-B", SCRIPTS / "chat.py", *flags],
                                    input=b'["--version"]', capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["version"], VERSION)

    def test_title_bound_check_is_single_redacted_read_in_all_clients(self):
        for app in OCR + DESKTOP:
            for title, ok in (("群 A", True), ("其他群", False)):
                guard = Mock(return_value=payload(app))
                with patch.object(chat, "ocr", guard):
                    status, data = invoke([app, "check", "--expect", title],
                                          guard if app in DESKTOP else None)
                self.assertIs(data["ok"], ok)
                self.assertEqual(status, 0 if ok else 4)
                self.assertEqual(data["operation"], "check")
                self.assertNotIn("群 A", str(data))
                self.assertNotIn("公告", str(data))
                self.assertEqual(guard.call_count, 1)
                self.assertIsNone(guard.call_args.args[0].name)
                self.assertEqual(guard.call_args.args[0].command, "read")
                if ok:
                    self.assertTrue(data["expected_verified"] and data["body_checked"])
                    self.assertEqual(data["text_count"], 3)
                else:
                    self.assertEqual(data["code"], "title_mismatch")

    def test_native_ocr_no_node_or_controller_required_for_visible_chat(self):
        with patch.object(chat, "node_path", side_effect=AssertionError), \
             patch("corporate.run", return_value=payload("wechat")) as local, \
             patch("wechat_history.run", return_value={}) as history:
            for op in ("read", "check"):
                chat.ocr(chat.parse(["wechat", op, "--local-ocr"]))
                local.assert_called_with("wechat", op, None, False)
            for args in (["history"], ["search", "示例"]):
                chat.ocr(chat.parse(["wechat", *args, "--local-ocr", "--pages", "1"]))
                self.assertIsNone(history.call_args.args[0])
            for args in (["qq", "read"], ["wechat", "switch", "示例"], ["wechat", "restore"]):
                with self.assertRaises(chat.Usage):
                    chat.parse([*args, "--local-ocr"])

    def test_invalid_boolean_diagnostics_cannot_turn_into_success(self):
        for k in ("clicked", "temporarily_restored", "keyboard_focus_changed", "switched"):
            result = finish("wechat", "read", dict(payload("wechat"), **{k: "false"}))
            self.assertFalse(result["ok"])
            self.assertNotIn("lines", result)

    def test_bad_stdin_never_does_partial_dispatch(self):
        for raw in (b"", b"{}", b"[]", b'["--stdin-json"]', b'[2]', b'["qq",null]',
                    b'["qq","read"]\n["qq","minimize"]', b'\xff', b' ' * 17000):
            with self.assertRaises(chat.Usage):
                chat.stdin_args(BytesIO(raw))

    @patch("qq_guard.guarded_request", new=lambda work, **kwargs: work())
    def test_worker_invalid_exit_shape_or_wire_version(self):
        row = dict(payload("qq"), app="qq", operation="read", version=VERSION)
        for stdout, code in ((b"invalid", 0), (b"{}", 0), (json.dumps(row).encode(), 4),
                             (json.dumps(dict(row, version="old")).encode(), 0)):
            with patch.object(sys, "platform", "win32"), \
                 patch.object(chat.importlib.util, "find_spec", return_value=True), \
                 patch.object(chat.subprocess, "run", return_value=Mock(stdout=stdout, returncode=code)):
                status, result = invoke(["qq", "read", "--count-only"])
                self.assertEqual(status, 4)
                self.assertEqual(result["code"], "invalid_response")
                self.assertNotIn("blocks", result)

    @patch("qq_guard.guarded_request", new=lambda work, **kwargs: work())
    def test_worker_must_report_the_expected_source_state_and_click_intent(self):
        row = dict(payload("qq"), app="qq", operation="read", version=VERSION, source="qq_msaa",
                   temporarily_restored=False, click_attempted=False, clicked=False)
        for variant, ok in ((row, True), (dict(row, source="feishu_uia"), False),
                            (dict(row, window_before=None), False),
                            (dict(row, clicked=True, click_attempted=True), False),
                            (dict(row, clicked=0), False), (dict(row, temporarily_restored=True), False)):
            response = Mock(stdout=json.dumps(variant).encode(), returncode=0)
            with patch.object(sys, "platform", "win32"), \
                 patch.object(chat.importlib.util, "find_spec", return_value=True), \
                 patch.object(chat.subprocess, "run", return_value=response):
                status, result = invoke(["qq", "read", "--count-only"])
            self.assertEqual(status, 0 if ok else 4)
            self.assertIs(result["ok"], ok)
            self.assertNotIn("blocks", result)

    def test_emoji_joiners_survive_and_controls_are_refused_consistently(self):
        args = ["qq", "read", "--expect", "开发 👨\u200d💻\u00a0组"]
        self.assertEqual(chat.parse(chat.stdin_args(BytesIO(json.dumps(args).encode()))).expect, args[-1])
        for char in ("\u0000", "\u007f", "\x85", "\ud800", "\u2029"):
            bad = [*args[:-1], "群" + char]
            with self.assertRaises(chat.Usage):
                chat.parse(bad)
            with self.assertRaises(chat.Usage):
                chat.stdin_args(BytesIO(json.dumps(bad).encode()))
