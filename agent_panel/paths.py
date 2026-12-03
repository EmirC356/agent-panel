"""Filesystem locations. Import-light (stdlib only): used by the hook on every call."""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent          # C:\dev\tools\agent-panel
CONFIG_PATH = Path(os.environ.get("AGENT_PANEL_CONFIG", APP_DIR / "config" / "projects.json"))


def state_root() -> Path:
    """~/.agent-panel (override with AGENT_PANEL_HOME for tests).

    Deliberately NOT under %LOCALAPPDATA%: the Claude desktop app is an MSIX package, and Windows
    silently redirects AppData writes made by its child processes (claude.exe -> our hook) to
    %LOCALAPPDATA%\\Packages\\Claude_...\\LocalCache. A panel started from the Start menu then reads
    the real folder and never sees desktop-app sessions. The user profile root isn't redirected.
    """
    override = os.environ.get("AGENT_PANEL_HOME")
    if override:
        return Path(override)
    return Path.home() / ".agent-panel"


def legacy_state_roots() -> list[Path]:
    """Where older versions kept state (to carry panel.json over once)."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return []
    roots = [Path(base) / "agent-panel"]
    try:
        roots += [p / "LocalCache" / "Local" / "agent-panel"
                  for p in (Path(base) / "Packages").glob("Claude_*")]
    except OSError:
        pass
    return roots


def sessions_dir() -> Path:
    return state_root() / "state" / "sessions"


def panel_state_path() -> Path:
    return state_root() / "state" / "panel.json"


def hook_log_path() -> Path:
    return state_root() / "hook.log"

