"""Local OCR for desktop chats, including short, nonactivating tray restores."""
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import time

from agentmouse_client import MouseError, connected, controller
from wechat_actions import (compact, confirm_target, read_area, require_delivery,
                            rows_for_sidebar, select_row, title_matches)
from wechat_frames import ChatView, HistoryError, capture
from wechat_restore import WeChatWindow


# Body bounds exclude the chat header, member list, composer and fixed toolbars.
# The second pair gives the expected top-left of the title, in window pixels.
LAYOUT = {
    "wechat": ((470, 113, 1320, 730), (486, 73)),
    "wxwork": ((470, 97, 2290, 1280), (489, 45)),
    "dingtalk": ((802, 143, 1815, 1052), (871, 72)),
}
TIME = re.compile(r"今天|昨天|前天|(?:周|星期)[一二三四五六日天]|"
                  r"(?:上午|下午|晚上|凌晨|中午)?\d{1,2}:\d\d|"
                  r"(?:\d{4}[年./-])?\d{1,2}[月./-]\d{1,2}日?")


def recognize(width, height, pixels):
    """Keep all image bytes off disk and out of process arguments."""
    code = Path(__file__).with_name("windows_ocr.ps1").read_text("utf-8")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", code],
            input=struct.pack("<II", width, height) + pixels, capture_output=True,
            timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        if not result.returncode:
            lines = json.loads(result.stdout)
            if isinstance(lines, list):
                return lines
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    raise HistoryError("ocr_failed")


def extract(app, lines, operation):
    (left, top, right, bottom), (hx, hy) = LAYOUT[app]
    headers = [line for line in lines if abs(line["x"] - hx) < 22
               and abs(line["y"] - hy) <= 16 and line["height"] >= 17 and compact(line["text"])]
    if len(headers) != 1 and operation != "list":
        raise HistoryError("title_unconfirmed")
    title = headers[0]["text"].strip() if len(headers) == 1 else None
    sidebar_left, sidebar_right, name_left, name_right = {
        "wechat": (170, 450, 179, 220),
        "wxwork": (180, left, 188, 217),
        "dingtalk": (510, left, 518, 533),
    }[app]
    side = [line for line in lines if line["x"] >= sidebar_left
            and line["x"] + line["width"] <= sidebar_right and line["y"] >= 110]
    if not any(name_left <= l["x"] <= name_right for l in side):
        raise HistoryError("sidebar_layout_unconfirmed")
    if operation in ("sidebar", "list"):
        return dict(title=title, side=side)
    body = [line for line in lines if left <= line["x"] and line["x"] + line["width"] <= right
            and top <= line["y"] and line["y"] + line["height"] <= bottom
            and any(c.isalnum() for c in line["text"])]
    body.sort(key=lambda line: (line["y"], line["x"]))
    if operation == "history-frame":
        return dict(title=title, lines=body, viewport_top=top)
    if not body:
        raise HistoryError("no_visible_text")
    if operation == "check":
        return dict(count=len(body))
    return dict(title=title, count=len(body), lines=[line["text"] for line in body])


def ding_title(image, width):
    # The group size and status can merge into the name depending on how much
    # text is on the page. Isolate the same strip for every operation.
    strip = bytearray(b"\xff" * (800 * 100 * 4))
    for y in range(60, 100):
        src = 4 * (width * y + 860)
        dst = 4 * (800 * (y - 40) + 10)
        strip[dst:dst + 2560] = image[src:src + 2560]
    labels = recognize(800, 100, strip)
    names = [label["text"].strip() for label in labels
             if 9 <= label["x"] <= 35 and 20 <= label["y"] <= 48
             and label["height"] >= 17 and compact(label["text"])]
    if len(names) != 1:
        raise HistoryError("title_unconfirmed")
    return names[0]


def snapshot(view):
    """Read pixels between two checks of the same title, window and geometry."""
    view.frame()
    image = capture(view.window, *view.rect[2:], image=True)
    view.frame()
    return image


def interpret(app, size, image, operation):
    width, height = size
    left, top, right, bottom = LAYOUT[app][0]
    # Restrict recognition to the panes needed for the operation. Sidebar mode
    # keeps the title but blanks the entire message pane, including the draft.
    sidebar = operation in ("sidebar", "list")
    limit = height if sidebar else bottom
    blank = b"\xff" * (4 * (right - left))
    rows = []
    for y in range(limit):
        mask = sidebar and y >= top
        start = 4 * y * width
        rows.append(image[start:start + 4 * (left if mask else right)] + (blank if mask else b""))
    lines = recognize(right, limit, b"".join(rows))
    result = extract(app, lines, operation)
    if app == "dingtalk" and operation != "check" and result.get("title"):
        try:
            result["title"] = ding_title(image, width)
        except HistoryError:
            if operation != "list":
                raise
            result["title"] = None
    return result


def observe(view, operation):
    result = interpret(view.window.app, view.rect[2:], snapshot(view), operation)
    view.frame()
    return result


