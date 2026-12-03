"""Pure logic: urgency, sessions, liveness, per-project aggregation. No Qt here."""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import statusfile, winutil
from .config import Config, Project

URGENCY_RANK = {"HIGH": 0, "MED": 1, "LOW": 2, "DONE": 3}
STATE_PRIORITY = {"waiting": 3, "done": 2, "working": 1, "idle": 0}
BADGE_STATES = ("waiting", "done")
NO_PID_STALE_S = 6 * 3600   # sessions we never got a PID for expire after 6 h without events


def urgency(deadline: date | None, importance: int, today: date | None = None) -> tuple[str, int | None]:
    """HIGH: days <= 1, or days <= 3 and importance 3. MED: days <= 7. LOW: later / no deadline."""
    if deadline is None:
        return "LOW", None
    days = (deadline - (today or date.today())).days
    if days <= 1 or (days <= 3 and importance >= 3):
        return "HIGH", days
    if days <= 7:
        return "MED", days
    return "LOW", days


@dataclass
class Session:
    id: str
    path: Path
    cwd: str = ""
    state: str = "idle"
    state_at: float = 0.0
    message: str | None = None
    started_at: float = 0.0
    last_event: str = ""
    last_event_at: float = 0.0
    pid: int | None = None
    pid_create_time: float | None = None
    hwnd: int | None = None
    source: str = "claude-code"      # terminal | app | vscode | sdk (older files: claude-code)
    title: str = ""                  # first prompt, so sessions in one folder can be told apart
    host_session_id: str = ""        # desktop app's own session id (local_...)

    @property
    def source_label(self) -> str:
        return {"claude-code": "claude", "app": "app", "terminal": "term"}.get(self.source, self.source)

    @classmethod
    def load(cls, path: Path) -> "Session | None":
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict) or not d.get("session_id"):
            return None
        return cls(
            id=d["session_id"], path=path, cwd=d.get("cwd") or "", state=d.get("state") or "idle",
            state_at=float(d.get("state_at") or 0), message=d.get("message"),
            started_at=float(d.get("started_at") or 0), last_event=d.get("last_event") or "",
            last_event_at=float(d.get("last_event_at") or 0), pid=d.get("pid"),
            pid_create_time=d.get("pid_create_time"), hwnd=d.get("hwnd"),
            source=d.get("source") or "claude-code", title=d.get("title") or "",
            host_session_id=d.get("host_session_id") or "",
        )

    def shown_state(self, ack_ts: float) -> str:
        """State after acknowledgements: a seen waiting/done session shows no indicator."""
        if self.state in BADGE_STATES and ack_ts >= self.state_at:
            return "idle"
        return self.state


def load_sessions(directory: Path) -> list[Session]:
    try:
        files = list(directory.glob("*.json"))
    except OSError:
        return []
    return [s for s in (Session.load(f) for f in files) if s]


def reap_dead(sessions: list[Session], now: float | None = None) -> tuple[list[Session], list[Session]]:
    """Split into (alive, dead) and delete dead sessions' state files."""
    now = now or time.time()
    alive, dead = [], []
    for s in sessions:
        ok = winutil.process_alive(s.pid, s.pid_create_time)
        if ok is None:  # no PID recorded
            ok = now - max(s.last_event_at, s.started_at) < NO_PID_STALE_S
        (alive if ok else dead).append(s)
    for s in dead:
        try:
            s.path.unlink(missing_ok=True)
        except OSError:
            pass
    return alive, dead


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.expandvars(p)))


def match_project(cwd: str, projects: list[Project]) -> Project | None:
    """The project whose folder contains cwd. Deepest folder wins when folders nest."""
    if not cwd:
        return None
    c = _norm(cwd)
    best, best_len = None, -1
    for p in projects:
        for f in p.folders:
            fn = _norm(f).rstrip("\\/")
            if (c == fn or c.startswith(fn + os.sep)) and len(fn) > best_len:
                best, best_len = p, len(fn)
    return best


