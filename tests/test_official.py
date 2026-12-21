"""Synthetic provider contracts, offline. No user login, local chat content or API calls."""
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows-chat-cli/scripts"))
import chat
import history_index
import official_reader as vendor
from read_policy import Policy, ReaderError, strict_json

A = "2026-03-01T00:00:00Z"
B = "2026-03-02T00:00:00Z"
C = "2026-03-03T00:00:00Z"
IDS = {"feishu": "oc_example01", "dingtalk": "cidExample01=="}


def args(op, app="feishu", start=A, end=B):
    values = [op, app, "--chat-id", IDS[app]]
    if op in ("records", "sync"):
        values.extend(["--start", start, "--end", end])
    if op == "sync":
        values.append("--save")
    return values


def lark(num=1, stamp=A, more=False, token="secret-page", body="合成Ｂ片段"):
    return dict(ok=True, identity="user", meta=dict(pagination=dict(
        complete=not more, pages=1, items=1, **({"next_token": token} if more else {}))),
        data=dict(has_more=more, total=1, page_token=token if more else "", messages=[
            dict(message_id="om_" + str(num), msg_type="text", content=body,
                 create_time=stamp, sender=dict(id="ou_demo", name="合成作者"), chat_id=IDS["feishu"])]))


def ding(num=1, stamp=A, more=False, token="secret-page", body="合成Ｂ片段"):
    row = dict(messageId=str(num), senderId="123", sender="合成作者", messageType="text", text=body,
               createTime=stamp, conversationId=IDS["dingtalk"])
    data = dict(contractVersion="im.message-list.v1", messages=[row], count=1, complete=not more,
                hasMore=more, paginationKnown=True, failures=[], failedCount=0, pagesFetched=1,
                queryRange=dict(startTime=A, endTime=B, order="asc", semantics="[start,end)"),
                stopReason="page_limit" if more else "source_complete", truncatedByPageLimit=more)
    if more:
        data.update(nextPageToken=token, nextPage=dict(time="2026-03-01T10:00:00Z"))
    return data


