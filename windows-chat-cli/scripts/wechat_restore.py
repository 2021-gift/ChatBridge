"""Window selection and nonactivating restores for the three OCR clients."""
from contextlib import ExitStack, contextmanager
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
import re
import shutil
import subprocess
import sys
import time

from agentmouse_client import MouseError, connected, require_idle, server_path


# Only the tested desktop layouts are safe for coordinate-based actions.
LAYOUTS = {"wechat": (1342, 971), "wxwork": (2566, 1534), "dingtalk": (1829, 1440)}
CORPORATE = {"wxwork": ("WXWork", "WeWorkWindow"),
             "dingtalk": ("DingTalk", r"Qt\d+QWindowIcon")}
CLIENTS = {**CORPORATE, "wechat": ("Weixin", r"Qt\d+QWindowIcon")}


class Placement(ct.Structure):
    _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT),
                ("minimum", wt.POINT), ("maximum", wt.POINT), ("normal", wt.RECT)]


def supported_size(app, width, height):
    w, h = LAYOUTS[app]
    # The 150% DingTalk tray layout can lose six pixels at the right edge.
    # Its rightmost capture ends at x=1815. Keep the left anchors fixed.
    if app == "dingtalk":
        return w - 6 <= width < w + 6 and abs(height - h) < 6
    return abs(width - w) < 6 and abs(height - h) < 6


def select_main(app, windows, include_hidden):
    """Qt creates multiple top-level windows. A process's MainWindowHandle can be a helper."""
    candidates = []
    for row in windows:
        if not row["visible"] and not include_hidden:
            continue
        if not re.fullmatch(CLIENTS[app][1], row["class_name"]) or row["owner"]:
            continue
        if (supported_size(app, *row["size"]) or
                (row["iconic"] and supported_size(app, *row["normal"]))):
            candidates.append(row)
    if len(candidates) != 1:
        raise ValueError("Expected one matching main window at the supported size")
    target = candidates[0]
    return target["pid"], target["hwnd"]


def class_name(u, handle):
    name = ct.create_unicode_buffer(256)
    u.GetClassNameW(handle, name, len(name))
    return name.value


def find_main(u, app, include_hidden):
    exe, pattern = CLIENTS[app]
    ids = set(map(int, subprocess.check_output([
        "powershell.exe", "-NoProfile", "-Command",
        f"Get-Process {exe} -ErrorAction SilentlyContinue | ForEach-Object {{$_.Id}}; exit 0"
    ], timeout=8, creationflags=subprocess.CREATE_NO_WINDOW).split()))
    windows = []
    u.GetWindow.restype = wt.HWND

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        pid, handle = wt.DWORD(), wt.HWND(hwnd)
        u.GetWindowThreadProcessId(handle, ct.byref(pid))
        if pid.value not in ids:
            return True
        name = class_name(u, handle)
        if not re.fullmatch(pattern, name):
            return True
        rect, placement = wt.RECT(), Placement()
        placement.length = ct.sizeof(placement)
        if not u.GetWindowRect(handle, ct.byref(rect)) or not u.GetWindowPlacement(handle, ct.byref(placement)):
            return True
        normal = placement.normal
        windows.append(dict(pid=pid.value, hwnd=hwnd, class_name=name, owner=u.GetWindow(handle, 4),
                            visible=bool(u.IsWindowVisible(handle)), iconic=bool(u.IsIconic(handle)),
                            size=(rect.right - rect.left, rect.bottom - rect.top),
                            normal=(normal.right - normal.left, normal.bottom - normal.top)))
        return True

    if not u.EnumWindows(visit, 0):
        raise ValueError("Window enumeration failed")
    return select_main(app, windows, include_hidden)


@contextmanager
def reserve_window(hwnd):
    # Prevent two agents from interleaving wheel events or restores.
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    name = f"Local\\ChatBridge.WeChat.{hwnd}"
    ct.set_last_error(0)
    mutex = kernel.CreateMutexW(None, False, name)
    if not mutex:
        raise ValueError("Cannot reserve the chat window")
    busy = ct.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    try:
        if busy:
            raise ValueError("Another ChatBridge operation is using this window")
        yield
    finally:
        kernel.CloseHandle(mutex)


