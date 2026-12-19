"""Read the Feishu feed and chat by UI Automation roles, even in the tray."""
import ctypes as ct
from ctypes import wintypes as wt
import subprocess
import time

from wechat_restore import class_name, reserve_window
from qq_session import merge_older, Refused


class FeishuError(Exception):
    """Stable error codes only. Never include UI text in failure messages."""


def windows(u):
    ids = set(map(int, subprocess.check_output([
        "powershell.exe", "-NoProfile", "-Command",
        "Get-Process Feishu -ErrorAction SilentlyContinue | ForEach-Object {$_.Id};exit 0"
    ], timeout=8, creationflags=subprocess.CREATE_NO_WINDOW).split()))
    if not ids:
        raise FeishuError("feishu_not_running")
    u.GetForegroundWindow.restype = u.GetWindow.restype = wt.HWND
    result = []

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        pid, handle = wt.DWORD(), wt.HWND(hwnd)
        u.GetWindowThreadProcessId(handle, ct.byref(pid))
        if (pid.value in ids and not u.GetWindow(handle, 4)
                and class_name(u, handle) == "Chrome_WidgetWin_1"):
            result.append((hwnd, pid.value))
        return True

    if not u.EnumWindows(visit, 0):
        raise FeishuError("window_enumeration_failed")
    return result


def state(u, hwnd, pid):
    owner, handle = wt.DWORD(), wt.HWND(hwnd)
    u.GetWindowThreadProcessId(handle, ct.byref(owner))
    if (owner.value != pid or class_name(u, handle) != "Chrome_WidgetWin_1"
            or u.GetWindow(handle, 4) or u.IsHungAppWindow(handle)):
        raise FeishuError("window_changed")
    if not u.IsWindowVisible(handle):
        return "hidden"
    if u.IsIconic(handle):
        return "minimized"
    return "foreground" if u.GetForegroundWindow() == hwnd else "background"


def unique(items, name):
    hits = [idx for idx, value in items.items() if value == name]
    if len(hits) != 1:
        raise FeishuError("ambiguous_title" if hits else "title_not_visible")
    return hits[0]


def prepend(older, known):
    try:
        return merge_older(older, known)[0]
    except Refused:
        return []


def confirm_render(view, nodes, previous):
    """Reject controls reused across chats, including a partial old conversation."""
    current = tuple(view.control_ids(nodes))
    if (not current or len(current) != len(nodes) or any(not item for item in current)
            or len(set(current)) != len(current) or previous.intersection(current)):
        raise FeishuError("content_unconfirmed")
    return current


def read_view(view, args):
    """Common postconditions for UIA and older MSAA clients."""
    if args.command == "status":
        return dict(header_detected=bool(view.title()), requires_restore=False)
    if args.command == "list":
        current = view.title()
        return dict(current=current if list(view.items.values()).count(current) == 1 else None,
                    items=view.items)
    expected = getattr(args, "expect", None)
    if expected and args.name:
        raise FeishuError("invalid_target")
    switched = bool(args.name and view.open_target(args.name))
    title = view.title()
    if not title:
        raise FeishuError("title_unavailable")
    if (expected or args.name) and title != (expected or args.name):
        raise FeishuError("title_mismatch")
    unique(view.items, title)
    previous = view.previous_controls if switched else frozenset()
    view.captures = 1
    nodes, rows = view.page(title)
    unique(view.items, title)
    # A user or a different agent can switch just before this request.
    # Require two stable observations even if we didn't initiate the switch.
    controls = confirm_render(view, nodes, previous)
    time.sleep(.65)
    view.refresh()
    unique(view.items, title)
    view.captures += 1
    nodes, check = view.page(title)
    if rows != check or controls != confirm_render(view, nodes, previous):
        raise FeishuError("pane_changed")
    unique(view.items, title)
    if args.command == "switch":
        return dict(title=title, switched=switched, verified=True)
    if args.command == "check":
        return dict(count=len(view.items), parts=len(rows), minimized=view.before == "minimized")
    result = dict(title=title, parts=rows, added=[])
    if args.command not in ("history", "latest"):
        return result
    latest = args.command == "latest"
    result.update(initial_count=len(rows), stop="page_limit", pages_read=1, position_restored=None)
    for _ in range(1 if latest else args.pages):
        view.guard()
        if view.title() != title:
            raise FeishuError("chat_changed")
        unique(view.items, title)
        view.scroll(nodes[-1 if latest else 0], latest)
        view.refresh()
        view.captures += 1
        nodes, new = view.page(title)
        confirm_render(view, nodes, previous)
        unique(view.items, title)
        if latest:
            # ScrollIntoView only certifies a request on the last loaded item.
            return dict(title=title, parts=new, added=[], bottom_verified=False, scrolls=1)
        try:
            more, reason = merge_older(new, result["parts"])
        except Refused as exc:
            raise FeishuError(str(exc)) from None
        result["pages_read"] += 1
        result["added"].append(len(more))
        if reason:
            result["stop"] = reason
            break
        result["parts"] = more + result["parts"]
    result["scrolls"] = len(result["added"])
    return result


