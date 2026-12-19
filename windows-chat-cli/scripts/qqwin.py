"""QQ Windows adapter. Only group headers with a member count are eligible."""
from ctypes import wintypes as wt
import ctypes as ct
import re
import subprocess
import sys
import time

from accessibility import at, attributes, identity, obj, scroll, text_elements, text_nodes, u
from qq_session import Refused, Session, preview_matches_row, unique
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


class QQ:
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

    def selected(self, name):
        sidebar = self.get(SIDE)
        count = sidebar.accChildCount
        if not 1 <= count <= 500:
            raise Refused("sidebar_unavailable")
        selected = []
        for i in range(1, count + 1):
            row = at(sidebar, (i,))
            if "recent-contact-item--selected" in attributes(row).get("class", "").split():
                selected.append(at(row, ROW_NAME).accName(0))
        return selected == [name]

    def preview_matches(self, name, blocks):
        """Validate the latest row against the selected card at the start of any read."""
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
        # Only trust the actual author slot. A role badge or a quoted name
        # elsewhere in the block must not satisfy the sender comparison.
        message = field(last, "message")
        if message is None:
            return False
        row_time = labels(field(message, "message__timestamp"))
        nested = field(message, "message")
        container = field(nested if nested is not None else message, "message-container")
        if container is None or len(card_time) > 1 or len(row_time) > 1:
            return False
        author = labels(field(container, "user-name"))
        content = labels(field(container, "message-content__wrapper"))
        if (not content or blocks[-1][-len(content):] != content
                or len(content) != len(preview) - int(len(preview) > 1)):
            return False
        if len(preview) > 1 and not author:
            return False
        return preview_matches_row(preview, [*author[:1], *content],
                                   card_time=next(iter(card_time), None),
                                   row_time=next(iter(row_time), None),
                                   author=next(iter(author), None))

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


def find_window():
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
        if len(matches) > 1:
            raise Refused("multiple_qq_windows")
        if matches:
            return matches[0]
        if not attempt and windows:
            time.sleep(.35)
    raise Refused("sidebar_unavailable")


def run(args):
    try:
        view = find_window()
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