def list_only(window, restore):
    """The sidebar can be useful on the welcome screen, before any chat is open.

    Validate a single, immutable frame. No chat actions use this weaker condition.
    The body area is masked before OCR and no preview text is returned.
    """
    with window.opened(restore, brief=True):
        view = ChatView(window, None, None)
        if window.was_hidden or window.was_minimized:
            time.sleep(.10)
        if view._rect() != view.rect:
            raise HistoryError("window_changed")
        image = capture(window, *view.rect[2:], image=True)
        if view._rect() != view.rect:
            raise HistoryError("window_changed")
    data = interpret(window.app, view.rect[2:], image, "list")
    rows = sidebar_rows(window.app, data["side"])
    window.verify_return()
    names = [row["name"] for row in rows]
    current = data["title"]
    if current and sum(title_matches(current, name) for name in names) != 1:
        current = None
    return dict(current=current, count=len(names), items=names)


def read_once(window, operation, restore):
    """Hide a tray window as soon as the frame is in memory, before running OCR."""
    brief = window.was_hidden or window.was_minimized
    with window.opened(restore, brief=brief):
        view = ChatView(window, None, None)
        if brief:
            # Some clients need another paint after the first nonactivating show.
            for attempt in range(6):
                try:
                    view.frame()
                    break
                except HistoryError as exc:
                    if str(exc) != "header_unconfirmed" or attempt == 5:
                        raise
                    time.sleep(.1)
            time.sleep(.08)
        image = snapshot(view)
        if not brief:
            data = interpret(window.app, view.rect[2:], image, operation)
            view.frame()
    if brief:
        data = interpret(window.app, view.rect[2:], image, operation)
        window.verify_return()
    return data


def complete_name(text):
    key = compact(text)
    return bool(key and ".." not in key and "⋯" not in key and not key.endswith((".", "。", "…"))
                and all(key.count(a) == key.count(b) for a, b in ("()", "[]", "【】")))


def sidebar_rows(app, lines):
    """Time badges sit on the preview baseline in WeCom, on the name in DingTalk."""
    if app == "wechat":
        return rows_for_sidebar([dict(line, left=line["x"], top=line["y"]) for line in lines], 0, 0)
    wx = app == "wxwork"
    pitch = 94.5 if wx else 91.5
    anchors, names = [], []
    for line in lines:
        x, y, width, height = (line[k] for k in ("x", "y", "width", "height"))
        text = line["text"].strip()
        right = x + width
        if (abs(right - (438 if wx else 768)) <= 6 and 11 <= height <= 19
                and x >= (348 if wx else 688) and TIME.fullmatch(compact(text))):
            anchors.append(y - (32 if wx else 2))
        if wx:
            fits = 188 <= x <= 216 and right <= 400 and 112 <= y <= 1480 and 17 <= height <= 25
        else:
            fits = 518 <= x <= 532 and right <= 704 and 135 <= y <= 1380 and 19 <= height <= 26
        if fits and width >= 12 and complete_name(text):
            names.append(dict(name=text, top=y, x=x + width // 2, y=y + height // 2))
    if not anchors:
        raise MouseError("sidebar_layout_unconfirmed")

    def aligned(row):
        return all(abs((row["top"] - t + pitch / 2) % pitch - pitch / 2) <= 9 for t in anchors)

    rows = sorted((r for r in names if aligned(r)), key=lambda row: row["top"])
    if not rows or any(b["top"] - a["top"] < 80 for a, b in zip(rows, rows[1:])):
        raise MouseError("sidebar_layout_unconfirmed")
    return rows


def row_pixels(view, row):
    x, length = (188, 213) if view.window.app == "wxwork" else (518, 188)
    return capture(view.window, *view.rect[2:], sample=(x, row["top"] - 2, row["top"] + 25, length))


class GuiThreadInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD), ("active", wt.HWND),
                ("focus", wt.HWND), ("capture", wt.HWND), ("menu", wt.HWND),
                ("move", wt.HWND), ("caret", wt.HWND), ("caret_rect", wt.RECT)]


def active_focus(u):
    # Some AgentMouse versions omit focus fields from the click receipt.
    info = GuiThreadInfo()
    info.size = ct.sizeof(info)
    if not u.GetGUIThreadInfo(0, ct.byref(info)) or not info.active:
        raise MouseError("focus_unconfirmed")
    return info.active, info.focus


def ding_click(client, view, row, signature):
    """DingTalk activates itself on bare Win32 clicks. Require an armed guard."""
    x, y = row["x"], row["y"]
    if not (518 <= x <= 704 and 135 <= y <= 1406):
        raise MouseError("unsafe_point")
    left, top = view.rect[:2]
    data = read_area(client, view, dict(x=510, y=117, width=269, height=1294))
    if data.get("inputAllowed") is not True:
        raise MouseError("input_not_allowed")
    matches = [line for line in data["lines"] if compact(line["text"]) == compact(row["name"])
               and 518 <= line["left"] - left <= 532 and 19 <= line["height"] <= 26]
    if (len(matches) != 1 or abs(matches[0]["top"] - top - row["top"]) > 3
            or row_pixels(view, row) != signature):
        raise MouseError("sidebar_moved")
    focus = active_focus(view.window.u)
    view.frame()
    view.window.click_attempted = True
    receipt = client.call("click", windowId=str(view.window.hwnd),
                          observationId=data["observationId"], x=left + x, y=top + y,
                          verify=True, keepObservation=False)
    require_delivery(receipt)
    view.window.clicked = True
    time.sleep(.65)
    if active_focus(view.window.u) != focus:
        raise MouseError("foreground_changed")


