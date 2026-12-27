"""QQ Windows adapter. Only group headers with a member count are eligible."""
from ctypes import wintypes as wt
import ctypes as ct
import re
import sys
import time

from accessibility import at, attributes, identity, obj, scroll, text_elements, text_nodes, u
from datetime import datetime
from qq_session import extended_preview, stale_sidebar_time
from qq_session import Refused, Session, preview_matches_row, unique
from qq_session import _preview_sender, _preview_content_mode, _preview_clean
from qq_session import (
    qq042_normalize,
    qq042_split_preview,
    PreviewEvidence, select_open_window,
)

from wechat_restore import class_name, reserve_window
from qq_guard import input_tick, ping, qq_pids, stable_state

BASE = (1, 1, 1, 1, 1, 1, 2, 1, 2, 5)
SIDE = BASE + (1, 1, 3, 1)
CHAT = BASE + (2, 2, 1, 3, 1, 1)
HEADER = BASE + (2, 1, 2)
ROW_NAME = (1, 2, 1)
GROUP_SIZE = re.compile(r"\s*(?:\(\s*\d+\s*\)|（\s*\d+\s*）)\s*")


def _row_decoration(node, parent, depth):
    """Ignore late badges and reaction counters, never text within a message wrapper."""
    if not 3 <= depth <= 5 or parent is None:
        return False
    tokens = attributes(node).get("class", "").split()
    if "group-member-label" in tokens:
        return "user-name" in attributes(parent).get("class", "").split()
    if "reaction-item" in tokens:
        return "message-container" in attributes(parent).get("class", "").split()
    return False


def _author_avatar(avatar, sender, authors):
    # QQ can show a literal entity on the avatar only. Require independent
    # confirmation from the author label before interpreting it as a space.
    if (avatar and avatar != sender and authors == [sender] and "&nbsp;" in avatar
            and qq042_normalize(avatar.replace("&nbsp;", " ")) == sender):
        return sender
    return avatar


def candidates():
    ids = qq_pids()
    result = []

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        pid, handle = wt.DWORD(), wt.HWND(hwnd)
        u.GetWindowThreadProcessId(handle, ct.byref(pid))
        if pid.value in ids and class_name(u, handle) == "Chrome_WidgetWin_1":
            result.append((hwnd, pid.value))
        return True

    if not u.EnumWindows(visit, 0):
        raise Refused("window_enumeration_failed")
    return result