class Feed:
    """Use only named feed cards and the chatMessages pane. Exclude the editor."""

    def __init__(self, api, module, u, hwnd, pid):
        self.api, self.module, self.u = api, module, u
        self.hwnd, self.pid = hwnd, pid
        self.before = state(u, hwnd, pid)
        self.cache = api.CreateCacheRequest()
        for prop in (30002, 30005, 30012):  # ProcessId, Name, ClassName
            self.cache.AddProperty(prop)
        self.groups = api.CreatePropertyCondition(30003, 50026)
        self.texts = api.CreatePropertyCondition(30003, 50020)
        self.refresh()

    def guard(self):
        if state(self.u, self.hwnd, self.pid) != self.before:
            raise FeishuError("window_state_changed")

    def children(self, root, condition):
        result = root.FindAllBuildCache(4, condition, self.cache)
        if not 0 <= result.Length <= 12000:
            raise FeishuError("tree_limit")
        for i in range(result.Length):
            item = result.GetElement(i)
            if item.CachedProcessId == self.pid:
                yield item

    def text_nodes(self, root):
        return [n for n in self.children(root, self.texts) if (n.CachedName or "").strip()]

    def refresh(self):
        self.guard()
        root = self.api.ElementFromHandle(self.hwnd)
        if root.CurrentProcessId != self.pid:
            raise FeishuError("wrong_window")
        self.cards, self.items, self.headers, self.panes = {}, {}, [], []
        for item in self.children(root, self.groups):
            tags = (item.CachedClassName or "").split()
            if "a11y_feed_card_item" in tags:
                # Never use preview text to guess the title.
                first = next(self.children(item, self.texts), None)
                if first and (first.CachedName or "").strip():
                    i = len(self.cards) + 1
                    self.items[i], self.cards[i] = first.CachedName, item
            elif "chatWindow_chatName" in tags:
                self.headers.append(item)
            elif "chatMessages" in tags:
                self.panes.append(item)
        self.guard()

    def title(self):
        if len(self.headers) == 1:
            names = self.text_nodes(self.headers[0])
            if len(names) == 1 and names[0].CachedName in self.items.values():
                return names[0].CachedName
        return None

    @staticmethod
    def control_ids(nodes):
        return tuple(tuple(n.GetRuntimeId()) for n in nodes)

    def prior_controls(self):
        if len(self.panes) > 1:
            raise FeishuError("pane_unconfirmed")
        if not self.panes:
            return frozenset()
        # FindAll without the name cache. Never retrieve previous chat text.
        elements = self.panes[0].FindAll(4, self.texts)
        if not 0 <= elements.Length <= 12000:
            raise FeishuError("tree_limit")
        ids = self.control_ids(elements.GetElement(i) for i in range(elements.Length))
        if not all(ids) or len(set(ids)) != len(ids):
            raise FeishuError("pane_unconfirmed")
        return frozenset(ids)

    def open_target(self, name):
        index = unique(self.items, name)
        old = self.title()
        if old == name:
            return False
        # Feishu can foreground itself when a hidden card is invoked.
        if self.before in ("hidden", "minimized"):
            raise FeishuError("open_target_in_feishu_first")
        original = tuple(self.cards[index].GetRuntimeId())
        previous = tuple(self.panes[0].GetRuntimeId()) if len(self.panes) == 1 else None
        self.previous_controls = self.prior_controls()
        self.refresh()
        node = self.cards[unique(self.items, name)]
        if (not original or tuple(node.GetRuntimeId()) != original or not node.CurrentIsEnabled
                or self.title() != old or len(self.panes) > 1
                or (tuple(self.panes[0].GetRuntimeId()) if self.panes else None) != previous):
            raise FeishuError("sidebar_moved")
        self.guard()
        action = node.GetCurrentPattern(10000)
        if not action:
            raise FeishuError("invoke_unavailable")
        invoke = action.QueryInterface(self.module.IUIAutomationInvokePattern)
        self.guard()
        self.click_attempted = True
        invoke.Invoke()
        self.clicked = True
        time.sleep(1.5)
        self.refresh()
        if self.title() != name:
            raise FeishuError("switch_title_mismatch")
        if len(self.panes) != 1 or tuple(self.panes[0].GetRuntimeId()) == previous:
            raise FeishuError("switch_unconfirmed")
        return True

    def page(self, title):
        if not title or title != self.title() or len(self.panes) != 1:
            raise FeishuError("chat_unconfirmed")
        pane = self.panes[0]
        anchor = tuple(pane.GetRuntimeId())
        if not anchor:
            raise FeishuError("pane_unconfirmed")
        nodes = self.text_nodes(pane)
        if not nodes:
            raise FeishuError("no_visible_text")
        self.refresh()
        if (len(self.panes) != 1 or tuple(self.panes[0].GetRuntimeId()) != anchor
                or title != self.title()):
            raise FeishuError("chat_changed")
        return nodes, [n.CachedName for n in nodes]

    def scroll(self, node, latest):
        pattern = node.GetCurrentPattern(10017)
        if not pattern:
            raise FeishuError("scroll_unavailable")
        self.guard()
        pattern.QueryInterface(self.module.IUIAutomationScrollItemPattern).ScrollIntoView()
        time.sleep(1)

    def read(self, args):
        return read_view(self, args)


