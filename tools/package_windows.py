"""Build the offline Windows x64 distribution from pinned upstream files."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import time
from urllib.request import urlopen
from zipfile import ZipFile

import package_skill as pkg

ASSET = "ChatBridge-windows-x64.zip"
PINS = {
    "python-3.13.13-embed-amd64.zip": (
        "https://www.python.org/ftp/python/3.13.13/python-3.13.13-embed-amd64.zip",
        "8766a8775746235e23cf5aee5027ab1060bb981d93110577adcf3508aa0cbd55"),
    "node.exe": ("https://nodejs.org/dist/v24.20.0/win-x64/node.exe",
                 "5c976096e04e5c2c1f091938926234cc9fbebfe9787ddd149351b3b0ecc707b5"),
    "node-license.txt": ("https://raw.githubusercontent.com/nodejs/node/v24.20.0/LICENSE",
                         "5888dbb9a1d2b18f2c3e6c5f6af1b39de658372b402a0577b002777f14c62ace"),
    "AgentMouse-0.8.3-windows-x64.zip": (
        "https://github.com/Mint-hfut/AgentMouse/releases/download/v0.8.3/AgentMouse-0.8.3-windows-x64.zip",
        "281adee83e2e14371b1be7c3f525cc497a6a4af4fcfd7f9280d806426a6f4f60"),
}


def pinned(key, cache=None):
    url, digest = PINS[key]
    if cache:
        data = (cache / key).read_bytes()
    else:
        for attempt in range(3):
            try:
                with urlopen(url, timeout=100) as stream:
                    data = stream.read(180_000_000)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2)
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"Unexpected SHA-256 for {key}")
    return data


def cmd(mode):
    return (r"""@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
"%~dp0runtime\python\python.exe" -B -X utf8 "%~dp0manager.py" MODE
set "rc=%errorlevel%"
if not "%rc%"=="0" echo ChatBridge failed. See the diagnostic above.
if not defined CHATBRIDGE_NO_PAUSE pause
exit /b %rc%
""".replace("MODE", mode).replace("\n", "\r\n")).encode("ascii")


def build(folder, cache):
    skill = folder / "windows-chat-cli.zip"
    with ZipFile(skill) as z:
        files = {f: z.read(f) for f in z.namelist()}
    sources = pkg.skill_files(pkg.ROOT)
    if any(files.get(k) != v for k, v in sources.items()) or any(
            k not in sources and not k.startswith(pkg.DEPS) for k in files):
        raise ValueError("Rebuild windows-chat-cli.zip from this checkout first")
    files["windows-chat-cli/LICENSE"] = files["LICENSE"]
    with ZipFile(BytesIO(pinned("python-3.13.13-embed-amd64.zip", cache))) as z:
        for name in z.namelist():
            if "/" in name or "\\" in name:
                raise ValueError("Unexpected Python layout")
            files["runtime/python/" + name] = z.read(name)
    files["runtime/node.exe"] = pinned("node.exe", cache)
    files["runtime/node-LICENSE.txt"] = pinned("node-license.txt", cache)
    mouse = pinned("AgentMouse-0.8.3-windows-x64.zip", cache)
    with ZipFile(BytesIO(mouse)) as z:
        for info in z.infolist():
            if not info.is_dir():
                files["runtime/mouse/" + info.filename] = z.read(info)
    for name in ("LICENSE", "runtime/python/LICENSE.txt", "runtime/python/python.exe", "runtime/mouse/LICENSE",
                 "runtime/mouse/mcp-server.mjs", "runtime/mouse/THIRD_PARTY_NOTICES.md"):
        if not files.get(name):
            raise ValueError(f"Missing component: {name}")
    files["manager.py"] = (pkg.ROOT / "tools/desktop_manager.py").read_bytes().replace(b"\r\n", b"\n")
    files["README.md"] = (pkg.ROOT / "README.md").read_bytes().replace(b"\r\n", b"\n")
    files["ThirdParty.txt"] = ("\n".join(f"{key}  {h}  {url}" for key, (url, h) in PINS.items())
                               + "\ncomtypes 1.5.0  " + pkg.DIGEST + "  " + pkg.WHEEL + "\n").encode()
    for mode in ("Install", "Doctor", "Update", "Uninstall", "Enable-OCR"):
        files[mode + ".cmd"] = cmd(mode.lower())
    for label, script in (("ChatBridge", "chat"), ("ChatBridge-MCP", "mcp_server")):
        files[label + ".cmd"] = (r"""@echo off
setlocal DisableDelayedExpansion
"%~dp0runtime\python\python.exe" -B -X utf8 "%~dp0windows-chat-cli\scripts\SCRIPT.py" %*
exit /b %errorlevel%
""".replace("SCRIPT", script).replace("\n", "\r\n")).encode("ascii")
    if len(set(f.casefold() for f in files)) != len(files):
        raise ValueError("Duplicate path")
    files["manifest.json"] = json.dumps({k: sha256(v).hexdigest() for k, v in files.items()},
                                        sort_keys=True, indent=2).encode()
    data = pkg.archive(files)
    with ZipFile(BytesIO(data)) as z:
        if z.testzip() or set(z.namelist()) != set(files):
            raise ValueError("Invalid archive")
    dest = folder / ASSET
    pkg.replace_file(dest, data)
    checksum = f"{sha256(data).hexdigest()}  {ASSET}\n"
    pkg.replace_file(dest.with_suffix(".zip.sha256"), checksum.encode("ascii"))
    print(f"{len(files)} files, {len(data)} bytes. {checksum}", end="")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, help="Local directory with all four verified upstream files")
    p.add_argument("--out", type=Path, default=pkg.ROOT / "dist")
    a = p.parse_args()
    build(a.out, a.cache)
