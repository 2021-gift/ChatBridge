"""ChatBridge per-user installation, always run from the extracted Windows bundle."""
from base64 import b64decode, b64encode
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PureWindowsPath
import ntpath
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
USER = Path.home().resolve()
HOME = USER / ".local/share/chatbridge"
RECEIPT = HOME / "desktop.json"
SELECT = HOME / "active.txt"
ASSET = "ChatBridge-windows-x64.zip"
REPO = "2021-gift/ChatBridge"
HOSTS = (".codex", ".workbuddy")
SKILL = "windows-chat-cli"
BIN = ".local/bin/"
CONFIG = ".local/share/chatbridge/mcp.json"
CURRENT = ".local/share/chatbridge/active.txt"
NAMES = {BIN + "chatbridge-cli.cmd", BIN + "chatbridge-cli.json", BIN + "chatbridge-mcp.cmd", CONFIG, CURRENT}
NAMES.update(f"{host}/skills/{SKILL}/SKILL.md" for host in HOSTS)


def digest(body):
    return sha256(body).hexdigest()


def number(v):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v):
        raise ValueError("Invalid version")
    return tuple(map(int, v.split(".")))


def safe(name):
    reserved = getattr(ntpath, "isreserved", lambda s: PureWindowsPath(s).is_reserved())
    if (not name or "\\" in name or ":" in name or PureWindowsPath(name).anchor
            or any(not part or part.endswith((".", " ")) or reserved(part)
                   for part in name.split("/"))):
        raise ValueError("Unsafe file path")
    return name


