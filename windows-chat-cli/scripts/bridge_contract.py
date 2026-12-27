"""Public response contract shared by all clients. Never echo exceptions or failed payloads."""
from pathlib import Path
import re
import unicodedata

DESKTOP = ("qq", "feishu")
OCR = ("wechat", "wxwork", "dingtalk")
FIELDS = {"qq": "blocks", "feishu": "parts", **{app: "lines" for app in OCR}}
UNITS = {"qq": "text_blocks", "feishu": "text_parts", **{app: "ocr_lines" for app in OCR}}
STATES = {"foreground", "background", "minimized", "hidden", "unavailable", "visible"}
SOURCES = {"wechat_uia", "qq_msaa", "feishu_uia", "feishu_msaa", "windows_ocr", "agentmouse",
           "visible_ocr", "history_ocr", "search_ocr"}
STOPS = {"no_movement", "page_limit", "match_found", "no_new_text", "loaded_only"}
CODES = set("""
    accessibility_unavailable agentmouse_busy agentmouse_not_ready agentmouse_pause_unconfirmed agentmouse_disconnected agentmouse_identity
    agentmouse_missing agentmouse_protocol_error agentmouse_rpc_error agentmouse_timeout
    ambiguous_overlap ambiguous_title backend_error backend_timeout bottom_unconfirmed
    capture_failed chat_changed chat_unconfirmed click_failed click_unconfirmed
    controller_not_armed controller_not_paused dingtalk_requires_current_desktop
    feishu_not_running focus_unconfirmed foreground_changed foreground_qq foreground_required
    geometry_unavailable header_unconfirmed hidden_switch_unsupported incomplete_title
    input_not_allowed invalid_action invalid_response invalid_target invoke_unavailable
    minimize_unconfirmed multiple_feishu_windows multiple_qq_windows no_overlap no_text
    no_visible_text node_missing ocr_failed open_target_in_feishu_first pane_changed
    pane_unconfirmed position_unconfirmed qq_not_running release_failed restore_limit
    process_query_failed qq_unresponsive qq_cooling_down not_pinned sidebar_stalled
    user_intervened input_state_unknown row_offscreen qq_requires_current_desktop
    restore_stalled restore_unconfirmed scroll_unavailable sidebar_layout_unconfirmed
    sidebar_moved sidebar_unavailable switch_title_mismatch switch_unconfirmed target_required
    title_mismatch title_not_visible title_unavailable title_unconfirmed tray_restore_unconfirmed
    tree_limit unexpected_action unexpected_motion unsupported_layout wechat_window_not_unique
    wheel_failed window_busy window_changed window_enumeration_failed window_state_changed
    window_unavailable windows_required wrong_window restore_required layout_unconfirmed
    missing_dependency interrupted invalid_arguments empty_query selection_unconfirmed content_unconfirmed
    unsafe_point agentmouse_malformed_result
""".split())
MESSAGES = {
    "Another ChatBridge operation is using this window": "window_busy",
    "Expected one matching main window at the supported size": "window_unavailable",
    "OCR requires an interactive Windows desktop": "windows_required",
    "Window unavailable": "window_unavailable",
    "Window unavailable or minimized": "window_unavailable",
    "Window state changed": "window_state_changed",
    "Window focus changed": "foreground_changed",
    "Window minimized or hidden. Use --restore for a temporary reveal": "restore_required",
}
HINTS = {
    "foreground_required": "use_loaded_read_or_search",
    "hidden_switch_unsupported": "confirm_before_minimize",
    "window_busy": "wait_for_other_operation",
    "process_query_failed": "check_desktop_session",
    "qq_unresponsive": "stop_batch_check_qq",
    "qq_cooling_down": "stop_batch_check_qq",
    "not_pinned": "check_loaded_sidebar",
    "sidebar_stalled": "stop_batch_check_qq",
    "row_offscreen": "check_loaded_sidebar",
    "qq_requires_current_desktop": "stop_batch_check_qq",
    "user_intervened": "stop_batch_check_qq",
    "input_state_unknown": "stop_batch_check_qq",
    "backend_timeout": "check_current_before_retry",
    "agentmouse_busy": "wait_for_other_operation",
    "open_target_in_feishu_first": "check_open_conversation",
    "title_not_visible": "check_loaded_sidebar",
    "ambiguous_title": "check_loaded_sidebar",
    "pane_changed": "check_current_before_retry",
    "switch_title_mismatch": "check_current_before_retry",
    "switch_unconfirmed": "check_current_before_retry",
    "content_unconfirmed": "check_current_before_retry",
    "selection_unconfirmed": "check_open_conversation",
    "title_mismatch": "check_current_without_switching",
    "title_unavailable": "check_open_conversation",
    "header_unconfirmed": "check_open_conversation",
    "title_unconfirmed": "check_open_conversation",
    "sidebar_unavailable": "check_login_and_chat_tab",
    "window_unavailable": "check_window_size_and_dpi",
    "restore_required": "confirm_before_restore",
    "ocr_failed": "check_ocr_and_layout",
    "missing_dependency": "run_doctor",
}


