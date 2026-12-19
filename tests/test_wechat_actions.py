"""No real window, controller or chat data is used."""
from pathlib import Path
from types import SimpleNamespace
import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
import agentmouse_client as mouse
import wechat_actions as actions
from agentmouse_client import MouseError


def line(text, x, y, w, h):
    return dict(text=text, left=1200 + x, top=50 + y, width=w, height=h)


def sample(win="42"):
    return dict(pid=87, windowId=win, ownerWindowId="0", className="Qt51514QWindowIcon",
                bounds={"width": 1342, "height": 971}, minimized=False, enabled=True,
                visible=False, cloaked=False)


def inventory(*items):
    return dict(processes=[dict(pid=87, process="Weixin", windows=list(items))])


def fake_view(header):
    view = SimpleNamespace(rect=(1200, 50, 1342, 971), header=header, window=SimpleNamespace(hwnd=42, u=Mock()),
                           node="node", script="visible.mjs")
    view.frame = lambda: SimpleNamespace(header=header)
    return view


class SidebarTests(unittest.TestCase):
    def test_excludes_preview_timestamp_and_ellipsis(self):
        rows = actions.rows_for_sidebar([
            line("示 例 群", 187, 144, 66, 21), line("17:00", 405, 146, 38, 12),
            line("其他群", 188, 175, 66, 19), line("太长…", 188, 240, 120, 20),
            line("未完整展示的长标题", 187, 339, 250, 20),
            line("另一个", 187, 436, 66, 20)], 1200, 50)
        self.assertEqual([r["name"] for r in rows], ["示 例 群", "另一个"])
        self.assertEqual(actions.select_row(rows, "示例群")["x"], 220)

    def test_no_timestamps_no_candidates(self):
        with self.assertRaisesRegex(MouseError, "sidebar_layout_unconfirmed"):
            actions.rows_for_sidebar([line("示例", 187, 123, 60, 17)], 1200, 50)

    def test_no_fuzzy_or_duplicate_clicks(self):
        rows = [dict(name="课程群"), dict(name="课 程 群")]
        with self.assertRaisesRegex(MouseError, "ambiguous_title"):
            actions.select_row(rows, "课程群")
        with self.assertRaisesRegex(MouseError, "title_not_visible"):
            actions.select_row(rows, "课程")
        self.assertTrue(actions.title_matches("示 例 群（35）", "示例群"))
        self.assertFalse(actions.title_matches("示例群 2", "示例群"))

    def op(self, client, movement=0, allowed=True, after="示例群（33）"):
        first = dict(name="示例群", x=220, y=153)
        data = dict(observationId="fresh", inputAllowed=allowed)
        with patch("corporate.active_focus", return_value=(1, 2)), \
             patch.object(actions, "header_title", side_effect=["原会话", after]), \
             patch.object(actions, "sidebar", side_effect=[([first], {}),
                          ([dict(first, y=153 + movement)], data), ([first], {})]), \
             patch.object(actions, "ChatView", return_value=fake_view("B")), \
             patch.object(actions.time, "sleep"):
            return actions.operate(client, fake_view("A"), "示例群")

    def test_exact_one_verified_click_with_screen_coordinates(self):
        client = Mock()
        client.call.return_value = dict(buttonReleased=True, inputDelivered=True)
        self.assertTrue(self.op(client)["verified"])
        client.call.assert_called_once_with("click", windowId="42", observationId="fresh",
                                             x=1420, y=203, verify=True, keepObservation=False)

    def test_member_count_suffix_cannot_disambiguate_collision(self):
        for rows, reason in ((["课程群", "课程群（10）"], "ambiguous_title"),
                             (["其他群"], "title_not_visible")):
            with self.assertRaisesRegex(MouseError, reason):
                actions.confirm_target([dict(name=n) for n in rows], "课程群（10）", "课程群")

    def test_malformed_focus_flags_never_certify_delivery(self):
        for extra in (dict(foregroundUnchanged=0), dict(keyboardFocusUnchanged=None),
                      dict(keyboardFocusChanged=True), dict(keyboardFocusChanged="false")):
            with self.assertRaisesRegex(MouseError, "switch_unconfirmed"):
                actions.require_delivery(dict(inputDelivered=True, buttonReleased=True, **extra))

    def test_moved_or_disallowed_row_aborts(self):
        for kw in ({"movement": 97}, {"allowed": False}):
            client = Mock()
            with self.assertRaises(MouseError):
                self.op(client, **kw)
            client.call.assert_not_called()

    def test_delivery_alone_is_not_success(self):
        for receipt, reason in ((dict(buttonReleased=True, inputDelivered=True), "switch_title_mismatch"),
                                (dict(buttonReleased=False, inputDelivered=True), "switch_unconfirmed")):
            client = Mock()
            client.call.return_value = receipt
            with self.assertRaisesRegex(MouseError, reason):
                self.op(client, after="其他会话")
            client.call.assert_called_once()

    def test_wrong_window_rejected(self):
        client = Mock()
        client.call.return_value = dict(windowId="54", observationId="fresh", lines=[])
        with self.assertRaisesRegex(MouseError, "wrong_window"):
            actions.read_area(client, fake_view("A"), actions.SIDEBAR)


