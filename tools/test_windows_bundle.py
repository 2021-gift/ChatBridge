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


def smoke(zip_path):
    with tempfile.TemporaryDirectory(prefix="cb-") as tmp:
        base = Path(tmp).resolve()
        src, user = base / "安装 文件", base / "本机 用户"
        with ZipFile(zip_path) as z:
            check(not z.testzip(), "CRC")
            z.extractall(src)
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

        run(src / "Doctor.cmd")
        run(src / "Install.cmd")
        run(src / "Doctor.cmd")
        home = user / ".local/share/chatbridge"
        cli = user / ".local/bin/chatbridge-cli.cmd"
        version = json.loads(run(cli, "--version"))
        check(version["shared"] and version["build"] == (home / "active.txt").read_text().strip(), "wrong build")
        check(json.loads(run(cli, "qq", "send", rc=2))["code"] == "invalid_arguments", "invalid action")
        check(len(json.loads(run(cli, "--stdin-json", stdin=b'["capabilities"]'))["apps"]) == 5, "CLI")
        for host in (".codex", ".workbuddy"):
            skill = user / host / "skills/windows-chat-cli/SKILL.md"
            check("chatbridge-cli.cmd" in skill.read_text("utf8"), "missing integration")
        extra = skill.with_name("_user_meta.json")
        extra.write_bytes(b"{}")
        run(src / "Install.cmd")
        requests = [
            ("initialize", {"protocolVersion": "2025-06-18"}), ("tools/list", {}),
            ("tools/call", {"name": "chat_capabilities"}),
            ("tools/call", {"name": "chat_read", "arguments": {"app": "qq"}})]
        payload = b"".join(json.dumps(dict(jsonrpc="2.0", id=i, method=m, params=p)).encode() + b"\n"
                           for i, (m, p) in enumerate(requests))
        config = json.loads((home / "mcp.json").read_bytes())["mcpServers"]["chatbridge"]
        for args in ([user / ".local/bin/chatbridge-mcp.cmd"], [Path(config["command"]), *config["args"]]):
            rows = [json.loads(x) for x in run(*args, stdin=payload).splitlines()]
            check(len(rows[1]["result"]["tools"]) == 12, "tool listing")
            check(json.loads(rows[2]["result"]["content"][0]["text"])["sends_messages"] is False, "MCP")
            check(rows[3]["error"]["code"] == -32602, "unconfirmed read")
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
        print("Bundle lifecycle, isolated PATH, two Skill hosts, CLI, MCP, conflict checks OK", version)


if __name__ == "__main__":
    smoke(Path(sys.argv[1]))
