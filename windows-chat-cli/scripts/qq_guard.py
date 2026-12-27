"""QQ liveness and single-flight checks. Never send input or read accessibility data."""
import ctypes as ct
from ctypes import wintypes as wt
import math
import os
from pathlib import Path
import subprocess
import time

from qq_session import Refused

COOLDOWN = 60
MARKER = Path.home() / ".local/share/chatbridge/qq-paused"
PING_MS = 650


class ProcessEntry(ct.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ct.c_size_t), ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)
    ]


def process_snapshot():
    """One native snapshot. A failed or incomplete enumeration is not a missing QQ."""
    k = ct.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    k.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k.CloseHandle.argtypes = [wt.HANDLE]
    first, following = k.Process32FirstW, k.Process32NextW
    first.argtypes = following.argtypes = [wt.HANDLE, ct.POINTER(ProcessEntry)]
    snapshot = k.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ct.c_void_p(-1).value):
        raise Refused("process_query_failed")
    try:
        entry = ProcessEntry()
        entry.dwSize = ct.sizeof(entry)
        ids = set()
        if not first(snapshot, ct.byref(entry)):
            raise Refused("process_query_failed")
        while True:
            if entry.szExeFile.casefold() == "qq.exe":
                ids.add(entry.th32ProcessID)
            if not following(snapshot, ct.byref(entry)):
                if ct.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    raise Refused("process_query_failed")
                return ids
    finally:
        k.CloseHandle(snapshot)


def qq_pids():
    empty = 0
    for delay in (0, .25):
        if delay:
            time.sleep(delay)
        try:
            ids = process_snapshot()
        except Refused:
            if delay:
                raise
            continue
        if ids:
            return ids
        empty += 1
    raise Refused("qq_not_running" if empty == 2 else "process_query_failed")


class LastInput(ct.Structure):
    _fields_ = [("size", wt.UINT), ("tick", wt.DWORD)]


def input_tick(user32):
    """Observe a change of user input without inspecting any key or pointer data."""
    info = LastInput(ct.sizeof(LastInput), 0)
    if not user32.GetLastInputInfo(ct.byref(info)):
        raise Refused("input_state_unknown")
    return info.tick


def ping(user32, handle):
    """WM_NULL has no input semantics. Bound the wait even for a blocked UI thread."""
    send = user32.SendMessageTimeoutW
    send.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
                     ct.POINTER(ct.c_size_t)]
    send.restype = ct.c_ssize_t
    result = ct.c_size_t()
    # SMTO_BLOCK | SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT. Do not use NOTIMEOUTIFNOTHUNG.
    if user32.IsHungAppWindow(handle) or not send(handle, 0, 0, 0, 0x23, PING_MS, ct.byref(result)):
        raise Refused("qq_unresponsive")


def stable_state(state):
    """Only settle before the first observation. A change mid-operation must still abort."""
    previous = state()
    for delay in (.12, .25, .5):
        time.sleep(delay)
        current = state()
        if current == previous and current != "unavailable":
            return current
        previous = current
    raise Refused("window_changed")


def worker_timeout(command, pages, switching):
    if command in {"status", "list", "minimize"}:
        return 15
    if command == "switch":
        return 32
    if command == "latest":
        return 45
    return 32 + (22 if switching else 0) + (10 * (pages or 1) if command == "history" else 0)


def remaining(marker):
    try:
        elapsed = time.time() - marker.stat().st_mtime
    except FileNotFoundError:
        return 0
    return math.ceil(COOLDOWN - elapsed) if 0 <= elapsed < COOLDOWN else 0


def needs_cooldown(data):
    """Never let an uncertain action turn into a rapid series of clicks or scrolls."""
    code = data.get("code")
    if code in ("backend_timeout", "qq_unresponsive"):
        return True
    if data.get("click_attempted") and code in ("switch_unconfirmed", "click_unconfirmed", "chat_changed"):
        return True
    return bool(data.get("scrolls")) and code in (
        "sidebar_stalled", "sidebar_moved", "chat_changed", "bottom_unconfirmed")


def guarded_request(invoke, *, command=None, marker=MARKER):
    """Serialize discovery through worker exit, including hard timeouts across Agent hosts."""
    if os.name != "nt":
        return invoke()
    from wechat_restore import reserve_window
    with reserve_window("QQ.Request"):
        wait = remaining(marker)
        if wait and command not in {"capabilities", "status", "list"}:
            return dict(ok=False, code="qq_cooling_down", retry_after_seconds=wait), 4
        try:
            data, status = invoke()
        except subprocess.TimeoutExpired:
            data, status = dict(ok=False, code="backend_timeout"), 4
        if status and needs_cooldown(data):
            # Only the timestamp is persisted. Never write handles, titles or messages.
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                if not marker.is_symlink():
                    marker.touch()
                    data["retry_after_seconds"] = COOLDOWN
            except OSError:
                pass  # Preserve the original failure and never replay the request.
        return data, status
