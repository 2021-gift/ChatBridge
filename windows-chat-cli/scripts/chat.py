"""Public interface. Validate all arguments before opening a desktop connection."""
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unicodedata

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

if __name__ == "__main__" and (Path(__file__).resolve().parents[1] / "SHARED").is_file():
    from shared_entry import launch
    sys.exit(launch())

from read_policy import OFFICIAL, OPERATIONS, ReaderError, load_policy, parse_read
from bridge_contract import DESKTOP, OCR, VERSION, FIELDS, RECORD_SCHEMA, finish, normalize, result_schema

BASE = Path(__file__).resolve().parent
RUNTIME = BASE.parents[1] / "runtime"
if (RUNTIME / "python/python.exe").is_file() and (
        (RUNTIME / "python/python.exe").resolve() == Path(sys.executable).resolve()
        or RUNTIME.parent.parent == Path.home() / ".local/share/chatbridge/releases"):
    os.environ["QQCLI_NODE"] = str(RUNTIME / "node.exe")
    os.environ["CHATBRIDGE_AGENTMOUSE"] = str(RUNTIME / "mouse/mcp-server.mjs")
    os.environ.setdefault("CHATBRIDGE_LOCAL_OCR", "1")
COMMON = ("status", "list", "check", "read", "history", "search")
COMMANDS = {"qq": (*COMMON, "latest", "switch", "minimize"),
            "feishu": (*COMMON, "latest", "switch"),
            **{app: (*COMMON, "switch", "restore") for app in OCR}}
HELP = """ChatBridge - one JSON object per operation. Usage:
  chat.py --version | doctor | capabilities [APP]
  chat.py schema [OPERATION]   JSON schema for reader responses (default: records)
  chat.py --stdin-json    read one UTF-8 argument array, e.g. ["qq","status"]
  chat.py records APP --expect TITLE [--uia] [--pages N] [--restore] [--query WORD] [--text]
  chat.py records feishu|dingtalk --chat-id ID --start RFC3339 --end RFC3339 [--pages N] [--query WORD] [--text]
  chat.py directory feishu|dingtalk [--pages N] [--text]
  chat.py sync APP TARGET [--pages N] [--restore] [--restart] --save
  chat.py index APP TARGET [--start RFC3339 --end RFC3339] [--query WORD] [--limit N] [--offset N] [--text]
  chat.py index-status APP TARGET | purge-index APP TARGET --confirm
  TARGET: --expect TITLE [--uia] or --chat-id ID (time range required for official sync).
  Records, directory and index default to counts. Only sync --save stores plaintext locally.
  --uia is an explicit WeChat current-chat read. --pages on desktop requests scrolling.
  chat.py APP status   (no reveal, click, scroll, screenshot or body output)
  chat.py qq|feishu check|list
  chat.py qq list [--sidebar-step next|previous|refresh]
  chat.py qq switch TITLE [--pinned] [--from-chat TITLE]
  chat.py qq|feishu read [TITLE] | switch TITLE
  chat.py qq|feishu history [TITLE] [--pages 1-10] | latest
  chat.py qq|feishu search KEYWORD
  chat.py qq minimize
  chat.py wechat check|list|read [--restore]
  chat.py wechat history [--pages 1-10] [--restore]
  chat.py wechat search KEYWORD [--pages 1-10] [--all] [--restore]
  chat.py wechat switch TITLE [--restore] | restore
  Replace wechat with wxwork or dingtalk. Examples:
  chat.py wxwork history --pages 2 --expect TITLE --count-only
  chat.py dingtalk search KEYWORD --all --pages 3
  chat.py qq search KEYWORD --expect TITLE --count-only
Options:
  --expect TITLE   exact open header for check, read, search, history or latest.
                   Never switches. Positional TITLE may switch and mark read.
  --count-only     omit names and text from list, read, history and search.
  --local-ocr      WeChat check/read/history/search using native Windows OCR.
  --json           optional. Operations already return JSON.
  QQ list reports only rendered rows. next/previous request one scroll.
  refresh rechecks the frame. --pinned allows one click on a pinned row.
  QQ list/switch --from-chat TITLE stops if the current chat changed.
  QQ --require-state foreground|background|minimized|hidden checks the
  required state before operating. It never changes the window to match.
  QQ and Feishu search only loaded text. History requests additional batches
  (default 1). QQ scrolling requires foreground or --require-state background. Minimize changes window state.
  OCR pages include the starting view (default 3). Search stops on first
  matching view unless --all. Check position_restored and window_after.
  --restore may briefly show the window. Standalone restore leaves it visible.
  Desktop views do not prove complete history or time ranges. No sending or login.
  Exit 0: success. Exit 2: usage or missing dependency. Exit 4: failed operation."""


