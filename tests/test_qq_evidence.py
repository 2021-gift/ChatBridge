"""Synthetic WorkBuddy QC fixtures. Never load a live client or collect a group name."""
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
import importlib.util

SCRIPTS = Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"
sys.path.insert(0, str(SCRIPTS))
import qq_session as qq
from bridge_contract import finish


def example(**kw):
    d = dict(anchor=(10, ("a", "b")), all_ids=("a", "b"), all_controls=(1, 2, 3),
             controls=(2, 3), last_id="b", last_labels=("甲", "示例文字"),
             all_blocks=(("上文",), ("甲", "示例文字")), wrapper_ok=True, authors=("甲",), sender="甲",
             avatar="甲", body=("示例文字",), content=("示例文字",), snippets=("示例文字",),
             card_time="昨天 13:15", row_time="昨天 13:15", gray_tip=False, mix_shape=True,
             semantic_names=("", ""), mix_classes=("mix-message__container",),
             body_classes=("mix-message__inner",), image_count=0, element_count=1)
    return dict(d, **kw)


def adapter():
    # Keep COM and dependencies off the import path in CI.
    mod = SimpleNamespace(**{key: Mock() for key in
                          "at attributes identity obj scroll text_elements text_nodes u".split()})
    spec = importlib.util.spec_from_file_location("qq_test_adapter", SCRIPTS / "qqwin.py")
    lib = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, accessibility=mod):
        spec.loader.exec_module(lib)
    return lib


