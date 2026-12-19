"""Launch the active per-user ChatBridge installation, independent of the caller."""
import json
from pathlib import Path
import re
import runpy
import sys

BUILD = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+-[a-f0-9]{16}")
HOME = Path.home() / ".local/share/chatbridge"


def resolve_entry(home):
    home = home.resolve()
    selector = home / "active.txt"
    if selector.is_symlink() or selector.stat().st_size > 100:
        raise ValueError("Invalid selector")
    name = selector.read_text("ascii").strip()
    if not BUILD.fullmatch(name):
        raise ValueError("Invalid build name")
    root = home / "releases" / name / "windows-chat-cli"
    entry = root / "scripts/chat.py"
    if (entry.resolve(strict=True) != entry or not entry.is_file()
            or (root / "SHARED").exists()
            or (root / "VERSION").read_text("ascii").strip() != name.split("-")[0]):
        raise ValueError("Invalid installation")
    return entry


def launch():
    try:
        entry = resolve_entry(HOME)
    except (OSError, ValueError, RuntimeError):
        print(json.dumps(dict(ok=False, error="shared_build_unavailable",
                              code="shared_build_unavailable", next_action="check_active_installation")))
        return 2
    sys.path.insert(0, str(entry.parent))
    runpy.run_path(str(entry), run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(launch())
