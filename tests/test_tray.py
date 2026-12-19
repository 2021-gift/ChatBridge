"""Offline tray tests. Synthetic windows, accessibility nodes and OCR results only."""
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
import chat
import corporate
import feishu_uia as fs
import wechat_restore as restore
from agentmouse_client import MouseError
from wechat_frames import HistoryError


def fake_window(app="wxwork"):
    w = restore.WeChatWindow.__new__(restore.WeChatWindow)
    w.app, w.hwnd, w.h, w.u = app, 28, 28, Mock()
    w.pid = 7
    w.was_hidden, w.was_minimized, w.was_foreground = True, False, False
    w.temporarily_restored, w.restore_method = False, None
    w.identity = Mock(return_value=True)
    w.u.GetForegroundWindow.return_value = 42
    w.u.IsWindowVisible.return_value = False
    w.u.IsHungAppWindow.return_value = False
    w.u.IsIconic.return_value = False
    w.u.SetWindowPos.return_value = True

    def show(handle, mode):
        w.u.IsWindowVisible.return_value = mode != 0
        w.u.IsIconic.return_value = mode == 7

    w.u.ShowWindow.side_effect = show
    return w


def tray_receipt():
    return dict(windowId="28", foregroundUnchanged=True, keyboardFocusChanged=False,
                restoreMethod="verified-application-tray",
                window=dict(windowId="28", pid=7, visible=True, minimized=False, canCapture=True))