class Usage(ValueError):
    pass


@dataclass
class Request:
    app: str
    command: str
    name: str | None = None
    expect: str | None = None
    keyword: str | None = None
    pages: int | None = None
    count_only: bool = False
    restore: bool = False
    scan_all: bool = False
    local_ocr: bool = False
    pinned: bool = False
    sidebar_step: str | None = None
    require_state: str | None = None
    from_chat: str | None = None


def unsafe_string(value):
    # Keep ZWJ emoji sequences and non-breaking spaces in literal chat names.
    return not isinstance(value, str) or any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp")
                                            for c in value)


def argument(value):
    if (not value.strip() or value.startswith("--") or len(value) > 1024
            or unsafe_string(value)):
        raise Usage("Provide a nonempty title or keyword")
    return value


def parse(args):
    if args[:1] and args[0] in OPERATIONS:
        try:
            return parse_read(args)
        except (ValueError, TypeError, IndexError, OverflowError):
            raise Usage("Invalid reader options. Use --help") from None
    if len(args) < 2:
        raise Usage("Use --help")
    app, op, *rest = args
    if op not in COMMANDS.get(app, ()):
        raise Usage("Unsupported app or command")
    req = Request(app, op)
    if op == "search":
        req.keyword = argument(rest.pop(0) if rest else "")
        if not normalize(req.keyword):
            raise Usage("Empty keyword")
    elif op == "switch":
        req.name = argument(rest.pop(0) if rest else "")
    elif app in DESKTOP and op in ("read", "history") and rest and not rest[0].startswith("--"):
        req.name = argument(rest.pop(0))
    if op == "history" or (op == "search" and app in OCR):
        req.pages = 1 if app in DESKTOP else 3
    used = set()
    while rest:
        option = rest.pop(0)
        if option in used:
            raise Usage("Repeated option")
        used.add(option)
        if option == "--pages" and req.pages is not None and rest:
            value = rest.pop(0)
            if value not in {str(n) for n in range(1, 11)}:
                raise Usage("Use --pages 1-10")
            req.pages = int(value)
        elif option == "--expect" and not req.name and op in ("check", "read", "search", "history", "latest") and rest:
            req.expect = argument(rest.pop(0))
        elif option == "--count-only" and op in ("read", "search", "history", "list"):
            req.count_only = True
        elif option == "--pinned" and app == "qq" and op == "switch":
            req.pinned = True
        elif option == "--from-chat" and app == "qq" and op in ("list", "switch") and rest:
            req.from_chat = argument(rest.pop(0))
        elif option == "--require-state" and app == "qq" and op != "minimize" and rest:
            req.require_state = rest.pop(0)
            if req.require_state not in ("foreground", "background", "minimized", "hidden"):
                raise Usage("Invalid required QQ window state")
        elif option == "--sidebar-step" and app == "qq" and op == "list" and rest:
            req.sidebar_step = rest.pop(0)
            if req.sidebar_step not in ("next", "previous", "refresh"):
                raise Usage("Use --sidebar-step next, previous or refresh")
        elif option == "--local-ocr" and app == "wechat" and op in ("check", "read", "history", "search"):
            req.local_ocr = True
        elif option == "--restore" and app in OCR and op not in ("status", "restore"):
            req.restore = True
        elif option == "--all" and op == "search" and app in OCR:
            req.scan_all = True
        else:
            raise Usage("Unexpected argument or missing value. Use --help")
    return req


def wechat_args(op, args):
    request = parse(["wechat", op, *args])
    return request.restore, request.pages


