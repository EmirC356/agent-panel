"""projects.json (what to track) and panel.json (window/ack state)."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from . import paths, statusfile

DEFAULT_SETTINGS = {
    "status_root": None,           # folder of <Area>\<name>.md status reports; null = feature off
    "notify_waiting": True,
    "notify_done": True,           # acceptance test 3 wants a notification on "done" too
    "sound": True,
    "deadline_from_status": True,  # no deadline set -> use the earliest open Due in the status file
    "order": "urgency",            # "urgency" (sorted) | "manual" (dragged; order of `projects`)
    "mini_opacity": 50,            # mini mode background opacity, percent (text stays solid)
    "mini_click_through": True,    # mini rows let clicks through; only the top strip takes the mouse
    "mini_rows": 0,                # projects shown in mini mode, from the top; 0 = all
}

URGENCY_CHOICES = ("HIGH", "MED", "LOW", "DONE")   # manual override; None = from the deadline


@dataclass
class Project:
    id: str
    name: str
    tracked: bool = True
    status_file: str | None = None
    folders: list[str] = field(default_factory=list)   # [code dir, docs dir, ...]
    deadline: str | None = None                       # ISO date or null
    importance: int = 2                               # 1-3
    chat_links: list[str] = field(default_factory=list)
    urgency: str | None = None                        # manual override (URGENCY_CHOICES) or null

    @property
    def deadline_date(self) -> date | None:
        if not self.deadline:
            return None
        try:
            return date.fromisoformat(self.deadline[:10])
        except ValueError:
            return None

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        imp = d.get("importance", 2)
        try:
            imp = min(3, max(1, int(imp)))
        except (TypeError, ValueError):
            imp = 2
        return cls(
            id=str(d.get("id") or statusfile.slugify(d.get("name", "project"))),
            name=str(d.get("name") or d.get("id") or "project"),
            tracked=bool(d.get("tracked", True)),
            status_file=d.get("status_file") or None,
            folders=[str(f) for f in d.get("folders") or [] if f],
            deadline=d.get("deadline") or None,
            importance=imp,
            chat_links=[str(u) for u in d.get("chat_links") or [] if u],
            urgency=urg if (urg := str(d.get("urgency") or "").upper()) in URGENCY_CHOICES else None,
        )


class Config:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or paths.CONFIG_PATH)
        self.settings: dict = dict(DEFAULT_SETTINGS)
        self.ignored_status_files: list[str] = []
        self.projects: list[Project] = []
        self._extra: dict = {}
        self.load()

    # -------------------------------------------------- io
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            raw = {}
        if isinstance(raw, list):  # bare list of projects is accepted too
            raw = {"projects": raw}
        self.settings = {**DEFAULT_SETTINGS, **(raw.get("settings") or {})}
        self.ignored_status_files = list(raw.get("ignored_status_files") or [])
        self.projects = [Project.from_dict(p) for p in raw.get("projects") or []]
        self._extra = {k: v for k, v in raw.items()
                       if k not in ("settings", "projects", "ignored_status_files")}

    def save(self) -> None:
        data = {**self._extra, "settings": self.settings,
                "ignored_status_files": self.ignored_status_files,
                "projects": [asdict(p) for p in self.projects]}
        _write_json(self.path, data)

    # -------------------------------------------------- helpers
    @property
    def status_root(self) -> Path | None:
        """Optional folder of status reports. None = no status-file projects."""
        root = self.settings.get("status_root")
        return Path(os.path.expandvars(root)) if root else None

    def get(self, pid: str) -> Project | None:
        return next((p for p in self.projects if p.id == pid), None)

    def unique_id(self, base: str) -> str:
        ids = {p.id for p in self.projects}
        cand, n = base, 2
        while cand in ids:
            cand, n = f"{base}-{n}", n + 1
        return cand

    def sync_status_folder(self) -> int:
        """Add every new status report as an untracked project. Returns how many were added."""
        known = {_norm(p.status_file) for p in self.projects if p.status_file}
        known |= {_norm(f) for f in self.ignored_status_files}
        added = 0
        if self.status_root is None:
            return 0
        for d in statusfile.scan(self.status_root):
            if _norm(str(d.path)) in known:
                continue
            self.projects.append(Project(id=self.unique_id(d.id), name=d.name, tracked=False,
                                         status_file=str(d.path)))
            added += 1
        return added

    def int_setting(self, key: str, lo: int, hi: int) -> int:
        try:
            return min(hi, max(lo, int(self.settings.get(key))))
        except (TypeError, ValueError):
            return min(hi, max(lo, int(DEFAULT_SETTINGS[key])))

    def reorder(self, ids: list[str]) -> None:
        """Put these projects in this order (manual order). Others keep their slots."""
        pos = {pid: i for i, pid in enumerate(ids)}
        slots = [i for i, p in enumerate(self.projects) if p.id in pos]
        moved = sorted((p for p in self.projects if p.id in pos), key=lambda p: pos[p.id])
        for i, p in zip(slots, moved):
            self.projects[i] = p
        self.settings["order"] = "manual"

    def remove(self, pid: str) -> None:
        p = self.get(pid)
        if not p:
            return
        if p.status_file:  # don't let the next scan bring it back
            self.ignored_status_files.append(p.status_file)
        self.projects = [q for q in self.projects if q.id != pid]


class PanelState:
    """Window geometry, mode, expanded cards and badge acknowledgements."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or paths.panel_state_path())
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.data = {}
        self.data.setdefault("mode", "normal")
        self.data.setdefault("acks", {})
        self.data.setdefault("expanded", [])

    def ack(self, session_id: str) -> None:
        self.data["acks"][session_id] = time.time()
        self.save()

    def ack_time(self, session_id: str) -> float:
        return float(self.data["acks"].get(session_id, 0))

    def prune_acks(self, live_ids: set[str]) -> None:
        acks = self.data["acks"]
        for sid in [s for s in acks if s not in live_ids]:
            del acks[sid]

    def save(self) -> None:
        _write_json(self.path, self.data)


def _norm(p: str | None) -> str:
    return os.path.normcase(os.path.normpath(p)) if p else ""


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
