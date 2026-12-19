"""Offline WeChat tests. All coordinates, text and frame rows are synthetic."""
from contextlib import contextmanager
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
import chat
import wechat_history as history
from wechat_frames import Frame, HistoryError, displacement


def line(text, y, x=580, width=80):
    return dict(text=text, y=y, x=x, width=width, height=20)


def frame(offset=0, header="A"):
    return Frame(header, tuple(range(-offset, 600 - offset)))


class Window:
    def __init__(self):
        self.was_minimized = True
        self.temporarily_restored = False
        self.iconic = True
        self.user_active = False

    def minimized(self):
        return self.iconic

    def report(self):
        return dict(temporarily_restored=self.temporarily_restored, minimized_after=self.iconic,
                    window_before="minimized", window_after="minimized" if self.iconic else "foreground")

    @contextmanager
    def opened(self, allow_restore):
        if not allow_restore:
            raise ValueError("Use --restore")
        self.temporarily_restored = True
        self.iconic = False
        try:
            yield self
        finally:
            self.iconic = not self.user_active


class View:
    def __init__(self):
        self.offset = 0
        self.header = "A"
        self.wheels = []
        self.reads = 0

    def frame(self):
        return frame(self.offset, self.header)

    def wheel(self, units):
        self.wheels.append(units)
        self.offset += round(units * .75)
        return self.frame()

    def read(self):
        self.reads += 1
        # Two adjacent views share one row. OCR spelling of the title drifts.
        return dict(title=f"标题{self.reads}", viewport_top=113,
                    lines=[line("同意", 185), line("同意", 455)])


def run(view, pages=3, window=None, restore=True, **kwargs):
    with patch.object(history, "WeChatWindow", return_value=window or Window()), \
         patch.object(history, "ChatView", return_value=view):
        return history.run("node", "visible.mjs", pages, restore, **kwargs)