def version():
    root = Path(__file__).resolve().parents[1]
    for path in (root / "VERSION", root.parent / "VERSION"):
        if path.is_file():
            value = path.read_text("utf-8").strip()
            if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
                return value
    return "unknown"


VERSION = version()


RECORD_SCHEMA = "chatbridge.records.v1"


def result_schema(operation):
    """JSON Schema used by both the CLI and the local MCP server. No I/O."""
    string, boolean = {"type": "string"}, {"type": "boolean"}
    nullable = {"type": ["string", "null"]}
    count = {"type": "integer", "minimum": 0}
    app = {"enum": [*DESKTOP, *OCR]}
    backend = {"enum": ["desktop", "official", "uia"]}
    fields = dict(app=app, backend=backend, target=string, source=string, untrusted={"const": True},
                  record_id={"type": "string", "pattern": "^[0-9a-f]{64}$"},
                  unit={"enum": ["message", "text_block", "text_part", "ocr_line", "uia_item"]},
                  identity={"enum": ["provider_id", "ui_row", "snapshot_occurrence"]},
                  message_id=nullable, message_type=nullable, message_time=nullable,
                  sender=nullable, sender_id=nullable, text=nullable, observed_at=string,
                  time_confidence={"enum": ["unknown", "provider", "provider_local", "provider_local_minute", "provider_utc8"]})
    row = dict(type="object", required=list(fields),
               properties=dict(fields, ui_row_id=string, preview_verification=string))
    group = dict(type="object", required=["chat_id", "title"], additionalProperties=False,
                 properties=dict(chat_id=string, title=nullable))
    coverage = dict(type="object", required=["complete", "time_range_verified", "scope"],
                    properties=dict(complete=boolean, time_range_verified=boolean, scope=string,
                                    scanned=count, unit=string, views=count, stop=string,
                                    start=string, end=string, missing_text=count, resumable=boolean,
                                    has_more={"type": ["boolean", "null"]}, more=boolean,
                                    limit=count, offset=count, next_offset=count, revision=count,
                                    byte_limit_reached=boolean))
    required = {
        "records": ["coverage", "count", "observed_at"],
        "directory": ["coverage", "count", "observed_at"],
        "sync": ["coverage", "count", "inserted", "updated", "duplicates", "checkpoint_advanced",
                 "complete_through", "resume_pending"],
        "index": ["coverage", "count"],
        "index-status": ["count", "checkpoints"],
        "purge-index": ["deleted", "checkpoints_cleared"],
    }[operation]
    props = dict(ok=boolean, schema={"const": RECORD_SCHEMA}, app=app, version=string,
                 operation={"const": operation}, backend=backend, source=string, policy=string,
                 target_type={"enum": ["chat_id", "exact_header"]}, count_only=boolean,
                 code=string, error=string, next_action=string, observed_at=string,
                  input_changed=boolean,
                 retry_after_seconds={"type": "integer", "minimum": 1, "maximum": 60},
                 coverage=coverage, count=count, returned=count, matched=boolean)
    if operation in ("records", "index"):
        props.update(records=dict(type="array", items=row))
    if operation == "directory":
        props.update(conversations=dict(type="array", items=group), untrusted={"const": True})
    if operation == "index-status":
        props.update(checkpoints=dict(type="array", items=dict(type="object",
            required=["start", "complete_through", "pending_end"],
            properties=dict(start=string, complete_through=nullable, pending_end=nullable))))
    if operation == "sync":
        props.update(inserted=count, updated=count, duplicates=count, checkpoint_advanced=boolean,
                     complete_through=nullable, resume_pending=boolean)
    if operation == "purge-index":
        props.update(deleted=count, checkpoints_cleared=boolean)
    success = ["schema", "app", "version", "operation", "backend", "source", "policy",
               "target_type", "count_only", *required]
    common = dict(type="object", properties=props, required=["ok"])
    common["allOf"] = [
        {"if": {"properties": {"ok": {"const": True}}}, "then": {"required": success},
         "else": {"required": ["code"]}},
        {"if": {"properties": {"count_only": {"const": False}, "ok": {"const": True}},
                "required": ["count_only"]},
         "then": {"required": (["conversations", "untrusted"] if operation == "directory" else
                              ["records", "returned"] if operation in ("records", "index") else [])},
         "else": {"not": {"anyOf": [{"required": [key]} for key in ("records", "conversations")]}}},
    ]
    return common


def normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def number(value):
    return type(value) is int and value >= 0


def text(value):
    return isinstance(value, str) and bool(value.strip())


def safe_fields(data):
    """Only these diagnostics are safe on failure or when a caller requests counts."""
    out = {}
    seconds = data.get("retry_after_seconds")
    if (data.get("code") in ("qq_unresponsive", "qq_cooling_down", "backend_timeout",
                             "switch_unconfirmed", "click_unconfirmed", "chat_changed",
                             "sidebar_stalled", "sidebar_moved", "bottom_unconfirmed")
            and number(seconds) and 1 <= seconds <= 60):
        out["retry_after_seconds"] = seconds
    if data.get("preview_verification") in ("preview_exact", "preview_structured",
                                            "card_identity_only", "system_identity_only", "image_count_verified"):
        out["preview_verification"] = data["preview_verification"]
    for key in ("window_before", "window_after", "source", "restore_method"):
        valid = (SOURCES if key == "source" else
                 {"win32", "agentmouse_tray", "agentmouse_show"} if key == "restore_method" else STATES)
        if isinstance(data.get(key), str) and data[key] in valid:
            out[key] = data[key]
    for key in ("minimized", "minimized_after", "temporarily_restored", "click_attempted",
                "clicked", "foreground_changed", "input_changed", "current_verified", "controller_paused",
                "position_restored", "keyboard_focus_changed", "pointer_changed"):
        if key in data and (type(data[key]) is bool or data[key] is None):
            out[key] = data[key]
    for key in ("title_checks", "captures", "scrolls", "pages_requested", "pages_read"):
        if number(data.get(key)):
            out[key] = data[key]
    if data.get("sidebar_edge") in ("start", "end"):
        out["sidebar_edge"] = data["sidebar_edge"]
    for key in ("restore_error", "window_error", "stop"):
        value = data.get(key)
        if isinstance(value, str) and value in CODES | STOPS:
            out[key] = value
    return out


