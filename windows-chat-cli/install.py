"""Install a standalone Skill or share one versioned runtime between local agents."""
import argparse
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
from shared_entry import BUILD, HOME, resolve_entry

FILES = ("LICENSE", "SKILL.md", "install.py", "agents/openai.yaml", "VERSION") + tuple(
    "scripts/" + name for name in (
        "reader.py", "read_policy.py", "official_reader.py", "history_index.py", "wechat_uia.py",
        "chat.py", "mcp_server.py", "shared_entry.py", "bridge_contract.py", "probe.py", "qq_session.py",
        "qqwin.py", "qq_guard.py", "accessibility.py", "feishu.py", "feishu_uia.py", "wechat_restore.py",
        "wechat_history.py", "wechat_frames.py", "wechat_actions.py", "corporate.py",
        "windows_ocr.ps1", "visible.mjs", "agentmouse_client.py",
    )
)


def sources(root=ROOT):
    data = {}
    for name in FILES:
        path = root.parent / name if name == "LICENSE" and root == ROOT else root / name
        if (root != ROOT and not path.exists()
                and name in {"scripts/reader.py", "scripts/read_policy.py", "scripts/official_reader.py",
                             "scripts/history_index.py", "scripts/wechat_uia.py"}
                and (root / "VERSION").read_text("ascii").strip() in {"0.3.1", "0.4.0", "0.4.1", "0.4.2"}):
            continue
        if root != ROOT and not path.exists() and name in {"LICENSE", "scripts/qq_guard.py"}:
            # A digest will still reject a missing file in a build that originally included it.
            continue
        # Builds before 0.4.0 did not ship an MCP server. Keep their digest verifiable.
        if (name == "scripts/mcp_server.py" and root != ROOT and not path.exists()
                and (root / "VERSION").read_text("ascii").strip() == "0.3.1"):
            continue
        if name == "VERSION" and root == ROOT and not path.exists():
            path = root.parent / "VERSION"
        if path.resolve(strict=True) != path:
            raise ValueError("Unexpected source link")
        data[name] = path.read_bytes()
    deps = root / "scripts/uia-deps"
    if deps.is_dir():
        for path in [deps / "LICENSE.txt", *(deps / "comtypes").rglob("*.py")]:
            if set(path.relative_to(deps).parts) & {"gen", "test", "__pycache__"}:
                continue
            if path.resolve(strict=True) != path:
                raise ValueError("Unexpected dependency link")
            data[path.relative_to(root).as_posix()] = path.read_bytes()
    return data


def build_id(files):
    digest = sha256()
    for name, body in sorted(files.items()):
        digest.update(name.encode("utf-8") + b"\0" + sha256(body).digest())
    name = files["VERSION"].decode("ascii").strip() + "-" + digest.hexdigest()[:16]
    if not BUILD.fullmatch(name):
        raise ValueError("Invalid release version")
    return name


def install_new(dest, files):
    if (dest.exists() or dest.is_symlink() or dest == ROOT or ROOT in dest.parents
            or dest.resolve() != dest):
        raise ValueError("Destination exists, is redirected or overlaps source")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".chatbridge-") as temp:
        stage = Path(temp) / "windows-chat-cli"
        for name, body in files.items():
            entry = stage / name
            if not entry.resolve().is_relative_to(stage):
                raise ValueError("Unexpected file name")
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_bytes(body)
            if entry.read_bytes() != body:
                raise ValueError("Incomplete installation")
        if dest.exists() or dest.is_symlink():
            raise ValueError("Destination changed during installation")
        stage.rename(dest)


def stage_build(files, home=HOME):
    name = build_id(files)
    root = home / "releases" / name / "windows-chat-cli"
    if not root.exists():
        install_new(root, files)
    if root.resolve() != root or (root / "SHARED").exists():
        raise ValueError("Unexpected shared runtime")
    for path, body in files.items():
        dest = root / path
        if dest.resolve(strict=True) != dest or dest.read_bytes() != body:
            raise ValueError("Existing shared build has been modified")
    probe = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8",
                            root / "scripts/chat.py", "--version"],
                           timeout=15, capture_output=True, check=True)
    if json.loads(probe.stdout).get("version") != name.split("-")[0]:
        raise ValueError("Version check failed")
    return name


