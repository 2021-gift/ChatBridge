"""Shared, nonactivating window handling for WeChat OCR."""
from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
import subprocess
import sys
import time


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
        raise ValueError("Cannot reserve the WeChat window")
    busy = ct.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    try:
        if busy:
            raise ValueError("Another ChatBridge operation is using WeChat")
        yield
    finally:
        kernel.CloseHandle(mutex)


class WeChatWindow:
    def __init__(self):
        if os.name != "nt":
            raise ValueError("WeChat OCR requires an interactive Windows desktop")
        self.u = ct.windll.user32
        self.u.SetProcessDPIAware()
        self.u.GetForegroundWindow.restype = wt.HWND
        rows = subprocess.check_output([
            "powershell.exe", "-NoProfile", "-Command",
            "Get-Process Weixin -ErrorAction SilentlyContinue | "
            'Where-Object MainWindowHandle -ne 0 | ForEach-Object {"$($_.Id) $($_.MainWindowHandle)"}; exit 0'
        ], timeout=8, creationflags=subprocess.CREATE_NO_WINDOW).splitlines()
        if len(rows) != 1:
            raise ValueError("Open one Weixin window on the taskbar")
        self.pid, self.hwnd = map(int, rows[0].split())
        self.h = wt.HWND(self.hwnd)
        if not self.valid():
            raise ValueError("Window unavailable")
        self.was_minimized = self.minimized()
        self.was_foreground = self.foreground()
        self.temporarily_restored = False

    def valid(self):
        owner = wt.DWORD()
        self.u.GetWindowThreadProcessId(self.h, ct.byref(owner))
        return owner.value == self.pid and bool(self.u.IsWindowVisible(self.h))

    def minimized(self):
        return bool(self.u.IsIconic(self.h)) if self.valid() else None

    def foreground(self):
        return self.u.GetForegroundWindow() == self.hwnd

    def ensure_visible(self):
        if self.minimized() is not False or self.u.IsHungAppWindow(self.h):
            raise ValueError("Window unavailable or minimized")

    @contextmanager
    def opened(self, allow_restore):
        with reserve_window(self.hwnd):
            try:
                if self.minimized() != self.was_minimized or self.foreground() != self.was_foreground:
                    raise ValueError("Window state changed")
                if self.was_minimized:
                    if not allow_restore:
                        raise ValueError("WeChat is minimized. Use --restore to temporarily show it")
                    self.u.ShowWindow(self.h, 4)  # SW_SHOWNOACTIVATE
                    self.temporarily_restored = True
                    # HWND_BOTTOM, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
                    if not self.u.SetWindowPos(self.h, 1, 0, 0, 0, 0, 19):
                        raise ValueError("Could not put window behind other apps")
                    time.sleep(0.55)
                self.ensure_visible()
                yield self
            finally:
                if self.temporarily_restored and self.valid() and not self.foreground():
                    self.u.ShowWindow(self.h, 7)  # SW_SHOWMINNOACTIVE

    def ocr(self, node, script, operation):
        self.ensure_visible()
        p = subprocess.run(
            [node, script, "wechat", operation], capture_output=True,
            env=dict(os.environ, CHATBRIDGE_EXPECT_HWND=str(self.hwnd),
                     CHATBRIDGE_EXPECT_PID=str(self.pid)),
            timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.ensure_visible()
        data = json.loads(p.stdout)
        if p.returncode or not data.get("ok"):
            raise ValueError("Check the open chat, DSH and OCR layout")
        return data


def run(node, script, operation):
    window = WeChatWindow()
    with window.opened(allow_restore=True):
        data = window.ocr(node, script, operation)
    if window.minimized() != window.was_minimized:
        raise ValueError("Window state changed during OCR")
    return dict(data, temporarily_restored=window.temporarily_restored,
                minimized_after=window.was_minimized)


if __name__ == "__main__":
    try:
        print(json.dumps(run(*sys.argv[1:])))
    except Exception as exc:
        msg = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(json.dumps(dict(ok=False, error=msg)))
        sys.exit(4)
