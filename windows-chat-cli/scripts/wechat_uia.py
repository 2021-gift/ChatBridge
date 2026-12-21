"""Opt-in Weixin UIA read. No interaction patterns, inputs, OCR fallback or window reveal."""
import json
from pathlib import Path
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from bridge_contract import failure
from read_policy import ReaderError, valid


def unique(nodes, code):
    if len(nodes) != 1:
        raise ReaderError(code)
    return nodes[0]


def descendants(parent, condition, pid, limit, scope=4):
    found = parent.FindAll(scope, condition)
    if not 0 <= found.Length <= limit:
        raise ReaderError("tree_limit")
    result = [found.GetElement(i) for i in range(found.Length)]
    if any(n.CurrentProcessId != pid for n in result):
        raise ReaderError("wrong_window")
    return result


def roles(api, window, title):
    root = api.ElementFromHandle(window.hwnd)
    if root.CurrentProcessId != window.pid:
        raise ReaderError("wrong_window")
    def by_type(t, n):
        return descendants(root, api.CreatePropertyCondition(30003, t), window.pid, n)
    headers = [n for n in by_type(50020, 6000)
               if (n.CurrentAutomationId or "").endswith("current_chat_name_label")]
    header = unique(headers, "header_unconfirmed")
    if header.CurrentName != title:
        raise ReaderError("title_mismatch")
    # Require the chat editor role, but never access its value or its text.
    editors = [n for n in by_type(50004, 100)
               if (n.CurrentAutomationId or "").endswith("chat_input_field")]
    editor = unique(editors, "pane_unconfirmed")
    messages = unique([n for n in by_type(50008, 100) if n.CurrentName in ("消息", "Messages")],
                      "pane_unconfirmed")
    ids = tuple(tuple(n.GetRuntimeId()) for n in (root, header, editor, messages))
    if not all(ids) or len(set(ids)) != len(ids):
        raise ReaderError("pane_unconfirmed")
    return ids, messages


def snapshot(api, window, title):
    window.verify_return()
    ids, pane = roles(api, window, title)
    rows = descendants(pane, api.CreatePropertyCondition(30003, 50007), window.pid, 1000, scope=2)
    if not rows:
        raise ReaderError("no_text")
    keys = tuple(tuple(n.GetRuntimeId()) for n in rows)
    if not all(keys) or len(set(keys)) != len(keys):
        raise ReaderError("pane_unconfirmed")
    names = tuple(n.CurrentName for n in rows)
    if any(not isinstance(s, str) or not s.strip() or len(s) > 65536 for s in names):
        raise ReaderError("content_unconfirmed")
    if sum(map(len, names)) > 1000000:
        raise ReaderError("tree_limit")
    if roles(api, window, title)[0] != ids:
        raise ReaderError("pane_changed")
    window.verify_return()
    return ids, keys, names


def sample(api, window, title, counts):
    first = snapshot(api, window, title)
    time.sleep(.65)
    if snapshot(api, window, title) != first:
        raise ReaderError("pane_changed")
    n = len(first[-1])
    out = dict(ok=True, scope="loaded", source="wechat_uia", expected_verified=True, count=n,
               count_only=counts, unit="uia_items", captures=2,
               coverage=dict(complete=False, time_range_verified=False, views=1, scanned=n,
                             unit="uia_items", stop="loaded_only"), **window.report())
    if not counts:
        out.update(title=title, lines=list(first[-1]))
    return out


def worker():
    from wechat_restore import WeChatWindow, reserve_window
    from accessibility import cc
    title, counts = json.load(sys.stdin)
    if not valid(title) or type(counts) is not bool:
        raise ReaderError("invalid_arguments")
    window = WeChatWindow("wechat", include_hidden=True)
    with reserve_window(window.hwnd):
        before = window.u.GetForegroundWindow()
        module = cc.GetModule("UIAutomationCore.dll")
        api = cc.CreateObject(module.CUIAutomation8, interface=module.IUIAutomation)
        result = sample(api, window, title, counts)
        window.verify_return()
        if window.u.GetForegroundWindow() != before:
            raise ReaderError("foreground_changed")
        return result


def guarded_read(req):
    counts = not req.query and not req.text and req.command != "sync"
    if sys.platform != "win32":
        raise ReaderError("windows_required")
    flags = (["-E"] if sys.flags.ignore_environment else []) + (["-s"] if sys.flags.no_user_site else [])
    proc = subprocess.run([sys.executable, "-B", *flags, "-X", "utf8", Path(__file__).resolve()],
                          input=json.dumps([req.target, counts]).encode("ascii"),
                          capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        data = json.loads(proc.stdout)
        if proc.returncode or not isinstance(data, dict):
            raise ValueError()
        if data.get("ok") is False:
            return failure(data), 4
        if (data.get("ok") is not True or data.get("source") != "wechat_uia"
                or data.get("expected_verified") is not True or data.get("count_only") is not counts
                or data.get("window_before") not in ("foreground", "background", "minimized", "hidden")
                or data["window_before"] != data.get("window_after") or data.get("temporarily_restored") is not False
                or type(data.get("count")) is not int or not 1 <= data["count"] <= 1000
                or (counts and ("lines" in data or "title" in data))
                or (not counts and (data.get("title") != req.target or not isinstance(data.get("lines"), list)
                                    or len(data["lines"]) != data["count"]
                                    or not all(isinstance(s, str) and s.strip() for s in data["lines"])))):
            raise ValueError()
        return data, 0
    except (ValueError, KeyError, TypeError):
        raise ReaderError("invalid_response") from None


if __name__ == "__main__":
    try:
        result = worker()
    except ModuleNotFoundError:
        result = dict(ok=False, code="missing_dependency")
    except (ReaderError, ValueError) as exc:
        result = failure(dict(error=str(exc)), "accessibility_unavailable")
    except Exception:
        result = dict(ok=False, code="accessibility_unavailable")
    print(json.dumps(result, ensure_ascii=True))