class ReportCache:
    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, statusfile.StatusReport]] = {}

    def get(self, path: str | None) -> statusfile.StatusReport | None:
        if not path:
            return None
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return None
        hit = self._cache.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
        rep = statusfile.parse(Path(path))
        self._cache[path] = (mtime, rep)
        return rep


@dataclass
class ProjectView:
    project: Project
    urgency: str = "LOW"
    days: int | None = None
    deadline: date | None = None
    deadline_source: str | None = None      # "set" | "status" | None
    urgency_set: bool = False               # urgency chosen by hand, not from the deadline
    sessions: list[Session] = field(default_factory=list)
    status: str = "idle"                    # waiting | done | working | idle (after acks)
    badge_session: Session | None = None    # the session that caused the badge
    working_count: int = 0
    report: statusfile.StatusReport | None = None

    @property
    def needs_text(self) -> str:
        if self.status == "waiting":
            return "NEEDS YOU"
        if self.status == "done":
            return "DONE · CHECK"
        return ""

    @property
    def deadline_text(self) -> str:
        if self.urgency == "DONE":
            return "✓ done"
        if self.deadline is None:
            return "no deadline"
        if self.urgency_set:     # a hand-set urgency means the date no longer drives anything
            return f"{self.deadline.isoformat()} · urgency set by hand"
        d = self.days
        rel = "today" if d == 0 else "tomorrow" if d == 1 else f"{-d}d overdue" if d < 0 else f"{d}d"
        return f"{self.deadline.isoformat()} · {rel}"


def build_views(cfg: Config, sessions: list[Session], ack_time, reports: ReportCache,
                today: date | None = None) -> tuple[list[ProjectView], list[Session]]:
    """One view per tracked project, sorted by urgency, plus sessions that match no project."""
    tracked = [p for p in cfg.projects if p.tracked]
    views = {p.id: ProjectView(project=p) for p in tracked}
    unmatched: list[Session] = []
    for s in sessions:
        p = match_project(s.cwd, tracked)
        (views[p.id].sessions if p else unmatched).append(s)

    for v in views.values():
        p = v.project
        v.report = reports.get(p.status_file)
        v.deadline, v.deadline_source = p.deadline_date, ("set" if p.deadline_date else None)
        if v.deadline is None and cfg.settings.get("deadline_from_status") and v.report:
            v.deadline = v.report.earliest_due()
            v.deadline_source = "status" if v.deadline else None
        v.urgency, v.days = urgency(v.deadline, p.importance, today)
        if p.urgency in URGENCY_RANK:
            v.urgency, v.urgency_set = p.urgency, True
        aggregate(v, ack_time)
    if cfg.settings.get("order") == "manual":
        pos = {p.id: i for i, p in enumerate(cfg.projects)}
        ordered = sorted(views.values(), key=lambda v: pos[v.project.id])
    else:
        ordered = sorted(views.values(), key=lambda v: (
            URGENCY_RANK[v.urgency], v.days if v.days is not None else 10**6, v.project.name.lower()))
    return ordered, unmatched


def aggregate(v: ProjectView, ack_time) -> ProjectView:
    """Project status = most important shown state of its sessions (waiting > done > working)."""
    v.sessions.sort(key=lambda s: s.started_at)
    v.status, v.badge_session, v.working_count = "idle", None, 0
    best = 0
    for s in v.sessions:
        shown = s.shown_state(ack_time(s.id))
        if shown == "working":
            v.working_count += 1
        pr = STATE_PRIORITY.get(shown, 0)
        newer = v.badge_session is not None and s.state_at > v.badge_session.state_at
        if pr > best or (pr == best and pr >= 2 and newer):
            best, v.status = pr, shown
            v.badge_session = s if shown in BADGE_STATES else None
    return v


OTHER_ID = "__other__"


def other_view(sessions: list[Session], ack_time) -> ProjectView | None:
    """Pseudo-project for agents running outside every tracked folder, so none go unseen."""
    if not sessions:
        return None
    v = ProjectView(project=Project(id=OTHER_ID, name="(other folders)", importance=1),
                    sessions=list(sessions))
    return aggregate(v, ack_time)
