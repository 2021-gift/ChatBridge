"""Internal worker. One validated desktop request on stdin, captured by chat.py."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from chat import parse, DESKTOP, VERSION


def main():
    envelope = {}
    try:
        args = json.load(sys.stdin)
        if not isinstance(args, list) or not all(isinstance(s, str) for s in args):
            raise ValueError()
        req = parse(args)
        if req.app not in DESKTOP or req.command not in ("status", "list", "read", "history", "latest", "minimize", "switch", "search", "check"):
            raise ValueError()
        envelope = dict(app=req.app, operation=req.command, version=VERSION)
        if req.app == "qq":
            from qqwin import run
        else:
            from feishu import run
        op = req.command
        if op == "search":
            req.command = "read"
        data = run(req)
        data.update(envelope)
        print(json.dumps(data, ensure_ascii=True, allow_nan=False))
        return 0 if data["ok"] else 4
    except Exception:
        print(json.dumps(dict(ok=False, error="accessibility_unavailable", **envelope)))
        return 4


if __name__ == "__main__":
    sys.exit(main())
