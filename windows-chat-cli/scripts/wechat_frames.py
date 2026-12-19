"""Observe one open chat window. No screenshots on disk or global input."""
from collections import Counter
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
import time
import os

from wechat_restore import CORPORATE, supported_size

# Window-relative physical pixels. Headers exclude controls and status text.
# The body sample deliberately excludes fixed toolbars and scrollbars.
# (header x/y1/y2/width, body x/y1/y2/width, wheel point, wheel units)
REGIONS = {
    "wechat": ((480, 59, 102, 720), (495, 122, 720, 760), (905, 435), 360),
    "wxwork": ((487, 36, 76, 618), (483, 110, 1198, 1777), (1420, 635), 360),
    "dingtalk": ((868, 65, 99, 414), (877, 188, 1045, 878), (1335, 602), 240),
}
# A fixed textured background in WeCom produces false zero-motion votes.
# Quantize a single colour channel to retain moving text and suppress texture.
CONTRAST = bytes(int(i >= 140) for i in range(256))
DARK = bytes(int(i < 160) for i in range(256))


class HistoryError(Exception):
    """A stable, non-content diagnostic suitable for CLI output."""


@dataclass(frozen=True)
class Frame:
    header: tuple
    body: tuple
    profile: tuple = ()


def profile_shift(first, second):
    """Match re-rendered DingTalk cards using the amount of dark ink on each row."""
    if not first or len(first) != len(second):
        raise HistoryError("no_overlap")

    def smooth(values):
        return [a + 2*b + 3*c + 2*d + e
                for a, b, c, d, e in zip(values, values[1:], values[2:], values[3:], values[4:])]

    a, b = smooth(first), smooth(second)
    n = len(a)
    scores = []
    for delta in range(-n // 2, n // 2 + 1):
        left, right = a[max(0, -delta):min(n, n - delta)], b[max(0, delta):min(n, n + delta)]
        total = sum(left) + sum(right)
        if not total:
            continue
        error = sum(abs(x - y) for x, y in zip(left, right)) / total
        if error <= .22 and sum(x > 72 and y > 72 for x, y in zip(left, right)) >= 40:
            scores.append((error, delta))
    if not scores:
        raise HistoryError("no_overlap")
    error, best = min(scores)
    if error > .11 or any(cost < error + .09 and abs(d - best) > 5 for cost, d in scores):
        raise HistoryError("no_overlap")
    return best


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
        return profile_shift(before.profile, after.profile)
    # At 150% DPI two parts of a bubble can shift by adjacent pixel counts.
    peak = max(votes, key=lambda d: (votes[d - 1] + votes[d] + votes[d + 1], votes[d]))
    support = sum(v for d, v in votes.items() if abs(d - peak) <= 1)
    if support < 8 or support < 2 * (sum(votes.values()) - support):
        return profile_shift(before.profile, after.profile)
    return peak


def capture(window, width, height, *, sample=None, image=False):
    """Return row fingerprints or a transient BGRA buffer for local OCR."""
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
        # PW_RENDERFULLCONTENT can leave the lower Qt tiles unpainted on DingTalk.
        flags = 0 if window.app in CORPORATE else 2
        if not u.PrintWindow(window.h, mem, flags) or not g.GdiFlush():
            raise HistoryError("capture_failed")
        if image:
            return ct.string_at(bits.value, width * height * 4)

        profile = []

        def rows(x, y_start, y_end, length, quantize=False, measure=False):
            if not (0 <= x < x + length <= width and 0 <= y_start < y_end <= height):
                raise HistoryError("unsupported_layout")
            values = []
            for y in range(y_start, y_end):
                row = ct.string_at(bits.value + 4 * (y * width + x), length * 4)
                if quantize:
                    row = row[1::4].translate(CONTRAST)
                if measure:
                    profile.append(row[1::4].translate(DARK).count(1))
                values.append(hash(row))
            return tuple(values)

        if sample is not None:
            return rows(*sample)
        header_box, body_box = REGIONS[window.app][:2]
        header = rows(*header_box)
        if len(set(header)) < 5:
            raise HistoryError("header_unconfirmed")
        body = rows(*body_box, quantize=window.app == "wxwork", measure=window.app == "dingtalk")
        return Frame(header, body, tuple(profile))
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
        if not supported_size(window.app, width, height):
            raise HistoryError("unsupported_layout")
        self.wheel_point, self.step = REGIONS[window.app][2:]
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
        if self.rect != self._rect():
            raise HistoryError("window_changed")
        if snap.header != self.header:
            raise HistoryError("chat_changed")
        return snap

    def read(self):
        if (self.window.app in CORPORATE or self.node is None
                or os.getenv("CHATBRIDGE_LOCAL_OCR") == "1"
                or self.window.was_hidden or self.window.was_minimized):
            from corporate import observe
            return observe(self, "history-frame")
        try:
            return self.window.ocr(self.node, self.script, "history-frame")
        except Exception as exc:
            raise HistoryError("ocr_failed") from exc

    def wheel(self, units):
        # Each message is addressed to the verified HWND only.
        x, y = self.rect[:2]
        dx, dy = self.wheel_point
        point = ((x + dx) & 0xffff) | (((y + dy) & 0xffff) << 16)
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
