"""Synthetic QQ hangs and races. No real client, titles or conversations required."""
from contextlib import nullcontext
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"
sys.path.insert(0, str(SCRIPTS))
import chat
import qq_guard as g
from bridge_contract import failure, finish
from test_qq_evidence import adapter
from test_qq_session import View
from qq_session import Session
from read_policy import Policy, ReaderError
import mcp_server as mcp


class RenderedView(View):
    """Synthetic sidebar that recycles row indices after every scroll."""
    def __init__(self):
        super().__init__()
        self.rows = dict(enumerate("ABCDE", 1))
        self.pins = (1, 2, 3, 4, 5)
        self.visible = (1, 2, 3, 4)
        self.steps = []
        self.refresh_page = lambda: None

    def sidebar_snapshot(self):
        selection = self.active if self.active in self.rows.values() else None
        return dict(self.rows), selection, self.pins

    def visible_rows(self, snapshot):
        return self.visible if self.mode in ("foreground", "background") else ()

    def step_sidebar(self, snapshot, direction, state):
        self.steps.append(direction)
        self.refresh_page()

    def action(self, index, name, *, pinned=False):
        if not pinned or index not in self.pins:
            raise AssertionError("expected pin check")
        return super().action(index, name)


class SidebarTests(unittest.TestCase):
    def test_origin_guard_prevents_a_click_or_scroll_on_a_different_chat(self):
        view = RenderedView()
        view.mode = "background"
        for op, kwargs in (("list", {}), ("list", {"sidebar_step":"next"}),
                           ("switch", {"name":"B", "pinned":True})):
            result = Session(view, view.wait, background_opt_in=True).run(op, from_chat="C", **kwargs)
            self.assertEqual(result["code"], "chat_changed")
            self.assertFalse(view.steps or view.clicks or view.reads)
        listed = view.run("list", from_chat="A")
        self.assertTrue(finish("qq","list", listed, count_only=True)["origin_verified"])
        self.assertNotIn("current", finish("qq","list", listed, count_only=True))
        view.invoke = view.load_b
        result = view.run("switch","B", pinned=True, from_chat="A")
        self.assertTrue(finish("qq","switch",result,expected="B")["origin_verified"])
        self.assertEqual(len(view.clicks),1)
        self.assertEqual(chat.parse(["qq","list","--from-chat","A"]).from_chat,"A")
        with self.assertRaises(chat.Usage):
            chat.parse(["qq","read","--from-chat","A"])

    def test_virtual_gap_never_claims_start_or_clicks_a_missing_row(self):
        view = RenderedView()
        view.mode = "background"
        view.sidebar_gap = lambda *_:True
        result = Session(view,view.wait,background_opt_in=True).run("list",sidebar_step="previous")
        out = finish("qq","list",result)
        self.assertTrue(out["ok"] and out["sidebar_gap"])
        self.assertNotIn("sidebar_edge",out)
        self.assertFalse(finish("qq","list",dict(result, sidebar_edge="start"))["ok"])
        self.assertFalse(view.clicks)
        view.sidebar_gap = lambda *_:False
        out = finish("qq","list", Session(view,view.wait,background_opt_in=True).run("list",sidebar_step="previous"))
        self.assertEqual(out["sidebar_edge"], "start")

    def test_background_frame_can_mount_the_first_visible_row_without_another_scroll(self):
        view = RenderedView()
        view.mode = "background"
        view.visible = (2, 3, 4, 5)
        def barrier(state):
            self.assertEqual(state, "background")
            view.visible = (1, 2, 3, 4, 5)
        view.sidebar_barrier = Mock(side_effect=barrier)
        for step, scrolls in (("previous", 1), ("refresh", 0)):
            with self.subTest(step=step):
                session = Session(view, view.wait, background_opt_in=True)
                result = finish("qq", "list", session.run("list", sidebar_step=step))
                self.assertTrue(result["ok"], result)
                self.assertNotIn("sidebar_edge", result)
                self.assertEqual(result["scrolls"], scrolls)
                self.assertEqual(result["visible_indices"], [1,2,3,4,5])
        self.assertEqual(view.steps, ["previous"])
        self.assertEqual(view.sidebar_barrier.call_count, 2)
        self.assertFalse(view.clicks or view.reads)
        self.assertEqual(view.run("list", sidebar_step="refresh")["code"], "foreground_required")

    def test_background_sidebar_rejects_a_visible_row_race(self):
        view = RenderedView()
        view.mode = "background"
        observations = iter(((1,2,3,4), (2,3,4,5), (1,2,3,4)))
        view.visible_rows = lambda _:next(observations)
        result = Session(view, view.wait, background_opt_in=True).run("list", sidebar_step="next")
        self.assertEqual(result["code"], "sidebar_moved")
        self.assertEqual(view.steps, ["next"])
        self.assertFalse(view.clicks or view.reads)

    def test_history_stops_after_one_unchanged_geometry_and_count_only_hides_stamps(self):
        view = RenderedView()
        view.mode = "background"
        view.key = (1, ("10000000001", "10000000002", "10000000003"))
        view.timestamp_indices = (0,None,0)
        view.scroll_position = lambda: ("10000000003",100,20)
        result = Session(view, view.wait, background_opt_in=True).run("history", expected="A", pages=10)
        out = finish("qq", "history", result, pages=10, expected="A")
        self.assertTrue(out["ok"], out)
        self.assertEqual((out["stop"], out["added"], view.wheels), ("no_movement", [0], [False]))
        self.assertEqual(out["timestamp_indices"], [0,None,0])
        counts = finish("qq", "history", result, pages=10, expected="A", count_only=True)
        self.assertTrue(counts["ok"])
        self.assertFalse({"timestamp_indices", "row_ids", "title", "blocks"} & counts.keys())
        for indices in ([0,0], [None,-1,0], [None,False,0], [None,1,0], "bad"):
            rejected = finish("qq", "history", dict(result, timestamp_indices=indices), pages=10, expected="A")
            self.assertFalse(rejected["ok"])

    def test_history_merges_labels_and_rejects_changed_overlap(self):
        for changed in (False, True):
            view = RenderedView()
            view.mode = "background"
            view.timestamp_indices = (0,None,0)
            def move():
                view.key = (1, (0,1,2))
                view.body = [["A0"],["A1"],["A2"]]
                view.timestamp_indices = (None,0,0 if changed else None)
            view.scroll_action = move
            result = Session(view, view.wait, background_opt_in=True).run("history",expected="A",pages=1)
            if changed:
                self.assertEqual(result["code"], "ambiguous_overlap")
                self.assertNotIn("blocks", result)
            else:
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["timestamp_indices"], [None,0,None,0])
                self.assertEqual(result["added"], [1])

    def test_rendered_only_counts_do_not_expose_pins_or_current(self):
        view = RenderedView()
        data = view.run("list")
        result = finish("qq", "list", data)
        self.assertEqual(result["pinned_indices"], list(view.pins))
        self.assertEqual(result["sidebar_scope"], "rendered")
        counts = finish("qq", "list", data, count_only=True)
        self.assertEqual(counts["pinned_count"], 5)
        self.assertFalse({"current", "items", "pinned_indices"} & counts.keys())
        self.assertFalse(view.reads or view.steps or view.clicks)
        for values in ([0], [1, 1], [2, 1], [True], [6], ["A"]):
            self.assertFalse(finish("qq", "list", dict(data, pinned_indices=values))["ok"])

    def test_verified_one_step_in_each_direction(self):
        view = RenderedView()
        view.mode = "foreground"
        for direction, labels in (("next", "DEFGH"), ("previous", "ABCDE")):
            view.refresh_page = lambda: setattr(view, "rows", dict(enumerate(labels, 1)))
            data = finish("qq", "list", view.run("list", sidebar_step=direction))
            self.assertTrue(data["ok"])
            self.assertEqual(data["sidebar_step"], direction)
            self.assertEqual(data["scrolls"], 1)
            self.assertEqual(data["current_verified"], direction == "previous")
        self.assertEqual(view.steps, ["next", "previous"])
        self.assertFalse(view.reads or view.clicks)

    def test_viewport_shift_with_stable_rendered_rows_is_verified(self):
        view = RenderedView()
        view.mode = "foreground"
        view.visible = (1, 2, 3, 4)
        view.refresh_page = lambda: setattr(view, "visible", (2, 3, 4, 5))
        result = finish("qq", "list", view.run("list", sidebar_step="next"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["visible_indices"], [2, 3, 4, 5])
        self.assertEqual(result["current"], "A")
        self.assertFalse(view.reads or view.clicks)

    def test_sidebar_edge_is_reported_only_at_loaded_render_boundary(self):
        for direction, visible, edge in (("previous", (1, 2, 3, 4), "start"),
                                         ("next", (2, 3, 4, 5), "end")):
            view = RenderedView()
            view.mode = "foreground"
            view.visible = visible
            view.refresh_page = lambda: None
            data = view.run("list", sidebar_step=direction)
            self.assertTrue(data["ok"], data)
            self.assertEqual(data["sidebar_edge"], edge)
            checked = finish("qq", "list", data)
            self.assertTrue(checked["ok"], checked)
            self.assertEqual(checked["sidebar_edge"], edge)
        view = RenderedView()
        view.mode = "foreground"
        view.visible = (1, 2, 3, 4)
        view.refresh_page = lambda: None
        self.assertEqual(view.run("list", sidebar_step="next")["code"], "sidebar_stalled")

    def test_refuse_hidden_stalled_reordered_ambiguous_or_interrupted_scroll(self):
        for labels, code in [("ABCDE", "sidebar_stalled"), ("EDFGH", "sidebar_moved"),
                             ("EFGHI", "sidebar_moved"), ("DEEFF", "ambiguous_title"),
                             ("FGHIJ", "sidebar_moved")]:
            view = RenderedView()
            view.mode = "foreground"
            view.refresh_page = lambda: setattr(view, "rows", dict(enumerate(labels, 1)))
            result = view.run("list", sidebar_step="next")
            self.assertEqual(result["code"], code)
            self.assertNotIn("items", result)
            self.assertEqual(view.steps, ["next"])
        view = RenderedView()
        for mode in ("hidden", "minimized", "background"):
            view.mode = mode
            self.assertEqual(view.run("list", sidebar_step="next")["code"], "foreground_required")
            self.assertFalse(view.steps or view.reads or view.clicks)
        view.mode = "foreground"
        view.refresh_page = lambda: setattr(view, "active", "B")
        self.assertEqual(view.run("list", sidebar_step="next")["code"], "chat_changed")
        self.assertFalse(view.reads or view.clicks)

    def test_visible_current_row_must_be_selected_before_and_after_a_step(self):
        for missing_before in (True, False):
            view = RenderedView()
            view.mode = "foreground"
            view.active = "D"
            view.refresh_page = lambda: setattr(view, "rows", dict(enumerate("DEFGH", 1)))
            def snapshot():
                missing = not view.steps if missing_before else bool(view.steps)
                return view.items(), None if missing else "D", view.pins
            view.sidebar_snapshot = snapshot
            result = view.run("list", sidebar_step="next")
            self.assertEqual(result["code"], "sidebar_moved" if missing_before else "chat_changed")
            self.assertEqual(len(view.steps), 0 if missing_before else 1)
            self.assertNotIn("items", result)

    def test_stalled_latest_stops_after_one_scroll_even_when_window_responds(self):
        view = RenderedView()
        view.mode = "foreground"
        view.scroll_position = Mock(return_value=("last", 1, 100))
        result = view.run("latest", expected="A")
        self.assertEqual(result["code"], "bottom_unconfirmed")
        self.assertEqual(view.wheels, [True])
        self.assertFalse(view.reads or view.clicks)

    def test_pinned_switch_one_click_even_if_the_window_goes_blank(self):
        view = RenderedView()
        view.pins = (1,)
        self.assertEqual(view.run("switch", "B", pinned=True)["code"], "not_pinned")
        self.assertFalse(view.clicks)
        view.pins = (1, 2)
        view.empty_aio = lambda: view.active is None
        def blank():
            view.active = view.key = None
        view.invoke = blank
        self.assertEqual(view.run("switch", "B", pinned=True)["code"], "switch_unconfirmed")
        self.assertEqual(len(view.clicks), 1)
        self.assertFalse(view.reads)

    def test_pinned_cold_start_requires_named_empty_panel(self):
        view = RenderedView()
        view.active = view.key = None
        view.invoke = view.load_b
        self.assertEqual(view.run("switch", "B", pinned=True)["code"], "title_unavailable")
        self.assertFalse(view.clicks)
        view.empty_aio = lambda: view.active is None
        listing = finish("qq", "list", view.run("list"))
        self.assertTrue(listing["empty_panel_verified"])
        self.assertFalse(listing["current_verified"])
        result = finish("qq", "switch", view.run("switch", "B", pinned=True), expected="B")
        self.assertTrue(result["pinned_verified"])
        self.assertEqual(len(view.clicks), 1)
        self.assertFalse(view.reads)

    def test_pinned_click_refuses_recycled_row_or_changed_pin(self):
        lib = adapter()
        row = Mock()
        row.accRole.return_value = 20
        row.accDefaultAction.return_value = "click"
        lib.at.return_value.accName.return_value = "B"
        lib.identity.return_value = 12
        lib.attributes.return_value = {"class": "recent-contact-item"}
        view = Mock()
        view.check_health.return_value = "background"
        view.get.return_value = row
        invoke = lib.QQ.action(view, 2, "B", pinned=True)
        with self.assertRaisesRegex(g.Refused, "not_pinned"):
            invoke()
        lib.identity.return_value = 34
        with self.assertRaisesRegex(g.Refused, "sidebar_moved"):
            invoke()
        row.accDoDefaultAction.assert_not_called()

    def test_cli_mcp_and_policy_require_explicit_sidebar_movement(self):
        p = Policy("demo", {"qq": {"titles": "*", "allow": ["list"]}})
        p.legacy(chat.parse(["qq", "list", "--count-only"]))
        args = mcp.arguments("chat_list", dict(app="qq", sidebar_step="next", allow_scroll=True))
        self.assertEqual(args, ["qq", "list", "--sidebar-step", "next", "--count-only"])
        with self.assertRaises(ReaderError):
            p.legacy(chat.parse(args))
        self.assertEqual(mcp.arguments("chat_switch", dict(app="qq", title="A", allow_switch=True, pinned=True)),
                         ["qq", "switch", "A", "--pinned"])
        for fields in (dict(app="qq", sidebar_step="next"), dict(app="qq", allow_scroll=True),
                       dict(app="feishu", sidebar_step="next", allow_scroll=True)):
            with self.assertRaises(ValueError):
                mcp.arguments("chat_list", fields)
        for args in (["qq", "read", "A", "--pinned"], ["feishu", "switch", "A", "--pinned"],
                     ["qq", "list", "--sidebar-step", "all"], ["qq", "status", "--sidebar-step", "next"]):
            with self.assertRaises(ValueError):
                chat.parse(args)


class GuardTests(unittest.TestCase):
    def test_missing_qq_is_distinct_from_broken_snapshot(self):
        with patch.object(g.time, "sleep"), patch.object(g, "process_snapshot") as scan:
            scan.side_effect = [set(), {14}]
            self.assertEqual(g.qq_pids(), {14})
            scan.side_effect = [set(), set()]
            with self.assertRaisesRegex(g.Refused, "qq_not_running"):
                g.qq_pids()
            scan.side_effect = [g.Refused("process_query_failed")] * 2
            with self.assertRaisesRegex(g.Refused, "process_query_failed"):
                g.qq_pids()
            scan.side_effect = [g.Refused("process_query_failed"), set()]
            with self.assertRaisesRegex(g.Refused, "process_query_failed"):
                g.qq_pids()
            scan.side_effect = [g.Refused("process_query_failed"), {15}]
            self.assertEqual(g.qq_pids(), {15})

    def test_required_state_blocks_action_before_accessing_sidebar(self):
        argv = mcp.arguments("chat_switch", dict(app="qq", title="B", allow_switch=True,
                                                 require_state="minimized", pinned=True))
        req = chat.parse(argv)
        self.assertEqual(req.require_state, "minimized")
        lib = adapter()
        lib.reserve_window = lambda _: nullcontext()
        lib.find_window = Mock()
        lib.stable_state = Mock(return_value="foreground")
        lib.Session = Mock()
        self.assertEqual(lib.run(req)["code"], "window_changed")
        lib.Session.assert_not_called()
        for bad in (["feishu", "read", "--require-state", "minimized"],
                    ["qq", "minimize", "--require-state", "foreground"],
                    ["qq", "switch", "B", "--require-state", "visible"]):
            with self.assertRaises(ValueError):
                chat.parse(bad)

    def test_foreground_user_input_aborts_before_sending_anything(self):
        lib = adapter()
        view = lib.QQ.__new__(lib.QQ)
        view.input_before = 10
        lib.input_tick = Mock(return_value=11)
        lib.ping = Mock()
        with self.assertRaisesRegex(g.Refused, "user_intervened"):
            view.state()
        lib.ping.assert_not_called()
        lib.u.GetWindowThreadProcessId.assert_not_called()
        self.assertEqual(failure(dict(code="user_intervened", click_attempted=True))["next_action"],
                         "stop_batch_check_qq")

    def test_session_does_not_query_an_unresponsive_window_again(self):
        view = RenderedView()
        view.state = Mock(side_effect=["minimized", g.Refused("qq_unresponsive")])
        result = view.run("read", expected="A")
        self.assertEqual(result["code"], "qq_unresponsive")
        self.assertEqual(view.state.call_count, 2)
        self.assertFalse(view.reads or view.clicks)

    def test_settle_only_before_first_observation(self):
        with patch.object(g.time, "sleep"):
            state = Mock(side_effect=["foreground", "background", "minimized", "minimized"])
            self.assertEqual(g.stable_state(state), "minimized")
            for values in (["unavailable"] * 4, ["hidden", "minimized"] * 2):
                with self.assertRaisesRegex(g.Refused, "window_changed"):
                    g.stable_state(Mock(side_effect=values))

    def test_unresponsive_window_must_not_trigger_another_ax_probe(self):
        lib = adapter()
        lib.reserve_window = lambda _: nullcontext()
        lib.candidates = Mock(return_value=[(1, 10), (2, 10)])
        lib.QQ = Mock(side_effect=g.Refused("qq_unresponsive"))
        with self.assertRaisesRegex(g.Refused, "qq_unresponsive"):
            lib.find_window()
        lib.QQ.assert_called_once_with(1, 10)
        lib.obj.assert_not_called()

    def test_delayed_failure_removes_payload_and_retains_click_diagnostics(self):
        lib = adapter()
        lib.reserve_window = lambda _: nullcontext()
        view = Mock()
        lib.find_window = Mock(return_value=view)
        lib.stable_state = Mock(return_value="minimized")
        view.check_health.side_effect = ["minimized", g.Refused("qq_unresponsive")]
        lib.Session = Mock()
        lib.Session.return_value.before = "minimized"
        lib.Session.return_value.run.return_value = dict(
            ok=True, window_after="minimized", title="private", blocks=[["private"]],
            row_ids=["private"], clicked=True, click_attempted=True)
        result = lib.run(chat.parse(["qq", "read", "example"]))
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "qq_unresponsive")
        self.assertTrue(result["clicked"] and result["click_attempted"])
        self.assertNotIn("private", repr(result))

    def test_no_win32_input_and_no_hang_retries(self):
        u = Mock()
        u.IsHungAppWindow.return_value = True
        with self.assertRaisesRegex(g.Refused, "qq_unresponsive"):
            g.ping(u, 12)
        u.SendMessageTimeoutW.assert_not_called()
        u.IsHungAppWindow.return_value = False
        u.SendMessageTimeoutW.return_value = 0
        with self.assertRaisesRegex(g.Refused, "qq_unresponsive"):
            g.ping(u, 12)
        self.assertEqual(u.SendMessageTimeoutW.call_args.args[:6], (12, 0, 0, 0, 0x23, g.PING_MS))
        u.SendMessageTimeoutW.assert_called_once()

    def test_worker_deadlines_and_failed_response(self):
        self.assertLess(g.worker_timeout("status", None, False), 20)
        self.assertLess(g.worker_timeout("read", None, False), 60)
        self.assertGreater(g.worker_timeout("history", 10, False), g.worker_timeout("read", 1, True))
        for code in ("qq_unresponsive", "qq_cooling_down", "backend_timeout"):
            data = failure(dict(code=code, retry_after_seconds=57, title="private", blocks=[["private"]]))
            self.assertEqual(data["next_action"], "stop_batch_check_qq")
            self.assertEqual(data["retry_after_seconds"], 57)
            self.assertNotIn("private", repr(data))
            for bad in (True, 0, 500, "57"):
                self.assertNotIn("retry_after_seconds", failure(dict(code=code, retry_after_seconds=bad)))