@patch("wechat_restore.time.sleep", lambda *_: None)
@patch("wechat_restore.reserve_window", lambda *_: nullcontext())
class WindowTests(unittest.TestCase):
    def test_hidden_needs_opt_in(self):
        w = fake_window()
        with self.assertRaisesRegex(ValueError, "--restore"), w.opened(False):
            self.fail()
        w.u.ShowWindow.assert_not_called()
        self.assertEqual(w.report()["window_after"], "hidden")

    def test_restore_then_return_to_hidden(self):
        w = fake_window()
        with w.opened(True):
            self.assertEqual(w.state(), "background")
        self.assertEqual(w.report(), dict(window_before="hidden", window_after="hidden",
                                          minimized_after=False, temporarily_restored=True,
                                          restore_method="win32"))
        self.assertEqual([r.args[1] for r in w.u.ShowWindow.call_args_list], [8, 0])

    def test_real_restore_keeps_client_visible(self):
        w = fake_window()
        with w.opened(True, permanent=True):
            pass
        self.assertEqual(w.state(), "background")
        self.assertFalse(w.temporarily_restored)

    def test_failure_or_interrupt_hides_again(self):
        for exc in (HistoryError("ocr_failed"), KeyboardInterrupt()):
            w = fake_window()
            with self.assertRaises(type(exc)), w.opened(True):
                raise exc
            self.assertEqual(w.state(), "hidden")

    def test_position_failure_hides_again(self):
        w = fake_window()
        w.u.SetWindowPos.return_value = False
        with self.assertRaisesRegex(ValueError, "behind"), w.opened(True):
            self.fail()
        self.assertEqual(w.state(), "hidden")

    def test_leave_user_foreground_alone(self):
        w = fake_window()
        with self.assertRaisesRegex(ValueError, "window_state_changed"), w.opened(True):
            w.u.GetForegroundWindow.return_value = w.hwnd
        self.assertEqual(w.state(), "foreground")
        w.u.ShowWindow.assert_called_once()

    def test_never_hide_replaced_window(self):
        w = fake_window()
        with self.assertRaisesRegex(ValueError, "window_state_changed"), w.opened(True):
            w.identity.return_value = False
        w.u.ShowWindow.assert_called_once()
        self.assertEqual(w.report()["window_after"], "unavailable")

    def test_bad_hide_is_failure_and_private_data_not_returned(self):
        w = fake_window()
        w.u.ShowWindow.side_effect = lambda *_: setattr(w.u.IsWindowVisible, "return_value", True)
        with patch.object(corporate, "WeChatWindow", return_value=w), \
             patch.object(corporate, "ChatView"), patch.object(corporate, "snapshot"), \
             patch.object(corporate, "interpret") as ocr:
            outcome = corporate.run("wxwork", "read", restore=True)
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["error"], "window_state_changed")
        self.assertNotIn("lines", outcome)
        ocr.assert_not_called()

    def test_hide_before_ocr_and_hold_no_lock_during_processing(self):
        w = fake_window("dingtalk")
        def interpret(*_):
            self.assertEqual(w.state(), "hidden")
            return dict(title="示例", count=1, lines=["正文"])
        with patch.object(corporate, "WeChatWindow", return_value=w), \
             patch.object(corporate, "ChatView"), patch.object(corporate, "snapshot"), \
             patch.object(corporate, "interpret", side_effect=interpret):
            outcome = corporate.run("dingtalk", "read", restore=True)
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["window_after"], "hidden")

    def test_reveal_during_ocr_discards_content(self):
        w = fake_window()
        def interpret(*_):
            w.u.IsWindowVisible.return_value = True
            return dict(title="示例", count=1, lines=["正文"])
        with patch.object(corporate, "WeChatWindow", return_value=w), \
             patch.object(corporate, "ChatView"), patch.object(corporate, "snapshot"), \
             patch.object(corporate, "interpret", side_effect=interpret):
            outcome = corporate.run("wxwork", "read", restore=True)
        self.assertFalse(outcome["ok"])
        self.assertNotIn("title", outcome)
        self.assertNotIn("lines", outcome)
        self.assertEqual(w.state(), "background")

    def test_protected_wechat_tray(self):
        client = Mock()
        w = fake_window("wechat")
        def call(method, **kwargs):
            if method == "status":
                return dict(armed=False)
            self.assertEqual(kwargs, {"mode": "show", "windowId": "28"})
            w.u.IsWindowVisible.return_value = True
            return tray_receipt()
        client.call.side_effect = call
        with w.opened(True, client=client):
            self.assertEqual(w.restore_method, "agentmouse_tray")
        self.assertEqual(w.state(), "hidden")
        w.u.ShowWindow.assert_called_once_with(w.h, 0)

    def test_guard_failure_hides_again_and_never_retries(self):
        for field, wrong in (("foregroundUnchanged", False), ("keyboardFocusChanged", True),
                             ("windowId", "29"), ("window", {})):
            w = fake_window("wechat")
            client = Mock()
            def call(method, **kwargs):
                if method == "status":
                    return dict(armed=False)
                w.u.IsWindowVisible.return_value = True
                return dict(tray_receipt(), **{field: wrong})
            client.call.side_effect = call
            with self.assertRaisesRegex(ValueError, "tray_restore_unconfirmed"), w.opened(True, client=client):
                self.fail()
            self.assertEqual(w.state(), "hidden")
            self.assertEqual(client.call.call_count, 2)

    def test_agentmouse_busy_does_not_trigger_native_reveal(self):
        w = fake_window("wechat")
        client = Mock()
        client.call.return_value = {"armed": True}
        with self.assertRaisesRegex(MouseError, "agentmouse_busy"), w.opened(True, client=client):
            self.fail()
        self.assertFalse(w.temporarily_restored)
        w.u.ShowWindow.assert_not_called()

    def test_wechat_filter_hidden_tray_helpers_and_duplicates(self):
        valid = dict(visible=False, owner=0, class_name="Qt51514QWindowIcon",
                     size=(1342, 971), pid=77, hwnd=99, iconic=False)
        helper = dict(valid, hwnd=1, class_name="Qt51514WxTrayIconMessageWindowClass")
        for rows, hidden in (([helper], True), ([valid], False), ([valid, dict(valid, hwnd=66)], True)):
            with self.assertRaises(ValueError):
                restore.select_main("wechat", rows, hidden)
        self.assertEqual(restore.select_main("wechat", [helper, valid], True), (77, 99))

    def test_local_wechat_cli_dispatch(self):
        with patch("builtins.print"), patch.object(corporate, "run") as backend:
            for op in ("check", "read", "list"):
                backend.return_value = {"ok": True, "count": 1, **{
                    "check": {}, "list": {"items": ["示例群"], "current": "示例群"},
                    "read": {"title": "示例群", "lines": ["示例"]}}[op]}
                self.assertEqual(chat.main(["wechat", op, "--restore"]), 0)
                backend.assert_called_with("wechat", op, None, True)