def failure(data, fallback="backend_error"):
    fields = safe_fields(data)
    for key in ("code", "window_error", "restore_error", "error", "stop"):
        value = data.get(key)
        if isinstance(value, str) and (value in CODES or value in MESSAGES):
            code = MESSAGES.get(value, value)
            break
    else:
        code = fallback
    hint = "check_current_before_retry" if fields.get("click_attempted") else HINTS.get(code)
    if (code in ("qq_unresponsive", "qq_cooling_down", "user_intervened", "input_state_unknown")
            or "retry_after_seconds" in fields):
        hint = "stop_batch_check_qq"
    if hint:
        fields["next_action"] = hint
    return dict(ok=False, code=code, error=code, **fields)


def finish(app, op, result, *, expected=None, pages=None, count_only=False, keyword=None,
           scan_all=False):
    base = dict(app=app, operation=op, version=VERSION)
    data = result if isinstance(result, dict) else {}
    if data.get("ok") is not True:
        return dict(base, **failure(data, "backend_error" if data else "invalid_response"))

    def reject(code="invalid_response"):
        return dict(base, **failure(dict(safe_fields(data), code=code)))

    if data.get("app", app) != app or data.get("operation", op) != op:
        return reject()
    out = dict(base, ok=True, **safe_fields(data))
    if any(key in data and type(data[key]) is not bool for key in
           ("clicked", "click_attempted", "temporarily_restored", "controller_paused",
            "keyboard_focus_changed", "foreground_changed", "pointer_changed", "switched", "restored")):
        return reject()
    if "code" in data or "error" in data or (out.get("clicked") and not out.get("click_attempted")):
        return reject()
    if out.get("keyboard_focus_changed") or out.get("controller_paused") is False:
        return reject("focus_unconfirmed")
    if op != "restore" and app in OCR and out.get("foreground_changed"):
        return reject("foreground_changed")
    if "window_error" in data or "restore_error" in data:
        return reject("window_changed" if "window_error" in data else "position_unconfirmed")
    if any(key in data and (key not in out or out[key] == "unavailable")
           for key in ("window_before", "window_after")):
        return reject("window_changed")
    if op not in ("minimize", "restore") and out.get("window_before") != out.get("window_after"):
        return reject("window_changed")
    if expected is not None:
        if not text(expected) or not text(data.get("title")):
            return reject("title_mismatch")
        if op == "switch" and app in OCR:
            from wechat_actions import title_matches
            if not title_matches(data["title"], expected):
                return reject("title_mismatch")
        elif data["title"] != expected:
            return reject("title_mismatch")
    if "agentmouse_version" in data and isinstance(data["agentmouse_version"], str) and re.fullmatch(
            r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", data["agentmouse_version"]):
        out["agentmouse_version"] = data["agentmouse_version"]
    if app == "qq" and op in ("list", "switch") and data.get("origin_verified") is True:
        out["origin_verified"] = True
    if op in ("switch", "minimize", "restore"):
        if data.get("verified") is not True:
            return reject("switch_unconfirmed" if op == "switch" else op + "_unconfirmed")
        if op == "switch":
            if not text(data.get("title")):
                return reject("title_unavailable")
            out["title"] = data["title"]
            out["body_checked"] = app == "feishu"
            if app == "qq" and data.get("pinned_verified") is True:
                out["pinned_verified"] = True
        if op == "minimize" and out.get("window_after") != "minimized":
            return reject("minimize_unconfirmed")
        if op == "restore" and out.get("window_after") not in ("background", "foreground"):
            return reject("restore_unconfirmed")
        for key in ("switched", "restored"):
            if type(data.get(key)) is bool:
                out[key] = data[key]
        out["verified"] = True
        return out
    if op == "latest" and app == "qq":
        if data.get("bottom") is not True or data.get("verified") is not True:
            return reject("bottom_unconfirmed")
        out.update(bottom=True, verified=True)
        if expected is not None:
            out["expected_verified"] = True
        if text(data.get("title")):
            out["title"] = data["title"]
        return out
    if op == "status":
        if any(out.get(k) for k in ("temporarily_restored", "click_attempted", "scrolls", "captures")):
            return reject()
        if not out.get("window_before") or type(data.get("requires_restore")) is not bool:
            return reject()
        out.update(scope="window_only", requires_restore=data["requires_restore"], body_checked=False)
        if type(data.get("header_detected")) is bool:
            out["header_detected"] = data["header_detected"]
        return out
    if op == "list":
        items = data.get("items")
        if not isinstance(items, (dict, list)) or not items:
            return reject("sidebar_unavailable")
        if isinstance(items, dict) and any(not str(i).isascii() or not str(i).isdecimal() for i in items):
            return reject()
        if not all(text(name) for name in (items.values() if isinstance(items, dict) else items)):
            return reject()
        if not number(data.get("count", len(items))) or data.get("count", len(items)) != len(items):
            return reject()
        current = data.get("current")
        names = items.values() if isinstance(items, dict) else items
        verified = text(current) and data.get("current_verified", True) is True
        if verified and app in OCR:
            from wechat_actions import title_matches
            verified = sum(title_matches(current, item) for item in names) == 1
        elif verified:
            verified = sum(item == current for item in names) == 1
        out.update(count=len(items), scope="loaded_sidebar", unit="conversations",
                   current_verified=verified)
        if app == "qq":
            out["sidebar_scope"] = "rendered"
            if data.get("sidebar_gap") is True:
                if data.get("sidebar_edge") == "start" or not data.get("visible_indices"):
                    return reject()
                out["sidebar_gap"] = True
            if data.get("empty_panel_verified") is True:
                if current is not None or verified or data.get("scrolls"):
                    return reject()
                out["empty_panel_verified"] = True
            if "pinned_indices" in data:
                pins = data["pinned_indices"]
                if (not isinstance(items, dict) or not isinstance(pins, list)
                        or any(not number(i) or i < 1 or (str(i) not in items and i not in items) for i in pins)
                        or sorted(set(pins)) != pins):
                    return reject()
                out["pinned_count"] = len(pins)
                if not count_only:
                    out["pinned_indices"] = pins
            if "visible_indices" in data:
                visible = data["visible_indices"]
                if (not isinstance(items, dict) or not isinstance(visible, list)
                        or any(not number(i) or i < 1 or (i not in items and str(i) not in items) for i in visible)
                        or sorted(set(visible)) != visible
                        or (visible and out.get("window_before") not in ("foreground", "background"))):
                    return reject()
                in_view = [i for i in data.get("pinned_indices", []) if i in visible]
                out.update(visible_count=len(visible), visible_pinned_count=len(in_view))
                if not count_only:
                    out.update(visible_indices=visible, visible_pinned_indices=in_view)
            step = data.get("sidebar_step")
            if step is not None:
                if (step not in ("next", "previous", "refresh") or out.get("scrolls") != int(step != "refresh")
                        or out.get("window_before") not in ("foreground", "background")
                        or (out.get("foreground_changed") and out.get("window_before") != "background")
                        or out.get("click_attempted")
                        or (out.get("sidebar_edge") is not None and
                            out.get("sidebar_edge") != ("end" if step == "next" else "start" if step == "previous" else None))):
                    return reject()
                out["sidebar_step"] = step
            elif out.get("scrolls"):
                return reject()
        if not count_only:
            out.update(items=items, current=data["current"] if out["current_verified"] else None)
        else:
            out["count_only"] = True
        return out
    if op == "check":
        for key in ("count", "conversations", "blocks", "parts"):
            if number(data.get(key)):
                out[key] = data[key]
        field = FIELDS[app] if app in DESKTOP else "count"
        if not out.get(field):
            return reject("no_text")
        out.update(unit=UNITS[app], text_count=out[field], body_checked=True)
        return out
    if op not in ("read", "history", "search", "latest"):
        return reject("invalid_action")
    title, field = data.get("title"), FIELDS[app]
    values = data.get(field)
    if not text(title):
        return reject("title_unavailable")
    if not isinstance(values, list):
        return reject()
    if app == "qq":
        if any(not isinstance(b, list) or not b or not all(map(text, b)) for b in values):
            return reject()
    elif not all(map(text, values)):
        return reject()
    if not values and op != "search":
        return reject("no_text")
    if not number(data.get("count", len(values))) or data.get("count", len(values)) != len(values):
        return reject()
    scrolling = op == "history" or (op == "search" and app in OCR)
    if scrolling and app in OCR and out.get("position_restored") is not True:
        return reject("position_unconfirmed")
    scanned = len(values)
    if op == "search":
        if not text(keyword) or not normalize(keyword):
            return reject("empty_query")
        key = normalize(keyword)
        if app in DESKTOP:
            if not values:
                return reject("no_text")
            values = [b for b in values if key in normalize("".join(b) if app == "qq" else b)]
            out["stop"] = "loaded_only"
        else:
            scanned = data.get("scanned_count")
            if (not number(scanned) or not scanned or scanned < len(values)
                    or data.get("found") is not bool(values)
                    or any(key not in normalize(line) for line in values)):
                return reject()
        out.update(found=bool(values), scanned_count=scanned)
    for key in ("added", "scroll_pixels"):
        if key in data:
            if not isinstance(data[key], list) or not all(map(number, data[key])):
                return reject()
            out[key] = data[key]
    if number(data.get("initial_count")):
        out["initial_count"] = data["initial_count"]
    if scrolling:
        views = out.get("pages_read")
        initial = out.get("initial_count")
        added = out.get("added", [])
        if (not number(pages) or not 1 <= pages <= 10 or not views
                or views > pages + int(app in DESKTOP) or len(added) != views - 1
                or not initial or initial + sum(added) != scanned
                or out.get("stop") not in ("match_found", "page_limit", "no_new_text", "no_movement")):
            return reject()
        if out["stop"] == "page_limit" and views != pages + int(app in DESKTOP):
            return reject()
        if "pages_requested" in out and out["pages_requested"] != pages:
            return reject()
        if out["stop"] == "match_found" and (op != "search" or scan_all or not values):
            return reject()
        out["pages_requested"] = pages
        out["scope"] = "loaded_history" if app in DESKTOP else "ocr_views"
    else:
        views = 1
        out["scope"] = "loaded" if app in DESKTOP else "visible"
    if op == "latest":
        out["bottom_verified"] = data.get("bottom_verified") is True
    out.update(count=len(values), unit=UNITS[app],
               coverage=dict(complete=False, time_range_verified=False, views=views,
                             scanned=scanned, unit=UNITS[app], stop=out.get("stop") or out["scope"]))
    if scrolling:
        out["coverage"].update(limit=pages, limit_unit="scroll_batches" if app in DESKTOP else "views")
    if count_only:
        out["count_only"] = True
    else:
        out.update(title=title, **{field: values})
        if app == "qq" and op in ("read", "history") and "row_ids" in data:
            ids = data["row_ids"]
            if (not isinstance(ids, list) or len(ids) != len(values)
                    or any(not isinstance(i, str) or not re.fullmatch(r"[0-9]{10,24}", i) for i in ids)
                    or len(set(ids)) != len(ids)):
                return reject()
            out["row_ids"] = ids
            if "timestamp_indices" in data:
                indices = data["timestamp_indices"]
                if (not isinstance(indices, list) or len(indices) != len(values)
                        or any(i is not None and (type(i) is not int or not 0 <= i < len(block))
                               for block, i in zip(values, indices))):
                    return reject()
                out["timestamp_indices"] = indices
    if expected is not None:
        out["expected_verified"] = True
    if "stop" not in out and "stop" in data and data["stop"] is None:
        out["stop"] = None
    return out


def desktop_main(app, run):
    # A legacy direct invocation must go through the same parser and privacy filter.
    import sys
    from chat import main
    return main([app, *sys.argv[1:]], desktop=run)