def capabilities(app=None):
    if app is not None and app not in COMMANDS:
        raise Usage("Unknown app")
    clients = {}
    for key in ([app] if app else COMMANDS):
        desktop = key in DESKTOP
        backends = ["desktop"] + (["uia"] if key == "wechat" else []) + (["official"] if key in OFFICIAL else [])
        clients[key] = dict(record_backends=backends, official_user_cli=OFFICIAL.get(key),
                            reader_units=(["text_block"] if key == "qq" else
                                          ["text_part", "message"] if key == "feishu" else
                                          ["ocr_line", "uia_item"] if key == "wechat" else
                                          ["ocr_line", "message"] if key == "dingtalk" else ["ocr_line"]),
                            official_time_alignment=({"dingtalk": "second", "feishu": "minute"}.get(key)),
                            time_range_backend="official" if key in OFFICIAL else None,
                            commands=COMMANDS[key], search="loaded" if desktop else "ocr_views",
                            page_unit="additional_batches" if desktop else "views_including_first",
                            default_pages=1 if desktop else 3, max_pages=10,
                            tray="loaded_only" if desktop else "explicit_temporary_restore",
                            switch_states=["foreground", "background"],
                            foreground_required=[],
                            local_ocr_option=["check", "read", "history", "search"] if key == "wechat" else [],
                            exact_header_guard=True,
                            expect=["check", "read", "history", "search"] + (["latest"] if desktop else []),
                            may_mark_read=["switch"] + (["read_with_title", "history_with_title"] if desktop else []),
                            on_current_virtual_desktop_for_switch=key == "dingtalk")
        if key == "qq":
            clients[key].update(sidebar_scope="rendered", sidebar_step=["next", "previous", "refresh"],
                                sidebar_step_requires_foreground=False, sidebar_edges=True, require_state=True,
                                scroll_states=["foreground", "background"], on_current_virtual_desktop_for_switch=True,
                                background_scroll_requires_state=True, visible_pinned_indices=True,
                                pinned_switch=True, cooldown_seconds=60, timestamp_indices=True,
                                from_chat=True, sidebar_gap=True)
    return dict(ok=True, version=VERSION, apps=clients, sends_messages=False,
                reader=dict(schema=RECORD_SCHEMA, operations=OPERATIONS, default_output="counts",
                            schema_command="schema", official_page_size=50, default_official_pages=1,
                            desktop_scroll_requires_pages=True, query_filter="normalized_substring",
                            text_requires_opt_in=True, explicit_backend=True, auto_fallback=False,
                            index_plaintext=True, index_scoped_by=["agent", "app", "backend", "target"],
                            index_page_limit=500, index_page_bytes=4 * 1024 * 1024,
                            stores_only_on_explicit_sync=True, official_interval="[start,end)",
                            complete_history=False, policy_env="CHATBRIDGE_POLICY"),
                expect=["check", "read", "history", "search", "latest"],
                count_only=["list", "read", "search", "history"],
                complete_history=False, time_range_verified=False)


def node_path():
    return shutil.which(os.getenv("QQCLI_NODE") or "node")


def runtime_info():
    from shared_entry import HOME, BUILD
    folder = BASE.parents[1]
    shared = folder.parent == HOME / "releases" and bool(BUILD.fullmatch(folder.name))
    return dict(shared=shared, build=folder.name if shared else None)


def doctor():
    """Probe prerequisites only. Do not initialize a chat or mouse controller."""
    from agentmouse_client import server_path, MouseError
    try:
        mouse = server_path().is_file()
    except MouseError:
        mouse = False
    ps = shutil.which("powershell.exe")
    bundled = (BASE / "uia-deps" / "comtypes" / "__init__.py").is_file()
    info = dict(windows=sys.platform == "win32", python=sys.version.split()[0],
                powershell=bool(ps), node=bool(node_path()), agentmouse_file=mouse,
                dsh_file=Path(os.getenv("QQCLI_DSH_SERVER") or
                              r"C:\Tools\DshComputerUse\mcp\server.mjs").is_file(),
                comtypes="bundled" if bundled else "installed" if importlib.util.find_spec("comtypes")
                else "missing", chinese_ocr=None)
    if info["windows"] and ps:
        probe = ("$ErrorActionPreference='Stop';"
                 "$o=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime];"
                 "$l=[Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime];"
                 "if($o::TryCreateFromLanguage($l::new('zh-Hans'))){'yes'}else{'no'}")
        try:
            proc = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", probe],
                                  timeout=12, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            if not proc.returncode:
                info["chinese_ocr"] = proc.stdout.strip() == b"yes"
        except (OSError, subprocess.TimeoutExpired):
            pass
    from official_reader import executable, OFFICIAL
    info["official_cli"] = {name: bool(executable(app)) for app, name in OFFICIAL.items()}
    info["sqlite"] = importlib.util.find_spec("sqlite3") is not None
    try:
        policy = "restricted" if load_policy().restricted else "local"
    except ReaderError:
        policy = "invalid"
    return dict(ok=True, version=VERSION, dependencies=info, policy=policy,
                clients_checked=False, scope="dependencies_only", **runtime_info())


