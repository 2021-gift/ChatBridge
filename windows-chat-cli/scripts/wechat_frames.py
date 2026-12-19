"""Observe only the open WeChat window. No screenshots on disk or global input."""
from collections import Counter
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
import time


class HistoryError(Exception):
    """A stable, non-content diagnostic suitable for CLI output."""


@dataclass(frozen=True)
class Frame:
    header: tuple
    body: tuple


def displacement(before, after):
    """Positive means older content has scrolled into view from the top."""
    if before.header != after.header:
        raise HistoryError("chat_changed")
    if before.body == after.body:
        return 0

    def unique(rows):
        counts = Counter(rows)
        return {value: i for i, value in enumerate(rows) if counts[value] == 1}

    a, b = unique(before.body), unique(after.body)
    # Equal blank rows, repeated bubbles and repetitive borders do not vote.
    votes = Counter(b[key] - a[key] for key in a.keys() & b.keys())
    if not votes:
        raise HistoryError("no_overlap")
    # At 150% DPI two parts of a bubble can shift by adjacent pixel counts.
    peak = max(votes, key=lambda d: (votes[d - 1] + votes[d] + votes[d + 1], votes[d]))
    support = sum(v for d, v in votes.items() if abs(d - peak) <= 1)
    if support < 8 or support < 2 * (sum(votes.values()) - support):
        raise HistoryError("no_overlap")
    return peak


def capture(window, width, height):
    """PrintWindow to a top-down 32-bit DIB, keeping only per-row fingerprints."""
    u, g = window.u, ct.windll.gdi32
    for func in (u.GetDC, g.CreateCompatibleDC, g.CreateDIBSection, g.SelectObject):
        func.restype = ct.c_void_p
    dc = ct.c_void_p(u.GetDC(None))
    mem, bitmap, original = None, None, None
    try:
        if not dc:
            raise HistoryError("capture_failed")
        mem = ct.c_void_p(g.CreateCompatibleDC(dc))
        bits = ct.c_void_p()
        info = (ct.c_int * 10)(40, width, -height, 1 | (32 << 16))
        bitmap = ct.c_void_p(g.CreateDIBSection(dc, info, 0, ct.byref(bits), None, 0))
        if not mem or not bitmap or not bits:
            raise HistoryError("capture_failed")
        original = ct.c_void_p(g.SelectObject(mem, bitmap))
        if not original or original.value == ct.c_void_p(-1).value:
            raise HistoryError("capture_failed")
        if not u.PrintWindow(window.h, mem, 2) or not g.GdiFlush():
            raise HistoryError("capture_failed")

        def rows(x, y_start, y_end, length):
            return tuple(hash(ct.string_at(bits.value + 4 * (y * width + x), length * 4))
                         for y in range(y_start, y_end))

        header = rows(480, 59, 102, 720)
        if len(set(header)) < 5:
            raise HistoryError("header_unconfirmed")
        return Frame(header, rows(495, 122, 720, 760))
    finally:
        if original:
            g.SelectObject(mem, original)
        if bitmap:
            g.DeleteObject(bitmap)
        if mem:
            g.DeleteDC(mem)
        if dc:
            u.ReleaseDC(None, dc)


class ChatView:
    def __init__(self, window, node, script):
        self.window, self.node, self.script = window, node, script
        self.rect = self._rect()
        _, _, width, height = self.rect
        if abs(width - 1342) >= 6 or abs(height - 971) >= 6:
            raise HistoryError("unsupported_layout")
        self.header = None

    def _rect(self):
        w = self.window
        r = wt.RECT()
        if (w.minimized() is not False or w.foreground() != w.was_foreground
                or w.u.IsHungAppWindow(w.h) or not w.u.GetWindowRect(w.h, ct.byref(r))):
            raise HistoryError("window_changed")
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def frame(self):
        if self.rect != self._rect():
            raise HistoryError("window_changed")
        snap = capture(self.window, *self.rect[2:])
        if self.header is None:
            self.header = snap.header
        if snap.header != self.header:
            raise HistoryError("chat_changed")
        return snap

    def read(self):
        try:
            return self.window.ocr(self.node, self.script, "history-frame")
        except Exception as exc:
            raise HistoryError("ocr_failed") from exc

    def wheel(self, units):
        # Each message is addressed to the verified WeChat HWND only.
        x, y = self.rect[:2]
        point = ((x + 905) & 0xffff) | (((y + 435) & 0xffff) << 16)
        while units:
            self.frame()  # Recheck title and window between notches.
            tick = min(120, max(-120, units))
            delta = (tick & 0xffff) << 16
            if not self.window.u.PostMessageW(self.window.h, 0x020A, wt.WPARAM(delta), wt.LPARAM(point)):
                raise HistoryError("wheel_failed")
            units -= tick
            time.sleep(0.11)
        time.sleep(0.50)
        return self.frame()