class WeChatWindow:
    def __init__(self, app="wechat", *, include_hidden=False):
        if os.name != "nt":
            raise ValueError("OCR requires an interactive Windows desktop")
        self.app = app
        self.u = ct.windll.user32
        self.u.SetProcessDPIAware()
        self.u.GetForegroundWindow.restype = wt.HWND
        self.pid, self.hwnd = find_main(self.u, app, include_hidden)
        self.h = wt.HWND(self.hwnd)
        if not self.identity() or (not include_hidden and not self.u.IsWindowVisible(self.h)):
            raise ValueError("Window unavailable")
        self.was_hidden = not self.u.IsWindowVisible(self.h)
        self.was_minimized = bool(self.u.IsIconic(self.h))
        self.was_foreground = self.foreground()
        self.click_attempted = self.clicked = False
        self.temporarily_restored = False
        self.restore_method = None

    def identity(self):
        owner = wt.DWORD()
        self.u.GetWindowThreadProcessId(self.h, ct.byref(owner))
        if owner.value != self.pid:
            return False
        return bool(re.fullmatch(CLIENTS[self.app][1], class_name(self.u, self.h))
                    and not self.u.GetWindow(self.h, 4) and self.u.GetDpiForWindow(self.h) == 144
                    and self.u.IsWindowEnabled(self.h) and not self.u.IsHungAppWindow(self.h))

    def valid(self):
        return self.identity() and bool(self.u.IsWindowVisible(self.h))

    def minimized(self):
        return bool(self.u.IsIconic(self.h)) if self.valid() else None

    def foreground(self):
        return self.u.GetForegroundWindow() == self.hwnd

    def state(self):
        if not self.identity():
            return "unavailable"
        if not self.u.IsWindowVisible(self.h):
            return "hidden"
        if self.u.IsIconic(self.h):
            return "minimized"
        return "foreground" if self.foreground() else "background"

    @property
    def initial_state(self):
        if self.was_hidden:
            return "hidden"
        if self.was_minimized:
            return "minimized"
        return "foreground" if self.was_foreground else "background"

    def report(self):
        after = self.state()
        click = (dict(click_attempted=True, clicked=self.clicked)
                 if getattr(self, "click_attempted", False) else {})
        return dict(window_before=self.initial_state, window_after=after, **click,
                    temporarily_restored=self.temporarily_restored,
                    restore_method=self.restore_method,
                    minimized_after=bool(self.u.IsIconic(self.h)) if after != "unavailable" else None)

    def verify_return(self):
        if (self.state() != self.initial_state or self.foreground() != self.was_foreground
                or bool(self.u.IsIconic(self.h)) != self.was_minimized):
            raise ValueError("window_state_changed")

    def ensure_visible(self):
        if self.minimized() is not False or self.u.IsHungAppWindow(self.h):
            raise ValueError("Window unavailable or minimized")

    def tray_client(self, stack, client):
        # A plain Win32 show can leave Weixin displaying a frozen pre-tray frame.
        # Prefer the application's own tray action. Never bypass a busy controller.
        if self.app != "wechat" or not self.was_hidden:
            return None
        if client is None:
            node = shutil.which(os.getenv("QQCLI_NODE") or "node")
            if not node:
                return None
            try:
                server_path()
            except MouseError as exc:
                if str(exc) == "agentmouse_missing":
                    return None
                raise
            client = stack.enter_context(connected(node))
        require_idle(client)
        return client

    def show_tray(self, client):
        receipt = client.call("app", mode="show", windowId=str(self.hwnd))
        item = receipt.get("window") or {}
        if (receipt.get("windowId") != str(self.hwnd) or item.get("pid") != self.pid
                or item.get("windowId") != str(self.hwnd) or item.get("visible") is not True
                or item.get("minimized") is not False or item.get("canCapture") is not True
                or receipt.get("foregroundUnchanged") is not True
                or receipt.get("keyboardFocusChanged") is not False or not self.valid()):
            raise ValueError("tray_restore_unconfirmed")
        self.restore_method = ("agentmouse_tray" if receipt.get("restoreMethod") ==
                               "verified-application-tray" else "agentmouse_show")

    @contextmanager
    def opened(self, allow_restore, *, permanent=False, brief=False, client=None):
        with reserve_window(self.hwnd), ExitStack() as stack:
            shown = completed = False
            try:
                if (not self.identity() or (not self.u.IsWindowVisible(self.h)) != self.was_hidden
                        or bool(self.u.IsIconic(self.h)) != self.was_minimized
                        or self.foreground() != self.was_foreground):
                    raise ValueError("Window state changed")
                if self.was_minimized or self.was_hidden:
                    if not allow_restore:
                        raise ValueError("Window minimized or hidden. Use --restore for a temporary reveal")
                    if self.was_foreground:
                        raise ValueError("Window focus changed")
                    tray = self.tray_client(stack, client)
                    # Recheck ownership and state after connecting to the helper.
                    self.verify_return()
                    shown = True
                    self.temporarily_restored = not permanent
                    if tray is not None:
                        self.show_tray(tray)
                    else:
                        self.restore_method = "win32"
                        # SW_SHOWNA keeps an already maximized WeCom maximized.
                        # SW_SHOWNOACTIVATE is needed for an iconic window.
                        self.u.ShowWindow(self.h, 4 if self.was_minimized else 8)
                        # HWND_BOTTOM, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
                        if not self.u.SetWindowPos(self.h, 1, 0, 0, 0, 0, 19):
                            raise ValueError("Could not put window behind other apps")
                        time.sleep(0.20 if brief else (0.85 if self.app in CORPORATE else 0.55))
                self.ensure_visible()
                if self.foreground() != self.was_foreground:
                    raise ValueError("Window focus changed")
                yield self
                completed = True
            finally:
                if shown and not (permanent and completed) and self.valid() and not self.foreground():
                    if self.was_minimized:
                        self.u.ShowWindow(self.h, 7)  # SW_SHOWMINNOACTIVE
                    if self.was_hidden and self.identity() and not self.foreground():
                        self.u.ShowWindow(self.h, 0)  # SW_HIDE
            if not permanent:
                self.verify_return()

    def ocr(self, node, script, operation):
        self.ensure_visible()
        p = subprocess.run(
            [node, script, self.app, operation], capture_output=True,
            env=dict(os.environ, CHATBRIDGE_EXPECT_HWND=str(self.hwnd),
                     CHATBRIDGE_EXPECT_PID=str(self.pid)),
            timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.ensure_visible()
        data = json.loads(p.stdout)
        if (p.returncode or not isinstance(data, dict) or data.get("ok") is not True
                or data.get("app") != self.app):
            code = data.get("error") if isinstance(data, dict) else None
            if code in ("window_changed", "layout_unconfirmed", "no_visible_text"):
                raise ValueError(code)
            raise ValueError("ocr_failed")
        return data


def run(node, script, operation):
    window = WeChatWindow(include_hidden=True)
    with window.opened(allow_restore=True):
        data = window.ocr(node, script, operation)
    return dict(data, **window.report())


if __name__ == "__main__":
    try:
        print(json.dumps(run(*sys.argv[1:])))
    except Exception as exc:
        msg = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(json.dumps(dict(ok=False, error=msg)))
        sys.exit(4)