def click_row(view, row, signature):
    """Send just one verified click. No cursor movement or typing."""
    window = view.window
    u, handle = window.u, window.h
    x, y = row["x"], row["y"]
    foreground = active_focus(u)
    if window.app == "dingtalk":
        cloaked = wt.DWORD()
        if (ct.windll.dwmapi.DwmGetWindowAttribute(handle, 14, ct.byref(cloaked), 4) != 0
                or cloaked.value):
            raise MouseError("dingtalk_requires_current_desktop")
        node = shutil.which(os.getenv("QQCLI_NODE") or "node")
        if not node:
            raise MouseError("node_missing")
        with connected(node) as client, controller(client, True):
            ding_click(client, view, row, signature)
        if foreground != active_focus(u):
            raise MouseError("foreground_changed")
        return
    if window.app != "wxwork" or not 188 <= x <= 400 or not 110 <= y < view.rect[3] - 25:
        raise MouseError("unsafe_point")
    view.frame()
    if row_pixels(view, row) != signature:
        raise MouseError("sidebar_moved")
    point = wt.POINT(view.rect[0] + x, view.rect[1] + y)
    bounds = wt.RECT()
    if (not u.ScreenToClient(handle, ct.byref(point)) or not u.GetClientRect(handle, ct.byref(bounds))
            or not (0 <= point.x < bounds.right and 0 <= point.y < bounds.bottom)
            or any(u.GetAsyncKeyState(key) & 0x8000 for key in (1, 2, 16, 17, 18))
            or view._rect() != view.rect or foreground != active_focus(u)):
        raise MouseError("input_not_allowed")
    pos = wt.LPARAM(point.x | (point.y << 16))
    window.click_attempted = True
    if not u.PostMessageW(handle, 0x0201, 1, pos):
        raise MouseError("click_failed")
    if not u.PostMessageW(handle, 0x0202, 0, pos):
        raise MouseError("release_failed")
    window.clicked = True
    time.sleep(.65)
    if foreground != active_focus(u):
        raise MouseError("foreground_changed")


def operate(view, target):
    app = view.window.app
    first = observe(view, "sidebar")
    rows = sidebar_rows(app, first["side"])
    if target is None:
        return dict(current=first["title"], count=len(rows), items=[row["name"] for row in rows])
    if not complete_name(target):
        raise MouseError("incomplete_title")
    if sum(compact(r["name"]) == compact(target) for r in rows) > 1:
        raise MouseError("ambiguous_title")
    if title_matches(first["title"], target):
        confirm_target(rows, first["title"], target)
        return dict(title=first["title"], switched=False, verified=True)
    row = select_row(rows, target)
    signature = row_pixels(view, row)
    again = observe(view, "sidebar")
    hit = select_row(sidebar_rows(app, again["side"]), target)
    if (compact(first["title"]) != compact(again["title"]) or
            any(row[k] != hit[k] for k in ("x", "y", "top"))):
        raise MouseError("sidebar_moved")
    click_row(view, hit, signature)
    after = ChatView(view.window, view.node, view.script)
    if after.rect != view.rect or after.frame().header == view.header:
        raise MouseError("switch_unconfirmed")
    final = observe(after, "sidebar")
    title = final["title"]
    if not title_matches(title, target):
        raise MouseError("switch_title_mismatch")
    confirm_target(sidebar_rows(app, final["side"]), title, target)
    return dict(title=title, verified=True, switched=True)


def run(app, operation, target=None, restore=False):
    result = dict(ok=False, app=app, source="windows_ocr", operation=operation)
    window = None
    try:
        if (operation not in ("check", "read", "list", "switch", "restore")
                or (operation == "switch") != bool(target)):
            raise MouseError("invalid_action")
        permanent = operation == "restore"
        if app == "wechat" and operation not in ("check", "read", "list"):
            raise MouseError("invalid_action")
        window = WeChatWindow(app, include_hidden=True)
        if operation == "list":
            payload = list_only(window, restore)
        elif operation in ("check", "read"):
            payload = read_once(window, operation, restore)
        else:
            with window.opened(restore or permanent, permanent=permanent):
                view = ChatView(window, None, None)
                if permanent:
                    observe(view, "sidebar")
                    window.ensure_visible()
                    if window.foreground() != window.was_foreground:
                        raise MouseError("window_state_changed")
                    payload = dict(restored=window.was_hidden or window.was_minimized, verified=True)
                else:
                    payload = operate(view, target)
        result.update(ok=True, **payload)
    except (MouseError, HistoryError) as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = str(exc) if type(exc) is ValueError else type(exc).__name__
    finally:
        if window is not None:
            result.update(window.report())
    return result
