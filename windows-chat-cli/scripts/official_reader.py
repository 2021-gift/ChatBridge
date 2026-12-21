"""Read-only adapters for the public Feishu and DingTalk user CLIs."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess
import threading

from read_policy import OFFICIAL, ReaderError, UTC, chat_id, instant, strict_json, utc, valid

MAX_RESPONSE = 12 * 1024 * 1024
VARIABLES = {"feishu": "CHATBRIDGE_LARK_CLI", "dingtalk": "CHATBRIDGE_DWS"}


def executable(app):
    filename = OFFICIAL[app] + ".exe"
    explicit = os.environ.get(VARIABLES[app])
    if explicit is None:
        # Never resolve an executable out of the caller's working directory by accident.
        folders = [p for p in os.get_exec_path() if Path(p).is_absolute()]
        explicit = next((str(Path(p) / filename) for p in folders if (Path(p) / filename).is_file()), "")
    path = Path(explicit)
    if path.is_absolute() and path.name.lower() == filename and path.is_file():
        return path
    return None


def command(req, cursor=None):
    """No executable, shell fragment, untyped ID or vendor switch comes from MCP."""
    lark = req.app == "feishu"
    if req.command == "directory":
        args = ["im" if lark else "chat", "+chat-list", "--types", "group"]
    else:
        if not chat_id(req.app, req.target) or not req.start or not req.end:
            raise ReaderError("invalid_arguments")
        args = (["im", "+chat-messages-list", "--chat-id"] if lark
                else ["chat", "+chat-messages", "--conversation-id"])
        args += [req.target, "--start", req.start, "--end", req.end, "--order", "asc", "--no-reactions"]
    if lark:
        args += ["--as", "user"]
    if cursor:
        if not token_ok(cursor):
            raise ReaderError("invalid_checkpoint")
        args += ["--page-token", cursor]
    return args + ["--page-size", "50", "--page-all", "--page-limit", str(req.pages or 1), "--format", "json"]


def token_ok(value):
    return (isinstance(value, str) and 0 < len(value) <= 8192 and not value.startswith("-")
            and all(32 < ord(c) < 127 for c in value))


def run_vendor(app, args):
    path = executable(app)
    if not path:
        raise ReaderError("official_cli_missing")
    stdout, stderr = bytearray(), bytearray()
    overflow = threading.Event()
    env = dict(os.environ, NO_COLOR="1", CI="1", DWS_NO_UPDATE_CHECK="1",
               LARK_CLI_NO_UPDATE_CHECK="1")
    try:
        with subprocess.Popen([str(path), *args], shell=False, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            def drain(pipe, buf, cap):
                while part := pipe.read(65536):
                    if len(buf) + len(part) > cap:
                        overflow.set()
                        proc.kill()
                        return
                    buf.extend(part)
            workers = [threading.Thread(target=drain, daemon=True, args=spec) for spec in
                       ((proc.stdout, stdout, MAX_RESPONSE), (proc.stderr, stderr, 262144))]
            for worker in workers:
                worker.start()
            try:
                code = proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise ReaderError("backend_timeout") from None
            finally:
                for worker in workers:
                    worker.join(timeout=2)
            if overflow.is_set() or any(w.is_alive() for w in workers):
                raise ReaderError("response_too_large")
    except OSError:
        raise ReaderError("official_cli_unavailable") from None
    if code:
        # Error streams may contain user names, commands, URLs or sensitive identifiers.
        diagnostic = bytes(stderr[:65536] + stdout[:65536]).decode("utf-8", "ignore").lower()
        if any(s in diagnostic for s in ("not_configured", "access token", "not logged", "unauthorized",
                                         "insufficient_scope", "permission", "authentication", "授权", "登录", "权限")):
            raise ReaderError("official_auth_required")
        raise ReaderError("official_cli_failed")
    try:
        return strict_json(stdout.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ReaderError("invalid_response") from None


def timestamp(raw, app="feishu"):
    """Some CLI versions present a local clock after formatting the provider timestamp."""
    if type(raw) not in (int, str):
        raise ValueError()
    v = str(raw)
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", v):
        if app != "feishu":
            raise ValueError()
        wall, _ = timestamp(v + ":00", app)
        return wall, "provider_local_minute"
    if re.fullmatch(r"[0-9]{10}(?:[0-9]{3})?", v):
        return utc(datetime.fromtimestamp(int(v[:10]), UTC)), "provider"
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
                    r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})?", v):
        if re.search(r"[+-](?:2[4-9]|[3-9][0-9]):[0-9]{2}$|[+-][0-9]{2}:[6-9][0-9]$", v):
            raise ValueError()
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        if dt.tzinfo is None and app == "dingtalk":
            # DWS parses unzoned chat messages in a fixed +08:00, even on a UTC host.
            return utc(dt.replace(tzinfo=timezone(timedelta(hours=8)))), "provider_utc8"
        if dt.tzinfo is None:
            # Ambiguous and nonexistent local clock values must never advance a cursor.
            if (dt.replace(fold=0).timestamp() != dt.replace(fold=1).timestamp()
                    or datetime.fromtimestamp(dt.timestamp()) != dt):
                raise ValueError()
            return utc(dt), "provider_local"
        return utc(dt), "provider"
    raise ValueError()


def metadata(value):
    if value is None or value == "":
        return None
    if type(value) is int:
        value = str(value)
    if not valid(value):
        raise ValueError()
    return value


def project(row, req):
    if not isinstance(row, dict):
        raise ValueError()
    lark = req.app == "feishu"
    for field in ("chat_id", "chatId", "conversationId", "openConversationId"):
        if field in row and row[field] != req.target:
            raise ReaderError("target_mismatch")
    msg_id = metadata(row.get("message_id" if lark else "messageId"))
    if not msg_id:
        raise ValueError()
    stamp, confidence = timestamp(row.get("create_time" if lark else "createTime"), req.app)
    if confidence == "provider_local_minute":
        # Feishu emits minute-precision create_time. Require the whole minute to be in scope.
        minute_end = utc(datetime.fromisoformat(stamp.replace("Z", "+00:00")) + timedelta(minutes=1))
        if minute_end > req.end:
            raise ReaderError("time_out_of_range")
    if not req.start <= stamp < req.end:
        raise ReaderError("time_out_of_range")
    text = row.get("content" if lark else "text")
    if text is not None:
        if not isinstance(text, str) or len(text) > 262144 or "\x00" in text:
            raise ValueError()
        text.encode("utf-8")  # Reject isolated surrogate code points before JSON or SQLite output.
    sender = row.get("sender")
    if isinstance(sender, dict):
        sender_id = sender.get("id") or sender.get("open_id") or sender.get("user_id")
        sender = sender.get("name")
    else:
        sender_id = row.get("senderId")
    return dict(message_id=msg_id, message_time=stamp, time_confidence=confidence,
                sender=metadata(sender), sender_id=metadata(sender_id), text=text,
                message_type=metadata(row.get("msg_type" if lark else "messageType")),
                unit="message", identity="provider_id")


def pagination(payload, data, lark, pages, directory=False):
    meta = payload.get("meta", {})
    page = meta.get("pagination", {}) if lark else data
    if not isinstance(page, dict):
        raise ValueError()
    more = data.get("has_more" if lark else "hasMore")
    token = data.get("page_token" if lark else "nextPageToken")
    if lark and page.get("next_token"):
        if token and page["next_token"] != token:
            raise ValueError()
        token = page["next_token"]
    if token == "":
        token = None
    if token is not None and not token_ok(token):
        raise ValueError()
    if more is not None and type(more) is not bool:
        raise ValueError()
    n = page.get("pages" if lark else "pagesFetched")
    if n is not None and (type(n) is not int or not 1 <= n <= pages):
        raise ValueError()
    objects = (payload, data, page, meta)
    if any(obj.get(k) for obj in objects for k in (
            "failures", "failedCount", "decryptFailedCount", "errors", "failed_count",
            "error", "failed", "partialFailures", "partial", "partial_failure")):
        raise ReaderError("official_partial_failure")
    # These are explicit contracts, not defaults. Older or abbreviated envelopes may
    # yield useful rows but cannot attest to a completed interval or a safe resume.
    if lark:
        known = ("items" in page and "pages" in page and "has_more" in data
                 and (directory or "total" in data))
    else:
        known = (page.get("paginationKnown") is True
                 and {"pagesFetched", "stopReason", "hasMore", "count", "failures",
                      "failedCount", "truncatedByPageLimit"} <= data.keys()
                 and data["failures"] == [] and type(data["failedCount"]) is int
                 and type(data["truncatedByPageLimit"]) is bool
                 and (directory or (data.get("contractVersion") == "im.message-list.v1"
                                         and "queryRange" in data)))
    # Field presence alone is insufficient. A null count, mixed continuation
    # flags or a malformed truncation marker cannot certify a checkpoint.
    limits = ("truncated", "truncatedByPageLimit", "truncatedByResultLimit", "truncated_by_page_limit")
    known = (known and n is not None
             and all(type(obj[k]) is bool for obj in objects for k in limits if k in obj)
             and (not lark or page.get("has_more", more) is more))
    truncated = any(obj.get(k) for obj in objects for k in limits)
    complete = (known and page.get("complete") is True and more is False and not token
                and not data.get("nextPage") and not truncated
                and data.get("complete", True) is True and page.get("has_more", False) is False
                and page.get("stopReason", "source_complete") in ("source_complete", "range_end", "end_time",
                                                                  "range_complete", "exhausted"))
    resume = (known and more is True and token and page.get("complete") is False
              and (page.get("next_token") == token if lark else
                   page["stopReason"] == "page_limit" and page.get("truncatedByPageLimit") is True)
              and data.get("complete", False) is False and not data.get("truncatedByResultLimit")
              and not data.get("truncated") and not (lark and truncated))
    return dict(complete=bool(complete), has_more=more, page_limit=pages, pages_read=n,
                stop="exhausted" if complete else "page_limit" if resume else "coverage_unknown",
                resumable=bool(resume)), token if resume else None


def decode(req, payload):
    """Validate all records before projecting a single row or accepting a checkpoint."""
    lark = req.app == "feishu"
    if (not isinstance(payload, dict) or payload.get("ok", not lark) is not True
            or payload.get("error") or payload.get("success", True) is not True
            or payload.get("dry_run") or payload.get("dryRun") or payload.get("_content_safety_alert")
            or (lark and payload.get("identity") != "user")):
        raise ReaderError("invalid_response")
    data = payload.get("data") if lark else payload
    directory = req.command == "directory"
    if not isinstance(data, dict):
        raise ValueError()
    items = data.get("chats" if directory else "messages")
    if (not isinstance(items, list) or len(items) > (req.pages or 1) * 50
            or any(not isinstance(item, dict) for item in items)):
        raise ValueError()
    count = data.get("total" if lark else "count", len(items))
    if type(count) is not int or count != len(items):
        raise ValueError()
    coverage, cursor = pagination(payload, data, lark, req.pages or 1, directory)
    if lark:
        meta_items = payload.get("meta", {}).get("pagination", {}).get("items", len(items))
        if type(meta_items) is not int or meta_items != len(items):
            raise ValueError()
    if directory:
        if not lark and data.get("requestedTypes", ["group"]) != ["group"]:
            raise ReaderError("invalid_response")
        rows = []
        for item in items:
            key = item.get("chat_id" if lark else "openConversationId")
            if (not chat_id(req.app, key) or item.get("chatMode", "group") != "group"
                    or item.get("chat_mode", "group") not in ("group", "topic")):
                raise ValueError()
            rows.append(dict(chat_id=key, title=metadata(item.get("name"))))
        keys = [r["chat_id"] for r in rows]
    else:
        for obj in (data, payload):
            for field in ("chat_id", "chatId", "openConversationId", "conversationId"):
                if field in obj and obj[field] != req.target:
                    raise ReaderError("target_mismatch")
        if "queryRange" in data:
            window = data["queryRange"]
            if (not isinstance(window, dict) or instant(window.get("startTime")) != req.start
                    or instant(window.get("endTime")) != req.end or window.get("semantics") != "[start,end)"
                    or window.get("order") != "asc"):
                raise ReaderError("time_out_of_range")
        if any(data.get("senderFilter", {}).get(k) for k in ("applied", "requested")):
            raise ReaderError("invalid_response")
        rows = [project(r, req) for r in items]
        keys = [r["message_id"] for r in rows]
        if any(a["message_time"] > b["message_time"] for a, b in zip(rows, rows[1:])):
            raise ValueError()
        target_fields = ("chat_id", "chatId", "conversationId", "openConversationId")
        echoed = any(k in obj for obj in (data, payload) for k in target_fields)
        verified_rows = sum(any(k in item for k in target_fields) for item in items)
        coverage.update(start=req.start, end=req.end, interval="[start,end)",
                        target_evidence=("response_id" if echoed or (items and verified_rows == len(items))
                                         else "request_id"),
                        target_rows_verified=verified_rows,
                        thread_replies="excluded" if lark else "not_verified",
                        missing_text=sum(not r["text"] for r in rows))
    if directory:
        # Directory requests do not persist a continuation or expose provider tokens.
        coverage["resumable"] = False
        cursor = None
    if len(set(keys)) != len(keys):
        raise ValueError()
    coverage.update(scanned=len(rows), time_range_verified=not directory and coverage["complete"],
                    scope="group_directory" if directory else "provider_window",
                    unit="conversations" if directory else "messages")
    return rows, coverage, cursor


def fetch(req, cursor=None):
    try:
        rows, coverage, nxt = decode(req, run_vendor(req.app, command(req, cursor)))
        if nxt and cursor == nxt:
            raise ReaderError("stalled_checkpoint")
        return rows, coverage, nxt
    except (TypeError, AttributeError, ValueError, KeyError, OSError, OverflowError, RecursionError):
        raise ReaderError("invalid_response") from None
