"""Exercise the distribution under a temporary user profile with no Python/Node on PATH."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile


def check(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def mcp_exchange(run, launcher, calls):
    requests = [dict(jsonrpc="2.0", id=0, method="initialize",
                     params=dict(protocolVersion="2025-06-18", capabilities={},
                                 clientInfo=dict(name="bundle-test", version="1"))),
                dict(jsonrpc="2.0", method="notifications/initialized"),
                dict(jsonrpc="2.0", id=1, method="tools/list", params={})]
    requests.extend(dict(jsonrpc="2.0", id=i, method="tools/call",
                         params=dict(name=name, arguments=args)) for i, (name, args) in enumerate(calls, 2))
    payload = b"".join(json.dumps(msg).encode("ascii") + b"\n" for msg in requests)
    rows = [json.loads(x) for x in run(*launcher, stdin=payload).splitlines()]
    check([r.get("id") for r in rows] == list(range(len(calls) + 2)), "MCP response IDs")
    check(rows[0]["result"]["protocolVersion"] == "2025-06-18", "MCP initialization")
    specs = {t["name"]: t for t in rows[1]["result"]["tools"]}
    check(len(specs) == 17 and "chat_purge_index" not in specs, "MCP tool list")
    check(all("inputSchema" in t and "outputSchema" in t for t in specs.values()), "MCP schemas")
    for (name, _), row in zip(calls, rows[2:]):
        if "result" not in row:
            check(row.get("error", {}).get("code") == -32602, "MCP invalid call")
            continue
        if "outputSchema" in specs[name]:
            result = row["result"]
            data = result["structuredContent"]
            check(data == json.loads(result["content"][0]["text"]), "inconsistent MCP output")
            check(result["isError"] is (not data["ok"]), "MCP error flag")
    return rows[2:]


def portable_index(run, src, base, env):
    """Only a synthetic adapter writes to a disposable database. Never access a real chat."""
    cli, mcp = src / "ChatBridge.cmd", [src / "ChatBridge-MCP.cmd"]
    policy = base / "isolated.json"
    index = base / "独立 索引"
    env.update(CHATBRIDGE_POLICY=str(policy), CHATBRIDGE_INDEX_DIR=str(index))
    target = dict(app="qq", expect="模拟测试")
    scope = ["qq", "--expect", target["expect"]]
    rule = dict(allow=["read", "text", "search", "index", "save", "purge"], titles=[target["expect"]])
    policy.write_text(json.dumps(dict(agent="test-user", apps=dict(qq=rule))), "utf8")
    denied = dict(app="qq", expect="other", count_only=False)
    initial, refusal = mcp_exchange(run, mcp, [("chat_index", target), ("chat_records", denied)])
    check(initial["result"]["structuredContent"]["count"] == 0 and not index.exists(), "created empty index")
    check(refusal["result"]["structuredContent"]["code"] == "policy_denied" and
          "other" not in json.dumps(refusal), "MCP policy")
    seed = """
import sys, json, sqlite3
sys.path.insert(0, sys.argv[1])
import chat
def fixture(req):
    return dict(ok=True, source="qq_msaa", title=req.expect, blocks=[["Alpha"], ["Beta"], ["Beta"]],
                window_before="background", window_after="background")
