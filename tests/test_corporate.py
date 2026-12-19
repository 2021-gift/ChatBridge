"""Pure, synthetic tests for the Windows OCR clients. No live desktop access."""
from contextlib import nullcontext
from pathlib import Path
import random
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
import chat
import corporate as corp
from agentmouse_client import MouseError
from wechat_frames import Frame, HistoryError, displacement, profile_shift
from wechat_history import return_units
from wechat_restore import WeChatWindow, select_main


def line(text, x, y, width=72, height=21):
    return dict(text=text, x=x, y=y, width=width, height=height)


def sidebar(app="wxwork", offset=0):
    if app == "wxwork":
        return [line("课程 群", 192, 215 + offset), line("昨 天", 406, 247 + offset, 32, 14),
                line("消息预览", 192, 246 + offset, 105, 18), line("通知", 193, 309 + offset)]
    return [line("课程 群", 522, 145 + offset), line("昨天", 733, 147 + offset, 35, 18),
            line("消息预览", 522, 180 + offset, 107, 20), line("通知", 523, 236 + offset)]


def view(app="wxwork", header="old"):
    w = SimpleNamespace(hwnd=45, app=app, u=Mock(), h=45)
    v = SimpleNamespace(rect=(12, 45, 2566, 1534), window=w, node=None, script=None, header=header)
    v.step = 240 if app == "dingtalk" else 360
    v.frame = Mock(return_value=Frame(header, (1, 2)))
    return v


