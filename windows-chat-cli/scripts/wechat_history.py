"""Read or search overlapping views of the current OCR chat."""
from bridge_contract import normalize as search_key
from agentmouse_client import MouseError
from wechat_frames import ChatView, HistoryError, displacement
from wechat_restore import WeChatWindow


def center(line):
    return line["y"] + line["height"] / 2


def same_row(a, b):
    # OCR can split a long line or recognize the same glyphs differently.
    if abs(center(a) - center(b)) > 7:
        return False
    right = min(a["x"] + a["width"], b["x"] + b["width"])
    left = max(a["x"], b["x"])
    return right - left >= 0.55 * min(a["width"], b["width"])


def merge_lines(known, page, distance, previous_top=None):
    """Prepend newly exposed rows, preserving repeats at different positions."""
    added = []
    for line in page:
        projected = dict(line, y=line["y"] - distance)
        # An OCR omission or a changed line break in the overlap must not
        # insert a new message into text that has already been read.
        if previous_top is not None and projected["y"] >= previous_top:
            continue
        if not any(same_row(projected, prior) for prior in known):
            added.append(projected)
    known.extend(added)
    known.sort(key=lambda line: (line["y"], line["x"]))
    return len(added)


def require_still(before, after):
    if displacement(before, after) != 0:
        raise HistoryError("unexpected_motion")


def return_units(view, size, shifts):
    app = getattr(getattr(view, "window", None), "app", "wechat")
    if app == "dingtalk":
        # One notch scrolls 180 physical pixels on the supported layout.
        return min(view.step, max(1, round(size / 1.5)))
    if app == "wxwork":
        # WeCom varies a few pixels between notches and ignores tiny deltas.
        # Preserve whole notches for full steps, including the last one.
        nominal = max(shifts)
        if size >= nominal - 9:
            return view.step
        return min(view.step, max(12, round(size * view.step / nominal)))
    return (360 if size >= 265 else 240 if size >= 170 else
            120 if size >= 100 else min(115, round(size * 4 / 3)))


def restore_position(view, frames, shifts):
    """Measure the return trip, accounting for variable wheel acceleration."""
    offsets = [0]
    for shift in shifts:
        offsets.append(offsets[-1] + shift)
    current = view.frame()
    require_still(frames[-1], current)
    remaining = offsets[-1]
    for _ in range(2 * len(frames) + 6):
        if not remaining:
            require_still(frames[0], view.frame())
            return
        # A short final delta can correct a few pixels without a full notch.
        units = return_units(view, abs(remaining), shifts)
        after = view.wheel(-units if remaining > 0 else units)
        change = displacement(current, after)
        if change * remaining >= 0:
            raise HistoryError("restore_stalled")
        estimate = remaining + change
        # Re-anchor against a previously observed view to avoid rounding drift.
        nearest = min(range(len(offsets)), key=lambda i: abs(offsets[i] - estimate))
        measured = offsets[nearest] + displacement(frames[nearest], after)
        if abs(measured - estimate) > 8:
            raise HistoryError("unexpected_motion")
        remaining, current = measured, after
    raise HistoryError("restore_limit")


def collect(view, pages, result, keyword=None, scan_all=False, expected=None):
    frames, lines = [], []
    distance = 0
    title = None
    previous_top = None
    key = search_key(keyword) if keyword is not None else None
    safe_to_return = True
    try:
        frames.append(view.frame())
        for index in range(pages):
            if index:
                require_still(frames[-1], view.frame())
                safe_to_return = False
                next_frame = view.wheel(getattr(view, "step", 360))
                delta = displacement(frames[-1], next_frame)
                if delta < 0:
                    raise HistoryError("unexpected_motion")
                if not delta:
                    safe_to_return = True
                    result["stop"] = "no_movement"
                    break
                frames.append(next_frame)
                result["scroll_pixels"].append(delta)
                distance += delta
                safe_to_return = True

            page = view.read()
            # Header pixels, not unstable OCR spelling, identify the open chat.
            require_still(frames[-1], view.frame())
            if expected is not None and page.get("title") != expected:
                raise HistoryError("title_mismatch")
            if index == 0:
                title = page["title"]
                if not title or not page["lines"]:
                    raise HistoryError("no_visible_text")
            count = merge_lines(lines, page["lines"], distance, previous_top)
            previous_top = page["viewport_top"] - distance
            result["pages_read"] += 1
            if index == 0:
                result["initial_count"] = count
            else:
                result["added"].append(count)
            if key and not scan_all and any(key in search_key(l["text"]) for l in lines):
                result["stop"] = "match_found"
                break
            if not count and key is None:
                result["stop"] = "no_new_text"
                break
        else:
            result["stop"] = "page_limit"
        output = [line["text"] for line in lines]
        if key is not None:
            result["scanned_count"] = len(output)
            output = [text for text in output if key in search_key(text)]
            result["found"] = bool(output)
        result.update(title=title, count=len(output), lines=output)
    except HistoryError as exc:
        result["stop"] = str(exc)
        # Withhold partial content on failure. A failed OCR can still be undone
        # when the last frame is unchanged. Never pursue a user's new chat.
        safe_to_return = safe_to_return and (str(exc) in ("ocr_failed", "no_visible_text")
                                             or (str(exc) == "title_mismatch" and len(frames) == 1))
    except Exception:
        result["stop"] = "backend_error"
        safe_to_return = False
    finally:
        if frames and safe_to_return:
            try:
                restore_position(view, frames, result["scroll_pixels"])
                result["position_restored"] = True
            except HistoryError as exc:
                result["restore_error"] = str(exc)
                result["position_restored"] = False
        elif frames:
            result["position_restored"] = False


def run(node, script, pages, restore=False, *, keyword=None, scan_all=False, app="wechat", expected=None):
    source = "search_ocr" if keyword is not None else "history_ocr"
    result = dict(ok=False, app=app, source=source, pages_requested=pages,
                  pages_read=0, initial_count=0, added=[], scroll_pixels=[],
                  position_restored=None, temporarily_restored=False, minimized_after=None)
    window = None
    try:
        if not 1 <= pages <= 10:
            raise ValueError("Use --pages 1-10")
        if keyword is not None and not search_key(keyword):
            raise ValueError("Empty keyword")
        window = WeChatWindow(app, include_hidden=True)
        with window.opened(restore):
            collect(ChatView(window, node, script), pages, result, keyword, scan_all, expected)
    except (HistoryError, MouseError) as exc:
        result["stop"] = str(exc)
    except Exception as exc:
        result["stop"] = "window_unavailable" if type(exc) is ValueError else "backend_error"
        result["error"] = str(exc) if type(exc) is ValueError else type(exc).__name__
    finally:
        if window is not None:
            result.update(window.report())
            if (result["minimized_after"] != window.was_minimized or
                    result["window_after"] != result["window_before"]):
                result["window_error"] = "window_state_changed"
    result["ok"] = (result["stop"] in ("page_limit", "no_movement", "no_new_text", "match_found")
                    and result["position_restored"] is True and "window_error" not in result)
    if not result["ok"]:
        result.setdefault("error", result.get("window_error") or result.get("restore_error") or result["stop"])
        for key in ("title", "lines", "count", "found"):
            result.pop(key, None)
    return result