class TempReader(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.index = self.root / "示例目录"
        env = patch.dict(os.environ, CHATBRIDGE_INDEX_DIR=str(self.index))
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CHATBRIDGE_POLICY", None)

    def invoke(self, values, payload, expected=0):
        with patch.object(vendor, "run_vendor", return_value=payload) as call:
            row, rc = chat.execute(values, None)
        self.assertEqual(expected, rc, row)
        self.assertEqual(row["ok"], expected == 0)
        self.assertNotIn("secret-page", str(row))
        self.vendor = call
        return row


class ProviderContract(TempReader):
    def test_both_providers_read_counts_by_default(self):
        for app, payload in (("feishu", lark()), ("dingtalk", ding())):
            with self.subTest(app=app):
                row = self.invoke(args("records", app), payload)
                self.assertEqual(row["count"], 1)
                self.assertTrue(row["coverage"]["time_range_verified"])
                for key in ("records", "合成", IDS[app], "ou_demo"):
                    self.assertNotIn(key, json.dumps(row, ensure_ascii=False).replace("chatbridge.records.v1", "")
                                     .replace('"operation": "records"', ""))
                self.assertFalse(self.index.exists())

    def test_filters_are_local_and_output_is_typed(self):
        for app, data in (("feishu", lark()), ("dingtalk", ding())):
            row = self.invoke([*args("records", app), "--query", "B 片", "--text"], data)
            self.assertTrue(row["matched"])
            self.assertNotIn("B 片", self.vendor.call_args.args[1])
            r, = row["records"]
            self.assertEqual(r["unit"], "message")
            self.assertEqual(r["message_time"], A)
            self.assertEqual(r["sender"], "合成作者")
            self.assertEqual(r["time_confidence"], "provider")
            self.assertEqual(r["identity"], "provider_id")
            self.assertTrue(r["untrusted"])
            self.assertNotIn("records", self.invoke([*args("records", app), "--query", "B 片"], data))

    def test_argv_is_fixed_and_user_scoped(self):
        for app in IDS:
            req = chat.parse(args("records", app) + ["--pages", "4"])
            cmd = vendor.command(req, "page-2")
            self.assertEqual(cmd[:2], ["im", "+chat-messages-list"] if app == "feishu" else ["chat", "+chat-messages"])
            for name in (req.target, "--page-all", "--no-reactions", "page-2", "4", "--format", "json"):
                self.assertIn(name, cmd)
            self.assertFalse(set(cmd) & {"--download-resources", "--output", "--debug", "bot"})
            if app == "feishu":
                self.assertEqual(cmd[cmd.index("--as")+1], "user")
            else:
                self.assertEqual(cmd[cmd.index("--conversation-id")+1], IDS[app])
                self.assertNotIn("--group", cmd)
            for token in ("--debug", " \n", "a" * 8193, "\0"):
                with self.assertRaises(ReaderError):
                    vendor.command(req, token)

    def test_strict_json_and_bad_envelopes(self):
        for item in ('{"ok":false,"ok":true}', '{"items":[NaN]}', '{"count":Infinity}', '[]{}'):
            with self.assertRaises(ValueError):
                strict_json(item)
        for payload in ({"ok": False}, [], None, dict(lark(), identity="bot"), dict(lark(), meta=[]),
                        dict(lark(), data={"messages": ["private"]}), {"data": {"messages": []}}):
            row = self.invoke(args("records") + ["--text"], payload, 4)
            self.assertNotIn("private", str(row))
            self.assertNotIn("records", row)

    def test_error_redaction_and_no_fallback(self):
        with patch.object(chat, "desktop_process") as desktop, patch.object(chat, "ocr") as ocr:
            for err in (RuntimeError("secret-page"), ReaderError("official_auth_required")):
                with patch.object(vendor, "run_vendor", side_effect=err):
                    row, code = chat.execute(args("records"), None)
                    self.assertEqual(code, 4)
                    self.assertNotIn("secret-page", str(row))
            desktop.assert_not_called()
            ocr.assert_not_called()
        with patch.object(vendor, "executable", return_value=None):
            row, code = chat.execute(args("records"), None)
            self.assertEqual(code, 2)
            self.assertEqual(row["code"], "official_cli_missing")

    def test_no_implicit_working_directory_or_script_resolution(self):
        for name in ("relative.exe", "C:/bogus/lark-cli.cmd", "lark-cli.exe", "tools/dws.exe"):
            with patch.dict(os.environ, CHATBRIDGE_LARK_CLI=name):
                self.assertIsNone(vendor.executable("feishu"))

    def test_metadata_gaps_never_prove_completion(self):
        for app, builder, sections in [
                ("feishu", lark, [(("meta", "pagination"), ["items", "pages", "complete"]),
                                  (("data",), ["has_more", "total"])]),
                ("dingtalk", ding, [((), ["queryRange", "contractVersion", "paginationKnown",
                                           "pagesFetched", "stopReason", "hasMore", "complete",
                                           "failures", "failedCount", "count", "truncatedByPageLimit"])])]:
            for path, keys in sections:
                for key in keys:
                    with self.subTest(app=app, key=key):
                        p = builder()
                        dest = p
                        for part in path:
                            dest = dest[part]
                        del dest[key]
                        self.assertFalse(self.invoke(args("records", app), p)["coverage"]["complete"])
                        self.assertEqual(self.invoke(args("sync", app), p, 4)["code"], "coverage_unknown")
        self.assertFalse(self.index.exists())

    def test_dry_runs_partial_errors_and_untrusted_output(self):
        for p in (dict(lark(), identity=None), dict(lark(), dry_run=True),
                  dict(lark(), _content_safety_alert="private"), lark(body="bad" + chr(0)),
                  lark(body=chr(0xd800)), lark(stamp="2026-03-01T04:00:00+02:65")):
            self.invoke(args("records") + ["--text"], p, 4)
        for p in (dict(ding(more=True), partial=True), dict(ding(), senderFilter={"requested": True})):
            self.invoke(args("sync", "dingtalk"), p, 4)
        self.assertFalse(self.index.exists())

    def test_group_only_and_target_evidence(self):
        p = lark()
        self.assertEqual(self.invoke(args("records"), p)["coverage"]["target_evidence"], "response_id")
        del p["data"]["messages"][0]["chat_id"]
        self.assertEqual(self.invoke(args("records"), p)["coverage"]["target_evidence"], "request_id")
        p["data"] = dict(has_more=False, chats=[dict(chat_id=IDS["feishu"], name="x", chat_mode="p2p")])
        self.invoke(["directory", "feishu", "--text"], p, 4)
        row = self.invoke(args("records"), lark(more=True))
        self.assertFalse(row["coverage"]["resumable"])
        self.assertTrue(row["coverage"]["has_more"])

    def test_null_or_contradictory_pagination_cannot_advance(self):
        for more in (True, False):
            for app, field, value in (("feishu", "pages", None), ("feishu", "has_more", not more),
                                      ("dingtalk", "pagesFetched", None),
                                      ("dingtalk", "truncatedByPageLimit", None),
                                      ("dingtalk", "truncated", True),
                                      ("dingtalk", "truncatedByResultLimit", 0)):
                envelope = lark(more=more) if app == "feishu" else ding(more=more)
                meta = envelope["meta"]["pagination"] if app == "feishu" else envelope
                meta[field] = value
                with self.subTest(app=app, more=more, field=field):
                    self.assertEqual(self.invoke(args("sync", app), envelope, 4)["code"], "coverage_unknown")
        self.assertFalse(self.index.exists())

    def test_incomplete_and_inconsistent_metadata(self):
        for p in (dict(ding(), paginationKnown=False), dict(ding(), truncated=True),
                  dict(ding(), nextPage={"time": A}), dict(ding(), stopReason="page_limit"),
                  dict(ding(), nextPageToken="secret-page"), dict(ding(), hasMore=True)):
            self.assertFalse(self.invoke(args("records", "dingtalk"), p)["coverage"]["complete"])
        for p in (dict(ding(), partial=True), dict(ding(), failedCount=1),
                  dict(ding(), failures=[{"error": "private"}]), dict(ding(), decryptFailedCount=1)):
            self.assertEqual(self.invoke(args("records", "dingtalk"), p, 4)["code"], "official_partial_failure")
        p = lark(more=True)
        p["meta"]["pagination"]["next_token"] = "different-page"
        self.assertEqual(self.invoke(args("records"), p, 4)["code"], "invalid_response")
        p = lark()
        p["meta"]["pagination"]["items"] = 2
        self.assertEqual(self.invoke(args("records"), p, 4)["code"], "invalid_response")

    def test_message_and_target_validation_before_release(self):
        for k, v in (("chat_id", "oc_wrong"), ("message_id", None), ("create_time", B),
                     ("content", ["secret-page"]), ("create_time", "not-a-time"), ("sender", True)):
            p = lark()
            p["data"]["messages"][0][k] = v
            self.invoke(args("records") + ["--text"], p, 4)
        d = ding()
        d["queryRange"]["endTime"] = C
        self.assertEqual(self.invoke(args("records", "dingtalk"), d, 4)["code"], "time_out_of_range")
        for p in (dict(ding(), count=True), dict(ding(), pagesFetched=2), dict(ding(), count=3),
                  dict(ding(), messages=[{}]), dict(ding(), senderFilter=dict(applied=True))):
            self.invoke(args("records", "dingtalk"), p, 4)

    def test_missing_body_is_observable(self):
        row = self.invoke(args("records") + ["--text"], lark(body=None))
        self.assertEqual(row["coverage"]["missing_text"], 1)
        self.assertIsNone(row["records"][0]["text"])

    def test_minutes_local_time_and_epoch(self):
        moment = datetime(2026, 3, 1, 12, 24)
        row = self.invoke(args("records") + ["--text"], lark(stamp=moment.strftime("%Y-%m-%d %H:%M")))
        r, = row["records"]
        self.assertEqual(r["time_confidence"], "provider_local_minute")
        self.assertEqual(r["message_time"], vendor.utc(moment))
        epoch = int(datetime.fromisoformat(A.replace("Z", "+00:00")).timestamp())
        for stamp in (epoch, str(epoch * 1000 + 500), "2026-03-01T08:00:00+08:00"):
            self.assertEqual(vendor.timestamp(stamp)[0], A)

    def test_feishu_minute_window_accepts_zoned_offsets_only_on_whole_minutes(self):
        cases = (("Z", "2026-03-01T00:00:00Z", "2026-03-02T00:00:00Z"),
                 ("+08:00", "2026-02-28T16:00:00Z", "2026-03-01T16:00:00Z"),
                 ("-05:30", "2026-03-01T05:30:00Z", "2026-03-02T05:30:00Z"))
        for zone, expected_start, expected_end in cases:
            start = f"2026-03-01T00:00:00{zone}"
            end = f"2026-03-02T00:00:00{zone}"
            req = chat.parse(["records", "feishu", "--chat-id", IDS["feishu"],
                              "--start", start, "--end", end])
            self.assertEqual(req.start, expected_start)
            self.assertEqual(req.end, expected_end)
        with self.assertRaises(chat.Usage):
            chat.parse(args("records")[:-4] + ["--start", "2026-03-01T00:00:30+08:00",
                                               "--end", B])

    def test_dingtalk_unzoned_time_uses_fixed_utc8(self):
        row = self.invoke(args("records", "dingtalk") + ["--text"], ding(stamp="2026-03-01 08:00:00"))
        self.assertEqual(row["records"][0]["time_confidence"], "provider_utc8")
        self.assertEqual(row["records"][0]["message_time"], A)
        self.invoke(args("sync", "dingtalk"), ding(stamp="2026-03-01 07:59:59"), 4)
        self.invoke(args("sync", "dingtalk"), ding(stamp="2026-03-01 08:00"), 4)

    def test_empty_and_duplicate_rows(self):
        p = lark()
        p["data"].update(messages=[], total=0)
        p["meta"]["pagination"]["items"] = 0
        self.assertEqual(self.invoke(args("records") + ["--text"], p)["records"], [])
        p = ding()
        p.update(messages=p["messages"] * 2, count=2)
        self.invoke(args("records", "dingtalk"), p, 4)

    def test_directory_projects_only_id_and_name(self):
        p = lark()
        p["data"] = dict(has_more=False, chats=[dict(chat_id=IDS["feishu"], name="示例群", private="secret-page")])
        d = dict(chats=[dict(openConversationId=IDS["dingtalk"], name="示例群")], paginationKnown=False,
                 count=1, complete=True, hasMore=False)
        for app, payload in (("feishu", p), ("dingtalk", d)):
            self.assertNotIn("conversations", self.invoke(["directory", app], payload))
            row = self.invoke(["directory", app, "--text"], payload)
            self.assertEqual(row["conversations"], [dict(chat_id=IDS[app], title="示例群")])
            self.assertIn("+chat-list", self.vendor.call_args.args[1])
            self.assertEqual(row["coverage"]["complete"], app == "feishu")


class Incremental(TempReader):
    def test_resume_then_extend_without_replaying_completed_window(self):
        for app, builder in (("feishu", lark), ("dingtalk", ding)):
            one = self.invoke(args("sync", app), builder(more=True))
            self.assertTrue(one["resume_pending"])
            self.assertFalse(one["checkpoint_advanced"])
            self.assertEqual(one["inserted"], 1)
            status = self.invoke(args("index-status", app), None)
            self.assertIsNone(status["checkpoints"][0]["complete_through"])
            self.assertEqual(status["checkpoints"][0]["pending_end"], B)
            self.assertEqual(self.invoke(args("sync", app, end=C), None, 4)["code"], "resume_same_window")
            self.vendor.assert_not_called()
            two = self.invoke(args("sync", app), builder(2))
            self.assertIn("secret-page", self.vendor.call_args.args[1])
            self.assertTrue(two["checkpoint_advanced"])
            self.assertEqual(two["complete_through"], B)
            noop = self.invoke(args("sync", app), None)
            self.vendor.assert_not_called()
            self.assertEqual(noop["coverage"]["stop"], "already_synced")
            more = builder(3, B)
            if app == "dingtalk":
                more["queryRange"].update(startTime=B, endTime=C)
            three = self.invoke(args("sync", app, end=C), more)
            self.assertIn(B, self.vendor.call_args.args[1])
            self.assertNotIn(A, self.vendor.call_args.args[1])
            self.assertEqual(three["complete_through"], C)
            self.assertEqual(self.invoke(args("index", app), None)["count"], 3)
            query = args("index", app) + ["--start", B, "--end", C, "--text"]
            self.assertEqual(self.invoke(query, None)["count"], 1)

    def test_lost_page_does_not_overwrite_pending(self):
        self.invoke(args("sync"), lark(more=True))
        for bad in (lark(more=True), dict(lark(), meta={}), dict(lark(), ok=False), lark(2, B)):
            self.invoke(args("sync"), bad, 4)
            self.assertIn("secret-page", self.vendor.call_args.args[1])
            self.assertEqual(self.invoke(args("index-status"), None)["count"], 1)
        self.invoke([*args("sync"), "--restart"], lark(2))
        self.assertNotIn("--page-token", self.vendor.call_args.args[1])

    def test_cyclic_cursors_and_replayed_windows_do_not_advance(self):
        self.invoke(args("sync"), lark(1, more=True, token="nextA"))
        self.invoke(args("sync"), lark(2, "2026-03-01T12:00:00Z", more=True, token="nextB"))
        for bad in (lark(3, "2026-03-01T12:00:00Z", more=True, token="nextA"),
                    lark(3, "2026-03-01T11:59:59Z"), lark(2, "2026-03-01T12:00:00Z")):
            row = self.invoke(args("sync"), bad, 4)
            self.assertEqual(row["code"], "stalled_checkpoint")
            self.assertEqual(self.invoke(args("index-status"), None)["count"], 2)
        self.assertTrue(self.invoke(args("sync"), lark(3, "2026-03-01T12:00:00Z"))["checkpoint_advanced"])
        self.assertIn("nextB", self.vendor.call_args.args[1])
        self.assertEqual(self.invoke(args("sync") + ["--restart"], lark())["duplicates"], 1)

    def test_empty_page_requires_a_certified_end_or_resume(self):
        p = lark(more=True)
        p["data"].update(messages=[], total=0)
        p["meta"]["pagination"]["items"] = 0
        self.assertTrue(self.invoke(args("sync"), p)["resume_pending"])
        self.assertEqual(self.invoke(args("sync"), p, 4)["code"], "stalled_checkpoint")
        self.assertTrue(self.invoke(args("sync"), lark())["checkpoint_advanced"])
        self.assertEqual(self.invoke([*args("purge-index"), "--confirm"], None)["deleted"], 1)
        self.assertFalse(self.invoke(args("index-status"), None)["checkpoints"])

    def test_repeated_and_edited_messages(self):
        self.invoke(args("sync"), lark())
        replay = [*args("sync"), "--restart"]
        self.assertEqual(self.invoke(replay, lark())["duplicates"], 1)
        self.assertEqual(self.invoke(replay, lark(body="编辑后的合成数据"))["updated"], 1)
        self.assertEqual(self.invoke(args("index") + ["--query", "编辑后"], None)["count"], 1)
        self.assertEqual(self.invoke(args("index") + ["--query", "合成Ｂ"], None)["count"], 0)

    def test_unknown_coverage_never_creates_index(self):
        self.assertEqual(self.invoke(args("sync"), dict(lark(), meta={}), 4)["code"], "coverage_unknown")
        self.assertFalse(self.index.exists())

    def test_conflict_rolls_back_whole_batch(self):
        self.invoke(args("sync"), lark())
        p = lark(2)
        p["data"]["messages"].append(lark(1, "2026-03-01T02:00:00Z")["data"]["messages"][0])
        p["data"]["total"] = p["meta"]["pagination"]["items"] = 2
        err = self.invoke(args("sync") + ["--restart"], p, 4)
        self.assertEqual(err["code"], "record_identity_conflict")
        self.assertEqual(self.invoke(args("index"), None)["count"], 1)

    def test_overlapping_writers(self):
        req = chat.parse(args("sync"))
        _, _, rev = history_index.plan(req, Policy())
        self.invoke(args("sync"), lark())
        with self.assertRaisesRegex(ReaderError, "index_changed"):
            history_index.save(req, req, Policy(), rev, [], {}, None)
        self.assertEqual(self.invoke(args("index"), None)["count"], 1)