def desktop_process(req, args):
    # This subprocess cannot own a temporary restore. OCR cleanup runs in the parent.
    if sys.platform != "win32":
        return dict(ok=False, error="windows_required"), 4
    if not ((BASE / "uia-deps" / "comtypes" / "__init__.py").is_file()
            or importlib.util.find_spec("comtypes")):
        return dict(ok=False, code="missing_dependency", error="Install comtypes==1.5.0"), 2
    if req.app == "qq":
        from qq_guard import guarded_request, worker_timeout
        limit = worker_timeout(req.command, req.pages, bool(req.name))
        # A sidebar step causes an IA2 action even though its public verb is list.
        command = "sidebar_step" if req.sidebar_step else req.command
        return guarded_request(lambda: _desktop_worker(req, args, limit), command=command)
    return _desktop_worker(req, args, 50 + 10 * (req.pages or 1))


def _desktop_worker(req, args, timeout):
    flags = (["-E"] if sys.flags.ignore_environment else []) + (["-s"] if sys.flags.no_user_site else [])
    result = subprocess.run([sys.executable, "-B", *flags, "-X", "utf8", BASE / "probe.py"],
                            input=json.dumps(args).encode("ascii"), capture_output=True,
                            timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return dict(ok=False, error="invalid_response"), 4
    if (not isinstance(data, dict) or type(data.get("ok")) is not bool
            or result.returncode != (0 if data["ok"] else 4)
            or data.get("app") != req.app or data.get("operation") != req.command
            or data.get("version") != VERSION):
        return dict(ok=False, code="invalid_response", error="invalid_response"), 4
    if data["ok"]:
        sources = ("qq_msaa",) if req.app == "qq" else ("feishu_msaa", "feishu_uia")
        valid_state = ("foreground", "background", "minimized", "hidden")
        if (data.get("source") not in sources
                or data.get("window_before") not in valid_state
                or data.get("window_after") not in valid_state
                or (req.require_state and (data["window_before"] != req.require_state
                                           or data["window_after"] != req.require_state))
                or data.get("temporarily_restored") is not False
                or (req.command != "status" and any(type(data.get(k)) is not bool
                                                   for k in ("click_attempted", "clicked")))
                or (data.get("click_attempted") and not req.name)
                or (data.get("click_attempted", False) is not data.get("clicked", False))
                or (req.command == "switch" and data.get("switched") is not data.get("clicked"))
                or (req.app == "qq" and req.command == "list" and
                    (data.get("scrolls", 0) != int(req.sidebar_step in ("next", "previous")) or
                     data.get("sidebar_step") != req.sidebar_step or
                     (data.get("sidebar_edge") is not None and
                      data.get("sidebar_edge") != ("end" if req.sidebar_step == "next" else
                                                   "start" if req.sidebar_step == "previous" else None))))
                or (req.pinned and data.get("pinned_verified") is not True)
                or (req.from_chat and data.get("origin_verified") is not True)
                or (req.app == "qq" and (req.command in ("history", "latest") or req.sidebar_step)
                    and data["window_before"] != "foreground"
                    and not (req.require_state == data["window_before"] == "background"))):
            return dict(ok=False, error="invalid_response"), 4
    return data, result.returncode


def ocr(req):
    app, op, name, restore = req.app, req.command, req.name, req.restore
    if (app == "wechat" and op in ("check", "read", "history", "search")
            and os.environ.get("CHATBRIDGE_LOCAL_OCR") == "1"):
        req.local_ocr = True
    if op == "status":
        from wechat_restore import WeChatWindow, reserve_window
        window = WeChatWindow(app, include_hidden=True)
        with reserve_window(window.hwnd):
            window.verify_return()
            return dict(ok=True, requires_restore=window.initial_state in ("hidden", "minimized"),
                        **window.report())
    if app == "wechat" and (op == "list" or ((restore or req.local_ocr) and op in ("check", "read"))):
        from corporate import run
        return run(app, op, name, restore)
    node = node_path() if app == "wechat" and not req.local_ocr else None
    if app == "wechat" and not node and not req.local_ocr:
        raise Usage("Install Node.js or set QQCLI_NODE")
    if req.pages is not None:
        from wechat_history import run
        return run(node, BASE / "visible.mjs", req.pages, restore, keyword=req.keyword,
                   scan_all=req.scan_all, app=app, expected=req.expect)
    if app != "wechat":
        from corporate import run
        return run(app, op, name, restore)
    if op in ("switch", "restore"):
        from wechat_actions import run
        return run(node, BASE / "visible.mjs", op, name, restore)
    from wechat_restore import WeChatWindow
    from wechat_frames import ChatView
    window = WeChatWindow(include_hidden=True)
    with window.opened(False):
        view = ChatView(window, node, BASE / "visible.mjs")
        view.frame()
        data = window.ocr(node, BASE / "visible.mjs", op)
        view.frame()
    return dict(data, **window.report())


def execute(args, desktop):
    if args in (["--help"], ["-h"]):
        return dict(ok=True, help=HELP), 0
    if args == ["--version"]:
        return dict(ok=True, version=VERSION, **runtime_info()), 0
    if args == ["doctor"]:
        return doctor(), 0
    if args[:1] == ["schema"]:
        operation = args[1] if len(args) == 2 else "records"
        if len(args) > 2 or operation not in OPERATIONS:
            raise Usage("Unknown reader operation")
        return dict(ok=True, version=VERSION, operation=operation, schema=RECORD_SCHEMA,
                    outputSchema=result_schema(operation)), 0
    if args[:1] == ["capabilities"] and len(args) < 3:
        return capabilities(*args[1:]), 0
    req = parse(args)
    try:
        policy = load_policy()
        if req.command in OPERATIONS:
            from reader import read
            return read(req, policy, lambda values: _legacy(values, desktop))
        policy.legacy(req)
    except ReaderError as exc:
        from reader import envelope, failed
        return failed(str(exc), envelope(req, "invalid") if req.command in OPERATIONS else None)
    # A restricted WeChat reader must never forward pixels to a configured DSH server.
    if (policy.restricted and req.app == "wechat" and req.command in ("check", "read", "history", "search")
            and not req.local_ocr):
        args = [*args, "--local-ocr"]
    return _legacy(args, desktop)


def _legacy(args, desktop):
    req = parse(args)
    op = req.command
    if op == "check" and req.expect:
        # Use the same guarded and redacted read path for every adapter.
        # This is a single dispatch and cannot initiate a switch.
        data, status = _legacy([req.app, "read", *args[2:], "--count-only"], desktop)
        data["operation"] = op
        if data.get("ok") is True:
            data.update(body_checked=True, text_count=data["count"])
            if req.app in DESKTOP:
                data[FIELDS[req.app]] = data["count"]
        return data, status
    try:
        if req.app in DESKTOP and desktop is None:
            raw, status = desktop_process(req, args)
            if status == 2:
                return dict(ok=False, code="missing_dependency",
                            error="Install comtypes==1.5.0 or use the bundled Skill"), 2
            if status and raw.get("ok"):
                raw = dict(ok=False, error="invalid_response")
        elif desktop:
            if op == "search":
                req.command = "read"
            raw = desktop(req)
        else:
            raw = ocr(req)
    except ValueError as exc:
        if isinstance(exc, Usage):
            raise
        raw = dict(ok=False, error=str(exc))
    expected = req.expect or req.name
    data = finish(req.app, op, raw, expected=expected, keyword=req.keyword,
                  pages=req.pages, scan_all=req.scan_all, count_only=req.count_only)
    return data, 0 if data["ok"] else 4


def stdin_args(stream):
    try:
        raw = stream.read(16385)
        if not raw or len(raw) > 16384:
            raise ValueError()
        args = json.loads(raw.decode("utf-8-sig"))
        if (not isinstance(args, list) or not 1 <= len(args) <= 32
                or any(unsafe_string(value) or value == "--stdin-json" for value in args)):
            raise ValueError()
        return args
    except (ValueError, RecursionError):
        raise Usage("Expected one UTF-8 JSON string array of CLI arguments") from None


def main(args, *, desktop=None):
    args = list(args)
    if args in (["--help"], ["-h"]):
        print(HELP)
        return 0
    try:
        if args in (["--json", "--stdin-json"], ["--stdin-json", "--json"]):
            args = ["--stdin-json"]
        if args == ["--stdin-json"]:
            if sys.stdin.isatty():
                raise Usage("Pipe a UTF-8 JSON argument array to --stdin-json")
            args = stdin_args(sys.stdin.buffer)
        if args[:1] == ["--json"]:
            args.pop(0)
        elif args[-1:] == ["--json"]:
            args.pop()
        data, status = execute(args, desktop)
    except Usage as exc:
        code = "missing_dependency" if "QQCLI_NODE" in str(exc) else "invalid_arguments"
        data, status = dict(ok=False, code=code, error=str(exc)), 2
    except subprocess.TimeoutExpired:
        data, status = dict(ok=False, code="backend_timeout", error="backend_timeout",
                            next_action="check_current_before_retry"), 4
    except KeyboardInterrupt:
        data, status = dict(ok=False, code="interrupted", error="interrupted"), 4
    except Exception:
        data, status = dict(ok=False, code="backend_error", error="backend_error"), 4
    print(json.dumps(data, ensure_ascii=True, allow_nan=False))
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