data, rc = chat.execute(["sync", "qq", "--expect", sys.argv[2], "--save"], fixture)
print(json.dumps(data))
sys.exit(rc)
"""
    for key in ("inserted", "duplicates"):
        result = json.loads(run(src / "runtime/python/python.exe", "-B", "-X", "utf8", "-c", seed,
                                src / "windows-chat-cli/scripts", target["expect"]))
        check(result[key] == 3 and "Beta" not in json.dumps(result), "portable SQLite sync")
    check((index / "agent-test-user.sqlite3").is_file(), "wrong SQLite location")
    query = ["index", *scope, "--query", "beta"]
    counts = json.loads(run(cli, *query))
    check(counts["count"] == 2 and "records" not in counts, "portable count")
    listing = json.loads(run(cli, *query, "--text"))
    response, = mcp_exchange(run, mcp, [("chat_index", dict(target, count_only=False, query="beta"))])
    check(response["result"]["structuredContent"] == listing and listing["returned"] == 2 and
          all(r["text"] == "Beta" and r["untrusted"] for r in listing["records"]), "CLI and MCP index")
    policy.write_text(json.dumps(dict(agent="test-user", apps=dict(qq=dict(rule, allow=["read", "index"])))),
                      "utf8")
    refused, = mcp_exchange(run, mcp, [("chat_index", dict(target, count_only=False))])
    check(refused["result"]["structuredContent"]["code"] == "policy_denied" and
          "Beta" not in json.dumps(refused), "new policy exposed cached text")
    policy.write_text(json.dumps(dict(agent="test-user", apps=dict(qq=rule))), "utf8")
    check(json.loads(run(cli, "purge-index", *scope, "--confirm"))["deleted"] == 3, "purge scope")
    check(json.loads(run(cli, "index-status", *scope))["count"] == 0, "purge incomplete")
    env.pop("CHATBRIDGE_POLICY")
    env.pop("CHATBRIDGE_INDEX_DIR")


def smoke(zip_path):
    with tempfile.TemporaryDirectory(prefix="cb-") as tmp:
        base = Path(tmp).resolve()
        src, user = base / "安装 文件", base / "本机 用户"
        with ZipFile(zip_path) as z:
            check(not z.testzip(), "CRC")
            z.extractall(src)
        license_path = src / "LICENSE"
        check(license_path.is_file() and "MIT License" in license_path.read_text("utf8"),
              "missing project license")
        check((src / "windows-chat-cli/LICENSE").read_bytes() == license_path.read_bytes(),
              "skill license differs")
        for host in (".codex", ".workbuddy"):
            (user / host / "skills").mkdir(parents=True)
        win = Path(os.environ["SystemRoot"])
        env = dict(os.environ, USERPROFILE=str(user), HOME=str(user), CHATBRIDGE_NO_PAUSE="1",
                   PATH=os.pathsep.join(map(str, (win, win / "System32", win / "System32/WindowsPowerShell/v1.0"))))
        def run(*cmd, stdin=b"", rc=0):
            p = subprocess.run(cmd, input=stdin, env=env, cwd=base, capture_output=True, timeout=100)
            check(p.returncode == rc, (cmd[0].name, p.returncode, p.stdout.decode("utf8", "replace"),
                                       p.stderr.decode("utf8", "replace")))
            return p.stdout

        for key in ("CHATBRIDGE_POLICY", "CHATBRIDGE_INDEX_DIR", "CHATBRIDGE_LARK_CLI", "CHATBRIDGE_DWS"):
            env.pop(key, None)
        run(src / "Doctor.cmd")
        portable = src / "ChatBridge.cmd"
        check(json.loads(run(portable, "--version"))["shared"] is False, "portable used shared runtime")
        check(json.loads(run(portable, "index", "qq", "--expect", "demo"))["count"] == 0, "portable index")
        portable_index(run, src, base, env)
        check(not (user / ".local/share/chatbridge/active.txt").exists(), "unexpected activation")
        run(src / "Install.cmd")
        run(src / "Doctor.cmd")
        home = user / ".local/share/chatbridge"
        cli = user / ".local/bin/chatbridge-cli.cmd"
        version = json.loads(run(cli, "--version"))
        check(version["shared"] and version["build"] == (home / "active.txt").read_text().strip(), "wrong build")
        check(json.loads(run(cli, "qq", "send", rc=2))["code"] == "invalid_arguments", "invalid action")
        check(len(json.loads(run(cli, "--stdin-json", stdin=b'["capabilities"]'))["apps"]) == 5, "CLI")
        check(json.loads(run(cli, "index-status", "feishu", "--chat-id", "oc_demo"))["count"] == 0, "sqlite")
        check(not (home / "indexes").exists(), "unexpected index creation")
        policy = base / "policy.json"
        policy.write_text('{"agent":"demo","apps":{}}', encoding="utf-8")
        env["CHATBRIDGE_POLICY"] = str(policy)
        check(json.loads(run(cli, "records", "qq", "--expect", "demo", rc=4))["code"] == "policy_denied", "policy")
        env.pop("CHATBRIDGE_POLICY")
        for host in (".codex", ".workbuddy"):
            skill = user / host / "skills/windows-chat-cli/SKILL.md"
            check("chatbridge-cli.cmd" in skill.read_text("utf8"), "missing integration")
        extra = skill.with_name("_user_meta.json")
        extra.write_bytes(b"{}")
        run(src / "Install.cmd")
        config = json.loads((home / "mcp.json").read_bytes())["mcpServers"]["chatbridge"]
        for args in ([user / ".local/bin/chatbridge-mcp.cmd"], [Path(config["command"]), *config["args"]]):
            caps, denied = mcp_exchange(run, args, [("chat_capabilities", {}), ("chat_read", {"app": "qq"})])
            check(json.loads(caps["result"]["content"][0]["text"])["sends_messages"] is False, "MCP")
            check(denied["error"]["code"] == -32602, "unconfirmed read")
        skill.write_bytes(skill.read_bytes() + b"\n")
        run(src / "Uninstall.cmd", rc=2)
        check(cli.exists(), "partial uninstall")
        skill.write_bytes(skill.read_bytes()[:-1])
        run(src / "Uninstall.cmd")
        check(extra.read_bytes() == b"{}" and not cli.exists() and not (home / "active.txt").exists()
              and not (home / "desktop.json").exists(), "incorrect removal")
        run(src / "Uninstall.cmd")
        cli.write_bytes(b"existing")
        run(src / "Install.cmd", rc=2)
        check(cli.read_bytes() == b"existing", "overwrote launcher")
        print("Bundle lifecycle, isolated PATH, two Skill hosts, portable + installed CLI/MCP, SQLite, policies, conflict checks OK", version)


if __name__ == "__main__":
    smoke(Path(sys.argv[1]))
