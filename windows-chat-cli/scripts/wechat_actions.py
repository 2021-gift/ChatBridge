"""Opt-in Weixin sidebar and tray operations through AgentMouse, without typing."""
import ctypes as ct
from ctypes import wintypes as wt
import os
import re
import time
import unicodedata

from agentmouse_client import MouseError, connected, controller, require_idle
from wechat_frames import ChatView, HistoryError
from wechat_restore import WeChatWindow, reserve_window


# Weixin 4.2, 150% DPI. Keep avatar badges and message previews out of candidates.
SIDEBAR = dict(x=170, y=110, width=280, height=853)
HEADER = dict(x=457, y=47, width=829, height=62)


def compact(title):
    return "".join(unicodedata.normalize("NFKC", title).split())


def title_matches(title, expected):
    current, want = compact(title), compact(expected)
    return bool(want) and (current == want or re.sub(r"\(\d+\)$", "", current) == want)


def rows_for_sidebar(lines, left, top):
    """Confirm name baselines with right-aligned time labels, not preview text."""
    candidates, times = [], []
    for line in lines:
        x, y = line["left"] - left, line["top"] - top
        width, height = line["width"], line["height"]
        text = line["text"].strip()
        if 350 <= x <= 425 and 10 <= height <= 17 and x + width >= 425:
            times.append(y)
        if not (179 <= x <= 220 and 116 <= y <= 933 and 15 <= height <= 27):
            continue
        if not text or x + width > 410 or compact(text).endswith(("...", "⋯")):
            continue
        candidates.append(dict(name=text, x=x + width // 2, y=y + height // 2, top=y))
    # A 65 logical pixel row is 97.5 physical pixels at this scale. Scroll
    # offsets need not be multiples of one row. A missing anchor fails closed.
    if not times:
        raise MouseError("sidebar_layout_unconfirmed")
    def aligned(y):
        return all(abs((y - t + 48.75) % 97.5 - 48.75) <= 8 for t in times)
    rows = [c for c in candidates if aligned(c["top"])]
    rows.sort(key=lambda item: item["top"])
    if not rows or any(b["top"] - a["top"] < 85 for a, b in zip(rows, rows[1:])):
        raise MouseError("sidebar_layout_unconfirmed")
    return rows


def select_row(rows, target):
    hits = [r for r in rows if compact(r["name"]) == compact(target)]
    if not hits:
        raise MouseError("title_not_visible")
    if len(hits) != 1:
        raise MouseError("ambiguous_title")
    # Under a host policy a title grant is literal. Do not equate whitespace,
    # full-width glyphs or other NFKC variants with a different licensed target.
    if "CHATBRIDGE_POLICY" in os.environ and hits[0]["name"] != target:
        raise MouseError("title_not_visible")
    return hits[0]


def confirm_target(rows, title, target):
    """Reject duplicate names including a literal name that looks like a member count."""
    if not title_matches(title, target):
        raise MouseError("switch_title_mismatch")
    select_row(rows, target)
    if sum(title_matches(title, row["name"]) for row in rows) != 1:
        raise MouseError("ambiguous_title")


def require_delivery(receipt):
    # Older agents omit the focus fields. Native focus checks still run separately.
    if (receipt.get("foregroundUnchanged", True) is not True
            or receipt.get("keyboardFocusUnchanged", True) is not True
            or receipt.get("keyboardFocusChanged", False) is not False
            or receipt.get("buttonReleased") is not True or receipt.get("inputDelivered") is not True):
        raise MouseError("switch_unconfirmed")


def read_area(client, view, region):
    view.frame()
    window_id = str(view.window.hwnd)
    data = client.call("read_text", windowId=window_id, region=region, regionSpace="window")
    if data.get("windowId") != window_id or not data.get("observationId"):
        raise MouseError("wrong_window")
    view.frame()
    return data


def header_title(client, view):
    data = read_area(client, view, HEADER)
    left, top = view.rect[:2]
    titles = [line["text"] for line in data["lines"]
              if 470 <= line["left"] - left <= 505 and 57 <= line["top"] - top <= 89]
    if len(titles) != 1 or not compact(titles[0]):
        raise MouseError("title_unconfirmed")
    return titles[0]


def sidebar(client, view):
    data = read_area(client, view, SIDEBAR)
    return rows_for_sidebar(data["lines"], *view.rect[:2]), data


def operate(client, view, target):
    current = header_title(client, view)
    rows, _ = sidebar(client, view)
    if target is None:
        if sum(title_matches(current, row["name"]) for row in rows) != 1:
            current = None
        return dict(current=current, items=[r["name"] for r in rows], count=len(rows))
    if sum(compact(r["name"]) == compact(target) for r in rows) > 1:
        raise MouseError("ambiguous_title")
    if title_matches(current, target):
        confirm_target(rows, current, target)
        return dict(title=current, switched=False, verified=True)
    candidate = select_row(rows, target)
    # Re-observe just before the only allowed click. A new message can reorder rows.
    rows, data = sidebar(client, view)
    hit = select_row(rows, target)
    if any(abs(hit[k] - candidate[k]) > 3 for k in ("x", "y")):
        raise MouseError("sidebar_moved")
    if data.get("inputAllowed") is not True:
        raise MouseError("input_not_allowed")
    view.frame()
    x, y = view.rect[:2]
    from corporate import active_focus
    focus = active_focus(view.window.u)
    view.window.click_attempted = True
    receipt = client.call("click", windowId=str(view.window.hwnd),
                          observationId=data["observationId"], x=x + hit["x"],
                          y=y + hit["y"], verify=True, keepObservation=False)
    require_delivery(receipt)
    view.window.clicked = True
    time.sleep(.55)
    if active_focus(view.window.u) != focus:
        raise MouseError("foreground_changed")
    after = ChatView(view.window, view.node, view.script)
    if after.rect != view.rect or after.frame().header == view.header:
        raise MouseError("switch_unconfirmed")
    title = header_title(client, after)
    if not title_matches(title, target):
        raise MouseError("switch_title_mismatch")
    new_rows, _ = sidebar(client, after)
    confirm_target(new_rows, title, target)
    if active_focus(view.window.u) != focus:
        raise MouseError("foreground_changed")
    return dict(title=title, switched=True, verified=True)


def choose_main(inventory):
    candidates = []
    for proc in inventory["processes"]:
        if proc["process"].casefold() != "weixin":
            continue
        for win in proc["windows"]:
            box = win["bounds"]
            if (win["pid"] != proc["pid"] or win.get("ownerWindowId") != "0"
                    or not re.fullmatch(r"Qt\d+QWindowIcon", win["className"])
                    or win.get("cloaked") or win.get("hung") or not win.get("enabled")):
                continue
            if win["minimized"] or (abs(box["width"] - 1342) < 6 and abs(box["height"] - 971) < 6):
                candidates.append(win)
    if len(candidates) != 1:
        raise MouseError("wechat_window_not_unique")
    return candidates[0]


def restore_existing(client):
    """Restore one known Weixin main window. Never launch a second process."""
    require_idle(client)
    u = ct.windll.user32
    u.SetProcessDPIAware()
    u.GetForegroundWindow.restype = wt.HWND
    win = choose_main(client.call("app", mode="find", query="Weixin"))
    with reserve_window(int(win["windowId"])):
        return confirm_restore(client, u, win)


def confirm_restore(client, u, win):
    h = wt.HWND(int(win["windowId"]))
    pid = wt.DWORD()
    u.GetWindowThreadProcessId(h, ct.byref(pid))
    if pid.value != win["pid"]:
        raise MouseError("wrong_window")
    before = "minimized" if win["minimized"] else "visible" if win["visible"] else "hidden"
    focus = u.GetForegroundWindow()
    if before != "visible":
        client.call("app", mode="show", windowId=win["windowId"])
        time.sleep(.65)
    after = choose_main(client.call("app", mode="find", query="Weixin"))
    if (win["windowId"] != after["windowId"] or win["pid"] != after["pid"]
            or not after["visible"] or after["minimized"] or not after["canCapture"]
            or not u.IsWindowVisible(h) or u.IsIconic(h)):
        raise MouseError("restore_unconfirmed")
    if focus != h.value and u.GetForegroundWindow() == h.value:
        raise MouseError("foreground_changed")
    return dict(window_before=before, restored=before != "visible",
                window_after="foreground" if u.GetForegroundWindow() == h.value else "background",
                verified=True)


def run(node, script, operation, target=None, restore=False):
    result = dict(ok=False, app="wechat", operation=operation, source="agentmouse")
    window = None
    try:
        if operation not in ("restore", "switch", "list") or (operation == "switch") != bool(target):
            raise MouseError("invalid_action")
        if os.name != "nt":
            raise MouseError("windows_required")
        with connected(node) as client:
            result["agentmouse_version"] = client.info["version"]
            if operation == "restore":
                payload = restore_existing(client)
            else:
                window = WeChatWindow(include_hidden=True)
                if restore and (window.was_minimized or window.was_hidden):
                    require_idle(client)
                with window.opened(restore, client=client):
                    with controller(client, allow_input=operation == "switch"):
                        payload = operate(client, ChatView(window, node, script), target)
                    result["controller_paused"] = True
                window.verify_return()
        result.update(ok=True, **payload)
    except (MouseError, HistoryError) as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = str(exc) if type(exc) is ValueError else type(exc).__name__
    finally:
        if window is not None:
            result.update(window.report())
    return result