class QQ(PreviewEvidence):
    def __init__(self, hwnd, pid):
        self.hwnd, self.pid, self.handle = hwnd, pid, wt.HWND(hwnd)
        self.captured_ids = ()
        self.silent_stickers = ()
        self.silent_cards = ()
        self.next_ping = 0
        self.input_before = None
        self.allow_post_click_input = False
        self.input_changed = False
        self.scroll_state = "foreground"
        self.refresh()

    def focus(self):
        return u.GetForegroundWindow()

    def state(self):
        if self.input_before is not None and input_tick(u) != self.input_before:
            self.input_changed = True
            if not getattr(self, "allow_post_click_input", False):
                raise Refused("user_intervened")
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(self.handle, ct.byref(pid))
        if pid.value != self.pid or class_name(u, self.handle) != "Chrome_WidgetWin_1":
            return "unavailable"
        now = time.monotonic()
        if now >= self.next_ping:
            ping(u, self.handle)
            self.next_ping = now + .8
        if not u.IsWindowEnabled(self.handle):
            return "unavailable"
        # A hidden iconic window may be in the tray. It must never authorize a click.
        if not u.IsWindowVisible(self.handle):
            return "hidden"
        if u.IsIconic(self.handle):
            return "minimized"
        return "foreground" if self.focus() == self.hwnd else "background"

    def check_health(self, *, force=False):
        if force:
            self.next_ping = 0
        state = self.state()
        if state == "unavailable":
            raise Refused("window_changed")
        return state

    def refresh(self):
        self.check_health()
        self.root = obj(self.hwnd)
        self.base = at(self.root, BASE)

    def get(self, path):
        return at(self.base, path[len(BASE):])

    def title(self):
        names = set()
        try:
            header = self.get(HEADER)
        except Exception:
            return None
        for path in ((1,), (), (1, 1), (2,)):
            try:
                pair = at(header, path)
                count = at(pair, (2,)).accName(0) or ""
                if GROUP_SIZE.fullmatch(count):
                    name = at(pair, (1,)).accName(0)
                    if name and name.strip():
                        names.add(name)
            except Exception:
                continue
        if len(names) > 1:
            raise Refused("ambiguous_title")
        return next(iter(names), None)

    def empty_aio(self):
        """QQ NT may replace the entire chat with a named placeholder."""
        try:
            panel = at(self.base, (2,))
            classes = attributes(panel).get("class", "").split()
            page = attributes(at(panel, (2,))).get("class", "").split()
            return ("empty-aio" in classes and "empty-panel" in classes
                    and "q-empty-page" in page and "empty-panel--noTitle" in page
                    and at(panel, (1,)).accChildCount == 0)
        except Exception:
            return False

    def empty(self):
        try:
            area = self.get(BASE + (2, 2, 1))
            return (self.get(BASE + (2, 1)).accChildCount == 0
                    and area.accChildCount == 1 and at(area, (1,)).accRole(0) == 40)
        except Exception:
            return False

    @staticmethod
    def message_id(row):
        attrs = attributes(row)
        key = attrs.get("id", "")
        if ("ml-item" not in attrs.get("class", "").split()
                or not re.fullmatch(r"[0-9]{10,24}", key)):
            raise Refused("pane_unconfirmed")
        return key

    def anchor(self):
        # Chromium may reconstruct the accessibility tree before replacing the
        # messages. Use the actual ml-item IDs, never COM pointer addresses.
        try:
            pane = self.get(CHAT)
            n = pane.accChildCount
            if not 1 <= n <= 1000:
                return None
            ids = []
            for i in range(1, n + 1):
                if (i - 1) % 8 == 0:
                    self.check_health()
                ids.append(self.message_id(at(pane, (i,))))
            if len(set(ids)) != n:
                return None
            return identity(pane), tuple(ids)
        except Refused as exc:
            if str(exc) != "pane_unconfirmed":
                raise
            return None
        except Exception:
            return None

    def selected_name(self):
        sidebar = self.get(SIDE)
        count = sidebar.accChildCount
        if not 1 <= count <= 500:
            raise Refused("sidebar_unavailable")
        selected = []
        for i in range(1, count + 1):
            if (i - 1) % 8 == 0:
                self.check_health()
            row = at(sidebar, (i,))
            if "recent-contact-item--selected" in attributes(row).get("class", "").split():
                selected.append(at(row, ROW_NAME).accName(0))
        if len(selected) > 1 or (selected and not selected[0]):
            raise Refused("sidebar_moved")
        return selected[0] if len(selected) == 1 and selected[0] else None

    def selected(self, name):
        return self.selected_name() == name

    @staticmethod
    def _simple_nodes(node, reject_tokens):
        """Keep rich layouts on the structured evidence path, including hidden quotes."""
        stack, budget = [(node, 0)] if node is not None else [], 128
        while stack:
            current, depth = stack.pop()
            budget -= 1
            if budget < 0 or depth > 12:
                raise Refused("tree_limit")
            tokens = attributes(current).get("class", "").lower().split()
            if any(word in token for token in tokens for word in reject_tokens):
                return False
            count = current.accChildCount
            if not 0 <= count <= min(64, budget):
                raise Refused("tree_limit")
            stack.extend((at(current, (i,)), depth + 1) for i in range(1, count + 1))
        return True

    def _preview_matches_042_original(self, name, blocks):
        """Validate the latest row against the selected sidebar card."""
        row = self.get(SIDE + (unique(self.items(), name),))
        if (at(row, ROW_NAME).accName(0) != name or
                "recent-contact-item--selected" not in attributes(row).get("class", "").split()):
            return False
        info = at(row, (1, 2))
        if not 1 <= info.accChildCount <= 12:
            return False

        def field(parent, token):
            values = []
            if not 0 <= parent.accChildCount <= 32:
                raise Refused("tree_limit")
            for i in range(1, parent.accChildCount + 1):
                node = at(parent, (i,))
                if token in attributes(node).get("class", "").split():
                    values.append(node)
            if len(values) > 1:
                raise Refused("content_unconfirmed")
            return values[0] if values else None

        def labels(node):
            return [t for _, t in text_nodes(node, [128])] if node is not None else []

        summary_node = field(info, "summary-main")
        preview = labels(summary_node)
        card_time = labels(field(info, "secondary-info"))
        if not preview or not blocks or not self.captured_ids:
            return False

        pane = self.get(CHAT)
        last = at(pane, (pane.accChildCount,))
        if (self.message_id(last) != self.captured_ids[-1] or
                [s for _, s in text_nodes(last, [128], omit=_row_decoration)] != blocks[-1]):
            return False

        message = field(last, "message")
        if message is None:
            return False
        row_time = labels(field(message, "message__timestamp"))
        nested = field(message, "message")
        if nested is not None:
            inner_time = labels(field(nested, "message__timestamp"))
            if row_time and inner_time:
                return False
            if inner_time:
                row_time = inner_time
            if field(message, "message-container") is not None:
                return False

        container = field(nested if nested is not None else message, "message-container")
        if container is None or len(card_time) > 1 or len(row_time) > 1:
            return False

        author_node = field(container, "user-name")
        wrapper = field(container, "message-content__wrapper")
        if (not self._simple_nodes(author_node, ("group-member-label", "badge"))
                or not self._simple_nodes(wrapper, ("reply", "quote"))):
            return False
        author = labels(author_node)
        if len(author) > 1:
            return False
        content = labels(wrapper)
        if not content or blocks[-1][-len(content):] != content:
            return False

        card = card_time[0] if card_time else None
        stamp = row_time[0] if row_time else None

        # Preserve the existing senderless, single-content-node path.
        if len(preview) == 1:
            if len(content) != 1:
                return False
            return preview_matches_row(
                preview, [*author[:1], *content],
                card_time=card, row_time=stamp,
                author=author[0] if author else None,
            )

        expected = _preview_sender(preview)
        if expected is None:
            return False

        avatar_used = False
        if author_node is not None:
            # Badge-bearing or ambiguous author subtrees use the structural path.
            if not author:
                return False
            sender = author[0]
            if _preview_clean(sender) != _preview_clean(expected):
                return False
        else:
            # Only the unique direct avatar of this message container qualifies.
            avatar = field(container, "avatar-span")
            if avatar is None:
                return False
            try:
                sender = avatar.accName(0)
            except Exception:
                return False
            # Literal equality, without trimming, normalization or fuzzy matching.
            if not isinstance(sender, str) or not sender.strip() or sender != expected:
                return False
            avatar_used = True

        if not avatar_used:
            avatar = field(container, "avatar-span")
            if avatar is not None and avatar.accName(0) and _preview_clean(avatar.accName(0)) != _preview_clean(sender):
                return False
        mode = _preview_content_mode(preview, content)
        if mode is None:
            return False

        # A summary that occurs in another captured message is ambiguous.
        # Apply this check to the new lossy or reconstructed representations.
        reconstructed = (
            avatar_used or mode in ("tail", "capped")
            or len(content) != len(preview) - 1
        )
        if reconstructed:
            if not card or not stamp:
                return False
            snippet = _preview_clean("".join(preview[1:]))
            for previous in blocks[:-1]:
                if snippet in _preview_clean("".join(previous)):
                    return False

        if not card or not stamp:
            # Keep the original exact-layout path, without new fallbacks.
            return preview_matches_row(
                preview, [sender, *content],
                card_time=card, row_time=stamp, author=sender,
            )

        now = datetime.now()
        if extended_preview(preview, content, sender, card, stamp, False, now):
            return True

        # Only the two documented rollover forms may use stale-sidebar evidence.
        a, b = ("".join(x.split()) for x in (card, stamp))
        minute_re = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
        possible_rollover = (
            (re.fullmatch(minute_re, a) and b == "昨天" + a)
            or (re.fullmatch("昨天" + minute_re, a)
                and re.fullmatch("星期[一二三四五六日天]" + minute_re, b)
                and a[-5:] == b[-5:])
        )
        if not possible_rollover:
            return False

        def times():
            for index in self.items():
                other = self.get(SIDE + (index, 1, 2))
                yield from labels(field(other, "secondary-info"))

        if not stale_sidebar_time(times(), now):
            return False
        return extended_preview(preview, content, sender, card, stamp, True, now)

    @staticmethod
    def _silent_sticker(row):
        """Recognize one textless animated emoji. An arbitrary missing row is never a sticker."""
        node = row
        for token in ("message", "message-container", "message-content__wrapper",
                      "mix-message__container--lottie-face", "mix-message__inner", "lottie"):
            count = node.accChildCount
            if not 1 <= count <= 12:
                return False
            children = [at(node, (i,)) for i in range(1, count + 1)]
            hits = [child for child in children
                    if token in attributes(child).get("class", "").split()]
            if len(hits) != 1 or (token in ("mix-message__inner", "lottie") and count != 1):
                return False
            node = hits[0]
        return node.accChildCount == 0

    @staticmethod
    def _silent_card(row):
        """Only an empty, non-final QQ Ark card can account for this gap."""
        node = row
        for depth, token in enumerate(("message", "message-container", "message-content__wrapper",
                                       "ark-msg-content-container", "", "ark-item-container", "ark-view-message")):
            count = node.accChildCount
            if not 1 <= count <= 12 or (depth != 2 and count != 1):
                return False
            children = [at(node, (i,)) for i in range(1, count + 1)]
            tokens = [attributes(child).get("class", "").split() for child in children]
            hits = [child for child, names in zip(children, tokens)
                    if (token in names if token else not names)]
            if (len(hits) != 1 or (depth == 2 and any(
                    "message-content__wrapper" not in x and "avatar-span" not in x for x in tokens))):
                return False
            node = hits[0]
        return node.accChildCount == 0

    @staticmethod
    def _inline_reply(elements, content, labels, classes):
        """Split the first reply-element from the actual new text, preserving exact node boundaries."""
        if len(elements) < 2 or "reply-element" not in classes(elements[0]):
            return None
        quoted = labels(elements[0])
        body = []
        for element in elements[1:]:
            tokens = classes(element)
            if any("reply" in t or "quote" in t for t in tokens):
                return None
            values = labels(element)
            if element.accRole(0) != 41 and not tokens.intersection({"text-element", "text-element--at"}):
                return None
            body.extend(values)
        if not quoted or not body or quoted + body != content:
            return None
        return tuple(quoted), tuple(body)

    def _qq042_preview_evidence(self, name, blocks):
        def classes(node):
            if node is None:
                return set()
            return set(attributes(node).get("class", "").split())

        def children(node):
            if node is None:
                return []
            count = node.accChildCount
            if not 0 <= count <= 64:
                raise Refused("tree_limit")
            return [at(node, (i,)) for i in range(1, count + 1)]

        def field(node, token):
            found = [n for n in children(node) if token in classes(n)]
            if len(found) > 1:
                raise Refused("content_unconfirmed")
            return found[0] if found else None

        def labels(node):
            if node is None:
                return []
            return [s for _, s in text_nodes(node, [128])]

        def accessible_name(node):
            if node is None:
                return ""
            return qq042_normalize(node.accName(0) or "")

        def author_labels(node):
            result = []
            budget = [64]

            def visit(current, depth):
                budget[0] -= 1
                if budget[0] < 0 or depth > 8:
                    raise Refused("tree_limit")
                tokens = classes(current)
                if any("group-member-label" in x or "badge" in x.lower() for x in tokens):
                    return
                if current.accRole(0) == 41:
                    value = accessible_name(current)
                    if value:
                        result.append(value)
                for child in children(current):
                    visit(child, depth + 1)

            if node is not None:
                visit(node, 0)
            return result

        if (not blocks or not self.captured_ids
                or len(blocks) != len(self.captured_ids)
                or len(set(self.captured_ids)) != len(self.captured_ids)):
            return None

        controls = tuple(self.rendered_controls)
        if not controls or len(controls) != len(set(controls)):
            return None

        if self.title() != name or not self.selected(name):
            return None

        anchor = self.anchor()
        if not anchor or anchor[1][-1] != self.captured_ids[-1]:
            return None

        index = unique(self.items(), name)
        row = self.get(SIDE + (index,))
        if (at(row, ROW_NAME).accName(0) != name
                or "recent-contact-item--selected" not in classes(row)):
            return None

        info = at(row, (1, 2))
        if not 1 <= info.accChildCount <= 12:
            return None

        summary_node = field(info, "summary-main")
        preview = labels(summary_node)
        card_times = labels(field(info, "secondary-info"))
        parsed = qq042_split_preview(preview)
        if len(card_times) != 1:
            return None
        sender, snippets = parsed if parsed is not None else (None, tuple(preview))

        pane = self.get(CHAT)
        count = pane.accChildCount
        if not 1 <= count <= 1000:
            return None
        last = at(pane, (count,))
        if self.message_id(last) != self.captured_ids[-1]:
            return None

        observed = list(text_nodes(last, [128], omit=_row_decoration))
        if [s for _, s in observed] != list(blocks[-1]):
            return None
        last_controls = tuple(identity(n) for n, _ in observed)
        if not last_controls or controls[-len(last_controls):] != last_controls:
            return None

        outer = field(last, "message")
        if outer is None:
            return None
        inner = field(outer, "message")
        if inner is not None and field(outer, "message-container") is not None:
            return None
        owner = inner if inner is not None else outer

        timestamp_nodes = []
        for parent in (outer, inner):
            if parent is not None:
                stamp = field(parent, "message__timestamp")
                if stamp is not None:
                    timestamp_nodes.append(stamp)
        if len(timestamp_nodes) > 1:
            return None

        row_times = labels(timestamp_nodes[0]) if timestamp_nodes else []
        if timestamp_nodes and len(row_times) != 1:
            return None

        container = field(owner, "message-container")
        gray_tip = (
            "gray-tip-message" in classes(owner)
            or "gray-tip-message" in classes(outer)
            or any("gray-tip-message" in classes(n) for n in children(owner))
        )
        if container is None:
            if not gray_tip:
                return None
            return {
                "anchor": anchor,
                "all_ids": tuple(self.captured_ids),
                "silent_stickers": self.silent_stickers,
                "silent_cards": self.silent_cards,
                "all_blocks": tuple(tuple(b) for b in blocks),
                "all_controls": controls,
                "last_id": self.captured_ids[-1],
                "last_labels": tuple(s for _, s in observed),
                "controls": last_controls,
                "row_identity": identity(row),
                "card_time": qq042_normalize(card_times[0]),
                "row_time": qq042_normalize(row_times[0]) if row_times else None,
                "gray_tip": True,
                "sender": None,
                "authors": (),
                "avatar": "",
                "snippets": tuple(qq042_normalize(x) for x in preview),
                "content": (),
                "body": (),
                "mix_shape": False,
                "semantic_names": (),
            }
        if parsed is None or sender is None:
            return None

        avatar = accessible_name(field(container, "avatar-span"))
        authors = author_labels(field(container, "user-name"))
        avatar = _author_avatar(avatar, sender, authors)
        if not authors and field(container, "user-name") is None and avatar == sender:
            authors = [avatar]
        if authors != [sender] or (avatar and avatar != sender):
            return None

        wrapper = field(container, "message-content__wrapper")
        if wrapper is None:
            return None
        content = labels(wrapper)
        if content and list(blocks[-1])[-len(content):] != content:
            return None

        def find_descendant(root, token, max_depth=4):
            if root is None:
                return None
            found = []
            budget = [96]

            def walk(node, depth):
                budget[0] -= 1
                if budget[0] < 0:
                    raise Refused("tree_limit")
                if depth > max_depth:
                    return
                tokens = classes(node)
                if token in tokens:
                    found.append(node)
                    return
                if any("reply" in t.lower()
                       or "quote" in t.lower()
                       for t in tokens):
                    return
                if depth < max_depth:
                    for child in children(node):
                        if child is not None:
                            walk(child, depth + 1)

            walk(root, 0)
            if len(found) > 1:
                raise Refused("content_unconfirmed")
            return found[0] if found else None

        mix = field(wrapper, "msg-content-container")
        if mix is None:
            mix = find_descendant(wrapper, "msg-content-container")
        if mix is None:
            mix = find_descendant(wrapper, "mix-message__contain")

        body_node = field(mix, "message-content")
        if body_node is None:
            body_node = find_descendant(mix, "message-content")
        if body_node is None:
            body_node = find_descendant(mix, "mix-message__inner")

        body = labels(body_node)
        elements = children(body_node)
        image_count = sum("pic-element" in classes(item) for item in elements)

        if body and (not content or content[-len(body):] != body):
            return None

        # 仅允许结构上独立、位于正文之前的引用区。
        # 未识别的额外文本一律拒绝，避免把引用当作新消息。
        if body and content != body:
            if mix is None or labels(mix) != content:
                return None
            prefix = []
            seen_body = False
            for child in children(mix):
                if "message-content" in classes(child):
                    if seen_body:
                        return None
                    seen_body = True
                    continue
                values = labels(child)
                if not values:
                    continue
                tokens = classes(child)
                if seen_body or not any(
                    "reply" in t.lower() or "quote" in t.lower()
                    for t in tokens
                ):
                    return None
                prefix.extend(values)
            if not seen_body or prefix + body != content:
                return None

        inline_quote = ()
        faces = 0
        if "reply-message__inner" in classes(body_node):
            if "reply-message__container" not in classes(mix) or content != body:
                return None
            # QQ places textless faces after the reply in both places. Never
            # discard an unknown element or use any text from the quoted row.
            def tail_faces(nodes):
                count = 0
                for child in reversed(nodes):
                    if "face-element" not in classes(child):
                        break
                    if labels(child) or len(children(child)) != 1 or (
                            "face-element__icon" not in classes(children(child)[0])):
                        raise Refused("content_unconfirmed")
                    count += 1
                return count
            faces = tail_faces(elements)
            if faces != tail_faces(children(summary_node)) or faces > 16:
                return None
            if faces:
                elements = elements[:-faces]
            split = self._inline_reply(elements, content, labels, classes)
            if not split:
                return None
            inline_quote, body = split

        # QQ groups adjacent messages under a single clock label. Look for
        # the nearest actual timestamp element, never a date in message text.
        group_time = None
        if not row_times and count > 1:
            for pos in range(count - 1, max(0, count - 13), -1):
                previous = at(pane, (pos,))
                if self.message_id(previous) != anchor[1][pos - 1]:
                    return None
                owner = field(previous, "message")
                if owner is None:
                    break
                stamps = [field(owner, "message__timestamp")]
                nested = field(owner, "message")
                if nested is not None:
                    stamps.append(field(nested, "message__timestamp"))
                stamps = [x for x in stamps if x is not None]
                if stamps:
                    times = labels(stamps[0])
                    if len(stamps) != 1 or len(times) != 1:
                        return None
                    group_time = times[0]
                    break

        link_preview = (len(elements) == 2 and "text-link" in classes(elements[0])
                        and "link-info" in classes(elements[1])
                        and labels(elements[0]) == list(snippets) and len(snippets) == 1
                        and bool(labels(elements[1])) and content == body)
        text_only = (bool(elements) and len(elements) == len(body)
                     and all(el.accRole(0) == 41 and el.accChildCount == 0 for el in elements)
                     and "mix-message__container" in classes(mix)
                     and "mix-message__inner" in classes(body_node)
                     and self._simple_nodes(wrapper, ("reply", "quote")))

        # 以下证据仅在本次调用内保留，不打印、不落盘。
        return {
            "anchor": anchor,
            "index": index,
            "row_identity": identity(row),
            "last_id": self.captured_ids[-1],
            "controls": last_controls,
            "sender": sender,
            "authors": tuple(authors),
            "avatar": avatar,
            "snippets": tuple(snippets),
            "card_time": card_times[0],
            "row_time": row_times[0] if row_times else None,
            "group_time": group_time,
            "independent_author": field(container, "user-name") is not None,
            "link_preview": link_preview,
            "trailing_faces": faces,
            "content": tuple(content),
            "body": tuple(body),
            "inline_quote": inline_quote,
            "plain_text": text_only,
            "mix_shape": (
                mix is not None
                and body_node is not None
                and "mix-message__contain" in classes(mix)
                and "mix-message__inner" in classes(body_node)
            ),
            "wrapper_ok": (
                "message-content__wrapper" in classes(wrapper)
            ),
            "mix_classes": tuple(sorted(classes(mix))),
            "body_classes": tuple(sorted(classes(body_node))),
            "all_ids": tuple(self.captured_ids),
            "silent_stickers": self.silent_stickers,
            "silent_cards": self.silent_cards,
            "all_controls": controls,
            "all_blocks": tuple(tuple(b) for b in blocks),
            "last_labels": tuple(s for _, s in observed),
            "semantic_names": (
                accessible_name(mix),
                accessible_name(body_node),
            ),
            "element_count": len(elements),
            "image_count": image_count,
            "gray_tip": False,
        }

    def preview_matches(self, name, blocks):
        self._qq042_preview_diagnostic = "unconfirmed"
        if self._preview_matches_042_original(name, blocks):
            self._qq042_preview_diagnostic = "preview_exact"
            return True
        try:
            first = self._qq042_preview_evidence(name, blocks)
            if first is not None and self._qq042_accept_evidence(first):
                time.sleep(0.65)
                self.refresh()
                if self.title() != name or not self.selected(name):
                    return False
                if self.anchor() != first.get("anchor"):
                    return False
                again = self.blocks()
                second = self._qq042_preview_evidence(name, again)
                if (second is not None and first == second
                        and self._qq042_accept_evidence(second)
                        and self.title() == name and self.selected(name)
                        and self.anchor() == first.get("anchor")):
                    if first["gray_tip"]:
                        self._qq042_preview_diagnostic = "system_identity_only"
                    elif first["image_count"] and self._qq042_card_fallback(first):
                        self._qq042_preview_diagnostic = "image_count_verified"
                    elif self._qq042_card_fallback(first):
                        self._qq042_preview_diagnostic = "card_identity_only"
                    else:
                        self._qq042_preview_diagnostic = "preview_structured"
                    return True
        except Refused:
            raise
        except Exception:
            self._qq042_preview_diagnostic = "observation_error"
        # A stable pane alone cannot disprove a stale body or a mismatched preview.
        return False

    def items(self):
        sidebar = self.get(SIDE)
        count = sidebar.accChildCount
        if not 1 <= count <= 500:
            raise Refused("sidebar_unavailable")
        result = {}
        for i in range(1, count + 1):
            if (i - 1) % 8 == 0:
                self.check_health()
            try:
                name = at(sidebar, (i, *ROW_NAME)).accName(0)
            except Exception:
                continue
            if name and name.strip():
                result[i] = name
        return result

    def sidebar_snapshot(self):
        """Read title, selected state and pin together from each rendered row, never the body."""
        side = self.get(SIDE)
        count = side.accChildCount
        if not 1 <= count <= 500:
            raise Refused("sidebar_unavailable")
        items, pins, selected = {}, [], None
        for index in range(1, count + 1):
            if (index - 1) % 8 == 0:
                self.check_health()
            row = at(side, (index,))
            tokens = attributes(row).get("class", "").split()
            name = at(row, ROW_NAME).accName(0)
            if not name or not name.strip():
                raise Refused("sidebar_moved")
            items[index] = name
            if "recent-contact-item--top" in tokens:
                pins.append(index)
            if "recent-contact-item--selected" in tokens:
                if selected is not None:
                    raise Refused("sidebar_moved")
                selected = name
        if side.accChildCount != count:
            raise Refused("sidebar_moved")
        return items, selected, tuple(pins)

    def viewport(self):
        """MSAA keeps stale screen coordinates even on an iconic or cloaked window."""
        state = self.check_health()
        if state not in ("foreground", "background"):
            raise Refused("restore_required")
        if unsupported_cloak(self.handle):
            raise Refused("qq_requires_current_desktop")
        rect = wt.RECT()
        x, y, w, h = self.root.accLocation(0)
        if (not u.GetWindowRect(self.handle, ct.byref(rect)) or min(w, h) <= 0
                or max(abs(a - b) for a, b in zip((x, y, x+w, y+h),
                       (rect.left, rect.top, rect.right, rect.bottom))) > 4):
            raise Refused("geometry_unavailable")
        left, top, width, height = self.get(SIDE[:-1]).accLocation(0)
        if (min(width, height) <= 0 or left < x - 2 or top < y - 2
                or left + width > x + w + 2 or top + height > y + h + 2):
            raise Refused("geometry_unavailable")
        return left, top, left + width, top + height

    @staticmethod
    def row_center(row, box):
        x, y, w, h = row.accLocation(0)
        left, top, right, bottom = box
        if (min(w, h) <= 0 or row.accState(0) & 0x18001 or x < left - 2 or x + w > right + 2
                or not top <= y + h // 2 < bottom):
            return None
        # At half-row offsets the nominal centre can be the viewport's
        # border. Probe the interior of the visible part of that row.
        return x + w // 2, (max(top, y) + min(bottom, y+h)) // 2

    def visible_rows(self, snapshot):
        items, _, _ = snapshot
        if self.check_health() not in ("foreground", "background") or unsupported_cloak(self.handle):
            return ()
        box = self.viewport()
        side = self.get(SIDE)
        visible = []
        for index, title in items.items():
            row = at(side, (index,))
            if self.row_center(row, box) is not None:
                if at(row, ROW_NAME).accName(0) != title:
                    raise Refused("sidebar_moved")
                visible.append(index)
        if self.viewport() != box or side.accChildCount != len(items):
            raise Refused("sidebar_moved")
        return tuple(visible)

    def sidebar_gap(self, snapshot, visible):
        """A virtual first row below the top of the viewport is not a start marker."""
        if not visible or visible[0] != min(snapshot[0]):
            return False
        box = self.viewport()
        row = self.get(SIDE + (visible[0],))
        _, y, _, h = row.accLocation(0)
        if h <= 0 or self.row_center(row, box) is None:
            raise Refused("sidebar_moved")
        return y - box[1] >= max(4, h // 2)

    def verify_hit(self, row, box, original):
        """Resolve the hit inside QQ's own accessible tree, without touching the cursor."""
        from accessibility import acc
        point = self.row_center(row, box)
        if not point:
            raise Refused("row_offscreen")
        try:
            hit = row.accHitTest(*point)
            for _ in range(12):
                if identity(hit) == original:
                    if self.row_center(row, box) == point and self.viewport() == box:
                        return
                    break
                if "recent-contact-item" in attributes(hit).get("class", "").split():
                    break
                hit = hit.accParent.QueryInterface(acc.IAccessible)
        except Refused:
            raise
        except Exception:
            pass
        raise Refused("sidebar_layout_unconfirmed")

    def sidebar_barrier(self, state):
        """Drain one pending Chromium action on an already in-view, non-scrollable frame."""
        from accessibility import ia2
        box = self.viewport()
        frame = self.get(SIDE[:-1])
        location = frame.accLocation(0)
        if self.check_health(force=True) != state:
            raise Refused("window_changed")
        ia2(frame).scrollTo(6)  # IA2_SCROLL_TYPE_ANYWHERE, never a second click
        time.sleep(.35)
        if (self.check_health(force=True) != state or self.viewport() != box
                or self.get(SIDE[:-1]).accLocation(0) != location):
            raise Refused("window_changed")

    def pane_rows(self):
        rows = self.get(CHAT)
        n = rows.accChildCount
        if not 1 <= n <= 1000:
            raise Refused("pane_unconfirmed")
        ids = tuple(identity(at(rows, (i,))) for i in range(1, n + 1))
        if len(set(ids)) != n:
            raise Refused("pane_unconfirmed")
        return ids

    def step_sidebar(self, snapshot, direction, state):
        """Request one IA2 edge alignment, never send a wheel event or change focus."""
        items, _, pins = snapshot
        if len(items) < 5 or state != self.scroll_state:
            raise Refused("scroll_unavailable")
        visible = self.visible_rows(snapshot)
        if len(visible) < 4:
            raise Refused("scroll_unavailable")
        # Chromium can silently ignore an alignment request for a row that
        # is already visible. Bring the closest out-of-view row into view.
        # This is a scroll only. Clicks still require an in-viewport hit.
        from accessibility import ia2
        forward = direction == "next"
        border = visible[-1] if forward else visible[0]
        index = border + (1 if forward else -1)
        if index not in items:
            if border != (max(items) if forward else min(items)):
                raise Refused("sidebar_moved")
            index = border
        edge = self.get(SIDE + (border,))
        frame = self.viewport()
        self.verify_hit(edge, frame, identity(edge))
        row = self.get(SIDE + (index,))
        row_id = identity(row)
        tokens = attributes(row).get("class", "").split()
        if (at(row, ROW_NAME).accName(0) != items[index] or row.accRole(0) != 20
                or ("recent-contact-item--top" in tokens) != (index in pins)):
            raise Refused("sidebar_moved")
        x, y, width, height = row.accLocation(0)
        ex, ey, ew, eh = edge.accLocation(0)
        if (min(width, height) <= 0 or (x, width) != (ex, ew)
                or (index != border and abs((y-ey-eh) if forward else (ey-y-height)) > 2)
                or self.sidebar_snapshot() != snapshot or self.viewport() != frame
                or identity(self.get(SIDE + (index,))) != row_id):
            raise Refused("sidebar_moved")
        if self.check_health(force=True) != state:
            raise Refused("window_changed")
        ia2(row).scrollTo(6)
        time.sleep(.85)
        self.sidebar_barrier(state)

    def action(self, index, name, *, pinned=False):
        row = self.get(SIDE + (index,))
        original = identity(row)
        state = self.check_health()
        if state == "minimized":
            raise Refused("restore_required")
        box = self.viewport()
        self.verify_hit(row, box, original)

        def invoke():
            if self.check_health(force=True) != state or state == "hidden":
                raise Refused("window_changed")
            candidate = self.get(SIDE + (index,))
            if (identity(candidate) != original or candidate.accRole(0) != 20
                    or at(candidate, ROW_NAME).accName(0) != name):
                raise Refused("sidebar_moved")
            if pinned and "recent-contact-item--top" not in attributes(candidate).get("class", "").split():
                raise Refused("not_pinned")
            if candidate.accDefaultAction(0) not in ("点击", "单击", "click", "Click"):
                raise Refused("unexpected_action")
            self.verify_hit(candidate, box, original)
            if self.check_health(force=True) != state:
                raise Refused("window_changed")
            return candidate.accDoDefaultAction(0)
        return invoke

    def rendered_ids(self):
        # Obtain identities without ever requesting text in the previous pane.
        ids = tuple(identity(n) for n in text_elements(self.get(CHAT), [12000]))
        if not ids or len(ids) != len(set(ids)):
            raise Refused("pane_unconfirmed")
        return frozenset(ids)

    def blocks(self):
        pane = self.get(CHAT)
        count, budget, result = pane.accChildCount, [12000], []
        captured, controls, stickers, cards = [], [], [], []
        timestamps = []
        if not 1 <= count <= 1000:
            raise Refused("no_text" if count == 0 else "tree_limit")
        for i in range(1, count + 1):
            if (i - 1) % 4 == 0:
                self.check_health()
            row = at(pane, (i,))
            key = self.message_id(row)
            texts = []
            stamps = []
            def inspect(node, parent, depth):
                # Only QQ's structural time label is evidence of a message
                # date. A date quoted inside a text, file or reply is not.
                if (depth in (2, 3) and "message__timestamp" in attributes(node).get("class", "").split()
                        and "message" in attributes(parent).get("class", "").split()):
                    labels = list(text_nodes(node, [32]))
                    if len(labels) == 1:
                        stamps.append(identity(labels[0][0]))
                    else:
                        stamps.extend([None, None])
                return _row_decoration(node, parent, depth)
            start = len(controls)
            for node, name in text_nodes(row, budget, omit=inspect):
                controls.append(identity(node))
                texts.append(name)
            if texts:
                captured.append(key)
                result.append(texts)
                stamps_here = controls[start:]
                timestamps.append(stamps_here.index(stamps[0]) if len(stamps) == 1
                                  and stamps_here.count(stamps[0]) == 1 else None)
            elif i < count and self._silent_sticker(row):
                stickers.append(key)
            elif i < count and self._silent_card(row):
                cards.append(key)
        self.captured_ids = tuple(captured)
        self.timestamp_indices = tuple(timestamps)
        self.silent_stickers = tuple(stickers)
        self.silent_cards = tuple(cards)
        self.rendered_controls = tuple(controls)
        return result

    def minimize(self):
        if self.check_health(force=True) not in ("background", "hidden"):
            raise Refused("window_changed")
        if not u.ShowWindowAsync(self.handle, 7):  # SW_SHOWMINNOACTIVE
            raise Refused("minimize_unconfirmed")

    def at_bottom(self):
        pane = self.get(CHAT)
        _, y, width, height = pane.accLocation(0)
        frame = self.get(CHAT[:-1])
        _, top, frame_width, size = frame.accLocation(0)
        if min(width, height, frame_width, size) <= 0:
            raise Refused("geometry_unavailable")
        if y <= top + 4 and top < y + height <= top + size + 4:
            return True
        # On an occluded QQ NT window Chromium occasionally reports every
        # message one viewport too high. Only recognize this exact offset
        # with an independently verified scrollbar track and final row.
        if (self.scroll_state != "background" or height <= size or abs(y + height - top) > 2
                or not pane.accState(0) & 0x10000 or not 1 <= pane.accChildCount <= 1000):
            return False
        area = self.get(CHAT[:-2])
        if (area.accChildCount != 2 or "ml-area" not in attributes(area).get("class", "").split()
                or "q-scroll-view" not in attributes(frame).get("class", "").split()):
            return False
        track = at(area, (2,))
        if (track.accChildCount != 1 or "v-scrollbar-track" not in attributes(track).get("class", "").split()):
            return False
        thumb = at(track, (1,))
        if ("v-scrollbar-thumb" not in attributes(thumb).get("class", "").split()
                or thumb.accState(0) & 0x18001):
            return False
        _, ty, tw, th = track.accLocation(0)
        _, sy, sw, sh = thumb.accLocation(0)
        last = at(pane, (pane.accChildCount,))
        _, ly, lw, lh = last.accLocation(0)
        self.message_id(last)
        return (min(tw, th, sw, sh, lw, lh) > 0 and abs(ty-top) <= 2 and abs(th-size) <= 2
                and 0 < sh < th and sy >= ty and abs(sy + sh - ty - th) <= 2
                and abs(ly + lh - y - height) <= 2)

    def scroll_position(self):
        pane = self.get(CHAT)
        count = pane.accChildCount
        if not 1 <= count <= 1000:
            raise Refused("pane_unconfirmed")
        last = at(pane, (count,))
        _, top, width, height = last.accLocation(0)
        if min(width, height) <= 0:
            raise Refused("geometry_unavailable")
        return self.message_id(last), top, height

    def scroll(self, bottom):
        pane = self.get(CHAT)
        count = pane.accChildCount
        if not 1 <= count <= 1000:
            raise Refused("no_text")
        row = at(pane, (count if bottom else 1,))
        if self.check_health(force=True) != self.scroll_state:
            raise Refused("foreground_required")
        if unsupported_cloak(self.handle):
            raise Refused("qq_requires_current_desktop")
        scroll(row, bottom)
        self.sidebar_barrier(self.scroll_state)


def unsupported_cloak(handle):
    flag = wt.DWORD()
    if ct.windll.dwmapi.DwmGetWindowAttribute(handle, 14, ct.byref(flag), ct.sizeof(flag)):
        raise Refused("window_unavailable")
    # A cloaked Chromium window can expose stale geometry and defer an action
    # until the user returns to that desktop. Passive reads may still work.
    return flag.value != 0


def find_window(expected=None):
    # Allow one quiet reacquisition of an empty tree. Never retry a blocked window.
    for delay in (0, .8):
        if delay:
            time.sleep(delay)
        windows = candidates()
        matches = []
        for hwnd, pid in windows:
            with reserve_window(hwnd):
                try:
                    view = QQ(hwnd, pid)
                    if 1 <= view.get(SIDE).accChildCount <= 500:
                        matches.append(view)
                except Refused as exc:
                    if str(exc) != "window_changed":
                        raise
                except Exception:
                    continue
        if matches:
            return select_open_window(matches, expected)
    raise Refused("sidebar_unavailable")


def run(args):
    try:
        with reserve_window("QQ.Adapter"):
            # Capture before discovery. Reject a foreground handover during a
            # scheduled action, including between successive history pages.
            background = args.require_state == "background"
            tick = input_tick(u) if args.require_state == "foreground" or (args.sidebar_step and not background) else None
            view = find_window(args.expect if args.command == "read" else None)
            with reserve_window(view.hwnd):
                view.input_before = tick
                view.scroll_state = "background" if background else "foreground"
                before = stable_state(view.state)
                if args.require_state is not None and before != args.require_state:
                    raise Refused("window_changed")
                if view.check_health(force=True) != before:
                    raise Refused("window_changed")
                if args.command == "status":
                    result = dict(ok=True, source="qq_msaa", window_before=before,
                                  window_after=view.state(), header_detected=bool(view.title()),
                                  requires_restore=False, temporarily_restored=False)
                else:
                    session = Session(view, background_opt_in=background)
                    if session.before != before:
                        raise Refused("window_changed")
                    result = session.run(args.command, args.name, args.pages, args.expect,
                                         pinned=args.pinned, sidebar_step=args.sidebar_step,
                                         from_chat=getattr(args, "from_chat", None))
                # Keep click diagnostics but discard all payload on a late stall.
                if result.get("code") != "qq_unresponsive":
                    try:
                        # Let Chromium drain its AX event queue before the final check.
                        if (result.get("captures") or result.get("click_attempted") or result.get("scrolls")):
                            time.sleep(.4)
                        after = view.check_health(force=True)
                        if result["ok"] and after != result["window_after"]:
                            raise Refused("window_changed")
                    except Refused as exc:
                        result.update(ok=False, error=str(exc), code=str(exc))
                if not result["ok"]:
                    from bridge_contract import failure
                    return failure(result)
                return result
    except Refused as exc:
        code = str(exc)
    except ValueError as exc:
        code = "window_busy" if "Another ChatBridge" in str(exc) else "accessibility_unavailable"
    except Exception:
        code = "accessibility_unavailable"
    return dict(ok=False, error=code, code=code, source="qq_msaa",
                temporarily_restored=False, clicked=False, click_attempted=False)


if __name__ == "__main__":
    from chat import main
    sys.exit(main(["qq", *sys.argv[1:]]))
