"""Entry point: python -m agent_panel [--attached]

On Windows the panel must not live inside a console. uv's venv pythonw.exe starts the console
python.exe (so a console window pops up with the panel), and `python -m agent_panel` from a
terminal ties the panel to that terminal: closing either one killed the panel. So when we find
ourselves attached to a console, relaunch in a hidden console of our own and exit right away.
--attached (or AGENT_PANEL_ATTACHED=1) keeps it in the current console, for debugging.
"""
import os
import sys


def _detach() -> bool:
    if os.name != "nt" or "--attached" in sys.argv or os.environ.get("AGENT_PANEL_ATTACHED"):
        return False
    import ctypes
    if not ctypes.windll.kernel32.GetConsoleWindow():
        return False                      # no console (real pythonw, or already relaunched)
    import subprocess
    from pathlib import Path
    CREATE_NO_WINDOW, NEW_GROUP, BREAKAWAY = 0x08000000, 0x00000200, 0x01000000
    env = dict(os.environ, AGENT_PANEL_ATTACHED="1")   # the child must not relaunch again
    cmd = [sys.executable, "-m", "agent_panel", *sys.argv[1:]]
    cwd = str(Path(__file__).resolve().parent.parent)
    # Try to leave the terminal's job object too (some terminals kill the whole job on close).
    for extra in (BREAKAWAY, 0):
        try:
            subprocess.Popen(cmd, cwd=cwd, env=env, close_fds=True,
                             creationflags=CREATE_NO_WINDOW | NEW_GROUP | extra,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
        except OSError:
            continue
    return False


if __name__ == "__main__":
    if _detach():
        sys.exit(0)
    try:
        from agent_panel.app import main
    except Exception:  # detached = no console: leave a trace instead of vanishing
        import time
        import traceback
        from agent_panel import paths
        log = paths.state_root() / "panel.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(time.strftime("\n%Y-%m-%d %H:%M:%S startup failed\n") + traceback.format_exc())
        raise
    sys.exit(main())
