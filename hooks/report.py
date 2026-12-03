"""Claude Code hook -> session state file.

Registered for SessionStart, UserPromptSubmit, PostToolUse, Stop, Notification, SessionEnd.
Reads the hook JSON from stdin and writes ~/.agent-panel/state/sessions/<id>.json (see paths.state_root).

Rules for this script:
- Never print to stdout. For SessionStart/UserPromptSubmit, stdout is added to Claude's context.
- Always exit 0, even on errors (errors go to hook.log). A broken panel must not break Claude.
- Stay fast: runs on every tool call. psutil/pywin32 are only imported when a session is new.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent_panel import paths  # noqa: E402  (stdlib-only module)

# Notification messages that only mean "idle for a while", not "needs approval".
IDLE_PATTERNS = ("waiting for your input",)

# CLAUDE_CODE_ENTRYPOINT -> where the session runs (shown on the card).
ENTRYPOINTS = {"cli": "terminal", "claude-desktop": "app", "claude-vscode": "vscode",
               "sdk-cli": "sdk", "sdk-ts": "sdk", "sdk-py": "sdk"}


def source_from_env(env) -> str | None:
    ep = (env.get("CLAUDE_CODE_ENTRYPOINT") or "").strip().lower()
    return ENTRYPOINTS.get(ep, ep) if ep else None


def prompt_title(prompt: str) -> str:
    """First meaningful line of a prompt, short enough for a card."""
    # Injected context ("You are operating in a git worktree..." in desktop-app worktrees) isn't the ask.
    text = re.sub(r"<system-reminder>.*?</system-reminder>", " ", prompt or "", flags=re.S)
    text = re.sub(r"<[^>]{1,80}>", " ", text)                  # drop <pasted_content ...> tags
    for line in text.splitlines():
        line = " ".join(line.split())
        if len(line) >= 3:
            return line if len(line) <= 70 else line[:69] + "…"
    return ""


def transition(st: dict, event: str, data: dict, now: float, env=None) -> dict | None:
    """Return the new state dict, or None to delete the file. Pure function (tested)."""
    st = dict(st)
    st.setdefault("source", "claude-code")
    st.setdefault("started_at", now)
    st["session_id"] = data.get("session_id", st.get("session_id"))
    if data.get("cwd"):
        st["cwd"] = data["cwd"]
    if env is not None:
        src = source_from_env(env)
        if src:
            st["source"] = src
        host = env.get("CLAUDE_CODE_HOST_SESSION_ID")
        if host:
            st["host_session_id"] = host
    if event == "UserPromptSubmit" and not st.get("title"):
        title = prompt_title(data.get("prompt") or "")
        if title:
            st["title"] = title

    def set_state(s: str, message: str | None = None) -> None:
        st["state"] = s
        st["state_at"] = now
        st["message"] = message

    if event == "SessionEnd":
        return None
    if event == "SessionStart":
        src = data.get("source") or "startup"
        st["start_source"] = src
        if src == "compact" and st.get("state"):
            pass  # auto-compact happens mid-run; keep the current state
        else:
            set_state("idle")
        if src in ("startup", "resume"):
            st["started_at"] = now
    elif event in ("UserPromptSubmit", "PostToolUse"):
        if st.get("state") != "working":
            set_state("working")
    elif event == "Stop":
        set_state("done")
    elif event == "Notification":
        msg = (data.get("message") or "").strip()
        ntype = (data.get("notification_type") or "").lower()
        if ntype == "idle_prompt" or any(p in msg.lower() for p in IDLE_PATTERNS):
            # "Claude is waiting for your input" fires ~60 s after Stop. The session is
            # already "done"; re-flagging it as "waiting" would bring back a cleared badge.
            if not st.get("state"):
                set_state("idle")
            return st
        set_state("waiting", msg or "Needs your input")
    else:
        return st  # unknown event: keep file as is
    st["last_event"] = event
    st["last_event_at"] = now
    return st


def safe_name(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:120]


def write_atomic(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8")
    for attempt in range(20):  # Windows: replace fails while the panel has the file open
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.02 * (attempt + 1))
    tmp.unlink(missing_ok=True)


def attach_process_info(st: dict) -> None:
    from agent_panel import winutil
    known = os.environ.get("CLAUDE_PID")
    pid, ct, ancestors = winutil.find_agent_process(os.getppid(), int(known) if known and known.isdigit() else None)
    st["pid"], st["pid_create_time"] = pid, ct
    hwnd, how = winutil.find_terminal_window(pid, ancestors)
    st["hwnd"], st["hwnd_how"] = hwnd, how


def log(msg: str) -> None:
    try:
        p = paths.hook_log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > 256_000:
            p.write_text("", encoding="utf-8")
        with p.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def main() -> int:
    if os.environ.get("AGENT_PANEL_IGNORE"):   # the panel's own helper runs (ask-Claude auto-fill)
        return 0
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
        data = json.loads(raw) if raw.strip() else {}
        sid, event = data.get("session_id"), data.get("hook_event_name", "")
        if not sid:
            return 0
        path = paths.sessions_dir() / f"{safe_name(sid)}.json"
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            old = {}
        new = transition(old, event, data, time.time(), os.environ)
        if new is None:
            path.unlink(missing_ok=True)
            return 0
        if new == old:
            return 0
        # Find the process + window once: on SessionStart, or the first event we ever see
        # for a session that was already running when the hooks were installed.
        fresh_start = event == "SessionStart" and new.get("start_source") in ("startup", "resume")
        if fresh_start or "pid" not in new:
            try:
                attach_process_info(new)
            except Exception as e:
                log(f"process lookup failed: {e!r}")
        write_atomic(path, new)
    except Exception as e:
        log(f"hook error: {e!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
