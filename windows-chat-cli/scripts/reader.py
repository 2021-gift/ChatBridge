"""Versioned records for agents. Inputs are parsed and authorized before dispatch."""
from collections import Counter
from datetime import datetime
import subprocess

from bridge_contract import FIELDS, HINTS as DESKTOP_HINTS, RECORD_SCHEMA, VERSION, normalize, safe_fields
from read_policy import OFFICIAL, ReaderError, UTC, utc
from history_index import fingerprint, inspect, plan, save
import official_reader

SCHEMA = RECORD_SCHEMA
HINTS = {
    **DESKTOP_HINTS,
    "official_auth_required": "authorize_user_in_official_cli",
    "official_cli_missing": "configure_official_cli_path",
    "policy_denied": "contact_host_owner",
    "invalid_policy": "check_host_policy",
    "index_changed": "retry_sync",
    "record_too_large": "narrow_query_or_use_authorized_live_read",
    "stalled_checkpoint": "review_before_restart",
    "resume_same_window": "resume_with_original_start_and_end",
    "coverage_unknown": "check_provider_pagination",
    "time_out_of_range": "check_provider_timezone",
}


def failed(code, base=None):
    data = dict(base or {}, ok=False, error=code, code=code)
    if code in ("qq_unresponsive", "qq_cooling_down") or data.get("retry_after_seconds"):
        data["next_action"] = "stop_batch_check_qq"
    elif data.get("click_attempted"):
        data["next_action"] = "check_current_before_retry"
    elif code in HINTS:
        data["next_action"] = HINTS[code]
    return data, 2 if code in ("invalid_arguments", "missing_dependency", "official_cli_missing") else 4


def desktop_rows(req, data):
    if data.get("expected_verified") is not True:
        raise ReaderError("title_unconfirmed")
    if data.get("count_only"):
        return []
    if data.get("title") != req.target:
        raise ReaderError("title_mismatch")
    unit = {"text_blocks": "text_block", "text_parts": "text_part",
            "ocr_lines": "ocr_line", "uia_items": "uia_item"}[data["unit"]]
    result = []
    for i, value in enumerate(data[FIELDS[req.app]]):
        key = data.get("row_ids", [])[i] if data.get("row_ids") else None
        row = dict(unit=unit, text="\n".join(value) if isinstance(value, list) else value,
                   sender=None, sender_id=None, message_time=None, time_confidence="unknown",
                   message_id=None, message_type=None,
                   identity="ui_row" if key else "snapshot_occurrence")
        if key:
            row["ui_row_id"] = key
        if data.get("preview_verification"):
            row["preview_verification"] = data["preview_verification"]
        result.append(row)
    return result


def decorate(req, rows, observed, source):
    seen = Counter()
    for row in rows:
        identity = row.get("message_id") or row.get("ui_row_id")
        if identity:
            key = fingerprint(req.app, req.target, row["identity"], identity)
        else:
            # Preserve repeated equal lines within a view. Across views this is approximate.
            # A single-screen OCR read and the first view of an OCR history read
            # refer to the same scope even when the adapter's diagnostic name differs.
            item = fingerprint(req.app, req.backend, req.target, row["unit"], row["text"])
            seen[item] += 1
            key = fingerprint(item, seen[item])
        row.update(app=req.app, backend=req.backend, source=source, target=req.target,
                   observed_at=observed, record_id=key, untrusted=True)


def envelope(req, policy_mode):
    return dict(app=req.app, operation=req.command, version=VERSION, schema=SCHEMA, backend=req.backend,
                policy=policy_mode, target_type="chat_id" if req.backend == "official" else "exact_header",
                count_only=not req.text)


def read(req, policy, legacy):
    op, app = req.command, req.app
    base = envelope(req, "restricted" if policy.restricted else "local")
    try:
        policy.reader(req)
        if op in ("index", "index-status", "purge-index"):
            base.update(source="local_index")
            base.update(inspect(req, policy))
            return dict(base, ok=True), 0
        actual, cursor, revision = (plan(req, policy) if op == "sync" else (req, None, None))
        if actual is None:
            base.update(source="local_index")
            return dict(base, ok=True, count=0, inserted=0, updated=0, duplicates=0,
                        checkpoint_advanced=False, complete_through=req.end, resume_pending=False,
                        coverage=dict(scope="checkpoint", complete=True, time_range_verified=True,
                                      start=req.start, end=req.end, stop="already_synced", scanned=0)), 0
        if req.backend == "official":
            source = OFFICIAL[app]
            base.update(source=source, requested_identity="user")
            rows, coverage, nxt = official_reader.fetch(actual, cursor)
            if cursor:
                coverage.update(resumed=True)
            if req.command != "sync" and coverage["resumable"]:
                coverage["resumable"] = False
                base["next_action"] = "narrow_time_window_or_authorize_sync"
            count = len(rows)
        else:
            if req.backend == "uia":
                from wechat_uia import guarded_read
                data, code = guarded_read(req)
            else:
                data, code = legacy(req.desktop_args())
            base.update(safe_fields(data))
            if code or not data["ok"]:
                return failed(data.get("code", "backend_error"), base)
            if (data.get("foreground_changed") or data.get("pointer_changed")
                    or data.get("keyboard_focus_changed")):
                return failed("focus_unconfirmed", base)
            if data.get("click_attempted") or data.get("clicked"):
                return failed("unexpected_action", base)
            source = data.get("source") or "windows_ocr"
            coverage, count, nxt = dict(data["coverage"], scope=data["scope"]), data["count"], None
            rows = desktop_rows(req, data)
        observed = utc(datetime.now(UTC))
        base.update(source=source, observed_at=observed, coverage=coverage, count=count)
        if op == "directory":
            if req.text:
                base.update(conversations=rows, untrusted=True)
            return dict(base, ok=True), 0
        decorate(req, rows, observed, source)
        if op == "sync":
            if count != len(rows):
                raise ReaderError("invalid_response")
            if actual.start and not coverage["complete"] and not nxt:
                return failed("coverage_unknown", base)
            stats = save(req, actual, policy, revision, rows, coverage, nxt)
            if stats["resume_pending"]:
                base["next_action"] = "repeat_same_sync"
            return dict(base, ok=True, **stats), 0
        if req.query:
            needle = normalize(req.query)
            rows = [r for r in rows if needle in normalize(r["text"] or "")]
            base.update(count=len(rows), matched=bool(rows))
        if req.text:
            base.update(records=rows, returned=len(rows))
        return dict(base, ok=True), 0
    except ReaderError as exc:
        return failed(str(exc), base)
    except subprocess.TimeoutExpired:
        return failed("backend_timeout", base)
    except Exception:
        return failed("backend_error", base)