class EvidenceTests(unittest.TestCase):
    def accept(self, **kw):
        return qq.PreviewEvidence._qq042_accept_evidence(example(**kw))

    def test_fast_path_cannot_skip_quotes_or_badges(self):
        lib = adapter()
        def node(kind, *children):
            return SimpleNamespace(kind=kind, nodes=children, accChildCount=len(children))
        lib.attributes.side_effect = lambda n: {"class": n.kind}
        lib.at.side_effect = lambda n, path: n.nodes[path[0] - 1]
        for kind in ("reply", "reply-bar", "quote", "group-member-label text", "member-badge"):
            tree = node("wrapper", node("parent", node(kind)))
            self.assertFalse(lib.QQ._simple_nodes(tree, ("reply", "quote", "group-member-label", "badge")))
        simple = node("wrapper", node("mix-message__inner", node("text-element")))
        self.assertTrue(lib.QQ._simple_nodes(simple, ("reply", "quote")))
        for _ in range(13):
            simple = node("wrapper", simple)
        with self.assertRaisesRegex(qq.Refused, "tree_limit"):
            lib.QQ._simple_nodes(simple, ("reply", "quote"))

    def test_calendar_and_localized_dates(self):
        now = datetime(2026, 12, 21, 10)
        for t in ("12/8", "2026/12/08 15:20", "12月8日 下午 3:10", "2026-12-08 02:50:01"):
            self.assertTrue(qq.qq042_time_matches("12/8", t, now))
        for t in ("2025/12/08 15:20", "12/7", "12/8 25:00", "12/8 上午13:15", "12/08 junk"):
            self.assertFalse(qq.qq042_time_matches("12/8", t, now))
        for t in ("2/30", "1/0", "13/2", "12/22", "昨天x", "25:00"):
            self.assertFalse(qq.qq042_time_matches(t, t, now))

    def test_unicode_multiline_and_merged_nodes(self):
        self.assertTrue(self.accept(body=("示例", "文字")))
        self.assertTrue(self.accept(snippets=("示例", "文字")))
        self.assertTrue(self.accept(body=("引用", "示例", "文字"), snippets=("示例", "文字")))
        self.assertTrue(qq.qq042_multiline_matches(["A B 测试"], ["A", "B", "测试"]))
        self.assertFalse(qq.qq042_multiline_matches(["例文", "字内容"], ["示例文", "字内容"]))
        self.assertFalse(qq.qq042_multiline_matches(["示例", "文字"], ["示例", "文字"] * 2))
        self.assertFalse(self.accept(body=("引用", "示例", "文字"), snippets=("示例", "文字"),
                                     all_blocks=(("示例", "文字"), ("甲", "示例文字"))))

    def test_unique_tail_no_arbitrary_suffix(self):
        text = "完全独立并且唯一的末段"
        self.assertEqual(qq._preview_content_mode(["甲:", text], ["段首", text]), "tail")
        self.assertIsNone(qq._preview_content_mode(["甲:", text], ["段首" + text]))
        self.assertIsNone(qq._preview_content_mode(["甲:", text], [text, "中间", text]))
        self.assertFalse(self.accept(snippets=("收到",), body=("收到",)))
        self.assertFalse(self.accept(snippets=("示例文字…",), body=("示例文字…",)))

    def test_badges_and_quotes_cannot_replace_the_actual_author_or_body(self):
        self.assertTrue(self.accept())
        self.assertTrue(self.accept(content=("引用", "示例文字")))
        for kw in (dict(authors=("乙", "甲")), dict(avatar="乙"), dict(sender="乙", authors=("甲",)),
                   dict(snippets=("引用文字",), content=("引用文字", "示例文字")),
                   dict(row_time="昨天 13:16"), dict(body=("不同正文",)),
                   dict(body=(), content=()), dict(row_time=None)):
            self.assertFalse(self.accept(**kw))

    def test_card_or_system_requires_positive_structure(self):
        card = dict(content=(), body=(), snippets=("[卡片]",), row_time=None)
        self.assertTrue(self.accept(**card))
        for kw in (dict(semantic_names=("[文件]",)), dict(row_time="昨天 13:18"),
                   dict(snippets=("[其他]",)), dict(content=("冲突",)), dict(wrapper_ok=False),
                   dict(snippets=("[视频]", "[图片]"))):
            self.assertFalse(self.accept(**dict(card, **kw)))
        tip = dict(gray_tip=True, sender=None, authors=(), avatar="", body=(), content=(), snippets=())
        self.assertTrue(self.accept(**tip))
        self.assertFalse(self.accept(**dict(tip, row_time="昨天 13:18")))
        self.assertFalse(self.accept(**dict(tip, snippets=("甲：", "冲突正文"))))

    def test_image_placeholder_count_requires_matching_elements(self):
        pic = dict(content=(), body=(), snippets=("[图片]",) * 4, image_count=4, element_count=4)
        self.assertTrue(self.accept(**pic))
        for kw in (dict(element_count=5), dict(image_count=3), dict(row_time=None), dict(avatar=""),
                   dict(snippets=("[视频]",) * 4), dict(row_time="昨天 13:20"), dict(content=("冲突",))):
            self.assertFalse(self.accept(**dict(pic, **kw)))

    def test_controls_anchor_and_duplicates(self):
        for kw in (dict(anchor=(10, ("x", "b"))), dict(all_ids=("b", "b")), dict(controls=(1, 3)),
                   dict(all_controls=(1, 1, 3)), dict(last_labels=("甲", "冲突文字")), dict(last_id="z")):
            self.assertFalse(self.accept(**kw))

    def test_textless_stickers_must_account_for_exact_anchor_gaps(self):
        kw = dict(anchor=(10, ("a", "s", "b")), silent_stickers=("s",))
        self.assertTrue(self.accept(**kw))
        for bad in (dict(silent_stickers=()), dict(silent_stickers=("a",)),
                    dict(silent_stickers=("s", "x")), dict(anchor=(10, ("a", "b", "s"))),
                    dict(anchor=(10, ("a", "s", "s", "b"))), dict(anchor=(10, ("a", "s", "x", "b")))):
            self.assertFalse(self.accept(**dict(kw, **bad)))

    def test_ark_card_gaps_cannot_hide_unknown_or_final_rows(self):
        accepted = dict(anchor=(10, ("a", "x", "s", "y", "b")),
                        silent_cards=("x", "y"), silent_stickers=("s",))
        self.assertTrue(self.accept(**accepted))
        for cards in ((), ("x",), ("x", "s", "y"), ("y", "x"), ("x", "x", "y"), ("x", "y", "b")):
            self.assertFalse(self.accept(**dict(accepted, silent_cards=cards)))
        self.assertFalse(self.accept(**dict(accepted, anchor=(10, ("a","x","s","b","y")))))
        lib = adapter()
        def node(kind, *children):
            return SimpleNamespace(kind=kind, nodes=children, accChildCount=len(children))
        lib.attributes.side_effect = lambda n: {"class": n.kind}
        lib.at.side_effect = lambda n, path: n.nodes[path[0] - 1]
        def tree(leaf, *extra):
            item = node("ark-item-container", leaf)
            wrap = node("message-content__wrapper", node("ark-msg-content-container", node("", item)))
            return node("row", node("message", node("message-container", node("avatar-span"), wrap, *extra)))
        empty = node("ark-view-message")
        self.assertTrue(lib.QQ._silent_card(tree(empty)))
        self.assertFalse(lib.QQ._silent_card(tree(node("ark-view-message", node("text")))))
        self.assertFalse(lib.QQ._silent_card(tree(node("ark-view-message-unknown"))))
        self.assertFalse(lib.QQ._silent_card(tree(empty, node("text"))))
        self.assertFalse(lib.QQ._silent_card(tree(empty, node("message-content__wrapper"))))

    def test_group_time_requires_exact_author_structure_and_minute(self):
        shared = dict(row_time=None, independent_author=True, group_time="昨天 13:15")
        pic = dict(shared, content=(), body=(), snippets=("[图片]",), image_count=1,
                   mix_classes=("mix-message__container--pic",))
        for case in (dict(shared, plain_text=True), pic, dict(pic, snippets=("[动画表情]",))):
            self.assertTrue(self.accept(**case))
            for bad in (dict(group_time="昨天 13:19"), dict(group_time="前天 13:15"),
                        dict(independent_author=False), dict(avatar="乙"), dict(authors=("甲", "乙"))):
                self.assertFalse(self.accept(**dict(case, **bad)))
        for bad in (dict(mix_classes=("other",)), dict(body_classes=()), dict(element_count=2),
                    dict(body=("其他文字",)), dict(semantic_names=("[文件]",))):
            self.assertFalse(self.accept(**dict(pic, **bad)))

    def test_link_preview_cannot_match_by_prefix_or_duplicate(self):
        url = "https://example.invalid/report/abc123"
        full = (url, "附加标题")
        link = dict(link_preview=True, content=full, body=full, snippets=(url,), element_count=2)
        self.assertTrue(self.accept(**link))
        for bad in (dict(snippets=(url[:-1],)), dict(avatar=""), dict(row_time=None),
                    dict(content=(url,)), dict(element_count=3), dict(snippets=("附加标题",)),
                    dict(all_blocks=((url,), ("甲", "示例文字")))):
            self.assertFalse(self.accept(**dict(link, **bad)))

    def test_occluded_bottom_requires_exact_track_thumb_and_last_row(self):
        lib = adapter()
        def node(kind, y, h, state=0, *children):
            return SimpleNamespace(kind=kind, nodes=children, accChildCount=len(children),
                                   accState=lambda _:state, accLocation=lambda _:(10, y, 40, h))
        lib.attributes.side_effect = lambda n: {"class": n.kind}
        lib.at.side_effect = lambda n, path: n.nodes[path[0] - 1]
        def check(offset=0, last=0, state=0x10000, track="v-scrollbar-track", thumb_state=0,
                  scroll_state="background", pane_offset=0):
            pane = node("pane", -900+pane_offset, 1000, state, node("last", 50+last, 50))
            frame = node("q-scroll-view", 100, 300, 0, pane)
            bar = node(track, 100, 300, 0, node("v-scrollbar-thumb", 340+offset, 60, thumb_state))
            area = node("ml-area", 100, 300, 0, frame, bar)
            view = object.__new__(lib.QQ)
            view.scroll_state = scroll_state
            view.get = {lib.CHAT:pane, lib.CHAT[:-1]:frame, lib.CHAT[:-2]:area}.__getitem__
            view.message_id = Mock(return_value="1234567890")
            return view.at_bottom()
        self.assertTrue(check())
        for kwargs in (dict(offset=-10), dict(last=9), dict(state=0), dict(track="unknown"),
                       dict(thumb_state=0x8000), dict(scroll_state="foreground"), dict(pane_offset=-20)):
            self.assertFalse(check(**kwargs))

    def test_animated_sticker_requires_single_known_leaf(self):
        lib = adapter()
        def node(kind, *children):
            return SimpleNamespace(kind=kind, nodes=children, accChildCount=len(children))
        lib.attributes.side_effect = lambda n: {"class": n.kind}
        lib.at.side_effect = lambda n, path: n.nodes[path[0] - 1]
        def tree(*leaves):
            inner = node("mix-message__inner", *leaves)
            wrap = node("message-content__wrapper", node("mix-message__container--lottie-face", inner))
            return node("ml-item", node("message", node("message-container", node("avatar-span"), wrap)))
        self.assertTrue(lib.QQ._silent_sticker(tree(node("lottie"))))
        for children in ((), (node("pic-element"),), (node("lottie"), node("lottie")),
                         (node("lottie", node("unexpected")),)):
            self.assertFalse(lib.QQ._silent_sticker(tree(*children)))

    def test_inline_reply_checks_only_full_new_body(self):
        kw = dict(content=("引用文字", "示例文字"), inline_quote=("引用文字",),
                  body_classes=("reply-message__inner",), mix_classes=("reply-message__container",),
                  all_blocks=(("示例文字", "后续"), ("甲", "引用文字", "示例文字")),
                  last_labels=("甲", "引用文字", "示例文字"))
        self.assertTrue(self.accept(**kw))
        for bad in (dict(snippets=("引用文字",)), dict(avatar=""), dict(row_time=None),
                    dict(body_classes=()), dict(mix_classes=()), dict(wrapper_ok=False),
                    dict(content=("引用文字", "冲突文字")), dict(body=("冲突文字",)),
                    dict(all_blocks=(("其他", "示例文字"), kw["all_blocks"][-1])),
                    dict(inline_quote=("示例文字",), content=("示例文字", "示例文字"))):
            self.assertFalse(self.accept(**dict(kw, **bad)))

    def test_inline_reply_split_refuses_ambiguous_or_unrecognized_children(self):
        lib = adapter()
        def node(token, text, role=20):
            return SimpleNamespace(token=token, text=text, accRole=lambda _: role)
        quote = node("reply-element", ["引用内容"])
        mention = node("text-element--at", ["示例文字"])
        whitespace = node("", [], 41)
        def split(nodes):
            return lib.QQ._inline_reply(nodes, ["引用内容", "示例文字"], lambda n: n.text, lambda n: {n.token})
        self.assertEqual(split([quote, mention, whitespace]), (("引用内容",), ("示例文字",)))
        for nodes in ([quote], [mention, quote], [quote, quote, mention],
                      [quote, node("unknown", ["示例文字"])], [quote, node("text-element", ["其他"])],
                      [quote, mention, node("quote", [])]):
            self.assertIsNone(split(nodes))

    def test_no_unconditional_identity_fallback_and_stable_resampling(self):
        lib = adapter()
        view = lib.QQ.__new__(lib.QQ)
        view._preview_matches_042_original = Mock(return_value=False)
        view._qq042_identity_stable = Mock(return_value=True)
        view.refresh = Mock()
        view.selected = Mock(return_value=True)
        view.title = Mock(return_value="目标")
        view.blocks = Mock(return_value=[["虚构"]])
        view.anchor = Mock(return_value=example()["anchor"])
        card = example(content=(), body=(), snippets=("[图片]",) * 4, image_count=4, element_count=4)
        with patch.object(lib.time, "sleep"):
            for evidence in (None, example(body=("冲突",)), example(avatar="其他"), example(row_time=None)):
                view._qq042_preview_evidence = Mock(return_value=evidence)
                self.assertFalse(view.preview_matches("目标", []))
            view._qq042_preview_evidence = Mock(side_effect=[card, dict(card, element_count=3)])
            self.assertFalse(view.preview_matches("目标", []))
            view._qq042_preview_evidence = Mock(return_value=card)
            self.assertTrue(view.preview_matches("目标", []))
            self.assertEqual(view._qq042_preview_diagnostic, "image_count_verified")
        view._qq042_identity_stable.assert_not_called()

    def test_unique_open_window_never_guesses_or_switches(self):
        def view(title):
            return SimpleNamespace(title=lambda: title, selected=lambda x: x == title,
                                   items=lambda: {1: title})
        a, b = view("甲"), view("乙")
        self.assertIs(qq.select_open_window([a, b], "乙"), b)
        for windows, expected in (([a, b], None), ([a, b], "丙"), ([a, a], "甲")):
            with self.assertRaisesRegex(qq.Refused, "multiple_qq_windows"):
                qq.select_open_window(windows, expected)

    def test_redact_qq_ids_and_preview_diagnostics(self):
        raw = dict(ok=True, title="群", blocks=[["文字"]], row_ids=["12345678901"],
                   preview_verification="card_identity_only")
        out = finish("qq", "read", raw, count_only=True)
        self.assertTrue(out["ok"])
        self.assertEqual(out["preview_verification"], "card_identity_only")
        self.assertNotIn("row_ids", out)
        self.assertNotIn("preview_verification", finish("qq", "read", dict(raw, preview_verification="private")))
        self.assertFalse(finish("qq", "read", dict(raw, row_ids=["bad"]))["ok"])