def feed():
    v = fs.Feed.__new__(fs.Feed)
    v.before = "hidden"
    v.items = {1: "示例群", 2: "另一群"}
    v.guard = Mock()
    v.refresh = Mock()
    v.panes = [Mock()]
    v.panes[0].GetRuntimeId.return_value = (1, 2)
    v.title = Mock(return_value="示例群")
    v.text_nodes = Mock(return_value=[SimpleNamespace(CachedName="示例", GetRuntimeId=lambda: (4, 8))])
    v.cards = {1: Mock(), 2: Mock()}
    return v


def args(command, name=None):
    return SimpleNamespace(command=command, name=name, pages=1)


@patch.object(fs.time, "sleep", new=lambda _: None)
class FeishuTests(unittest.TestCase):
    def test_same_chat_never_invokes_a_card(self):
        v = feed()
        self.assertEqual(v.read(args("read", "示例群"))["parts"], ["示例"])
        v.cards[1].GetCurrentPattern.assert_not_called()

    def test_hidden_switch_and_ambiguous_names_refused(self):
        for state in ("minimized", "hidden"):
            v = feed()
            v.before = state
            with self.assertRaisesRegex(fs.FeishuError, "open_target"):
                v.read(args("read", "另一群"))
            v.cards[2].GetCurrentPattern.assert_not_called()
        with self.assertRaisesRegex(fs.FeishuError, "ambiguous"):
            fs.unique({1: "群", 2: "群"}, "群")

    def test_check_and_list_return_no_body(self):
        v = feed()
        self.assertEqual(v.read(args("check")), dict(count=2, parts=1, minimized=False))
        self.assertEqual(v.read(args("list")), dict(current="示例群", items=v.items))

    def test_changed_title_or_pane_rejects_snapshot(self):
        v = feed()
        v.title.side_effect = ["示例群", "示例群", "另一群"]
        with self.assertRaisesRegex(fs.FeishuError, "chat_changed"):
            v.read(args("read"))
        v = feed()
        v.panes[0].GetRuntimeId.side_effect = [(1, 2), (1, 3)]
        with self.assertRaisesRegex(fs.FeishuError, "chat_changed"):
            v.read(args("read"))

    def test_empty_or_duplicate_panes_refused(self):
        for items in ([], [Mock(), Mock()]):
            v = feed()
            v.panes = items
            with self.assertRaisesRegex(fs.FeishuError, "chat_unconfirmed"):
                v.read(args("read"))

    def test_no_missing_text_or_unverified_overlap(self):
        v = feed()
        v.text_nodes.return_value = []
        with self.assertRaisesRegex(fs.FeishuError, "no_visible_text"):
            v.read(args("read"))
        self.assertEqual(fs.prepend(["早", "甲", "乙"], ["甲", "乙", "晚"]), ["早"])
        self.assertEqual(fs.prepend(["甲"], ["甲", "乙"]), [])

    def test_ambiguous_window_fails_without_reading(self):
        first, second = feed(), feed()
        with patch.object(fs, "windows", return_value=[(33, 1), (44, 1)]), \
             patch.object(fs, "Feed", side_effect=[first, second]), \
             self.assertRaisesRegex(fs.FeishuError, "multiple_feishu_windows"):
            fs.run(None, None, None, args("read"))
        first.text_nodes.assert_not_called()


if __name__ == "__main__":
    unittest.main()