def read(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError("Redirected path")
    return path.read_bytes() if path.exists() else None


def write(path, before, body):
    if read(path) != before:
        raise ValueError(f"Concurrent edit to {path.name}")
    if before == body:
        return
    if body is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as t:
        temp = Path(t.name)
        t.write(body)
    try:
        if temp.read_bytes() != body or read(path) != before:
            raise ValueError("Incomplete write or concurrent change")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def transaction(plan, verify):
    changed = []
    try:
        for path, old, new in plan:
            write(path, old, new)
            changed.append((path, old, new))
        verify()
    except BaseException:
        for path, old, new in reversed(changed):
            write(path, new, old)
        raise


def manifest():
    data = json.loads(read(ROOT / "manifest.json"))
    for name, hexdigest in data.items():
        if digest(read(ROOT / safe(name))) != hexdigest:
            raise ValueError(f"Package checksum failed: {name}")
    return data


def payload(name):
    return safe(name).startswith(("runtime/", SKILL + "/"))


def folder(build):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-[a-f0-9]{16}", build):
        raise ValueError("Invalid build")
    return HOME / "releases" / build


def receipt():
    raw = read(RECEIPT)
    data = json.loads(raw) if raw is not None else {"files": {}, "releases": {}}
    if not data["files"].keys() <= NAMES:
        raise ValueError("Invalid managed file")
    for build, entries in data["releases"].items():
        folder(build)
        if not all(payload(k) for k in entries):
            raise ValueError("Invalid release path")
    return raw, data


def config(root):
    py = root / "runtime/python/python.exe"
    return dict(command=str(py), args=["-B", "-X", "utf8", str(root / SKILL / "scripts/mcp_server.py"), "--shared"])


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def launcher(build, mcp=False):
    base = "%~dp0..\\share\\chatbridge\\releases\\" + build
    entry = "mcp_server.py" if mcp else "shared_entry.py"
    args = " --shared" if mcp else " %*"
    return (f'@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
            f'"{base}\\runtime\\python\\python.exe" -B -X utf8 '
            f'"{base}\\{SKILL}\\scripts\\{entry}"{args}\r\nexit /b %errorlevel%\r\n').encode("ascii")


def outputs(build, data):
    targets = {
        BIN + "chatbridge-cli.cmd": launcher(build),
        BIN + "chatbridge-mcp.cmd": launcher(build, True),
        BIN + "chatbridge-cli.json": json_bytes(dict(
            description="面向 AI Agent 的 Windows 多平台聊天读取、查询与授权同步",
            example="capabilities",
            limitations="桌面依赖登录和布局。官方接口另需授权。sync --save 会明文保存记录。")),
        CONFIG: json_bytes({"mcpServers": {"chatbridge": config(folder(build))}}),
        CURRENT: (build + "\n").encode("ascii"),
    }
    doc = read(ROOT / SKILL / "SKILL.md").decode()
    start = doc.index("从本文件所在目录运行")
    end = doc.index("\n", start)
    doc = (doc[:start] + "Windows 一体版使用 PowerShell 调用共享入口，无需系统 Python。"
           "请使用完整路径并核对 --version。" + doc[end:])
    doc = doc.replace("python scripts/chat.py", '& "$HOME/.local/bin/chatbridge-cli.cmd"')
    doc = doc.split("发行包内含 comtypes", 1)[0].rstrip() + "\n\n一体版使用 Install.cmd 安装，Doctor.cmd 检查，Update.cmd 统一更新。\n"
    for host in HOSTS:
        key = f"{host}/skills/{SKILL}/SKILL.md"
        target = USER / key
        if key not in data["files"]:
            if not (USER / host).is_dir():
                continue
            if target.parent.exists():
                if not (target.parent / "SHARED").is_file() or not SELECT.is_file():
                    print(f"保留已有独立 Skill，未接管 {host}")
                    continue
                prev = folder(read(SELECT).decode().strip()) / SKILL / "SKILL.md"
                if read(prev) is None or read(target) != read(prev):
                    print(f"保留自定义 Skill，未覆盖 {host}")
                    continue
        targets[key] = doc.encode()
    return targets


def invoke(root, args, stdin=b""):
    proc = subprocess.run([root / "runtime/python/python.exe", "-B", "-X", "utf8", *args],
                          input=stdin, capture_output=True, timeout=40, check=True)
    return proc.stdout


def probe(root):
    scripts = root / SKILL / "scripts"
    info = json.loads(invoke(root, [scripts / "chat.py", "doctor"]))
    dep = info["dependencies"]
    if not all((dep["windows"], dep["comtypes"] == "bundled", dep["powershell"],
                dep["node"], dep["agentmouse_file"])):
        raise ValueError("Missing runtime files or Windows PowerShell")
    invoke(root, ["-c", "import sys,sqlite3;sys.path.insert(0,sys.argv[1]);import comtypes.client",
                  scripts / "uia-deps"])
    node = root / "runtime/node.exe"
    if subprocess.check_output([node, "--version"], timeout=12).strip() != b"v24.20.0":
        raise ValueError("Node version mismatch")
    init = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n'
    tools = b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'
    first, second = map(json.loads, invoke(root, [scripts / "mcp_server.py"], init + tools).splitlines())
    if (first["result"]["serverInfo"]["version"] != info["version"] or
            not {"chat_read", "chat_records", "chat_index_status", "chat_sync", "chat_directory", "chat_index"}
            <= {t["name"] for t in second["result"]["tools"]}):
        raise ValueError("MCP self-check failed")
    print("版本", info["version"], "· Python、SQLite、comtypes、Node 和 MCP 自检通过，AgentMouse 文件已找到。")
    print("QQ / 飞书的依赖齐全。未读取聊天或检查登录状态。")
    if dep["chinese_ocr"]:
        print("微信 / 企业微信 / 钉钉可用中文 OCR。窗口布局需另行确认。")
    else:
        print("中文 OCR 未确认。可双击 Enable-OCR.cmd 打开 Windows 语言设置，安装简体中文后再运行 Doctor.cmd。")
    return info


def deploy(api, migrate=False):
    files = manifest()
    source = api.sources()
    if any(digest(v) != files.get(SKILL + "/" + k) for k, v in source.items()):
        raise ValueError("Unexpected source files")
    build = api.build_id(source)
    raw, data = receipt()
    root = folder(build)
    old = read(SELECT)
    if old is not None:
        active = old.decode("ascii").strip()
        folder(active)
        if number(active.split("-")[0]) > number(build.split("-")[0]):
            raise ValueError("A newer build is already active. Use Update.cmd")
    targets = outputs(build, data)
    plan = []
    for key, new in targets.items():
        path = USER / key
        current = read(path)
        tracked = data["files"].get(key)
        if tracked:
            if current is None or digest(current) != tracked["sha256"]:
                raise ValueError(f"Managed file changed. Preserved: {key}")
        else:
            legacy = (migrate and old is not None and key in {BIN + "chatbridge-cli.cmd", BIN + "chatbridge-cli.json"}
                      and (USER / ".codex/skills" / SKILL / "SHARED").is_file()
                      and b"windows-chat-cli" in (read(USER / BIN / "chatbridge-cli.cmd") or b""))
            if current is not None and (key.startswith(BIN) or key == CONFIG) and not legacy:
                raise ValueError(f"Back up the existing file before installing: {key}")
            tracked = dict(previous=b64encode(current).decode() if current is not None else None)
        data["files"][key] = dict(tracked, sha256=digest(new))
        plan.append((path, current, new))
    owned = data["releases"].setdefault(build, {})
    fresh = not root.exists()
    if fresh:
        api.install_new(root, {k: read(ROOT / k) for k in files if payload(k)})
        owned.update({k: v for k, v in files.items() if payload(k)})
    try:
        for key, expected in files.items():
            if payload(key) and digest(read(root / key)) != expected:
                raise ValueError(f"Existing release differs: {key}")
        if probe(root)["build"] != build:
            raise ValueError("Build mismatch")
        data["build"] = build
        plan.append((RECEIPT, raw, json_bytes(data)))

        def verify():
            if any(read(p) != new for p, _, new in plan):
                raise ValueError("Installed file changed")
            row = json.loads(subprocess.check_output([USER / BIN / "chatbridge-cli.cmd", "--version"],
                                                     timeout=20))
            if row["build"] != build or not row["shared"]:
                raise ValueError("Launcher verification failed")
        transaction(plan, verify)
    except BaseException:
        if fresh:
            clean_release(root, owned)
        raise
    print("已安装", build, "· 接入", ", ".join(k.split("/")[0] for k in targets if k.endswith("SKILL.md")) or "仅 CLI / MCP")
    print("CLI", USER / BIN / "chatbridge-cli.cmd")
    print("MCP 配置示例", USER / CONFIG)
    print("请刷新 Agent 的技能列表。")


def clean_release(root, entries):
    dirs = set()
    for name, expected in entries.items():
        if not payload(name):
            raise ValueError("Unknown component")
        path = root / name
        body = read(path)
        if body is not None and digest(body) == expected:
            path.unlink()
            dirs.update(p for p in path.parents if p.is_relative_to(root))
        elif body is not None:
            print("保留修改过的文件", name)
    for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass


def uninstall():
    raw, data = receipt()
    if raw is None:
        print("未找到一体版安装记录，未更改已有文件。")
        return
    plans = []
    for key, rec in data["files"].items():
        path = USER / key
        current = read(path)
        if current is None or digest(current) != rec["sha256"]:
            raise ValueError(f"Managed file changed. Preserved: {key}")
        old = rec["previous"]
        plans.append((path, current, b64decode(old, validate=True) if old is not None else None))
    for build in data["releases"]:
        if ROOT.is_relative_to(folder(build)):
            raise ValueError("Run Uninstall.cmd from the extracted ZIP")
    def remove_files():
        for build, entries in data["releases"].items():
            clean_release(folder(build), entries)
        write(RECEIPT, raw, None)
    transaction(plans, remove_files)
    for p, _, old in plans:
        if p.name == "SKILL.md" and old is None:
            try:
                p.parent.rmdir()
            except OSError:
                pass
    print("已卸载一体版。保留用户文件、原有安装与系统语言组件。")


def fetch(url, limit):
    with urlopen(url, timeout=100) as response:
        if not response.url.startswith("https://"):
            raise ValueError("Expected HTTPS")
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Download exceeded limit")
    return raw


def release_info(meta):
    tag = meta["tag_name"]
    if not tag.startswith("v") or meta["draft"] or meta["prerelease"]:
        raise ValueError("Expected a stable release")
    ver = number(tag[1:])
    url = f"https://github.com/{REPO}/releases/download/{tag}/{ASSET}"
    assets = [a for a in meta["assets"] if a["name"] == ASSET and a["browser_download_url"] == url]
    if len(assets) != 1 or not re.fullmatch("sha256:[a-f0-9]{64}", assets[0].get("digest") or ""):
        raise ValueError("No verifiable Windows package in this release")
    return ver, url, assets[0]["digest"][7:]


def update():
    raw, data = receipt()
    if raw is None or read(SELECT).decode().strip() != data["build"]:
        raise ValueError("Install the Windows package first, then use Update.cmd")
    meta = json.loads(fetch(f"https://api.github.com/repos/{REPO}/releases/latest", 2_000_000))
    current = number(data["build"].split("-")[0])
    if meta["tag_name"].startswith("v") and number(meta["tag_name"][1:]) <= current:
        print("没有更新的稳定版。")
        return
    ver, url, expected = release_info(meta)
    body = fetch(url, 160_000_000)
    if digest(body) != expected:
        raise ValueError("Release SHA-256 mismatch")
    with tempfile.TemporaryDirectory(prefix="cb-") as tmp, ZipFile(BytesIO(body)) as z:
        names = {safe(i.filename).casefold() for i in z.infolist()}
        if len(names) != len(z.infolist()) or sum(i.file_size for i in z.infolist()) > 450_000_000:
            raise ValueError("Invalid package layout")
        if number(z.read(SKILL + "/VERSION").decode("ascii").strip()) != ver:
            raise ValueError("Wrong release version")
        z.extractall(tmp)
        stage = Path(tmp)
        subprocess.run([stage / "runtime/python/python.exe", "-B", "-X", "utf8", stage / "manager.py",
                        "install"], check=True, timeout=300)
    if number(receipt()[1]["build"].split("-")[0]) != ver:
        raise ValueError("Upgrade did not activate")


def main(action):
    if sys.platform != "win32":
        raise ValueError("Windows x64 required")
    if action == "update":
        update()
        return
    if action == "enable-ocr":
        if not probe(ROOT)["dependencies"]["chinese_ocr"]:
            print("在语言选项中安装简体中文和基本输入组件。完成后请运行 Doctor.cmd。")
            os.startfile("ms-settings:regionlanguage")
        return
    if action == "doctor":
        raw, data = receipt()
        if raw is None:
            manifest()
            probe(ROOT)
        else:
            build = data["build"]
            if read(SELECT).decode().strip() != build or any(
                    digest(read(USER / name)) != rec["sha256"] for name, rec in data["files"].items()):
                raise ValueError("Installed launcher or selection changed")
            for key, expected in data["releases"][build].items():
                if digest(read(folder(build) / key)) != expected:
                    raise ValueError(f"Installed file changed: {key}")
            if probe(folder(build))["build"] != build:
                raise ValueError("Unexpected build")
        return
    sys.path.insert(0, str(ROOT / SKILL))
    import install
    if HOME.resolve() != HOME:
        raise ValueError("Redirected install path")
    with install.installation_lock(HOME):
        if action == "install":
            deploy(install, migrate=sys.argv[2:] == ["--migrate-shared"])
        elif action == "uninstall":
            uninstall()
        else:
            raise ValueError("Unknown operation")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:
        print("ChatBridge:", str(exc), file=sys.stderr)
        sys.exit(2)
