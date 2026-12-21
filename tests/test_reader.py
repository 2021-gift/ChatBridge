"""Integration checks from CLI and MCP through the same reader and permission boundary."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
from test_official import TempReader, args, lark, IDS, A, B, C
import chat
import history_index
from read_policy import ReaderError, Policy
import mcp_server as mcp
import wechat_uia

QQ = ["qq", "--expect", "合成甲"]
APPS = {"qq": ("blocks", "qq_msaa"), "feishu": ("parts", "feishu_uia"),
        "wechat": ("lines", "windows_ocr"), "wxwork": ("lines", "windows_ocr"),
        "dingtalk": ("lines", "windows_ocr")}


def desktop(req):
    key, source = APPS[req.app]
    title = req.expect or req.name or "合成甲"
    body = [["合成发送人", "ＡＢＣ"], ["Ｂ组"], ["Ｂ组"]] if req.app == "qq" else ["ＡＢＣ", "Ｂ组", "Ｂ组"]
    out = dict(ok=True, title=title, source=source, window_before="background", window_after="background",
               **{key: body})
    if req.app == "qq":
        out.update(row_ids=["10000000001", "10000000002", "10000000003"], preview_verification="preview_exact")
    if req.command == "history":
        out.update(initial_count=2, added=[1], pages_read=2, stop="no_movement", position_restored=True)
    return out


class ReadTests(TempReader):
    def get(self, *values):
        out, rc = chat.execute(list(values), desktop)
        self.assertEqual(rc, 0, out)
        return out

    def test_five_desktop_backends_only_counts(self):
        for app in APPS:
            row = self.get("records", app, "--expect", "合成甲")
            self.assertTrue(row["count_only"])
            self.assertEqual(row["count"], 3)
            self.assertFalse(row["coverage"]["complete"])
            self.assertNotIn("合成", str(row))
            self.assertNotIn("records", row)
            self.assertNotIn("100000000", str(row))
            self.assertEqual(row["source"], APPS[app][1])
        self.assertFalse(self.index.exists())

    def test_failures_preserve_hints_without_returning_content(self):
        for update, code in (({"title": "wrong"}, "title_mismatch"),
                             ({"keyboard_focus_changed": True}, "focus_unconfirmed"),
                             ({"foreground_changed": True}, "focus_unconfirmed"),
                             ({"pointer_changed": True}, "focus_unconfirmed"),
                             ({"clicked": True, "click_attempted": True}, "unexpected_action")):
            for op, flag in (("records", "--text"), ("sync", "--save")):
                row, rc = chat.execute([op, *QQ, flag], lambda req: dict(desktop(req), **update))
                self.assertEqual((row.get("code"), rc), (code, 4))
                self.assertNotIn("合成", str(row))
                if code in ("title_mismatch", "unexpected_action"):
                    self.assertIn("next_action", row)
        self.assertFalse(self.index.exists())

    def test_equal_ocr_records_across_capture_paths(self):
        def fake(req):
            return dict(desktop(req), source="history_ocr" if req.command == "history" else "windows_ocr")
        cmd = ["sync", "wxwork", "--expect", "示例群", "--save"]
        self.assertEqual(chat.execute(cmd, fake)[0]["inserted"], 3)
        row, code = chat.execute(cmd + ["--pages", "2"], fake)
        self.assertEqual((code, row["updated"], row["duplicates"]), (0, 0, 3))
        self.assertEqual(self.get("index-status", "wxwork", "--expect", "示例群")["count"], 3)

    def test_cli_mcp_same_schema_no_desktop_access(self):
        callback = Mock()
        for op in chat.OPERATIONS:
            schema, code = chat.execute(["schema", op], callback)
            self.assertEqual(code, 0)
            spec = schema["outputSchema"]
            self.assertEqual(spec["properties"]["operation"]["const"], op)
            if op != "purge-index":
                self.assertEqual(spec, mcp.TOOLS["chat_" + op.replace("-", "_")]["outputSchema"])
        self.assertEqual(chat.execute(["schema"], callback)[0]["operation"], "records")
        with self.assertRaises(chat.Usage):
            chat.execute(["schema", "unexpected"], callback)
        callback.assert_not_called()
        self.assertFalse(self.index.exists())

    def test_same_text_different_records(self):
        for app in APPS:
            row = self.get("records", app, "--expect", "合成甲", "--text")
            self.assertEqual(len({r["record_id"] for r in row["records"]}), 3)
            first = row["records"][0]
            self.assertNotEqual(first["unit"], "message")
            self.assertEqual(first["time_confidence"], "unknown")
            self.assertIsNone(first["message_time"])
            self.assertIsNone(first["sender"])
            self.assertIsNone(first["message_id"])
            self.assertEqual(first["observed_at"], row["observed_at"])
            self.assertEqual(first["identity"], "ui_row" if app == "qq" else "snapshot_occurrence")
        self.assertFalse(self.index.exists())

    def test_history_inherits_guards_and_count_search(self):
        for app in APPS:
            row = self.get("records", app, "--expect", "合成甲", "--pages", "2", "--query", "a bc")
            self.assertEqual(row["count"], 1)
            self.assertEqual(row["coverage"]["scanned"], 3)
            self.assertEqual(row["coverage"]["views"], 2)
            self.assertFalse(row["coverage"]["time_range_verified"])
            self.assertNotIn("合成", str(row))

    def test_never_leak_failed_content(self):
        for app in APPS:
            def bad(req):
                return dict(desktop(req), title="wrong")
            result, rc = chat.execute(["records", app, "--expect", "合成甲", "--text"], bad)
            self.assertEqual(rc, 4)
            self.assertEqual(result["code"], "title_mismatch")
            self.assertNotIn("合成", str(result))
            self.assertNotIn("wrong", str(result))

    def test_explicit_sync_dedup_and_local_query(self):
        for app in APPS:
            target = [app, "--expect", "示例群"]
            first = self.get("sync", *target, "--save")
            self.assertEqual(first["inserted"], 3)
            self.assertFalse(first["checkpoint_advanced"])
            self.assertNotIn("示例", str(first))
            second = self.get("sync", *target, "--save")
            self.assertEqual(second["duplicates"], 3)
            self.assertEqual(second["inserted"], 0)
            find = self.get("index", *target, "--query", "B组", "--text", "--limit", "1")
            self.assertEqual(find["count"], 2)
            self.assertTrue(find["coverage"]["more"])
            self.assertEqual(find["returned"], 1)
            last = self.get("index", *target, "--offset", "1", "--text", "--query", "B组")
            self.assertNotEqual(find["records"][0]["record_id"], last["records"][0]["record_id"])
            self.assertFalse(last["coverage"]["more"])
            self.assertEqual(self.get("index", *target, "--query", "%")["count"], 0)
        self.assertEqual(len(list(self.index.iterdir())), 1)

    def test_index_size_limit_pages_without_truncating_individual_records(self):
        big = "合成文本" * 200
        def adapter(req):
            return dict(desktop(req), blocks=[[big]] * 3)
        self.assertEqual(chat.execute(["sync", *QQ, "--save"], adapter)[0]["inserted"], 3)
        with patch.object(history_index, "PAGE_BYTES", 4000):
            ids = set()
            for offset in range(3):
                page = self.get("index", *QQ, "--text", "--offset", str(offset))
                self.assertEqual((page["count"], page["returned"]), (3, 1))
                self.assertEqual(page["records"][0]["text"], big)
                ids.add(page["records"][0]["record_id"])
                coverage = page["coverage"]
                self.assertEqual(coverage["revision"], 1)
                self.assertEqual(coverage["more"], offset != 2)
                self.assertEqual(coverage.get("next_offset"), offset + 1 if offset < 2 else None)
                self.assertEqual(coverage.get("byte_limit_reached", False), offset != 2)
            self.assertEqual(len(ids), 3)
        with patch.object(history_index, "PAGE_BYTES", 5):
            row, rc = chat.execute(["index", *QQ, "--text"], desktop)
            self.assertEqual((row["code"], rc), ("record_too_large", 4))
            self.assertNotIn("合成", str(row))
        self.get("sync", *QQ, "--save")
        self.assertEqual(self.get("index", *QQ)["coverage"]["revision"], 2)

    def test_corrupted_index_refuses_to_release_untrusted_or_misplaced_rows(self):
        self.get("sync", *QQ, "--save")
        with history_index.database(Policy(), write=True) as db:
            document = json.loads(db.execute("SELECT document FROM records WHERE rowid=2").fetchone()[0])
            document.update(untrusted=False, record_id="private")
            db.execute("UPDATE records SET document=? WHERE rowid=2", (json.dumps(document),))
        row, code = chat.execute(["index", *QQ, "--text"], desktop)
        self.assertEqual((code, row["code"]), (4, "index_unavailable"))
        self.assertNotIn("records", row)
        self.assertNotIn("private", str(row))

    def test_purge_one_target_only(self):
        for title in ("甲", "乙"):
            self.get("sync", "qq", "--expect", title, "--save")
        self.assertEqual(self.get("purge-index", "qq", "--expect", "甲", "--confirm")["deleted"], 3)
        self.assertEqual(self.get("index-status", "qq", "--expect", "甲")["count"], 0)
        self.assertEqual(self.get("index-status", "qq", "--expect", "乙")["count"], 3)

    def test_bad_arguments_are_never_dispatched(self):
        for argv in (["records"], ["records", "qq"], ["directory", "qq"], ["purge-index", *QQ],
                     ["sync", *QQ], ["sync", *QQ, "--save", "--text"], ["records", *QQ, "--save"],
                     ["records", *QQ, "--text", "--count-only"], ["records", *QQ, "--expect", "乙"],
                     ["records", *QQ, "--uia"], ["records", *QQ, "--pages", "11"],
                     ["records", *QQ, "--query", "   "], ["records", *QQ, "--restore"],
                     ["records", "wechat", "--expect", "甲", "--uia", "--restore"],
                     ["index", *QQ, "--start", A, "--end", B], ["index", *QQ, "--limit", "501"],
                     ["index", *QQ, "--offset", "-1"], ["index", *QQ, "--db", "other"],
                     ["records", *QQ, "--policy", "root"], ["records", *QQ, "--agent", "root"],
                     args("records") + ["--expect", "甲"], args("records", start=B),
                     args("records", start="2026-03-01T00:00:30Z"), args("records", end="yesterday"),
                     args("records", end="2026-03-02"), args("records", end="2026-03-02T00:00:00"),
                     args("records", end="2026-03-02T00:00:00+25:00"),
                     args("records", start="2026-03-01T00:00:30Z"),
                     args("records", start="2026-03-01T00:00:30+08:00"),
                     ["records", "feishu", "--chat-id", "oc_bad&x", "--start", A, "--end", B],
                     ["records", "dingtalk", "--chat-id", "群名称", "--start", A, "--end", B],
                     ["directory", "feishu", "--query", "xx"], ["index-status", *QQ, "--text"]):
            with self.subTest(argv=argv), self.assertRaises(chat.Usage):
                chat.parse(argv)
        self.assertFalse(self.index.exists())

    def test_legacy_read_unchanged(self):
        row = self.get("qq", "read", "--expect", "甲")
        self.assertEqual(len(row["blocks"]), 3)
        self.assertTrue(self.get("wechat", "read", "--count-only")["count_only"])
        self.assertFalse(self.index.exists())

    def test_failed_or_unwritable_index_is_redacted(self):
        with patch.dict(os.environ, CHATBRIDGE_INDEX_DIR="relative"):
            row, rc = chat.execute(["index", *QQ, "--text"], desktop)
            self.assertEqual(rc, 4)
            self.assertEqual(row["code"], "invalid_index_path")
        self.index.mkdir()
        history_index.location(Policy()).write_bytes(b"synthetic malformed db")
        row, rc = chat.execute(["index", *QQ, "--text"], desktop)
        self.assertEqual(rc, 4)
        self.assertEqual(row["code"], "index_unavailable")
        self.assertNotIn(str(self.root), str(row))


class HostPolicy(TempReader):
    def config(self, apps, name="one"):
        policy = self.root / "host.json"
        policy.write_text(json.dumps(dict(agent=name, apps=apps)), encoding="utf-8")
        os.environ["CHATBRIDGE_POLICY"] = str(policy)

    def denied(self, values, code="policy_denied"):
        fake = Mock()
        with patch("official_reader.run_vendor") as vendor:
            data, rc = chat.execute(values, fake)
            vendor.assert_not_called()
            fake.assert_not_called()
        self.assertEqual(rc, 4)
        self.assertEqual(data["code"], code)
        self.assertNotIn("合成", str(data))

    def test_bad_configuration_fails_closed(self):
        for path in ("", "relative.json", str(self.root / "missing")):
            os.environ["CHATBRIDGE_POLICY"] = path
            self.denied(["records", *QQ], "invalid_policy")
        for app, rule in (("bad", {}), ("qq", dict(allow="read")), ("qq", dict(allow=["send"])),
                          ("qq", dict(allow=["read"], titles="xxx")), ("qq", dict(allow=[], max_pages=True)),
                          ("qq", dict(allow=[], max_pages=11)), ("feishu", dict(allow=[], chat_ids=["甲"])),
                          ("qq", dict(allow=[], invalid=True))):
            self.config({app: rule})
            self.denied(["qq", "read"], "invalid_policy")
        for name in ("local", "../root", ".", "A", ""):
            self.config({}, name)
            self.denied(["qq", "read"], "invalid_policy")
        path = self.root / "host.json"
        path.write_text('{"agent":"a","apps":{},"apps":{}}', encoding="utf8")
        self.denied(["qq", "read"], "invalid_policy")

    def test_all_legacy_paths_restricted(self):
        self.config({"qq": dict(allow=["read"], titles=["合成甲"])})
        for v in (["qq", "read"], ["qq", "read", "--count-only"], ["qq", "check"], ["qq", "list"],
                  ["qq", "read", "合成甲", "--count-only"], ["qq", "switch", "合成甲"], ["qq", "minimize"],
                  ["qq", "search", "x", "--expect", "合成甲", "--count-only"],
                  ["qq", "history", "--expect", "合成甲", "--count-only"],
                  ["qq", "latest", "--expect", "合成甲"], ["wechat", "restore"],
                  ["records", *QQ, "--text"], ["records", *QQ, "--pages", "1"],
                  ["records", *QQ, "--query", "abc"], ["records", "qq", "--expect", "合成乙"],
                  ["records", "wxwork", "--expect", "合成甲"], ["sync", *QQ, "--save"],
                  ["index", *QQ], ["index-status", *QQ], ["purge-index", *QQ, "--confirm"]):
            self.denied(v)
        for v in (["records", *QQ], ["qq", "check", "--expect", "合成甲"],
                  ["qq", "read", "--expect", "合成甲", "--count-only"]):
            row, rc = chat.execute(v, desktop)
            self.assertEqual(rc, 0, row)
            self.assertNotIn("合成", str(row))
        self.assertFalse(self.index.exists())

    def test_policy_forces_local_ocr_and_literal_sidebar(self):
        from wechat_actions import select_row, MouseError
        self.config({"wechat": dict(allow=["read", "switch"], titles=["Ａ群"])})
        self.denied(["wechat", "switch", "Ａ群"])
        with self.assertRaisesRegex(MouseError, "title_not_visible"):
            select_row([dict(name="A群")], "Ａ群")
        self.assertEqual(select_row([dict(name="Ａ群")], "Ａ群")["name"], "Ａ群")
        with patch.object(chat, "ocr", side_effect=desktop) as backend:
            row, rc = chat.execute(["wechat", "read", "--expect", "Ａ群", "--count-only"], None)
            self.assertEqual(rc, 0, row)
            self.assertTrue(backend.call_args.args[0].local_ocr)

    def test_title_scope_never_lists_other_conversations(self):
        self.config({"qq": dict(allow=["list", "read", "text"], titles=["合成甲"])})
        self.denied(["qq", "list"])
        self.denied(["qq", "list", "--count-only"])
        self.config({"feishu": dict(allow=["list", "official"], chat_ids=[IDS["feishu"]])})
        self.denied(["directory", "feishu"])

    def test_official_window_and_desktop_separation(self):
        self.config({"feishu": dict(allow=["read", "official", "index", "text"],
                                    chat_ids=[IDS["feishu"]], titles="*", since=A, until=B)})
        self.assertEqual(self.invoke(args("records"), lark())["count"], 1)
        for v in (args("records", end=C), [*args("records"), "--pages", "2"],
                  args("index"), ["records", "feishu", "--expect", "合成甲"],
                  ["feishu", "read", "--expect", "合成甲"], args("sync")):
            self.denied(v)
        self.assertEqual(self.invoke([*args("index"), "--start", A, "--end", B], None)["count"], 0)

    def test_scroll_restore_window_uia_permissions(self):
        self.config({"wechat": dict(allow=["read", "scroll"], titles="*", max_pages=2)})
        self.denied(["wechat", "restore"])
        self.denied(["wechat", "read", "--count-only", "--restore"])
        self.denied(["records", "wechat", "--expect", "合成甲", "--uia"])
        self.denied(["records", "wechat", "--expect", "合成甲", "--pages", "3"])
        row, rc = chat.execute(["records", "wechat", "--expect", "合成甲", "--pages", "2"], desktop)
        self.assertEqual(rc, 0, row)

    def test_agent_databases_are_partitioned(self):
        apps = {"qq": dict(allow=["read", "save", "text", "index"], titles=["合成甲"])}
        self.config(apps)
        self.assertEqual(chat.execute(["sync", *QQ, "--save"], desktop)[0]["inserted"], 3)
        self.config(apps, "two")
        self.assertEqual(chat.execute(["index", *QQ], desktop)[0]["count"], 0)
        self.config(apps)
        self.assertEqual(chat.execute(["index", *QQ], desktop)[0]["count"], 3)
        self.denied(["purge-index", *QQ, "--confirm"])
        self.config({"qq": dict(allow=["read", "save"], titles=["合成甲"])})
        self.denied(["sync", *QQ, "--save"])


class McpReader(TempReader):
    def call(self, name, **kwargs):
        return mcp.respond(dict(jsonrpc="2.0", id=1, method="tools/call",
                                params=dict(name="chat_" + name, arguments=kwargs)), True)

    def test_index_and_structured_content(self):
        row = self.call("index", app="qq", expect="合成甲", limit=20, offset=0)["result"]
        self.assertEqual(json.loads(row["content"][0]["text"]), row["structuredContent"])
        self.assertTrue(row["structuredContent"]["count_only"])
        self.assertFalse(self.call("index_status", app="qq", expect="甲")["result"]["isError"])

    def test_intent_and_no_arbitrary_paths(self):
        for name, options in (("records", {}), ("records", dict(pages=2, expect="甲")),
                              ("records", dict(agent="other", expect="甲")),
                              ("records", dict(allow_scroll=True, expect="甲")),
                              ("records", dict(allow_save=True, expect="甲")),
                              ("sync", dict(expect="甲")), ("sync", dict(expect="甲", allow_save=False)),
                              ("purge_index", dict(expect="甲", confirm=True)),
                              ("index", dict(expect="甲", db="x")), ("index", dict(expect="甲", limit=0)),
                              ("directory", {})):
            self.assertEqual(self.call(name, app="qq", **options)["error"]["code"], -32602)
        self.assertEqual(mcp.arguments("chat_records", dict(app="qq", expect="甲", allow_scroll=True, pages=2)),
                         ["records", "qq", "--expect", "甲", "--pages", "2"])

    def test_mcp_official_and_policy_denial(self):
        options = dict(app="feishu", chat_id=IDS["feishu"], start=A, end=B)
        with patch("official_reader.run_vendor", return_value=lark()) as vendor:
            self.assertTrue(self.call("records", **options)["result"]["structuredContent"]["count_only"])
            self.assertEqual(self.call("sync", **options, allow_save=True)["result"]["structuredContent"]["inserted"], 1)
            vendor.reset_mock()
            with patch.dict(os.environ, CHATBRIDGE_POLICY=""):
                result = self.call("records", **options)["result"]
                self.assertTrue(result["isError"])
                data = result["structuredContent"]
                self.assertEqual(data["code"], "invalid_policy")
                self.assertEqual(data["schema"], "chatbridge.records.v1")
                self.assertEqual((data["operation"], data["app"], data["policy"]), ("records", "feishu", "invalid"))
                self.assertNotIn(IDS["feishu"], str(data))
                vendor.assert_not_called()


class UiaTests(unittest.TestCase):
    def test_dual_observation_and_redaction(self):
        w = Mock()
        w.report.return_value = {"window_before": "hidden", "window_after": "hidden"}
        first = ((1,), (2,), ("甲",))
        with patch.object(wechat_uia, "snapshot", return_value=first), patch.object(wechat_uia.time, "sleep"):
            self.assertNotIn("甲", str(wechat_uia.sample(None, w, "甲", True)))
            self.assertEqual(wechat_uia.sample(None, w, "甲", False)["lines"], ["甲"])
        for last in (((1,), (3,), ("甲",)), ((1,), (2,), ("乙",)), ((2,), (2,), ("甲",))):
            with patch.object(wechat_uia, "snapshot", side_effect=[first, last]), patch.object(wechat_uia.time, "sleep"):
                with self.assertRaisesRegex(ReaderError, "pane_changed"):
                    wechat_uia.sample(None, w, "甲", False)

    def test_uia_does_not_fall_back_to_ocr(self):
        with patch.object(wechat_uia, "guarded_read", side_effect=ReaderError("header_unconfirmed")), \
                patch.object(chat, "ocr") as ocr:
            row, code = chat.execute(["records", "wechat", "--expect", "甲", "--uia"], None)
            self.assertEqual(code, 4)
            self.assertEqual(row["code"], "header_unconfirmed")
            ocr.assert_not_called()