def run(api, module, u, args):
    # Match the application-specific feed, never a notification or a login window.
    matches = []
    for hwnd, pid in windows(u):
        view = Feed(api, module, u, hwnd, pid)
        if view.items:
            matches.append(view)
    if not matches:
        return None  # an older visible build may expose only the MSAA layout
    if len(matches) != 1:
        raise FeishuError("multiple_feishu_windows")
    return transaction(matches[0], args, u, "feishu_uia")


def transaction(view, args, u, source):
    """Report a possibly delivered action even when the subsequent UIA call fails."""
    with reserve_window(view.hwnd):
        view.click_attempted = view.clicked = False
        view.captures = 0
        after = "unavailable"
        try:
            view.refresh()
            if not view.items:
                raise FeishuError("sidebar_unavailable")
            result = read_view(view, args)
        except FeishuError as exc:
            result = dict(ok=False, error=str(exc))
        except Exception:
            result = dict(ok=False, error="click_unconfirmed" if view.click_attempted
                          else "accessibility_unavailable")
        try:
            after = state(u, view.hwnd, view.pid)
        except Exception:
            pass
        if after != view.before:
            result = dict(ok=False, error="window_state_changed")
        return dict(source=source, window_before=view.before, window_after=after,
                    temporarily_restored=False, click_attempted=view.click_attempted,
                    clicked=view.clicked, captures=view.captures, **result)
