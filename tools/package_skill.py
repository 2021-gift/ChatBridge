"""Build the portable Skill from an explicit file list and a verified PyPI wheel."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "windows-chat-cli/"
DEPS = PREFIX + "scripts/uia-deps/"
SOURCES = ("LICENSE", "SKILL.md", "agents/openai.yaml", "install.py", "VERSION") + tuple(
    "scripts/" + name for name in (
        "reader.py", "read_policy.py", "official_reader.py", "history_index.py", "wechat_uia.py",
        "mcp_server.py", "shared_entry.py", "bridge_contract.py", "qq_session.py", "accessibility.py",
        "chat.py", "qqwin.py", "qq_guard.py", "feishu.py", "feishu_uia.py", "probe.py", "visible.mjs",
        "wechat_restore.py", "wechat_history.py", "wechat_frames.py",
        "agentmouse_client.py", "wechat_actions.py", "corporate.py", "windows_ocr.ps1",
    )
)
WHEEL = ("https://files.pythonhosted.org/packages/89/dc/"
         "818b43a6766800973e1611aeaff55e20cb38e36f3c499db1795838675f44/"
         "comtypes-1.5.0-py3-none-any.whl")
DIGEST = "c648ed3b243b1eb3b7cb893a873d1b35104ca1c8922061f4b1efafeb255bacb5"
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def version(text):
    value = text.strip()
    if not VERSION.fullmatch(value):
        raise ValueError("Expected a version like 0.2.0")
    return value


def dependencies(raw):
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Unexpected comtypes wheel SHA-256")
    with ZipFile(BytesIO(raw)) as wheel:
        files = {
            DEPS + name: wheel.read(name)
            for name in wheel.namelist()
            if name.startswith("comtypes/") and name.endswith(".py")
            and not name.startswith(("comtypes/test/", "comtypes/gen/"))
        }
        files[DEPS + "LICENSE.txt"] = wheel.read("comtypes-1.5.0.dist-info/licenses/LICENSE.txt")
    return files


def skill_files(root, committed=False):
    files = {}
    for source in SOURCES:
        name = source if source == "LICENSE" else PREFIX + source
        source_name = source if source in ("LICENSE", "VERSION") else name
        path = root / source_name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Unexpected source location: {name}")
        data = path.read_bytes()
        if committed:
            # Check the tested files, then use the original bytes regardless of core.autocrlf.
            original = subprocess.check_output(["git", "cat-file", "blob", "HEAD:" + source_name], cwd=root)
            if original.replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n"):
                raise ValueError(f"Uncommitted change in {name}")
            data = original
        if source == "VERSION":
            version(data.decode("utf-8"))
        files[name] = data.replace(b"\r\n", b"\n")
    return files


def archive(files):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as output:
        for name, data in sorted(files.items()):
            info = ZipInfo(name, (2026, 12, 19, 0, 0, 0))
            info.create_system = 0
            output.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    return buffer.getvalue()


def verify(raw, files):
    with tempfile.TemporaryDirectory(prefix="ChatBridge ") as temp:
        folder = Path(temp)
        with ZipFile(BytesIO(raw)) as package:
            if sorted(package.namelist()) != sorted(files) or package.testzip():
                raise ValueError("Unexpected ZIP contents")
            package.extractall(folder)
        dest = folder / "安装 验证"
        python = [sys.executable, "-B", "-E", "-s", "-X", "utf8"]
        cmd = [*python, folder / PREFIX / "install.py", dest]
        subprocess.run(cmd, check=True, capture_output=True)
        if subprocess.run(cmd, capture_output=True).returncode != 2:
            raise ValueError("Duplicate install should be rejected")
        for name, expected in files.items():
            installed = dest / (PREFIX + name if name == "LICENSE" else name)
            if installed.read_bytes() != expected:
                raise ValueError(f"Installation differs at {name}")
        entry = dest / PREFIX / "scripts/chat.py"
        help_text = subprocess.check_output([*python, entry, "--help"])
        if any(cmd not in help_text for cmd in (b"wechat search", b"wechat history",
                                                b"wxwork history", b"dingtalk search")):
            raise ValueError("Missing commands")
        release = version(files[PREFIX + "VERSION"].decode("utf-8"))
        for args, code in ((["--version"], 0), (["capabilities"], 0), (["qq", "send"], 2)):
            result = subprocess.run([*python, entry, *args], cwd=folder, capture_output=True, timeout=15)
            data = json.loads(result.stdout)
            if result.returncode != code or data.get("ok") is not (code == 0):
                raise ValueError("Unexpected portable CLI status")
            if code == 0 and data.get("version") != release:
                raise ValueError("Mismatched portable CLI version")
            if args == ["capabilities"] and set(data["apps"]) != {"qq", "wechat", "feishu", "dingtalk", "wxwork"}:
                raise ValueError("Missing portable client")
        if sys.platform == "win32":
            subprocess.run([*python, "-c",
                            "import sys;sys.path.insert(0,sys.argv[1]);import comtypes;"
                            "sys.exit(comtypes.__version__!='1.5.0' or "
                            "not comtypes.__file__.startswith(sys.argv[1]))",
                            dest / DEPS], check=True)


def replace_file(dest, data):
    if dest.is_symlink() or (dest.exists() and not dest.is_file()):
        raise ValueError("Unexpected output path")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(data)
    try:
        if temp.read_bytes() != data:
            raise ValueError("Incomplete write")
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, help="Local copy of the pinned wheel for offline builds")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--committed", action="store_true", help="Use exact source bytes from HEAD")
    args = parser.parse_args()
    release = version((ROOT / "VERSION").read_text("utf-8"))
    if (ROOT / "requirements.txt").read_text("utf-8").strip() != "comtypes==1.5.0":
        raise ValueError("Update the pinned dependency in package_skill.py")
    files = skill_files(ROOT, args.committed)
    if args.wheel:
        data = args.wheel.read_bytes()
    else:
        with urlopen(WHEEL, timeout=45) as response:
            data = response.read()
    files.update(dependencies(data))
    raw = archive(files)
    verify(raw, files)
    args.out.mkdir(parents=True, exist_ok=True)
    dest = args.out / "windows-chat-cli.zip"
    checksum = f"{sha256(raw).hexdigest()}  {dest.name}\n"
    replace_file(dest, raw)
    replace_file(dest.with_suffix(".zip.sha256"), checksum.encode("ascii"))
    print(f"ChatBridge v{release} - {len(files)} files verified\n{checksum}", end="")


if __name__ == "__main__":
    main()
