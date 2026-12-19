import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

BASE = Path(__file__).resolve().parent
HELP = """chat.py qq|feishu check|list|read|history|latest [title] [--pages 1-10]
chat.py qq switch TITLE
chat.py wechat|wxwork|dingtalk check|read
chat.py wechat check|read [--restore]
chat.py wechat history [--pages 1-10] [--restore]
chat.py wechat search KEYWORD [--pages 1-10] [--all] [--restore]
chat.py wechat list [--restore]
chat.py wechat switch TITLE [--restore]
chat.py wechat restore
  search returns matching OCR lines from the first matching view, or all
  requested views with --all. list/switch use visible sidebar names only.
  restore brings an existing tray or minimized WeChat window to the background.
  Read the open WeChat conversation, oldest lines first. Default: 3 views
  including the current view. Attempts to return to the starting position.
  --restore temporarily shows a minimized WeChat window behind other apps.
  JSON output. Exit 2: usage or prerequisite error. Exit 4: read/restore failed."""


def error(msg):
    print(json.dumps(dict(ok=False, error=msg)))
    sys.exit(2)


def wechat_args(op, args):
    args = args.copy()
    restore = bool(args) and "--restore" in (args[0], args[-1])
    if restore:
        args.remove("--restore")
    if op == "history":
        if not args:
            return restore, 3
        if (len(args) == 2 and args[0] == "--pages"
                and args[1] in {str(i) for i in range(1, 11)}):
            return restore, int(args[1])
        error("Use wechat history [--pages 1-10] [--restore] for the open chat")
    if args or op not in ("check", "read"):
        error("Use wechat check, read or history")
    return restore, None


def parse_wechat(op, args):
    """Validate all arguments before touching any window or opening AgentMouse."""
    args = args.copy()
    value = None
    scan_all = False
    if op in ("search", "switch"):
        if not args or args[0].startswith("--") or not args[0].strip():
            error("Provide a nonempty keyword or exact visible conversation title")
        value = args.pop(0).strip()
    if op == "search" and "--all" in args:
        if args.index("--all") > 0 and args[args.index("--all") - 1] == "--pages":
            error("Expected a number after --pages")
        scan_all = True
        args.remove("--all")
    if op in ("list", "switch", "restore"):
        if args and (args != ["--restore"] or op == "restore"):
            error("Unexpected WeChat argument")
        return bool(args), None, value, False
    restore, pages = wechat_args("history" if op == "search" else op, args)
    return restore, pages, value, scan_all


def main(args):
    if args in (["--help"], ["-h"]):
        print(HELP)
        return 0
    if len(args) < 2:
        error("Use --help")
    app, op, *rest = args
    if app in ("qq", "feishu"):
        if op not in ("list", "check", "read", "history", "latest") and not (app == "qq" and op == "switch"):
            error("Unsupported command")
        if op in ("list", "check", "latest") and rest:
            error("Unexpected argument")
        cmd = [sys.executable, BASE / ("qqwin.py" if app == "qq" else "feishu.py"), op, *rest]
    elif app in ("wechat", "wxwork", "dingtalk"):
        restore, pages = False, None
        if app == "wechat":
            restore, pages, value, scan_all = parse_wechat(op, rest)
        elif rest or op not in ("check", "read"):
            error("Only check and read of the currently open chat are available")
        node = shutil.which(os.getenv("QQCLI_NODE") or "node")
        if not node:
            error("Install Node.js or set QQCLI_NODE")
        if pages is not None:
            from wechat_history import run
            result = run(node, BASE / "visible.mjs", pages, restore, keyword=value, scan_all=scan_all)
            print(json.dumps(result))
            return 0 if result["ok"] else 4
        if app == "wechat" and op in ("list", "switch", "restore"):
            from wechat_actions import run
            result = run(node, BASE / "visible.mjs", op, value, restore)
            print(json.dumps(result))
            return 0 if result["ok"] else 4
        if restore:
            cmd = [sys.executable, BASE / "wechat_restore.py", node, BASE / "visible.mjs", op]
        else:
            cmd = [node, BASE / "visible.mjs", app, op]
    else:
        error("Unknown app")
    return subprocess.run(cmd, env=dict(os.environ, PYTHONUTF8="1")).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
