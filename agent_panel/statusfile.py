"""Read status reports (<status folder>\\<Area>\\<name>.md). Read-only: never writes there.

Report format (one markdown file per project):
    ---  frontmatter with area:, type:, updated: ...  ---
    | Item | Due | Weight | Hours left (est) | Study needed? | Status | Next action (≤15 min) |
    Blocked / waiting on: ...
There are no literal "Now:/Next:" lines, so Now = the earliest-due open row and
Next = that row's "Next action".
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


@dataclass
class Row:
    item: str
    due: str
    status: str
    next_action: str
    due_date: date | None = None

    @property
    def open(self) -> bool:
        text = f"{self.item} {self.status}".lower()
        return "✅" not in text and not re.search(r"\b(done|submitted|finished)\b", text)


@dataclass
class StatusReport:
    path: Path
    area: str = ""
    updated: str = ""
    rows: list[Row] = field(default_factory=list)
    blocked: str = ""

    @property
    def open_rows(self) -> list[Row]:
        rows = [r for r in self.rows if r.open]
        return sorted(rows, key=lambda r: (r.due_date is None, r.due_date or date.max))

    def earliest_due(self, today: date | None = None) -> date | None:
        """Earliest open dated item. Overdue items count (they are the most urgent)."""
        dated = [r.due_date for r in self.open_rows if r.due_date]
        return min(dated) if dated else None

    def now_next(self) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        rows = self.open_rows
        if rows:
            r = rows[0]
            now = r.item + (f" · due {r.due}" if r.due else "") + (f" · {r.status}" if r.status else "")
            lines.append(("Now", now))
            if r.next_action:
                lines.append(("Next", r.next_action))
            if len(rows) > 1:
                r2 = rows[1]
                lines.append(("Then", r2.item + (f" · due {r2.due}" if r2.due else "")))
        if self.blocked:
            lines.append(("Blocked", self.blocked))
        return lines


def _clean(cell: str) -> str:
    return re.sub(r"\*\*|__|`", "", cell).strip()


def parse_due(text: str) -> date | None:
    m = DATE_RE.search(text)
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def parse(path: Path) -> StatusReport:
    rep = StatusReport(path=path)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return rep
    lines = text.splitlines()

    # frontmatter
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                lines = lines[i + 1:]
                break
            key, _, val = lines[i].partition(":")
            val = val.split("#", 1)[0].strip()
            if key.strip() == "area":
                rep.area = val
            elif key.strip() == "updated":
                rep.updated = val

    cols: dict[str, int] | None = None
    for line in lines:
        s = line.strip()
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if cols is None:
                lower = [_clean(c).lower() for c in cells]
                if any(c.startswith("item") for c in lower) and any(c.startswith("due") for c in lower):
                    cols = {}
                    for i, c in enumerate(lower):
                        for key in ("item", "due", "status", "next"):
                            if c.startswith(key) and key not in cols:
                                cols[key] = i
                continue
            if set("".join(cells)) <= set("-: "):
                continue  # separator row

            def get(key: str) -> str:
                i = cols.get(key)
                return _clean(cells[i]) if i is not None and i < len(cells) else ""

            item = get("item")
            if item:
                due = get("due")
                rep.rows.append(Row(item, due, get("status"), get("next"), parse_due(due)))
        elif s.lower().startswith("blocked"):
            rep.blocked = s.split(":", 1)[1].strip() if ":" in s else ""
            if rep.blocked.lower() in ("", "-", "none", "nothing", "n/a"):
                rep.blocked = ""
    return rep


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "project"


@dataclass
class Discovered:
    id: str
    name: str
    area_folder: str
    path: Path


def scan(status_root: Path) -> list[Discovered]:
    """Every status\\<Area>\\*.md report. Doesn't recurse further, doesn't touch anything."""
    out: list[Discovered] = []
    try:
        areas = sorted(p for p in status_root.iterdir() if p.is_dir())
    except OSError:
        return out
    for area in areas:
        for f in sorted(area.glob("*.md")):
            if f.name.lower().startswith(("readme", "_")):
                continue
            out.append(Discovered(
                id=slugify(f"{area.name}-{f.stem}"),
                name=f.stem,  # short: fits the 220 px mini mode. Rename in the UI if needed.
                area_folder=area.name,
                path=f,
            ))
    return out
