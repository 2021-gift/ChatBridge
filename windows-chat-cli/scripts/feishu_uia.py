"""Read the Feishu feed and chat by UI Automation roles, even in the tray."""
import ctypes as ct
from ctypes import wintypes as wt
import subprocess
import time

from wechat_restore import class_name, reserve_window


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
    overlap = next((n for n in range(min(len(older), len(known)), 1, -1)
                    if older[-n:] == known[:n]), 0)
    return older[:-overlap] if overlap else []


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

    def open_target(self, name):
        index = unique(self.items, name)
        if self.title() == name:
            return
        # Feishu can foreground itself when a hidden card is invoked.
        if self.before in ("hidden", "minimized"):
            raise FeishuError("open_target_in_feishu_first")
        original = tuple(self.cards[index].GetRuntimeId())
        self.refresh()
        node = self.cards[unique(self.items, name)]
        if tuple(node.GetRuntimeId()) != original or not node.CurrentIsEnabled:
            raise FeishuError("sidebar_moved")
        self.guard()
        action = node.GetCurrentPattern(10000)
        if not action:
            raise FeishuError("invoke_unavailable")
        action.QueryInterface(self.module.IUIAutomationInvokePattern).Invoke()
        time.sleep(1.5)
        self.refresh()
        if self.title() != name:
            raise FeishuError("switch_title_mismatch")

    def page(self, title):
        if not title or title != self.title() or len(self.panes) != 1:
            raise FeishuError("chat_unconfirmed")
        pane = self.panes[0]
        anchor = tuple(pane.GetRuntimeId())
        nodes = self.text_nodes(pane)
        if not nodes:
            raise FeishuError("no_visible_text")
        self.refresh()
        if (len(self.panes) != 1 or tuple(self.panes[0].GetRuntimeId()) != anchor
                or title != self.title()):
            raise FeishuError("chat_changed")
        return nodes, [n.CachedName for n in nodes]

    def read(self, args):
        if args.command == "list":
            return dict(current=self.title(), items=self.items)
        if args.name:
            self.open_target(args.name)
        title = self.title()
        nodes, rows = self.page(title)
        if args.command == "check":
            return dict(count=len(self.items), parts=len(rows), minimized=self.before == "minimized")
        added = []
        if args.command in ("history", "latest"):
            latest = args.command == "latest"
            for _ in range(args.pages):
                self.guard()
                pattern = nodes[-1 if latest else 0].GetCurrentPattern(10017)
                if not pattern:
                    raise FeishuError("scroll_unavailable")
                pattern.QueryInterface(self.module.IUIAutomationScrollItemPattern).ScrollIntoView()
                time.sleep(1)
                self.refresh()
                nodes, new = self.page(title)
                if latest:
                    rows = new
                    break
                more = prepend(new, rows)
                if not more:
                    break
                rows = more + rows
                added.append(len(more))
        return dict(title=title, parts=rows, added=added)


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
    view = matches[0]
    with reserve_window(view.hwnd):
        view.refresh()
        if not view.items:
            raise FeishuError("sidebar_unavailable")
        result = view.read(args)
        after = state(u, view.hwnd, view.pid)
        if after != view.before:
            raise FeishuError("window_state_changed")
        return dict(source="feishu_uia", window_before=view.before,
                    window_after=after, temporarily_restored=False, **result)