class HistoryTests(unittest.TestCase):
    def test_keyword_found_on_older_page(self):
        view = View()
        with patch.object(view, "read", side_effect=[
                dict(title="示例", viewport_top=113, lines=[line("正文", 185)]),
                dict(title="示例", viewport_top=113,
                     lines=[line("ＡＢＣ 截 止", 155), line("正文", 455)])]):
            result = run(view, pages=8, keyword="abc截止")
        self.assertTrue(result["ok"] and result["found"] and result["position_restored"])
        self.assertEqual(result["pages_read"], 2)
        self.assertEqual(result["scanned_count"], 2)
        self.assertEqual(result["lines"], ["ＡＢＣ 截 止"])
        self.assertEqual(result["stop"], "match_found")
        self.assertEqual(view.offset, 0)

    def test_search_no_match_is_bounded(self):
        view = View()
        result = run(view, keyword="无命中", pages=4)
        self.assertTrue(result["ok"])
        self.assertFalse(result["found"])
        self.assertEqual(result["lines"], [])
        self.assertEqual(result["pages_read"], 4)
        self.assertEqual(result["count"], 0)
        self.assertEqual(view.offset, 0)

    def test_search_all_keeps_distinct_occurrences(self):
        result = run(View(), keyword="同意", scan_all=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["lines"], ["同意"] * 4)
        self.assertEqual(result["stop"], "page_limit")

    def test_search_failure_withholds_partial_results(self):
        view = View()
        view.wheel = lambda units: frame(270, "B")
        result = run(view, keyword="同意", scan_all=True)
        self.assertFalse(result["ok"])
        for k in ("title", "lines", "found", "count"):
            self.assertNotIn(k, result)

    def test_options(self):
        self.assertEqual(chat.wechat_args("history", []), (False, 3))
        self.assertEqual(chat.wechat_args("history", ["--restore", "--pages", "1"]), (True, 1))
        self.assertEqual(chat.wechat_args("history", ["--pages", "10", "--restore"]), (True, 10))

    def test_direction_and_subpixel_rounding(self):
        self.assertEqual(displacement(frame(), frame(294)), 294)
        self.assertEqual(displacement(frame(294), frame()), -294)
        rows = list(frame(212).body)
        # Only the 388 rows shared with the original frame vote.
        rows[430:] = frame(211).body[430:]
        self.assertEqual(displacement(frame(), Frame("A", tuple(rows))), 212)

    def test_ambiguous_and_unrelated_frames(self):
        for rows in (tuple(range(1000, 1600)), frame(80).body[:340] + frame(180).body[340:]):
            with self.assertRaisesRegex(HistoryError, "no_overlap"):
                displacement(frame(), Frame("A", rows))

    def test_projected_overlap_keeps_spatially_separate_repetitions(self):
        rows = [line("重复", 160), line("重复", 195)]
        page = [line("更早", 125), line("重夏", 375, x=582),
                line("重复", 407), line("同一高度", 407, x=900)]
        self.assertEqual(history.merge_lines(rows, page, 213), 2)
        self.assertEqual([x["text"] for x in rows], ["更早", "重复", "同一高度", "重复"])
        self.assertEqual(page[0]["y"], 125)

    def test_full_run_count_and_return(self):
        view = View()
        result = run(view, pages=10)
        self.assertTrue(result["ok"])
        self.assertEqual(result["lines"], ["同意"] * 11)
        self.assertEqual(result["title"], "标题1")
        self.assertEqual(result["added"], [1] * 9)
        self.assertEqual(result["pages_read"], 10)
        self.assertEqual(result["stop"], "page_limit")
        self.assertTrue(result["minimized_after"])
        self.assertTrue(result["temporarily_restored"])
        self.assertTrue(result["position_restored"])
        self.assertEqual(view.offset, 0)

    def test_extra_ocr_in_overlap_does_not_change_initial_view(self):
        rows = [line("第一行", 187), line("末行", 479)]
        page = [line("较早", 130), line("第一行", 398),
                line("重叠区误识别", 586, width=29), line("末行", 690)]
        self.assertEqual(history.merge_lines(rows, page, 211, 113), 1)
        self.assertEqual([x["text"] for x in rows], ["较早", "第一行", "末行"])

    def test_cropped_row_at_old_viewport_edge(self):
        rows = [line("原来的首行", 115)]
        page = [line("同一句", 300), line("原来的首行", 323)]
        self.assertEqual(history.merge_lines(rows, page, 211, 113), 1)
        self.assertEqual([x["text"] for x in rows], ["同一句", "原来的首行"])

    def test_one_page_never_scrolls(self):
        view = View()
        self.assertTrue(run(view, pages=1)["ok"])
        self.assertEqual(view.wheels, [])

    def test_no_movement_is_not_a_claim_about_oldest_message(self):
        view = View()
        view.wheel = lambda units: view.frame()
        result = run(view)
        self.assertTrue(result["ok"])
        self.assertEqual(result["stop"], "no_movement")
        self.assertEqual(result["pages_read"], 1)

    def test_only_overlap_stops_and_returns(self):
        view = View()
        with patch.object(view, "read", side_effect=[
            dict(title="群", viewport_top=113, lines=[line("示例", 145)]),
            dict(title="群", viewport_top=113, lines=[line("示例", 415)]),
        ]):
            result = run(view)
        self.assertTrue(result["ok"])
        self.assertEqual(result["stop"], "no_new_text")
        self.assertEqual(result["added"], [0])
        self.assertEqual(view.offset, 0)

    def test_changed_chat_never_merges_or_scrolls_back(self):
        view = View()
        real_read = view.read

        def changed_read():
            data = real_read()
            if view.reads == 2:
                view.header = "B"
            return data

        view.read = changed_read
        result = run(view)
        self.assertFalse(result["ok"])
        self.assertEqual(result["stop"], "chat_changed")
        self.assertEqual(view.wheels, [360])
        self.assertNotIn("lines", result)
        self.assertNotIn("title", result)

    def test_untrusted_motion_stops_before_second_read(self):
        view = View()
        view.wheel = lambda units: frame(900)
        result = run(view)
        self.assertFalse(result["ok"])
        self.assertEqual(result["stop"], "no_overlap")
        self.assertEqual(view.reads, 1)
        self.assertFalse(result["position_restored"])

    def test_ocr_failure_restores_position_and_window(self):
        view = View()
        with patch.object(view, "read", side_effect=[
                dict(title="群", viewport_top=113, lines=[line("示例", 150)]), HistoryError("ocr_failed")]):
            result = run(view)
        self.assertFalse(result["ok"])
        self.assertEqual(result["stop"], "ocr_failed")
        self.assertNotIn("lines", result)
        self.assertTrue(result["minimized_after"])
        self.assertTrue(result["position_restored"])
        self.assertEqual(view.offset, 0)

    def test_partial_scroll_and_variable_return(self):
        view = View()
        real_wheel = view.wheel

        def wheel(units):
            return real_wheel(281 if units == 360 else units)

        view.wheel = wheel
        result = run(view, pages=2)
        self.assertTrue(result["ok"])
        self.assertEqual(result["scroll_pixels"], [211])
        self.assertEqual(view.offset, 0)
        self.assertLess(abs(view.wheels[-1]), 120)

    def test_failed_return_is_not_success(self):
        view = View()
        real_wheel = view.wheel
        view.wheel = lambda units: real_wheel(units) if units > 0 else view.frame()
        result = run(view)
        self.assertFalse(result["ok"])
        self.assertFalse(result["position_restored"])
        self.assertTrue(result["minimized_after"])
        self.assertNotIn("lines", result)
        self.assertEqual(result["restore_error"], "restore_stalled")

    def test_minimized_without_restore_does_not_read(self):
        view = View()
        result = run(view, restore=False)
        self.assertFalse(result["ok"])
        self.assertEqual(view.reads, 0)
        self.assertTrue(result["minimized_after"])
        self.assertFalse(result["temporarily_restored"])

    def test_user_activation_preserves_window(self):
        w = Window()
        w.user_active = True
        result = run(View(), window=w)
        self.assertFalse(result["ok"])
        self.assertFalse(result["minimized_after"])
        self.assertEqual(result["window_error"], "window_state_changed")
        self.assertNotIn("lines", result)
