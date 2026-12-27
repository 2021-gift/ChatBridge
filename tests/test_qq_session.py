"""Deterministic renderer and window races. Never touch real UI or collect user data."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
from qq_session import Session, Refused, merge_older, merge_rows, preview_matches_row


class View:
    def __init__(self):
        self.now = 0
        self.mode = "minimized"
        self.foreground = 1
        self.active = "A"
        self.rows = {1: "A", 2: "B"}
        self.key = (101, (1, 2, 3))
        self.body = [["A1"], ["A2"], ["A3"]]
        self.clicks, self.reads, self.refreshes, self.wheels = [], [], [], []
        self.after = lambda: None
        self.invoke = lambda: None
        self.post_read = lambda: None
        self.scroll_action = lambda: None
        self.is_empty = False
        self.bottom = False

    def state(self):
        return self.mode

    def minimize(self):
        self.mode = "minimized"

    def focus(self):
        return self.foreground

    def title(self):
        return self.active

    def items(self):
        return dict(self.rows)

    def sidebar_snapshot(self):
        selected = self.active if self.selected(self.active) else None
        return dict(self.rows), selected, set(self.rows)

    def anchor(self):
        return self.key

    def selected_name(self):
        return self.active

    def selected(self, name):
        return self.active == name

    def preview_matches(self, name, data):
        return data[-1][0].startswith(name)

    def empty_aio(self):
        return False

    def empty(self):
        return self.is_empty

    def refresh(self):
        self.refreshes.append(self.now)

    def rendered_ids(self):
        return tuple(self.key[1]) if self.key else ()

    def blocks(self):
        self.reads.append(self.now)
        self.rendered_controls = self.rendered_ids()
        sample = list(self.body)
        self.captured_ids = tuple(self.key[1][:len(sample)])
        self.post_read()
        return sample

    def action(self, index, name, *, pinned=False):
        def click():
            self.clicks.append((index, name, self.now))
            self.invoke()
        return click

    def scroll(self, bottom):
        self.wheels.append(bottom)
        self.scroll_action()

    def at_bottom(self):
        return self.bottom

    def wait(self, seconds):
        self.now += seconds
        self.after()

    def run(self, *args, **kwargs):
        return Session(self, self.wait).run(*args, **kwargs)

    def load_b(self):
        self.active = "B"
        self.key = (202, (4, 5, 6))
        self.body = [["B1"], ["B2"], ["B3"]]


class InputView(View):
    """Model input arriving after a target switch has already been dispatched."""
    def __init__(self):
        super().__init__()
        self.input_changed = False
        self.allow_post_click_input = False

    def state(self):
        if self.input_changed and not self.allow_post_click_input:
            raise Refused("user_intervened")
        return self.mode

    def action(self, index, name, *, pinned=False):
        dispatch = super().action(index, name, pinned=pinned)

        def click():
            dispatch()
            self.input_changed = True

        return click


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.v = View()

    def refused(self, data, code):
        self.assertIs(data["ok"], False)
        self.assertEqual(data["code"], code)
        self.assertFalse({"blocks", "title", "items", "current"} & data.keys())

    def test_delayed_minimized_switch_and_header_blink(self):
        v = self.v
        def settle():
            if v.now >= 9:
                v.load_b()
                if 10 <= v.now < 11:
                    v.active = None
        v.after = settle
        self.assertTrue(v.run("switch", "B")["ok"])
        self.assertEqual(len(v.clicks), 1)
        self.assertFalse(v.reads)

    def test_midnight_and_capped_preview(self):
        from qq_session import extended_preview, stale_sidebar_time
        from datetime import datetime
        now = datetime(2026, 12, 20, 0, 5)
        self.assertTrue(stale_sidebar_time(["21:00"], now))
        self.assertFalse(stale_sidebar_time(["00:01", "昨天21:00", "25:00"], now))
        text = "一二三四五六七八九十" * 12
        def match(s=text, who="甲", stamp="星期五 13:00", stale=True):
            return extended_preview(["甲：", s], [text, "后续"], who, "昨天13:00", stamp, stale, now)
        long_text = "".join(chr(0x4e00+i) for i in range(120))
        for day, expected in (("星期五", True), ("星期六", False)):
            self.assertEqual(extended_preview(["甲：", long_text], [long_text+"后续"], "甲",
                                              day, "星期五 13:00", False, now), expected)
        self.assertTrue(match())
        self.assertFalse(match(text[:-1]))
        self.assertFalse(match(text[:-1]+"误"))
        self.assertFalse(match(who="乙"))
        self.assertFalse(match(stamp="星期五 13:01"))
        self.assertFalse(match(stamp="星期四 13:00"))
        self.assertFalse(match(stale=False))
        self.assertTrue(extended_preview(["甲：", text], [text], "甲", "13:00", "昨天13:00", True, now))

    def test_empty_aio_reselection(self):
        for initial in (True, False):
            v = View()
            def blank():
                v.active = v.key = None
            if initial:
                blank()
            v.empty_aio = lambda: not v.active
            v.invoke = lambda: blank() if v.active else v.load_b()
            result = v.run("switch", "B")
            self.assertEqual(result["ok"], initial)
            if not initial:
                self.assertEqual(result["code"], "switch_unconfirmed")
            self.assertEqual(len(v.clicks), 1)
            self.assertFalse(v.reads)

    def test_empty_aio_bounded_and_guarded(self):
        for case in ("stuck", "focus", "rows", "unknown", "delayed", "selected"):
            v = View()
            v.empty_aio = lambda: case != "unknown"
            def settle():
                v.active = v.key = None
                if v.now >= 5:
                    if case == "focus":
                        v.foreground = 2
                    if case == "rows":
                        v.rows[3] = "C"
                    if case == "delayed":
                        v.load_b()
                    if case == "selected":
                        v.selected_name = lambda: "C"
            v.after = settle
            self.assertEqual(v.run("switch", "B")["ok"], case == "delayed")
            self.assertEqual(len(v.clicks), 1)
            self.assertFalse(v.reads)

    def test_placeholder_never_authorizes_read(self):
        v = self.v
        v.active = v.key = None
        v.empty_aio = lambda: True
        self.refused(v.run("read", "B"), "title_unavailable")
        self.refused(v.run("read", expected="B"), "title_unavailable")
        self.assertFalse(v.reads or v.clicks)

    def test_missing_title_recovery(self):
        for target in ("A", "B"):
            v = View()
            v.active = None
            v.selected_name = lambda: "A"
            v.invoke = v.load_b if target == "B" else lambda: setattr(v, "active", "A")
            self.assertTrue(v.run("switch", target)["ok"])
            self.assertEqual(len(v.clicks), 1)
            self.assertFalse(v.reads)

    def test_foreground_pinned_switch_recovers_unknown_current_once(self):
        v = self.v
        v.mode = "foreground"
        v.active = None
        v.is_empty = False
        v.invoke = v.load_b
        result = Session(v, v.wait).run("switch", "B", pinned=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["title"], "B")
        self.assertEqual(len(v.clicks), 1)
        self.assertFalse(v.reads)

    def test_foreground_pinned_unknown_current_never_replays_uncertain_click(self):
        v = self.v
        v.mode = "foreground"
        v.active = None
        v.is_empty = False
        result = Session(v, v.wait).run("switch", "B", pinned=True)
        self.refused(result, "switch_unconfirmed")
        self.assertEqual(len(v.clicks), 1)
        self.assertFalse(v.reads)

    def test_minimized_pinned_switch_with_unknown_current_does_not_click(self):
        v = self.v
        v.active = None
        v.is_empty = False
        result = Session(v, v.wait).run("switch", "B", pinned=True)
        self.refused(result, "title_unavailable")
        self.assertFalse(v.clicks or v.reads)

    def test_confirmed_switch_survives_input_tick_and_reports_it(self):
        v = InputView()
        v.mode = "foreground"
        v.active = None
        v.is_empty = False
        v.invoke = v.load_b
        result = Session(v, v.wait).run("switch", "B", pinned=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["input_changed"])
        self.assertEqual(result["title"], "B")
        self.assertEqual(len(v.clicks), 1)

    def test_input_before_click_still_aborts_without_action(self):
        v = InputView()
        v.mode = "foreground"
        v.invoke = v.load_b
        session = Session(v, v.wait)
        v.input_changed = True
        result = session.run("switch", "B", pinned=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "user_intervened")
        self.assertFalse(v.clicks or v.reads)

    def test_missing_title_must_not_authorize_read_or_moving_selection(self):
        v = self.v
        v.active = None
        v.selected_name = Mock(side_effect=["A", "B"])
        self.refused(v.run("read", "B"), "title_unavailable")
        self.refused(v.run("switch", "B"), "sidebar_moved")
        self.assertFalse(v.reads or v.clicks)

    def test_retry_preview_must_revalidate_both_samples(self):
        for final in (True, False):
            v = View()
            v.preview_matches = Mock(side_effect=[False, final])
            result = v.run("read", expected="A")
            self.assertEqual(len(v.reads), 4)
            self.assertFalse(v.clicks)
            if final:
                self.assertTrue(result["ok"])
            else:
                self.refused(result, "content_unconfirmed")

    def test_retry_stops_if_chat_changes(self):
        v = self.v
        v.preview_matches = Mock(return_value=False)
        v.after = lambda: v.load_b() if v.now > 4 else None
        self.refused(v.run("read", expected="A"), "chat_changed")
        self.assertEqual(len(v.reads), 2)

    def test_hidden_read_does_not_click_or_restore(self):
        v = self.v
        v.mode = "hidden"
        result = v.run("read")
        self.assertTrue(result["ok"])
        self.assertEqual(result["window_before"], result["window_after"])
        self.assertEqual(result["blocks"], v.body)
        self.assertFalse(result["temporarily_restored"] or v.clicks)

    def test_hidden_expected_is_guard_only(self):
        self.v.mode = "hidden"
        self.refused(self.v.run("read", expected="B"), "title_mismatch")
        self.refused(self.v.run("switch", "B"), "hidden_switch_unsupported")
        self.assertFalse(self.v.clicks or self.v.reads)

    def test_exact_name_already_open(self):
        result = self.v.run("switch", "A")
        self.assertTrue(result["verified"] and not result["switched"])
        self.assertFalse(self.v.clicks or self.v.reads)

    def test_no_title_no_body_even_if_a_sidebar_exists(self):
        self.v.active = None
        listing = self.v.run("list")
        self.assertTrue(listing["ok"])
        self.assertFalse(listing["current_verified"])
        self.refused(self.v.run("read"), "title_unavailable")
        self.refused(self.v.run("switch", "B"), "title_unavailable")
        self.assertFalse(self.v.clicks or self.v.reads)

    def test_verified_empty_pane_can_accept_a_single_target(self):
        self.v.active, self.v.is_empty = None, True
        self.v.invoke = self.v.load_b
        self.assertTrue(self.v.run("switch", "B")["ok"])
        self.assertEqual(len(self.v.clicks), 1)

    def test_unrelated_title_after_dispatch_stops(self):
        self.v.invoke = lambda: setattr(self.v, "active", "C")
        self.refused(self.v.run("switch", "B"), "chat_changed")
        self.assertEqual(len(self.v.clicks), 1)

    def test_delayed_switch_one_click_quiet_period_no_old_text(self):
        for delay in (.3, 2.1, 5.5):
            v = View()
            v.after = lambda: v.load_b() if v.now >= delay else None
            result = v.run("read", "B")
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["blocks"], [["B1"], ["B2"], ["B3"]])
            self.assertEqual(v.clicks, [(2, "B", 0)])
            self.assertGreaterEqual(min(v.refreshes), 2)
            self.assertGreaterEqual(min(v.reads), delay)
            self.assertEqual(len(v.reads), 2)

    def test_new_pane_and_row_ids_do_not_validate_reused_text_controls(self):
        v = self.v
        v.rendered_ids = lambda: (201, 202, 203)
        def delayed():
            v.load_b()
            v.body = [["private A"], ["old A"], ["甲", "明天开会"]]
        v.invoke = delayed
        v.preview_matches = lambda name, data: preview_matches_row(
            ["甲：", "明天开会"], data[-1], author="甲", card_time="13:08", row_time="13:08")
        result = v.run("read", "B")
        self.refused(result, "content_unconfirmed")
        self.assertNotIn("private A", str(result))
        self.assertEqual(len(v.clicks), 1)
        self.assertEqual(len(v.reads), 1)

    def test_controls_replaced_with_identical_text_between_two_samples(self):
        self.v.rendered_ids = Mock(side_effect=[(1, 2, 3), (4, 5, 6)])
        self.refused(self.v.run("read"), "pane_changed")

    def test_title_and_row_ids_arrive_before_text(self):
        v = self.v
        def step():
            v.active, v.key = "B", (222, (7, 8, 9))
            if v.now >= 3:
                v.body, v.key = [["B"]], (222, (9,))
        v.after = step
        self.assertEqual(v.run("read", "B")["blocks"], [["B"]])

    def test_late_text_after_first_snapshot_is_rejected(self):
        v = self.v
        v.invoke = v.load_b
        v.post_read = lambda: setattr(v, "body", [["updated"]])
        self.refused(v.run("read", "B"), "pane_changed")

    def test_same_target_during_render_transition(self):
        v = self.v
        v.active = "B"
        v.after = lambda: v.load_b() if v.now >= 2 else None
        self.refused(v.run("read", "B"), "pane_changed")
        self.assertFalse(v.clicks)

    def test_old_pane_or_old_row_id_does_not_prove_a_switch(self):
        for key in (None, (101, (6, 7, 8)), (202, (2, 7, 9))):
            v = View()
            def invoke():
                v.active, v.key = "B", key
            v.invoke = invoke
            self.refused(v.run("read", "B"), "switch_unconfirmed")
            self.assertFalse(v.reads)
            self.assertEqual(len(v.clicks), 1)

    def test_unconfirmed_success_is_one_click_never_replayed(self):
        result = self.v.run("read", "B")
        self.refused(result, "switch_unconfirmed")
        self.assertTrue(result["click_attempted"] and result["clicked"])
        self.assertEqual(result["next_action"], "check_current_before_retry")
        self.assertEqual(len(self.v.clicks), 1)
        self.assertFalse(self.v.reads)

    def test_raised_click_is_not_a_confirmed_action(self):
        self.v.invoke = Mock(side_effect=RuntimeError("test body"))
        result = self.v.run("switch", "B")
        self.refused(result, "click_unconfirmed")
        self.assertTrue(result["click_attempted"])
        self.assertFalse(result["clicked"])
        self.assertNotIn("test body", str(result))

    def test_sidebar_moves_or_ambiguous(self):
        for items, code in (({1: "B", 2: "A"}, "sidebar_moved"),
                            ({2: "B", 3: "B"}, "ambiguous_title"),
                            ({1: "A"}, "title_not_visible")):
            v = View()
            v.items = Mock(side_effect=[v.rows, items])
            self.refused(v.run("read", "B"), code)
            self.assertFalse(v.clicks or v.reads)

    def test_duplicate_after_capture(self):
        v = self.v
        v.invoke = v.load_b
        v.post_read = lambda: v.rows.update({4: "B"})
        self.refused(v.run("read", "B"), "ambiguous_title")

    def test_foreground_switch_between_other_apps_is_diagnostic(self):
        v = self.v
        v.post_read = lambda: setattr(v, "foreground", 5)
        result = v.run("read")
        self.assertTrue(result["ok"] and result["foreground_changed"])

    def test_reject_mid_capture_identity_changes(self):
        for field, value, code in (("mode", "foreground", "window_changed"),
                                   ("key", (333, (1,)), "pane_changed"),
                                   ("active", None, "title_unavailable"),
                                   ("active", "B", "chat_changed")):
            v = View()
            v.post_read = lambda: setattr(v, field, value)
            self.refused(v.run("read"), code)

    def test_minimize_no_activation(self):
        for state in ("background", "minimized", "hidden"):
            v = View()
            v.mode = state
            result = v.run("minimize")
            self.assertTrue(result["verified"])
            self.assertEqual(result["window_after"], "minimized")
            self.assertFalse(v.reads or v.clicks)
        self.v.mode = "foreground"
        self.refused(self.v.run("minimize"), "foreground_qq")
        self.assertEqual(self.v.mode, "foreground")

    def test_no_scroll_or_switch_outside_foreground(self):
        for state in ("background", "minimized", "hidden"):
            v = View()
            v.mode = state
            self.refused(v.run("history", "B"), "foreground_required")
            self.refused(v.run("latest"), "foreground_required")
            self.assertFalse(v.reads or v.wheels or v.clicks)

    def test_expect_mismatch_before_foreground_scroll(self):
        self.v.mode = "foreground"
        for op in ("history", "latest"):
            self.refused(self.v.run(op, expected="B"), "title_mismatch")
        self.assertFalse(self.v.wheels or self.v.reads)

    def test_overlap_history_and_no_new_text(self):
        v = self.v
        v.mode = "foreground"
        def scroll():
            v.body, v.key = [["old"], ["A1"], ["A2"]], (101, (9, 1, 2))
        v.scroll_action = scroll
        result = v.run("history", pages=4)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["added"], [1, 0])
        self.assertEqual(result["pages_read"], 3)
        self.assertEqual(result["stop"], "no_new_text")
        self.assertEqual(result["blocks"], [["old"], ["A1"], ["A2"], ["A3"]])

    def test_unknown_overlap_discards_initial_page(self):
        v = self.v
        v.mode = "foreground"
        def scroll():
            v.body, v.key = [["old"], ["A1"]], (101, (9, 10))
        v.scroll_action = scroll
        self.refused(v.run("history"), "no_overlap")
        self.assertEqual(v.wheels, [False])

    def test_latest_must_observe_bottom_twice(self):
        v = self.v
        v.mode = "foreground"
        v.at_bottom = Mock(side_effect=[True, False])
        self.refused(v.run("latest"), "bottom_unconfirmed")
        v.at_bottom = Mock(side_effect=[False, True, True])
        self.assertTrue(v.run("latest")["verified"])
        self.assertEqual(v.wheels, [True])

    def test_changed_ids_but_late_body_rejected_independent_of_delay(self):
        v = self.v
        def step():
            v.active, v.key = "B", (222, (7, 8, 9))
            if v.now >= 5:
                v.body = [["B"]]
        v.after = step
        self.refused(v.run("read", "B"), "content_unconfirmed")
        self.assertEqual(len(v.clicks), 1)

    def test_target_card_not_selected(self):
        v = self.v
        v.selected = lambda name: False
        self.refused(v.run("read", expected="A"), "selection_unconfirmed")
        self.assertFalse(v.reads or v.clicks)

    def test_repeated_text_distinct_ids_and_reordered_history(self):
        repeat = [["同意"]] * 3
        extra, keys, reason = merge_rows(repeat, (1, 2, 3), repeat, (2, 3, 4))
        self.assertEqual((extra, keys, reason), ([["同意"]], (1,), None))
        for keys in ((1, 3, 2), (1, 2, 2), (9, 8, 7)):
            with self.assertRaises(Refused):
                merge_rows(repeat, keys, repeat, (2, 3, 4))

    def test_overlap_repeated_labels_ambiguous(self):
        for older, current in ((["z", "a", "a"], ["a", "a", "b"]),
                               (["z", "a", "b", "a", "b"], ["a", "b", "a", "b", "c"])):
            with self.assertRaisesRegex(Refused, "ambiguous_overlap"):
                merge_older(older, current)

    def test_external_switch_slow_body_all_initial_reads(self):
        for op, params in (("read", {"name": "B"}), ("read", {"expected": "B"}),
                           ("read", {}), ("check", {}), ("history", {"expected": "B"})):
            with self.subTest(op=op, params=params):
                v = View()
                v.active, v.key = "B", (222, (7, 8, 9))
                v.mode = "foreground" if op == "history" else "hidden"
                v.after = lambda: v.load_b() if v.now >= 5 else None
                self.refused(v.run(op, **params), "content_unconfirmed")
                self.assertFalse(v.clicks or v.wheels)

    def test_bodyless_last_message_cannot_be_substituted(self):
        self.v.key = (101, (1, 2, 3, 4))
        self.refused(self.v.run("read"), "content_unconfirmed")

    def test_empty_or_wrong_preview_refuses_and_does_not_scroll(self):
        v = self.v
        v.mode = "foreground"
        v.preview_matches = Mock(return_value=False)
        self.refused(v.run("history"), "content_unconfirmed")
        self.assertFalse(v.wheels)

    def test_exact_complete_latest_row_and_author(self):
        for labels, row, expected in (
                (["明天开会"], ["明天开会通知"], False),
                (["明天开会"], ["明天开会", "其他消息"], False),
                (["明天开会"], ["甲", "明天开会"], True),
                (["甲：", "明天开会"], ["乙", "明天开会"], False),
                (["甲：", "通知", "如下"], ["甲", "通知", "如下"], True),
                (["甲：", "收到"], ["昨天", "甲", "收到"], False),
                (["同学 甲：", "本周 开会"], ["同学\u00a0甲", "本周\n 开会"], True),
                (["同学 甲：", "本周 开会"], ["同学甲", "本周 开会"], False),
                (["甲：", "收到"], ["乙", "收到"], False),
                (["收到"], ["收到"], False),
                (["甲：", "[图片]"], ["甲", "[图片]"], False),
                (["明天开会…"], ["明天开会…"], False),
                ([], ["无文本"], False), (["无文本"], [], False)):
            with self.subTest(labels=labels, row=row):
                self.assertIs(preview_matches_row(labels, row), expected)

    def test_colliding_short_reply_is_not_attributed_to_new_chat(self):
        v = self.v
        def delayed():
            v.load_b()
            v.body = [["private A"], ["old A"], ["甲", "收到"]]
        v.invoke = delayed
        v.preview_matches = lambda name, data: preview_matches_row(
            ["甲：", "收到"], data[-1], author="甲", card_time="13:08", row_time="13:08")
        result = v.run("read", "B")
        self.refused(result, "content_unconfirmed")
        self.assertNotIn("private A", str(result))
        self.assertEqual(len(v.clicks), 1)
        self.assertEqual(len(v.reads), 2)
        for label in ("收到！！！", "哈哈哈哈", "👌👌👌👌", "OK!!"):
            self.assertFalse(preview_matches_row([label], [label]))

    def test_short_replies_remain_ambiguous_with_matching_minute(self):
        for author, stamp, body_time, ok in (
                ("甲", "昨天13:08", "昨天 13:08", False),
                ("甲", "13:08", "13:08", False),
                ("甲", "13:08", "13:09", False),
                ("甲", "昨天13:08", "13:08", False),
                ("甲", "昨天", "昨天", False), ("甲", None, None, False),
                ("乙", "13:08", "13:08", False), (None, "13:08", "13:08", False)):
            self.assertIs(preview_matches_row(["甲：", "收到"], ["甲", "收到"],
                                             author=author, card_time=stamp, row_time=body_time), ok)
        self.assertFalse(preview_matches_row(["甲：", "明天开会"], ["甲", "明天开会"],
                                             author="甲", card_time="08:30", row_time="昨天08:30"))

    def test_list_does_not_confirm_a_title_absent_from_the_sidebar(self):
        v = self.v
        v.rows = {2: "B"}
        self.assertIsNone(v.run("list")["current"])
        self.refused(v.run("read"), "title_not_visible")
        self.assertFalse(v.reads or v.clicks)
