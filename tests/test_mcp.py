"""MCP protocol and authorization checks, no live clients."""
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
import mcp_server as m


class ServerTests(unittest.TestCase):
    def stream(self, *rows):
        buf = BytesIO()
        m.serve(BytesIO(b"".join((row if isinstance(row, bytes) else json.dumps(row).encode()) + b"\n"
                                 for row in rows)), buf)
        return list(map(json.loads, buf.getvalue().splitlines()))

    def msg(self, method, params=None):
        return dict(jsonrpc="2.0", method=method, id=1, params=params or {})

    def test_negotiation_and_calls(self):
        rows = self.stream(self.msg("tools/list"), self.msg("initialize", dict(protocolVersion="2025-06-18")),
                           dict(jsonrpc="2.0", method="notifications/initialized"), self.msg("tools/list"),
                           self.msg("tools/call", dict(name="chat_capabilities")), self.msg("ping"))
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["error"]["code"], -32002)
        self.assertEqual(rows[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(len(rows[2]["result"]["tools"]), 17)
        self.assertFalse(json.loads(rows[3]["result"]["content"][0]["text"])["sends_messages"])
        self.assertEqual(rows[3]["result"]["structuredContent"],
                         json.loads(rows[3]["result"]["content"][0]["text"]))
        self.assertEqual(rows[4]["result"], {})

    def test_every_tool_has_structured_output(self):
        listed, = self.stream(self.msg("initialize"), self.msg("tools/list"))[1:]
        tools = listed["result"]["tools"]
        self.assertEqual(len(tools), 17)
        self.assertTrue(all("inputSchema" in item and "outputSchema" in item for item in tools))
        with patch.object(m, "arguments", return_value=[]), patch.object(
                m.chat, "execute", return_value=(dict(ok=True, count=3), 0)):
            for tool in tools:
                name = tool["name"]
                row = m.respond(self.msg("tools/call", dict(name=name, arguments={})), True)["result"]
                self.assertEqual(row["structuredContent"], dict(ok=True, count=3))
                self.assertEqual(json.loads(row["content"][0]["text"]), row["structuredContent"])

    def test_reject_duplicate_keys_before_dispatch(self):
        line = (b'{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"chat_records",'
                b'"arguments":{"app":"qq","expect":"demo","count_only":true,"count_only":false}}}')
        with patch.object(m.chat, "execute") as execute:
            rows = self.stream(self.msg("initialize"), line)
            self.assertEqual(rows[1]["error"]["code"], -32700)
            execute.assert_not_called()

    def test_malformed_and_oversize(self):
        rows = self.stream(b"{", b"x" * (m.LIMIT + 8), [], self.msg("ping"))
        self.assertEqual([x.get("error", {}).get("code") for x in rows], [-32700, -32700, -32600, None])

    def test_no_accidental_actions(self):
        with patch.object(m.chat, "execute") as execute:
            for name, args in [
                ("read", {"app": "qq"}), ("switch", {"app": "qq", "title": "demo"}),
                ("switch", {"app": "qq", "title": "demo", "allow_switch": 1}),
                ("restore", {"app": "wechat"}), ("minimize", {"app": "qq"}),
                ("latest", {"app": "qq", "expect": "demo"}),
                ("history", {"app": "qq", "expect": "demo", "allow_scroll": False}),
                ("read", {"app": "qq", "expect": "demo", "count_only": 0}),
                ("search", {"app": "wechat", "keyword": "a", "expect": "demo", "pages": 2}),
                ("status", {"app": "qq", "restore": True}),
                ("send", {"app": "qq"}), ("read", {"app": "qq", "expect": "--restore"})]:
                row = m.respond(self.msg("tools/call", dict(name="chat_" + name, arguments=args)), True)
                self.assertEqual(row["error"]["code"], -32602)
                self.assertNotIn("demo", str(row))
            execute.assert_not_called()

    def test_count_by_default_native_ocr_and_literal_names(self):
        args = m.arguments("chat_search", dict(app="wechat", expect="课 & 组", keyword="截止 %a%"))
        self.assertEqual(args, ["wechat", "search", "截止 %a%", "--pages", "1", "--expect",
                                "课 & 组", "--count-only", "--local-ocr"])
        self.assertEqual(m.arguments("chat_read", dict(app="qq", expect="课程", count_only=False)),
                         ["qq", "read", "--expect", "课程"])

    def test_explicit_intent(self):
        self.assertEqual(m.arguments("chat_switch", dict(app="qq", title="课程", allow_switch=True)),
                         ["qq", "switch", "课程"])
        self.assertIn("3", m.arguments("chat_history", dict(app="wechat", expect="课程", pages=3,
                                                           allow_scroll=True, restore=True)))

    def test_no_dispatch_on_notification_or_caught_error_leak(self):
        with patch.object(m.chat, "execute", side_effect=RuntimeError("private")) as call:
            row = self.msg("tools/call", dict(name="chat_status", arguments={"app": "qq"}))
            result = m.respond(row, True)
            self.assertTrue(result["result"]["isError"])
            self.assertNotIn("private", str(result))
            del row["id"]
            self.assertIsNone(m.respond(row, True))
            call.assert_called_once()
