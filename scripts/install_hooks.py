"""Add (or remove) the agent-panel hooks in Claude Code's user settings.

    .venv\\Scripts\\python.exe scripts\\install_hooks.py            # install
    .venv\\Scripts\\python.exe scripts\\install_hooks.py --uninstall
    ... --dry-run   print the result instead of writing

Keeps every other hook and setting, and writes a timestamped backup first.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
EVENTS = ["SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Notification", "SessionEnd"]
MATCHER_EVENTS = {"PostToolUse": "*"}   # tool events need a matcher; "*" = every tool
MARKER = "agent-panel/hooks/report.py"


def hook_command(python: Path) -> str:
    # Forward slashes on purpose: Claude Code on Windows runs hook commands through Git Bash,
    # where backslashes in C:\dev\... would be eaten as escape characters.
    py = str(python).replace("\\", "/")
    script = str(APP / "hooks" / "report.py").replace("\\", "/")
    return f'"{py}" "{script}"'


def is_ours(entry: dict) -> bool:
    return any(MARKER in (h.get("command") or "").replace("\\", "/") for h in entry.get("hooks", []))


def apply(settings: dict, command: str | None) -> dict:
    hooks = settings.setdefault("hooks", {})
    for ev in EVENTS:
        entries = [e for e in hooks.get(ev, []) if not is_ours(e)]
        if command:
            entry = {"hooks": [{"type": "command", "command": command, "timeout": 10}]}
            if ev in MATCHER_EVENTS:
                entry = {"matcher": MATCHER_EVENTS[ev], **entry}
            entries.append(entry)
        if entries:
            hooks[ev] = entries
        else:
            hooks.pop(ev, None)
    if not hooks:
        settings.pop("hooks")
    return settings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", type=Path, default=Path.home() / ".claude" / "settings.json")
    ap.add_argument("--python", type=Path, default=Path(sys.executable),
                    help="interpreter the hook runs with (default: this one, i.e. the venv's)")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    try:
        settings = json.loads(a.settings.read_text(encoding="utf-8-sig")) if a.settings.exists() else {}
    except ValueError as e:
        print(f"{a.settings} isn't valid JSON ({e}). Fix it first; nothing was changed.")
        return 1
    new = apply(settings, None if a.uninstall else hook_command(a.python))
    text = json.dumps(new, indent=2, ensure_ascii=False) + "\n"
    if a.dry_run:
        print(text)
        return 0
    if a.settings.exists():
        backup = a.settings.with_name(f"settings.json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(a.settings, backup)
        print(f"backup: {backup}")
    a.settings.parent.mkdir(parents=True, exist_ok=True)
    a.settings.write_text(text, encoding="utf-8")
    print(("removed agent-panel hooks from " if a.uninstall else "installed hooks in ") + str(a.settings))
    print("Restart running Claude Code sessions to pick them up.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
