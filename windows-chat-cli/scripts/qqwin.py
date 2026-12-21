"""QQ Windows adapter. Only group headers with a member count are eligible."""
from ctypes import wintypes as wt
import ctypes as ct
import re
import subprocess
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

BASE = (1, 1, 1, 1, 1, 1, 2, 1, 2, 5)
SIDE = BASE + (1, 1, 3, 1)
CHAT = BASE + (2, 2, 1, 3, 1, 1)
HEADER = BASE + (2, 1, 2)
ROW_NAME = (1, 2, 1)
GROUP_SIZE = re.compile(r"\s*(?:\(\s*\d+\s*\)|（\s*\d+\s*）)\s*")


def candidates():
    ids = set(map(int, subprocess.check_output([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        "Get-Process QQ -ErrorAction SilentlyContinue | ForEach-Object {$_.Id}; exit 0"
    ], timeout=8, creationflags=subprocess.CREATE_NO_WINDOW).split()))
    if not ids:
        raise Refused("qq_not_running")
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
        self.refresh()

    def focus(self):
        return u.GetForegroundWindow()

    def state(self):
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(self.handle, ct.byref(pid))
        if (pid.value != self.pid or class_name(u, self.handle) != "Chrome_WidgetWin_1"
                or u.IsHungAppWindow(self.handle) or not u.IsWindowEnabled(self.handle)):
            return "unavailable"
        if not u.IsWindowVisible(self.handle):
            return "hidden"
        if u.IsIconic(self.handle):
            return "minimized"
        return "foreground" if self.focus() == self.hwnd else "background"

    def refresh(self):
        if self.state() == "unavailable":
            raise Refused("window_changed")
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
            ids = tuple(self.message_id(at(pane, (i,))) for i in range(1, n + 1))
            if len(set(ids)) != n:
                return None
            return identity(pane), ids
        except Exception:
            return None

    def selected_name(self):
        sidebar = self.get(SIDE)
        count = sidebar.accChildCount
        if not 1 <= count <= 500:
            raise Refused("sidebar_unavailable")
        selected = []
        for i in range(1, count + 1):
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

        preview = labels(field(info, "summary-main"))
        card_time = labels(field(info, "secondary-info"))
        if not preview or not blocks or not self.captured_ids:
            return False

        pane = self.get(CHAT)
        last = at(pane, (pane.accChildCount,))
        if self.message_id(last) != self.captured_ids[-1] or labels(last) != blocks[-1]:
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

        preview = labels(field(info, "summary-main"))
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

        observed = list(text_nodes(last, [128]))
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
            "content": tuple(content),
            "body": tuple(body),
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
            try:
                name = at(sidebar, (i, *ROW_NAME)).accName(0)
            except Exception:
                continue
            if name and name.strip():
                result[i] = name
        return result

    def action(self, index, name):
        row = self.get(SIDE + (index,))
        original = identity(row)

        def invoke():
            candidate = self.get(SIDE + (index,))
            if (identity(candidate) != original or candidate.accRole(0) != 20
                    or at(candidate, ROW_NAME).accName(0) != name):
                raise Refused("sidebar_moved")
            if candidate.accDefaultAction(0) not in ("点击", "单击", "click", "Click"):
                raise Refused("unexpected_action")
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
        captured, controls = [], []
        if not 1 <= count <= 1000:
            raise Refused("no_text" if count == 0 else "tree_limit")
        for i in range(1, count + 1):
            row = at(pane, (i,))
            key = self.message_id(row)
            texts = []
            for node, name in text_nodes(row, budget):
                controls.append(identity(node))
                texts.append(name)
            if texts:
                captured.append(key)
                result.append(texts)
        self.captured_ids = tuple(captured)
        self.rendered_controls = tuple(controls)
        return result

    def minimize(self):
        if self.state() not in ("background", "hidden"):
            raise Refused("window_changed")
        u.ShowWindow(self.handle, 7)  # SW_SHOWMINNOACTIVE

    def at_bottom(self):
        _, y, width, height = self.get(CHAT).accLocation(0)
        _, top, frame_width, size = self.get(CHAT[:-1]).accLocation(0)
        if min(width, height, frame_width, size) <= 0:
            raise Refused("geometry_unavailable")
        return y <= top + 4 and top < y + height <= top + size + 4

    def scroll(self, bottom):
        pane = self.get(CHAT)
        count = pane.accChildCount
        if not 1 <= count <= 1000:
            raise Refused("no_text")
        row = at(pane, (count if bottom else 1,))
        if self.state() != "foreground":
            raise Refused("foreground_required")
        scroll(row, bottom)


def find_window(expected=None):
    windows = candidates()
    for attempt in range(2):
        matches = []
        for hwnd, pid in windows:
            with reserve_window(hwnd):
                try:
                    view = QQ(hwnd, pid)
                    if view.get(SIDE).accChildCount:
                        matches.append(view)
                except Exception:
                    continue
        if matches:
            return select_open_window(matches, expected)
        if not attempt and windows:
            time.sleep(.35)
    raise Refused("sidebar_unavailable")


def run(args):
    try:
        view = find_window(args.expect if args.command == "read" else None)
        with reserve_window(view.hwnd):
            if args.command == "status":
                before = view.state()
                header = bool(view.title())
                return dict(ok=True, source="qq_msaa", window_before=before, window_after=view.state(),
                            header_detected=header, requires_restore=False, temporarily_restored=False)
            return Session(view).run(args.command, args.name, args.pages, args.expect)
    except Refused as exc:
        code = str(exc)
    except ValueError as exc:
        code = "window_busy" if "Another ChatBridge" in str(exc) else "accessibility_unavailable"
    except Exception:
        code = "accessibility_unavailable"
    return dict(ok=False, error=code, code=code, source="qq_msaa",
                temporarily_restored=False, clicked=False, click_attempted=False)


if __name__ == "__main__":
    from bridge_contract import desktop_main
    sys.exit(desktop_main("qq", run))