@unittest.skipUnless(sys.platform == "win32", "Win32 only")
class WindowsGuardTests(unittest.TestCase):
    def test_uncertain_action_stops_other_hosts_but_preflight_failure_does_not(self):
        for detail in [dict(code="chat_changed", scrolls=1),
                       dict(code="switch_unconfirmed", click_attempted=True),
                       dict(code="sidebar_stalled", scrolls=1)]:
            with TemporaryDirectory() as temp:
                marker = Path(temp) / "paused"
                g.guarded_request(lambda: (dict(ok=False, code=detail["code"]), 4), marker=marker)
                self.assertFalse(marker.exists())
                result, _ = g.guarded_request(lambda: (dict(ok=False, **detail), 4), marker=marker)
                self.assertEqual(failure(result)["retry_after_seconds"], g.COOLDOWN)
                self.assertEqual(failure(result)["next_action"], "stop_batch_check_qq")
                blocked = Mock()
                self.assertEqual(g.guarded_request(blocked, marker=marker)[0]["code"], "qq_cooling_down")
                blocked.assert_not_called()

    def test_cooldown_allows_read_only_checks_but_blocks_mutating_calls(self):
        with TemporaryDirectory() as path:
            marker = Path(path) / "test-pause"
            marker.touch()
            for command in ("capabilities", "status", "list"):
                called = Mock(return_value=({"ok": True, "command": command}, 0))
                data, status = g.guarded_request(called, command=command, marker=marker)
                self.assertEqual(status, 0)
                self.assertEqual(data["command"], command)
                called.assert_called_once()
            for command in ("switch", "read", "history"):
                blocked = Mock()
                data, status = g.guarded_request(blocked, command=command, marker=marker)
                self.assertEqual(status, 4)
                self.assertEqual(data["code"], "qq_cooling_down")
                blocked.assert_not_called()

    def test_timeout_or_hung_blocks_second_call_then_recovers(self):
        with TemporaryDirectory() as path:
            marker = Path(path) / "test-pause"
            for code in ("backend_timeout", "qq_unresponsive"):
                worker = Mock()
                if code == "backend_timeout":
                    worker.side_effect = subprocess.TimeoutExpired("private", 1, output=b"private")
                else:
                    worker.return_value = dict(ok=False, code=code), 4
                first, status = g.guarded_request(worker, marker=marker)
                self.assertEqual(status, 4)
                self.assertNotIn("private", repr(first))
                self.assertEqual(first["code"], code)
                self.assertEqual(marker.read_bytes(), b"")
                second, status = g.guarded_request(worker, marker=marker)
                self.assertEqual(second["code"], "qq_cooling_down")
                self.assertEqual(status, 4)
                worker.assert_called_once()
                old = time.time() - g.COOLDOWN - 1
                os.utime(marker, (old, old))
                self.assertEqual(g.guarded_request(lambda: ({"ok": True}, 0), marker=marker)[1], 0)

    def test_busy_reservation_covers_discovery_across_processes(self):
        from wechat_restore import reserve_window
        script = "from qq_guard import guarded_request\ntry:\n guarded_request(lambda: print('worker'))\nexcept ValueError:\n print('busy')"
        with reserve_window("QQ.Request"):
            result = subprocess.check_output([sys.executable, "-B", "-c", script], cwd=SCRIPTS, timeout=8)
        self.assertEqual(result.strip(), b"busy")

    def test_bounded_ping_on_a_real_stalled_message_only_window(self):
        """The other thread intentionally does not process messages until released."""
        u = ct.WinDLL("user32", use_last_error=True)
        u.CreateWindowExW.restype = wt.HWND
        ready, pump, finish = threading.Event(), threading.Event(), threading.Event()
        info = {}

        def thread():
            hwnd = u.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, wt.HWND(-3), None, None, None)
            info["hwnd"] = hwnd
            ready.set()
            try:
                pump.wait(5)
                msg = wt.MSG()
                while not finish.wait(.005):
                    u.PeekMessageW(ct.byref(msg), None, 0, 0, 1)
            finally:
                u.DestroyWindow(wt.HWND(hwnd))

        worker = threading.Thread(target=thread, daemon=True)
        worker.start()
        try:
            self.assertTrue(ready.wait(3))
            self.assertTrue(info["hwnd"])
            handle = wt.HWND(info["hwnd"])
            start = time.monotonic()
            with self.assertRaisesRegex(g.Refused, "qq_unresponsive"):
                g.ping(u, handle)
            self.assertLess(time.monotonic() - start, 2.5)
            pump.set()
            g.ping(u, handle)
        finally:
            pump.set()
            finish.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