class WindowTests(unittest.TestCase):
    def test_tray_icon_itself_is_not_the_main_window(self):
        tray = dict(sample("2"), className="Qt51514WxTrayIconMessageWindowClass")
        self.assertEqual(actions.choose_main(inventory(tray, sample()))["windowId"], "42")
        for invalid in (inventory(tray), inventory(sample(), sample("7")),
                        inventory(dict(sample(), pid=12)), inventory(dict(sample(), hung=True))):
            with self.assertRaisesRegex(MouseError, "not_unique"):
                actions.choose_main(invalid)

    @staticmethod
    def native_window():
        u = Mock()
        def set_id(hwnd, pid):
            pid._obj.value = 87
        u.GetWindowThreadProcessId.side_effect = set_id
        u.GetForegroundWindow.return_value = 55
        u.IsWindowVisible.return_value = True
        u.IsIconic.return_value = False
        return u

    @patch.object(actions.time, "sleep")
    def test_hidden_restore_checks_visibility_and_handle(self, sleep):
        for identifier in ("42", "99"):
            client = Mock()
            client.call.side_effect = [{}, inventory(dict(sample(identifier), visible=True, canCapture=True))]
            if identifier == "42":
                result = actions.confirm_restore(client, self.native_window(), sample())
                self.assertTrue(result["verified"] and result["restored"])
            else:
                with self.assertRaisesRegex(MouseError, "restore_unconfirmed"):
                    actions.confirm_restore(client, self.native_window(), sample())
            self.assertEqual(client.call.call_args_list[0].kwargs, dict(mode="show", windowId="42"))

    def test_busy_controller_is_untouched(self):
        client = Mock()
        client.call.return_value = dict(armed=True)
        with self.assertRaisesRegex(MouseError, "busy"):
            with mouse.controller(client, True):
                self.fail("busy")
        client.call.assert_called_once_with("status")

    def test_restore_does_not_touch_busy_or_unknown_controller(self):
        for status in (dict(armed=True), {}):
            client = Mock()
            client.call.return_value = status
            with self.assertRaisesRegex(MouseError, "busy"):
                actions.restore_existing(client)
            client.call.assert_called_once_with("status")

    def test_failed_open_does_not_pause_another_controller(self):
        client = Mock()
        client.call.side_effect = [dict(armed=False), MouseError("agentmouse_busy")]
        with self.assertRaisesRegex(MouseError, "agentmouse_busy"), mouse.controller(client, True):
            self.fail("unavailable")
        self.assertEqual([e.args[0] for e in client.call.call_args_list], ["status", "open"])

    def test_owned_but_unguarded_controller_is_paused(self):
        client = Mock()
        client.call.side_effect = [dict(armed=False), dict(armed=True), dict(armed=False)]
        with self.assertRaisesRegex(MouseError, "agentmouse_not_ready"), mouse.controller(client, True):
            self.fail("invalid guards")
        client.call.assert_called_with("pause")

    def test_pause_after_failure(self):
        client = Mock()
        state = dict(armed=True, windowIdentityGuard=True, activationGuard=True, postActionFrameGuard=True)
        client.call.side_effect = [MouseError("not_running"), state, dict(armed=False)]
        with self.assertRaisesRegex(MouseError, "test_failure"):
            with mouse.controller(client, True):
                raise MouseError("test_failure")
        client.call.assert_called_with("pause")

    def test_missing_or_relative_server(self):
        with patch.dict(os.environ, {"CHATBRIDGE_AGENTMOUSE": "untrusted.mjs"}):
            with self.assertRaisesRegex(MouseError, "missing"):
                mouse.server_path()

    def test_tool_error_is_redacted(self):
        c = mouse.AgentMouse.__new__(mouse.AgentMouse)
        c.request = Mock(return_value=dict(isError=True, content=[
            dict(type="text", text='{"code":"unverified_frame","message":"sensitive title"}')]))
        with self.assertRaisesRegex(MouseError, "^unverified_frame$"):
            c.call("click")