def checked_build(name, home=HOME):
    if not BUILD.fullmatch(name):
        raise ValueError("Invalid shared build")
    root = home / "releases" / name / "windows-chat-cli"
    if root.resolve(strict=True) != root or (root / "SHARED").exists():
        raise ValueError("Unexpected shared runtime")
    if build_id(sources(root)) != name:
        raise ValueError("Shared files differ from the selected build")
    return root


def list_builds(home=HOME):
    selector = home / "active.txt"
    active = resolve_entry(home).parents[2].name if selector.exists() else None
    builds = []
    for path in sorted((home / "releases").glob("*")):
        if not BUILD.fullmatch(path.name):
            continue
        try:
            checked_build(path.name, home)
            intact = True
        except (ValueError, OSError, RuntimeError):
            intact = False
        builds.append(dict(build=path.name, verified=intact, active=path.name == active))
    return dict(active=active, builds=builds)


@contextmanager
def installation_lock(home=HOME):
    """Serialize shared installs. Closing the handle also releases the lock on a crash."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "install.lock"
    if path.resolve() != path or path.is_symlink():
        raise ValueError("Unexpected lock location")
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Another shared installation may be running") from exc
        yield


def activate(name, home=HOME):
    # The selector is the only mutable part of a shared deployment.
    if not BUILD.fullmatch(name):
        raise ValueError("Invalid shared build")
    entry = checked_build(name, home) / "scripts/chat.py"
    if entry.resolve(strict=True) != entry or not entry.is_file():
        raise ValueError("Build unavailable")
    selector = home / "active.txt"
    if selector.is_symlink():
        raise ValueError("Unexpected selector")
    old = selector.read_bytes() if selector.exists() else None
    if old is not None:
        resolve_entry(home)
    if old and old.decode("ascii").strip() == name:
        return

    def replace(data):
        with tempfile.NamedTemporaryFile(dir=home, delete=False) as handle:
            path = Path(handle.name)
            handle.write(data)
        try:
            if path.read_bytes() != data:
                raise ValueError("Incomplete selector")
            os.replace(path, selector)
        finally:
            path.unlink(missing_ok=True)

    new = (name + "\n").encode("ascii")
    replace(new)
    try:
        if resolve_entry(home) != entry:
            raise ValueError("Active version check failed")
    except BaseException:
        if selector.read_bytes() == new:
            if old is None:
                selector.unlink()
            else:
                replace(old)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("skills_root", nargs="?", type=Path)
    parser.add_argument("--shared", action="store_true", help="Use the per-user shared build")
    parser.add_argument("--activate", action="store_true", help="Only update the shared runtime")
    parser.add_argument("--list-builds", action="store_true", help="List and verify per-user builds")
    parser.add_argument("--select-build", metavar="BUILD", help="Select an intact prior shared build")
    args = parser.parse_args()
    modes = sum((args.activate, args.list_builds, args.select_build is not None))
    if modes > 1 or (modes and (args.skills_root or args.shared)):
        parser.error("Use one shared management command by itself")
    if not modes and not args.skills_root:
        parser.error("Provide the destination skills root")
    try:
        if args.list_builds:
            print(json.dumps(list_builds()))
            return
        with installation_lock() if modes or args.shared else nullcontext():
            if args.select_build is not None:
                activate(args.select_build)
                print(args.select_build)
                return
            files = sources()
            if args.activate:
                name = stage_build(files)
                activate(name)
                print(name)
                return
            dest = args.skills_root.expanduser().resolve() / "windows-chat-cli"
            if dest.exists() or dest.is_symlink() or ROOT in dest.parents:
                raise ValueError("Destination exists or overlaps source")
            if args.shared:
                name = stage_build(files)
                previous = HOME / "active.txt"
                if previous.exists() and previous.read_text("ascii").strip() != name:
                    raise ValueError("Use --activate first to change the shared version for all agents")
                activate(name)
                files["SHARED"] = b"Use the active per-user ChatBridge build.\n"
            install_new(dest, files)
            print(dest)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
