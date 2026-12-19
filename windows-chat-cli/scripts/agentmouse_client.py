"""Small stdio client for the optional, locally installed AgentMouse MCP server."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import threading
import time


class MouseError(RuntimeError):
    """A diagnostic code only. Never forward window contents or MCP error bodies."""


def server_path():
    custom = os.getenv("CHATBRIDGE_AGENTMOUSE")
    if custom:
        path = Path(custom)
    else:
        root = os.getenv("LOCALAPPDATA")
        if not root:
            raise MouseError("agentmouse_missing")
        path = Path(root) / "AgentMouse" / "0.8.3" / "mcp-server.mjs"
    if not path.is_absolute() or not path.is_file():
        raise MouseError("agentmouse_missing")
    return path


class AgentMouse:
    def __init__(self, node):
        self.proc = subprocess.Popen(
            [node, server_path()], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.seq = 0
        self.inbox = Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.inbox.put(line)
        finally:
            self.inbox.put(None)

    def request(self, method, params=None, notify=False):
        self.seq += 1
        data = dict(jsonrpc="2.0", method=method, params=params or {})
        if not notify:
            data["id"] = self.seq
        try:
            self.proc.stdin.write(json.dumps(data).encode("utf-8") + b"\n")
            self.proc.stdin.flush()
            if notify:
                return
            deadline = time.monotonic() + 20
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MouseError("agentmouse_timeout")
                raw = self.inbox.get(timeout=remaining)
                if raw is None:
                    raise MouseError("agentmouse_disconnected")
                reply = json.loads(raw)
                if reply.get("id") == self.seq:
                    if "error" in reply:
                        raise MouseError("agentmouse_rpc_error")
                    return reply["result"]
        except Empty:
            raise MouseError("agentmouse_timeout") from None
        except (OSError, ValueError, KeyError):
            raise MouseError("agentmouse_protocol_error") from None

    def initialize(self):
        data = self.request("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                            clientInfo=dict(name="ChatBridge", version="0.2")))
        if data["serverInfo"]["name"] != "agentmouse":
            raise MouseError("agentmouse_identity")
        self.request("notifications/initialized", notify=True)
        return data["serverInfo"]

    def call(self, name, **args):
        result = self.request("tools/call", dict(name="pointer_" + name, arguments=args))
        body = next((v["text"] for v in result["content"] if v["type"] == "text"), "")
        if result.get("isError"):
            try:
                code = json.loads(body).get("code", "")
            except (ValueError, AttributeError):
                code = ""
            if not isinstance(code, str) or not re.fullmatch("[a-z][a-z_]{2,60}", code):
                code = "agentmouse_" + name + "_failed"
            raise MouseError(code)
        try:
            return json.loads(body)
        except ValueError:
            raise MouseError("agentmouse_malformed_result") from None

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.reader.join(timeout=1)
        self.proc.stdout.close()


@contextmanager
def connected(node):
    client = AgentMouse(node)
    try:
        client.info = client.initialize()
        yield client
    finally:
        client.close()


def require_idle(client):
    """Refuse to disturb an active controller, including during window restores."""
    try:
        if client.call("status").get("armed") is not False:
            raise MouseError("agentmouse_busy")
    except MouseError as exc:
        if str(exc) != "not_running":
            raise


@contextmanager
def controller(client, allow_input=False):
    """Own just this operation. Never interrupt another active controller."""
    require_idle(client)
    try:
        state = client.call("open", allowInput=allow_input)
        guards = ("windowIdentityGuard", "activationGuard", "postActionFrameGuard")
        if not all(state.get(k) for k in guards) or state.get("armed") != allow_input:
            raise MouseError("agentmouse_not_ready")
        yield
    finally:
        if client.call("pause").get("armed") is not False:
            raise MouseError("agentmouse_pause_unconfirmed")
