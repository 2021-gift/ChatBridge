"""Prepare, test and push a single version change to trigger GitHub Releases."""
import argparse
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from package_skill import PREFIX, ROOT, SOURCES, version

REPO = "2021-gift/ChatBridge"
APPROVED = {PREFIX + f for f in SOURCES} | {
    "README.md", "CHANGELOG.md", "VERSION", "requirements.txt", ".gitignore",
    "tools/package_skill.py", "tools/publish.py", ".github/workflows/release.yml",
    "tests/test_cli.py", "tests/test_wechat_actions.py", "tests/test_wechat_history.py",
    "tests/test_publish.py", "tests/test_corporate.py", "tests/test_tray.py",
}
PRIVATE = re.compile(
    r"(?i)(?:[a-z]:[\\/]+users[\\/]+(?!public[\\/])|/home/[a-z0-9._-]+/|"
    r"-----BEGIN (?:\w+ )?PRIVATE KEY-----|github_pat_[\w]{20,}|gh[pousr]_[\w]{20,}|"
    r"https?://[^/\s:@]+:[^/\s]+@|https?://[^/\s]+@github\.com/)"
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf-8").strip()


def check_version(current, new):
    numbers = lambda text: tuple(map(int, version(text).split(".")))
    if numbers(new) <= numbers(current):
        raise ValueError("The new version must be higher than the current version")


def notes(current, changelog):
    sections = changelog.splitlines()
    if not sections or sections[0] != "## " + current:
        raise ValueError("The first entry in CHANGELOG.md must match VERSION")
    end = next((i for i, line in enumerate(sections[1:], 1) if line.startswith("## ")), len(sections))
    body = "\n".join(sections[1:end]).strip()
    if not body:
        raise ValueError("Missing release notes")
    return body + """

### 安装

下载下方的 **windows-chat-cli.zip** 并解压，在解压目录打开 PowerShell，运行
```powershell
python windows-chat-cli/install.py "$HOME/.codex/skills"
```
WorkBuddy 可将目标改为 `$HOME/.workbuddy/skills`。同名目录已存在时会停止，请先备份旧版。
需要 Windows 和 Python 3.10+。安装包内含 comtypes 及其许可。微信、企业微信和钉钉需要简体中文 OCR。微信常规读取另需 DSH。建议安装 AgentMouse 唤醒托盘中的微信，微信和钉钉切换会话也需要它。
[配置与使用说明](https://github.com/REPO_NAME/blob/vTAG_NAME/README.md)
""".replace("REPO_NAME", REPO).replace("TAG_NAME", current)


def audit(names):
    for name in names:
        if name not in APPROVED:
            raise ValueError(f"Review unlisted file before release: {name}")
        path = ROOT / name
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise ValueError(f"Unexpected path or deletion: {name}")
        data = path.read_text("utf-8")
        if "\0" in data or PRIVATE.search(data):
            raise ValueError(f"Review possible private content: {name}")


def changed_files():
    changed = git("diff", "--name-only", "--no-renames", "-z", "HEAD")
    new = git("ls-files", "--others", "--exclude-standard", "-z")
    return {name for group in (changed, new) for name in group.split("\0") if name}


def check_target():
    if git("branch", "--show-current") != "main":
        raise ValueError("Switch to main before publishing")
    allowed = {f"https://github.com/{REPO}.git", f"https://github.com/{REPO}", f"git@github.com:{REPO}.git"}
    if (git("remote", "get-url", "--all", "origin") not in allowed or
            git("remote", "get-url", "--push", "--all", "origin") not in allowed):
        raise ValueError(f"Expected only github.com/{REPO} as origin")
    if git("diff", "--cached", "--name-only"):
        raise ValueError("Review already staged files before publishing")


def prepare(new, summary):
    current = version((ROOT / "VERSION").read_text("utf-8"))
    check_version(current, new)
    if not summary.strip() or len(summary.splitlines()) != 1 or PRIVATE.search(summary):
        raise ValueError("Give one short public release summary")
    changes = (ROOT / "CHANGELOG.md").read_text("utf-8")
    notes(current, changes)
    return f"## {new}\n\n- {summary.strip()}\n\n{changes}"


def run_checks(wheel=None):
    subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT, check=True)
    subprocess.run(["node", "--check", "windows-chat-cli/scripts/visible.mjs"], cwd=ROOT, check=True)
    with tempfile.TemporaryDirectory() as folder:
        command = [sys.executable, "-B", ROOT / "tools/package_skill.py", "--out", folder]
        if wheel:
            command.extend(["--wheel", wheel.resolve()])
        subprocess.run(command, cwd=ROOT, check=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("new", nargs="?", type=version, help="Next version, such as 0.2.1")
    p.add_argument("summary", nargs="?", help="One-line public release notes")
    p.add_argument("--check", action="store_true", help="Test and preview without committing or pushing")
    p.add_argument("--release-notes", action="store_true", help="Print the current release notes for CI")
    p.add_argument("--wheel", type=Path, help="Verified local comtypes wheel, optional")
    args = p.parse_args()
    if args.release_notes:
        print(notes(version((ROOT / "VERSION").read_text("utf-8")), (ROOT / "CHANGELOG.md").read_text("utf-8")))
        return
    if not args.check and (not args.new or not args.summary):
        p.error('Use --check or specify a new version and a public summary')
    if bool(args.new) != bool(args.summary):
        p.error("Provide both the version and summary")
    check_target()
    changed = changed_files()
    audit(changed)
    if args.new:
        if not args.check and changed & {"VERSION", "CHANGELOG.md"}:
            raise ValueError("VERSION and CHANGELOG.md already have edits. Review them first")
        log = prepare(args.new, args.summary)
        print(notes(args.new, log))
    print("Files:", ", ".join(sorted(changed)) or "no source changes")
    if not args.check:
        git("fetch", "origin", "main")
        if git("rev-parse", "HEAD") != git("rev-parse", "FETCH_HEAD"):
            raise ValueError("Review local and remote commits before publishing")
        if git("ls-remote", "--tags", "origin", "refs/tags/v" + args.new):
            raise ValueError("The requested version already has a tag")
        git("push", "--dry-run", "origin", "HEAD:refs/heads/main")
    snapshot = {f: (ROOT / f).read_bytes() for f in APPROVED}
    run_checks(args.wheel)
    if args.check:
        print("Checks passed. No commit or upload.")
        return
    if changed_files() != changed or any((ROOT / f).read_bytes() != b for f, b in snapshot.items()):
        raise ValueError("Files changed during the checks, please review them")
    check_target()
    (ROOT / "VERSION").write_text(args.new + "\n", "utf-8", newline="\n")
    (ROOT / "CHANGELOG.md").write_text(log, "utf-8", newline="\n")
    paths = sorted(changed | {"VERSION", "CHANGELOG.md"})
    audit(paths)
    git("add", "--", *paths)
    git("-c", "core.whitespace=cr-at-eol", "diff", "--cached", "--check")
    git("commit", "--only", "-m", f"Release v{args.new}: {args.summary}", "--", *paths)
    try:
        git("push", "origin", "HEAD:refs/heads/main")
    except subprocess.CalledProcessError:
        print("Commit saved locally. After resolving the Git error, retry with git push origin main.", file=sys.stderr)
        raise
    print(f"Uploaded. Follow the build at https://github.com/{REPO}/actions")
    print(f"After it passes: https://github.com/{REPO}/releases/tag/v{args.new}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
