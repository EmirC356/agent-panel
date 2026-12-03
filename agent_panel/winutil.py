"""Process, window and launcher helpers.

Everything Windows-specific is imported lazily and fails soft, so the model and UI
also run (and are tested) on other platforms.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

IS_WIN = os.name == "nt"

CLAUDE_NAMES = {"claude.exe", "claude"}
NODE_NAMES = {"node.exe", "node", "bun.exe", "bun"}
# Terminals that are fine to take as "the window this session lives in".
TERMINAL_NAMES = {
    "windowsterminal.exe", "openconsole.exe", "conhost.exe", "cmd.exe", "powershell.exe",
    "pwsh.exe", "code.exe", "cursor.exe", "wezterm-gui.exe", "alacritty.exe", "mintty.exe",
    "tabby.exe", "hyper.exe", "warp.exe",
}


# ---------------------------------------------------------------- processes

def process_alive(pid: int | None, create_time: float | None) -> bool | None:
    """True/False if we can tell, None if pid is unknown. Checks create_time against PID reuse."""
    if not pid:
        return None
    try:
        import psutil
        p = psutil.Process(int(pid))
        if create_time and abs(p.create_time() - float(create_time)) > 2.0:
            return False  # PID was reused by another process
        return p.status() != psutil.STATUS_ZOMBIE
    except Exception as e:  # NoSuchProcess, AccessDenied, ImportError
        name = type(e).__name__
        if name == "AccessDenied":
            return True
        return False


def find_agent_process(start_pid: int, known_pid: int | None = None) -> tuple[int | None, float | None, list[int]]:
    """Walk up from the hook's parent to the Claude Code process.

    Hook tree on Windows: claude.exe -> bash.exe/cmd.exe -> python.exe (this hook).
    known_pid: the agent's PID if Claude Code told us (CLAUDE_PID); skips the guessing.
    Returns (agent_pid, agent_create_time, ancestor_pids_above_agent).
    """
    try:
        import psutil
    except ImportError:
        return None, None, []
    if known_pid:
        try:
            agent = psutil.Process(int(known_pid))
            return agent.pid, agent.create_time(), [p.pid for p in agent.parents()]
        except Exception:
            pass  # fall back to walking up from the hook
    chain: list = []
    try:
        p = psutil.Process(start_pid)
        while p is not None and len(chain) < 25:
            chain.append(p)
            p = p.parent()
    except Exception:
        pass

    agent_idx = None
    for i, p in enumerate(chain):
        try:
            name = p.name().lower()
            if name in CLAUDE_NAMES:
                agent_idx = i
                break
            if name in NODE_NAMES and "claude" in " ".join(p.cmdline()).lower():
                agent_idx = i
                break
        except Exception:
            continue
    if agent_idx is None:
        # Fallback: hook's shell's parent. chain[0] is the shell (start_pid = getppid()).
        agent_idx = 1 if len(chain) > 1 else (0 if chain else None)
    if agent_idx is None:
        return None, None, []
    agent = chain[agent_idx]
    try:
        ct = agent.create_time()
    except Exception:
        ct = None
    return agent.pid, ct, [p.pid for p in chain[agent_idx + 1:]]


# ---------------------------------------------------------------- windows

def _top_level_windows() -> list[tuple[int, int, str]]:
    """(hwnd, pid, title) of visible, unowned, non-tool top-level windows, in Z-order (top first)."""
    import win32con
    import win32gui
    import win32process

    out: list[tuple[int, int, str]] = []

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindow(hwnd, win32con.GW_OWNER):
                return True
            if win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW:
                return True
            title = win32gui.GetWindowText(hwnd)
            if not title:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            out.append((hwnd, pid, title))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return out


def find_terminal_window(agent_pid: int | None, ancestors: list[int]) -> tuple[int | None, str]:
    """Find the window the agent runs in. Returns (hwnd, how_found)."""
    if not IS_WIN:
        return None, "unsupported"
    try:
        import psutil
        windows = _top_level_windows()
        by_pid: dict[int, int] = {}
        for hwnd, pid, _ in windows:
            by_pid.setdefault(pid, hwnd)  # first = topmost window of that process

        # 1. First ancestor that owns a visible top-level window (WT, VS Code, ...).
        #    Classic consoles: the window belongs to the conhost.exe *child* of the shell,
        #    so check each ancestor's conhost/OpenConsole children as well.
        for pid in ([agent_pid] if agent_pid else []) + ancestors:
            if pid in by_pid:
                return by_pid[pid], "ancestor"
            try:
                for child in psutil.Process(pid).children():
                    if child.name().lower() in ("conhost.exe", "openconsole.exe") and child.pid in by_pid:
                        return by_pid[child.pid], "console-host"
            except Exception:
                pass

        # 2. Default-terminal handoff breaks the parent chain (shell started by conhost, shown
        #    in a separate WindowsTerminal.exe). At SessionStart you just typed `claude`, so the
        #    foreground window is almost always the right one.
        import win32gui
        import win32process
        fg = win32gui.GetForegroundWindow()
        if fg:
            _, fg_pid = win32process.GetWindowThreadProcessId(fg)
            try:
                if psutil.Process(fg_pid).name().lower() in TERMINAL_NAMES:
                    return fg, "foreground"
            except Exception:
                pass
    except Exception:
        pass
    return None, "not-found"


def window_for_pid(pid: int) -> int | None:
    """Re-locate a live agent's window (e.g. it was never recorded, or the terminal moved it)."""
    try:
        import psutil
        ancestors = [p.pid for p in psutil.Process(pid).parents()]
    except Exception:
        ancestors = []
    hwnd, how = find_terminal_window(pid, ancestors)
    return hwnd if how in ("ancestor", "console-host") else None  # never guess "foreground" here