class LayoutTests(unittest.TestCase):
    def test_correct_time_baseline_and_no_preview(self):
        for app in ("wxwork", "dingtalk"):
            for offset in (0, 18, 50):
                with self.subTest(app=app, offset=offset):
                    rows = corp.sidebar_rows(app, sidebar(app, offset))
                    self.assertEqual([r["name"] for r in rows], ["课程 群", "通知"])

    def test_ignore_ellipses_cut_names_badges_and_other_columns(self):
        for name in ("示例…", "示例...", "示例…图", "示例..", "示例.", "示例（", "示例⋯", ""):
            self.assertFalse(corp.complete_name(name))
        rows = corp.sidebar_rows("dingtalk", sidebar("dingtalk") +
                                 [line("导航", 240, 145), line("过宽", 522, 331, 213),
                                  line("残缺...", 522, 421), line("预览", 523, 459)])
        self.assertEqual(len(rows), 2)

    def test_no_anchor_or_two_names_on_one_row_aborts(self):
        for lines in ([line("示例", 192, 215)], sidebar() + [line("重复", 202, 216)]):
            with self.assertRaisesRegex(MouseError, "layout"):
                corp.sidebar_rows("wxwork", lines)

    def test_privacy_and_exclusion_zones(self):
        for app in ("wxwork", "dingtalk"):
            (left, top, right, bottom), (hx, hy) = corp.LAYOUT[app]
            source = sidebar(app) + [
                line("会话", hx, hy), line("新", left + 40, bottom - 42),
                line("旧", left + 40, top + 1), line("草稿", left + 40, bottom + 1),
                line("成员", right + 1, top + 5), line("工具栏", left + 40, top - 11),
                line("跨界", right - 8, top + 30)]
            self.assertEqual(corp.extract(app, source, "check"), {"count": 2})
            self.assertEqual(corp.extract(app, source, "read")["lines"], ["旧", "新"])
            self.assertNotIn("lines", corp.extract(app, source, "sidebar"))
            page = corp.extract(app, source, "history-frame")
            self.assertEqual(page["viewport_top"], top)
            self.assertEqual(page["lines"][0]["text"], "旧")
            for extra in ([], [line("重复标题", hx, hy), line("标题", hx, hy)]):
                with self.assertRaisesRegex(HistoryError, "title_unconfirmed"):
                    corp.extract(app, sidebar(app) + extra, "read")

    def test_invalid_ocr_not_forwarded(self):
        process = SimpleNamespace(returncode=4, stderr=b"private", stdout=b"private")
        with patch.object(corp.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
             patch.object(corp.subprocess, "run", return_value=process) as backend:
            with self.assertRaisesRegex(HistoryError, "^ocr_failed$"):
                corp.recognize(1, 1, b"abcd")
        self.assertNotIn("abcd", str(backend.call_args.args))
        self.assertEqual(backend.call_args.kwargs["input"][-4:], b"abcd")


class SwitchTests(unittest.TestCase):
    def test_switch_one_click_then_match(self):
        for app in ("wxwork", "dingtalk"):
            data = dict(title="原会话", side=sidebar(app))
            with patch.object(corp, "observe", side_effect=[data, data, dict(data, title="课程群（20）")]), \
                 patch.object(corp, "row_pixels", return_value=(1, 2)), \
                 patch.object(corp, "click_row") as click, \
                 patch.object(corp, "ChatView", return_value=view(app, "new")):
                result = corp.operate(view(app), "课程群")
            self.assertTrue(result["verified"] and result["switched"])
            click.assert_called_once()

    def test_same_target_does_not_click(self):
        with patch.object(corp, "observe", return_value=dict(title="课程群（10）", side=sidebar())), \
             patch.object(corp, "click_row") as click:
            self.assertFalse(corp.operate(view(), "课程 群")["switched"])
            click.assert_not_called()

    def test_duplicate_missing_and_moved_rejected(self):
        data = dict(title="原会话", side=sidebar())
        duplicate = dict(title="原会话", side=sidebar() + [line("课程群", 192, 404)])
        moved = dict(title="原会话", side=sidebar(offset=4))
        for name, replies, error in (
                ("课程", [data], "title_not_visible"), ("课程…", [data], "incomplete_title"),
                ("课程群", [duplicate], "ambiguous_title"), ("课程群", [data, moved], "sidebar_moved")):
            with patch.object(corp, "observe", side_effect=replies), \
                 patch.object(corp, "row_pixels", return_value=(1,)), patch.object(corp, "click_row") as click:
                with self.assertRaisesRegex(MouseError, error):
                    corp.operate(view(), name)
                click.assert_not_called()

    def test_duplicate_after_click_is_unconfirmed(self):
        data = dict(title="原会话", side=sidebar())
        after = dict(title="课程群（20）", side=sidebar() + [line("课程群", 192, 404)])
        with patch.object(corp, "observe", side_effect=[data, data, after]), \
             patch.object(corp, "row_pixels"), patch.object(corp, "click_row") as click, \
             patch.object(corp, "ChatView", return_value=view(header="new")), \
             self.assertRaisesRegex(MouseError, "ambiguous_title"):
            corp.operate(view(), "课程群")
        click.assert_called_once()

    def test_wrong_header_stops_after_one_click(self):
        data = dict(title="原会话", side=sidebar())
        with patch.object(corp, "observe", side_effect=[data, data, {"title": "另一会话"}]), \
             patch.object(corp, "row_pixels"), patch.object(corp, "click_row") as click, \
             patch.object(corp, "ChatView", return_value=view(header="new")):
            with self.assertRaisesRegex(MouseError, "switch_title_mismatch"):
                corp.operate(view(), "课程群")
            click.assert_called_once()

    def test_ding_click_requires_window_observation_and_focus(self):
        row = corp.sidebar_rows("dingtalk", sidebar("dingtalk"))[0]
        for allowed, focus, error in ((True, (1, 2), None), (False, (1, 2), "input_not_allowed"),
                                      (True, (3, 4), "foreground_changed")):
            client = Mock()
            data = dict(inputAllowed=allowed, lines=[dict(left=534, top=190, height=22, text="课程群")],
                        observationId="current")
            client.call.return_value = dict(inputDelivered=True, buttonReleased=True)
            with patch.object(corp, "read_area", return_value=data), patch.object(corp.time, "sleep"), \
                 patch.object(corp, "row_pixels", return_value=(10,)), \
                 patch.object(corp, "active_focus", side_effect=[(1, 2), focus]):
                if error:
                    with self.assertRaisesRegex(MouseError, error):
                        corp.ding_click(client, view("dingtalk"), row, (10,))
                else:
                    corp.ding_click(client, view("dingtalk"), row, (10,))
            self.assertEqual(client.call.call_count, int(allowed))
            if allowed:
                self.assertEqual(client.call.call_args.kwargs["windowId"], "45")
                self.assertEqual(client.call.call_args.kwargs["observationId"], "current")

    def test_failed_switch_has_no_private_output(self):
        w = Mock(was_minimized=False, temporarily_restored=False)
        w.report.return_value = dict(temporarily_restored=False, minimized_after=False)
        w.opened.return_value = nullcontext()
        with patch.object(corp, "WeChatWindow", return_value=w), patch.object(corp, "ChatView"), \
             patch.object(corp, "operate", side_effect=MouseError("switch_unconfirmed")):
            result = corp.run("wxwork", "switch", "私人名称")
            self.assertFalse(result["ok"])
            self.assertNotIn("私人名称", str(result))
            self.assertNotIn("lines", result)


class WindowAndHistoryTests(unittest.TestCase):
    def test_unique_main_with_minimized_qt_helper(self):
        row = dict(class_name="Qt51511QWindowIcon", owner=0, pid=88, hwnd=9, visible=True,
                   size=(237, 39), iconic=True, normal=(1829, 1440))
        helper = dict(row, hwnd=12, normal=(300, 255))
        self.assertEqual(select_main("dingtalk", [row, helper], False), (88, 9))
        for subset in ([helper], [dict(row, owner=6)], [dict(row, visible=False)], [row, dict(row, hwnd=3)]):
            with self.assertRaises(ValueError):
                select_main("dingtalk", subset, False)
        self.assertEqual(select_main("dingtalk", [dict(row, visible=False)], True), (88, 9))

    def test_hidden_maximized_and_minimized_restore_modes(self):
        for hidden, minimized, permanent, calls in [(True, False, True, [8]), (False, True, False, [4, 7]),
                                                    (False, True, True, [4])]:
            w = WeChatWindow.__new__(WeChatWindow)
            w.h, w.hwnd, w.app = 4, 4, "wxwork"
            w.was_minimized, w.was_hidden, w.was_foreground = minimized, hidden, False
            w.identity, w.valid, w.foreground = lambda: True, lambda: True, lambda: False
            w.ensure_visible = Mock()
            w.u = Mock()
            w.u.IsWindowVisible.return_value = not hidden
            w.u.IsIconic.return_value = minimized
            with patch("wechat_restore.reserve_window", return_value=nullcontext()), \
                 patch("wechat_restore.time.sleep"), w.opened(True, permanent=permanent):
                pass
            self.assertEqual([call.args[1] for call in w.u.ShowWindow.call_args_list], calls)

    def test_repainted_cards_and_repeated_patterns(self):
        randomizer = random.Random(15)
        profile = tuple(randomizer.randrange(150) for _ in range(800))
        shifted = (0,) * 360 + tuple(x + 1 for x in profile[:-360])
        a = Frame(("title",), tuple(range(800)), profile)
        b = Frame(("title",), tuple(range(800, 1600)), shifted)
        self.assertEqual(displacement(a, b), 360)
        self.assertEqual(displacement(b, a), -360)
        for ambiguous in ((10,) * 800, (1, 3, 20, 40) * 200, (0,) * 800):
            with self.assertRaisesRegex(HistoryError, "no_overlap"):
                profile_shift(ambiguous, ambiguous)

    def test_client_specific_return(self):
        self.assertEqual(return_units(view("dingtalk"), 120, [360]), 80)
        wx = view()
        self.assertEqual(return_units(wx, 255, [261, 258]), 360)

    def test_cli_dispatch_without_node(self):
        for app in ("wxwork", "dingtalk"):
            with patch("builtins.print"), patch.object(chat.shutil, "which", return_value=None), \
                 patch.object(corp, "run", return_value={"ok": True}) as direct, \
                 patch("wechat_history.run", return_value={"ok": True}) as history:
                for op in ["list", "read", "check", "restore"]:
                    direct.return_value = {"ok": True, **{
                        "check": {"count": 1}, "read": {"title": "课程群", "lines": ["示例"]},
                        "restore": {"verified": True, "window_after": "background"},
                        "list": {"items": ["课程群"]}}[op]}
                    self.assertEqual(chat.main([app, op]), 0)
                    direct.assert_called_with(app, op, None, False)
                direct.return_value = dict(ok=True, verified=True, title="课程群")
                self.assertEqual(chat.main([app, "switch", "课程群", "--restore"]), 0)
                direct.assert_called_with(app, "switch", "课程群", True)
                history.return_value = dict(ok=True, title="课程群", lines=["作业"], count=1,
                                            position_restored=True, stop="no_movement", pages_read=1,
                                            initial_count=1, added=[], found=True, scanned_count=1)
                self.assertEqual(chat.main([app, "search", "作业", "--pages", "10", "--all", "--restore"]), 0)
                self.assertEqual(history.call_args.kwargs, dict(app=app, keyword="作业", scan_all=True, expected=None))
                self.assertEqual(history.call_args.args[2:], (10, True))
                self.assertEqual(chat.main([app, "history"]), 0)
                self.assertEqual(history.call_args.args[2:], (3, False))
