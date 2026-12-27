"""Host-owned read policy. No caller-supplied policy names or filesystem paths."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import unicodedata

from bridge_contract import DESKTOP, OCR, normalize

OFFICIAL = {"feishu": "lark-cli", "dingtalk": "dws"}
OPERATIONS = ("records", "sync", "index", "index-status", "purge-index", "directory")
APPS = (*DESKTOP, *OCR)
GRANTS = {"read", "text", "search", "list", "switch", "scroll", "restore", "window",
          "official", "uia", "save", "index", "purge"}
UTC = timezone.utc


class ReaderError(Exception):
    """Only raise with a hardcoded, safe code."""


def strict_json(data):
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError()
        return result

    def reject(_):
        raise ValueError()
    return json.loads(data, object_pairs_hook=pairs, parse_constant=reject)


def valid(value):
    return (isinstance(value, str) and 1 <= len(value) <= 1024 and value.strip()
            and not value.startswith("--")
            and not any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in value))


def utc(dt):
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def instant(value):
    # Both providers accept second-aligned RFC3339 timestamps. No implicit local zone.
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value):
        raise ValueError()
    return utc(datetime.fromisoformat(value.replace("Z", "+00:00")))


ID_PATTERNS = {"feishu": r"oc_[a-zA-Z0-9_-]{1,160}", "dingtalk": r"cid[a-zA-Z0-9_+/=-]{1,256}"}


def chat_id(app, value):
    return app in ID_PATTERNS and isinstance(value, str) and bool(re.fullmatch(ID_PATTERNS[app], value))


def integer(value, maximum):
    if not re.fullmatch(r"[1-9][0-9]{0,6}", value) or int(value) > maximum:
        raise ValueError()
    return int(value)


@dataclass(frozen=True)
class ReadRequest:
    command: str
    app: str
    target: str | None
    backend: str
    start: str | None
    end: str | None
    pages: int | None
    restore: bool
    text: bool
    query: str | None
    limit: int
    offset: int
    restart: bool

    def desktop_args(self):
        args = [self.app, "history" if self.pages else "read", "--expect", self.target]
        if self.pages:
            args += ["--pages", str(self.pages)]
        if self.restore:
            args.append("--restore")
        if self.app == "wechat":
            args.append("--local-ocr")
        if not self.text and not self.query and self.command != "sync":
            args.append("--count-only")
        return args


def parse_read(args):
    op, app, *rest = args
    if op not in OPERATIONS or app not in APPS:
        raise ValueError()
    flags = {"--text", "--restore", "--save", "--uia", "--confirm", "--restart", "--count-only"}
    values = {"--expect", "--chat-id", "--start", "--end", "--pages", "--query", "--limit", "--offset"}
    options = {}
    while rest:
        k = rest.pop(0)
        if k in options or k not in flags | values:
            raise ValueError()
        if k in flags:
            options[k] = True
        elif rest and valid(rest[0]):
            options[k] = rest.pop(0)
        else:
            raise ValueError()
    allowed = {
        "records": {"--pages", "--restore", "--text", "--count-only", "--query"},
        "sync": {"--save", "--restart", "--pages", "--restore"},
        "directory": {"--text", "--count-only", "--pages"},
        "index": {"--text", "--count-only", "--query", "--limit", "--offset"},
        "index-status": set(), "purge-index": {"--confirm"},
    }[op]
    if op != "directory":
        allowed |= {"--expect", "--chat-id", "--uia"}
    if op in ("records", "sync", "index"):
        allowed |= {"--start", "--end"}
    if (options.keys() - allowed or ("--text" in options and "--count-only" in options)
            or (op == "sync" and "--save" not in options)
            or (op == "purge-index" and "--confirm" not in options)):
        raise ValueError()
    target = options.get("--chat-id") or options.get("--expect")
    if op != "directory" and (("--chat-id" in options) == ("--expect" in options)):
        raise ValueError()
    official = "--chat-id" in options or op == "directory"
    uia = "--uia" in options
    start = instant(options["--start"]) if "--start" in options else None
    end = instant(options["--end"]) if "--end" in options else None
    if (bool(start) != bool(end) or (start and (not official or start >= end))
            or (official and (app not in OFFICIAL or uia or "--restore" in options))
            or (official and target and not chat_id(app, target))
            or (official and op in ("records", "sync") and not start)
            or (op == "sync" and end and end > utc(datetime.now(UTC)))
            or (uia and (app != "wechat" or "--restore" in options or "--pages" in options))
            or ("--restore" in options and app not in OCR)
            or ("--restart" in options and not official)):
        raise ValueError()
    if official and app == "feishu" and start and any(
            datetime.fromisoformat(options[field].replace("Z", "+00:00")).second
            for field in ("--start", "--end")):
        raise ValueError()
    pages = integer(options["--pages"], 10) if "--pages" in options else None
    query = options.get("--query")
    if query and not normalize(query):
        raise ValueError()
    return ReadRequest(op, app, target, "official" if official else "uia" if uia else "desktop",
                       start, end, pages, "--restore" in options, "--text" in options, query,
                       integer(options.get("--limit", "100"), 500),
                       0 if options.get("--offset", "0") == "0" else integer(options["--offset"], 1000000),
                       "--restart" in options)


@dataclass(frozen=True)
class Policy:
    agent: str = "local"
    rules: dict | None = None

    @property
    def restricted(self):
        return self.rules is not None

    def require(self, app, grants, *, target=None, official=False, pages=None, start=None,
                end=None, directory=False, window_only=False):
        if not self.restricted:
            return
        rule = self.rules.get(app, {})
        deny = ReaderError("policy_denied")
        if not rule or not grants.issubset(rule["allow"]) or (pages or 1) > rule.get("max_pages", 1):
            raise deny
        if window_only:
            return
        targets = rule.get("chat_ids" if official else "titles", [])
        if targets != "*" and (directory or not target or target not in targets):
            raise deny
        # Desktop fragments have no trustworthy time. Do not silently drop a time restriction.
        if (("since" in rule and (not start or start < rule["since"]))
                or ("until" in rule and (not end or end > rule["until"]))):
            raise deny

    def reader(self, req):
        op = req.command
        grants = {"list" if op == "directory" else "read"}
        if req.text:
            grants.add("text")
        if req.query:
            grants.add("search")
        if req.backend == "official":
            grants.add("official")
        if req.backend == "uia":
            grants.add("uia")
        if req.pages and req.backend == "desktop":
            grants.add("scroll")
        if req.restore:
            grants.add("restore")
        if op == "sync":
            grants.update(("save", "text"))
        if op in ("index", "index-status", "purge-index"):
            grants.add("index")
        if op == "purge-index":
            grants.add("purge")
        self.require(req.app, grants, target=req.target, official=req.backend == "official",
                     pages=req.pages, start=req.start, end=req.end, directory=op == "directory")

    def legacy(self, req):
        op = req.command
        grants = {"list" if op == "list" else "read"}
        if req.name:
            grants.add("switch")
        if op == "switch" and req.app in OCR:
            # OCR may return an actual header with a member count instead of the
            # literal sidebar name. Authorize this title output independently.
            grants.add("text")
        if req.restore or op == "restore":
            grants.add("restore")
        if op in ("restore", "minimize"):
            grants.add("window")
        if op == "search":
            grants.add("search")
        if op in ("history", "latest") or (req.pages or 1) > 1 or req.sidebar_step:
            grants.add("scroll")
        if ((op in ("read", "history", "search", "list") and not req.count_only)
                or (op == "latest" and req.app == "feishu")):
            grants.add("text")
        # No unguarded current chat under an explicit per-title rule.
        if getattr(req, "from_chat", None):
            self.require(req.app, {"read"}, target=req.from_chat)
        self.require(req.app, grants, target=req.name or req.expect, pages=req.pages,
                     directory=op == "list", window_only=op in ("status", "minimize", "restore"))


def load_policy():
    if "CHATBRIDGE_POLICY" not in os.environ:
        return Policy()
    try:
        path = Path(os.environ["CHATBRIDGE_POLICY"])
        if not path.is_absolute() or path.stat().st_size > 65536:
            raise ValueError()
        config = strict_json(path.read_text(encoding="utf-8-sig"))
        if (not isinstance(config, dict) or set(config) != {"agent", "apps"}
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", config["agent"])
                or config["agent"] == "local" or not isinstance(config["apps"], dict)):
            raise ValueError()
        for app, rule in config["apps"].items():
            if (app not in APPS or not isinstance(rule, dict)
                    or set(rule) - {"allow", "titles", "chat_ids", "since", "until", "max_pages"}
                    or not isinstance(rule.get("allow"), list) or set(rule["allow"]) - GRANTS
                    or type(rule.get("max_pages", 1)) is not int or not 1 <= rule.get("max_pages", 1) <= 10):
                raise ValueError()
            for field in ("titles", "chat_ids"):
                items = rule.get(field, [])
                if items != "*" and (not isinstance(items, list) or not all(
                        valid(x) and (field == "titles" or chat_id(app, x)) for x in items)):
                    raise ValueError()
            for field in ("since", "until"):
                if field in rule:
                    rule[field] = instant(rule[field])
            if "since" in rule and "until" in rule and rule["since"] >= rule["until"]:
                raise ValueError()
        return Policy(config["agent"], config["apps"])
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        raise ReaderError("invalid_policy") from None