def window_exists(hwnd: int | None) -> bool:
    if not (IS_WIN and hwnd):
        return False
    try:
        import win32gui
        return bool(win32gui.IsWindow(int(hwnd)))
    except Exception:
        return False


def focus_window(hwnd: int) -> bool:
    """Bring a window forward without ever blocking or touching global input.

    Earlier versions faked an ALT key press and merged input queues (AttachThreadInput) when
    Windows refused; if the target app was busy, that could stall mouse input desktop-wide.
    Now: skip hung windows, use the asynchronous ShowWindow, and fall back to flashing the
    taskbar button. Right after a click on the panel we own the foreground, so
    SetForegroundWindow is normally allowed anyway.
    """
    if not window_exists(hwnd):
        return False
    import ctypes
    from ctypes import wintypes

    hwnd = int(hwnd)
    user32 = ctypes.windll.user32
    if user32.IsHungAppWindow(hwnd):
        return False
    SW_RESTORE, SW_SHOW = 9, 5
    user32.ShowWindowAsync(hwnd, SW_RESTORE if user32.IsIconic(hwnd) else SW_SHOW)
    user32.SetForegroundWindow(hwnd)
    if user32.GetForegroundWindow() == hwnd:
        return True

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]
    FLASHW_ALL, FLASHW_TIMERNOFG = 0x3, 0xC
    fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, FLASHW_ALL | FLASHW_TIMERNOFG, 0, 0)
    user32.FlashWindowEx(ctypes.byref(fi))
    return False


# ---------------------------------------------------------------- launchers

def resume_in_terminal(cwd: str, session_id: str, window_name: str, title: str) -> None:
    """Open `claude --resume <id>` in a new terminal.

    Uses `wt -w <window_name>` so every project gets its own named Windows Terminal window
    (the spec's one-window-per-project workaround). `cmd /k` runs both claude.exe and the npm
    claude.cmd shim, and keeps the tab open if claude exits with an error.
    """
    if not IS_WIN:
        raise RuntimeError("Resume is only implemented on Windows")
    if not os.path.isdir(cwd):
        raise FileNotFoundError(f"Folder no longer exists: {cwd}")
    inner = ["cmd", "/k", "claude", "--resume", session_id]
    wt = shutil.which("wt")
    if wt:
        subprocess.Popen([wt, "-w", window_name, "new-tab", "-d", cwd, "--title", title, *inner],
                         close_fds=True)
    else:
        subprocess.Popen(inner, cwd=cwd, creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)


def open_path(path: str) -> None:
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    if IS_WIN:
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def open_url(url: str) -> None:
    webbrowser.open(url)


def play_alert() -> None:
    if IS_WIN:
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            return
        except Exception:
            pass
    try:
        from PySide6.QtWidgets import QApplication
        QApplication.beep()
    except Exception:
        pass


def is_dir(p: str | Path) -> bool:
    try:
        return Path(p).is_dir()
    except OSError:
        return False
