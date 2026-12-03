"""Fill in a project from just its folder.

Everything here is local and instant (no network, no tokens):
- root:        a Claude worktree (.claude\\worktrees\\x) or subfolder is lifted to its git root
- status file: a status report whose name is one of the folder's path parts (CS301.md ↔ ...\\CS301\\...)
- existing:    the project that already owns that status file or folder (attach instead of duplicating)
- folders:     the root, the status-named folder above it, and other folders you've run Claude Code
               in that share the project's name (read from ~/.claude/projects history)
- chat links:  claude.ai links found in the status file, CLAUDE.md or README.md
ask_claude_* optionally runs a headless `claude -p` in the folder for a name/deadline guess.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from . import statusfile

GENERIC_LEAVES = {"src", "code", "project", "projects", "repo", "app", "main", "dev", "work",
                  "docs", "documents", "source", "files", "git"}
URL_RE = re.compile(r"https://(?:www\.)?claude\.ai/[^\s)\]>\"'`]+")


def key(text: str) -> str:
    """Comparison key: ASCII, lowercase, letters and digits only ('Project_CS301' -> 'projectcs301')."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def is_inside(path: str, folder: str) -> bool:
    a, b = _norm(path), _norm(folder).rstrip("\\/")
    return a == b or a.startswith(b + os.sep)


def project_root(path: str) -> str:
    """Strip a Claude worktree suffix, then walk up to the git root (never above home)."""
    p = Path(path)
    parts = list(p.parts)
    low = [x.lower() for x in parts]
    for i in range(len(parts) - 1):
        if low[i] == ".claude" and low[i + 1] == "worktrees":
            p = Path(*parts[:i])
            break
    home = Path.home()
    for cand in [p, *p.parents]:
        try:
            if (cand / ".git").exists():
                return str(cand)
        except OSError:
            break
        if cand == home or cand.parent == cand:
            break
    return str(p)


def nice_name(root: str) -> str:
    p = Path(root)
    leaf = p.name or str(p)
    if key(leaf) in GENERIC_LEAVES and p.parent.name:
        leaf = p.parent.name
    return leaf


# ------------------------------------------------------------------ Claude Code history

_history: tuple[float, list[tuple[str, float]]] | None = None


def claude_history(max_age_s: float = 60) -> list[tuple[str, float]]:
    """(cwd, last_used) for every folder Claude Code has run in, newest first.

    ~/.claude/projects/<encoded cwd>/*.jsonl. The folder name encoding is lossy ('Résumé' ->
    'R-sum-'), so it's resolved against the disk; the transcript's cwd is the fallback.
    """
    global _history
    if _history and time.time() - _history[0] < max_age_s:
        return _history[1]
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    out: dict[str, tuple[str, float]] = {}
    try:
        dirs = [d for d in root.iterdir() if d.is_dir()]
    except OSError:
        dirs = []
    for d in dirs:
        try:
            files = sorted(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
            t = files[0].stat().st_mtime if files else d.stat().st_mtime
        except OSError:
            continue
        # The folder name is the *current* path (folders moved since keep their transcripts'
        # old cwd), so resolve it against the disk first; the transcript is the fallback.
        cwd = decode_project_dir(d.name)
        if not cwd:
            cwd = next((c for c in map(_transcript_cwd, files[:3]) if c), None)
        if cwd:
            k = _norm(cwd)
            if k not in out or out[k][1] < t:
                out[k] = (cwd, t)
    hist = sorted(out.values(), key=lambda x: -x[1])
    _history = (time.time(), hist)
    return hist


def _enc(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "-", name.lower())


def decode_project_dir(name: str, max_depth: int = 14) -> str | None:
    """'C--dev-apps-adhd-app' -> 'C:\\dev\\apps\\adhd-app', by walking the real filesystem.

    Claude Code names the folder after the cwd with every non [A-Za-z0-9] char replaced by '-',
    which can't be reversed on its own ('Résumé' -> 'R-sum-'). Matching each level against
    the actual subfolders can. Returns None if the folder no longer exists.
    """
    m = re.match(r"^([A-Za-z])--(.*)$", name)
    if not m or os.name != "nt":
        return None
    rest = m[2].lower()

    def walk(base: str, rest: str, depth: int) -> str | None:
        if not rest:
            return base
        if depth > max_depth:
            return None
        try:
            kids = [e.name for e in os.scandir(base) if e.is_dir(follow_symlinks=False)]
        except OSError:
            return None
        for kid in sorted(kids, key=len, reverse=True):
            e = _enc(kid)
            if rest == e:
                return os.path.join(base, kid)
            if rest.startswith(e + "-"):
                found = walk(os.path.join(base, kid), rest[len(e) + 1:], depth + 1)
                if found:
                    return found
        return None

    return walk(m[1].upper() + ":\\", rest, 0)


def _transcript_cwd(f: Path) -> str | None:
    try:
        with f.open("r", encoding="utf-8", errors="replace") as fh:
            for _, line in zip(range(60), fh):
                if '"cwd"' not in line:
                    continue
                try:
                    cwd = json.loads(line).get("cwd")
                except ValueError:
                    m = re.search(r'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"', line)
                    cwd = json.loads(f'"{m[1]}"') if m else None
                if cwd:
                    return cwd
    except OSError:
        pass
    return None


# ------------------------------------------------------------------ suggestion

@dataclass
class Suggestion:
    root: str
    name: str
    folders: list[str] = field(default_factory=list)
    status_file: str | None = None
    existing_id: str | None = None          # a project that already covers this folder/status file
    chat_links: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # what was found, for the UI


def match_status(path: str, status_files: list[Path]) -> tuple[Path | None, int]:
    """Status report named like one of the path's parts. Returns (file, index of that part).

    Exact part match beats 'contains' (CS301 in 'Project_CS301'); deeper parts win ties.
    """
    parts = [key(x) for x in Path(path).parts]
    best, best_score = None, (-1, -1)
    for f in status_files:
        k = key(f.stem)
        if len(k) < 3:
            continue
        for i, part in enumerate(parts):
            score = (2, i) if part == k else (1, i) if len(k) >= 5 and k in part else None
            if score and score > best_score:
                best, best_score = f, score
    return best, (best_score[1] if best else -1)


def suggest(folder: str, cfg) -> Suggestion:
    root = project_root(folder)
    s = Suggestion(root=root, name=nice_name(root), folders=[root])

    # existing project that already contains this folder
    for p in cfg.projects:
        if any(is_inside(root, f) for f in p.folders):
            s.existing_id = p.id
            s.notes.append(f"already inside “{p.name}”")
            break

    # status report
    status_files = [d.path for d in statusfile.scan(cfg.status_root)] if cfg.status_root else []
    status_files += [Path(p.status_file) for p in cfg.projects
                     if p.status_file and Path(p.status_file) not in status_files]
    sf, idx = match_status(root, status_files)
    if sf:
        s.status_file = str(sf)
        s.name = sf.stem
        s.notes.append(f"status file {sf.parent.name}\\{sf.name}")
        owner = next((p for p in cfg.projects if p.status_file and _norm(p.status_file) == _norm(str(sf))), None)
        if owner and not s.existing_id:
            s.existing_id = owner.id
            s.notes.append(f"matches existing project “{owner.name}”")
        # the status-named folder above the repo (course folder holding code + docs)
        named = str(Path(*Path(root).parts[:idx + 1]))
        if _norm(named) != _norm(root) and is_inside(root, named) and _depth(named) >= 3:
            s.folders.insert(0, named)

    # other folders with the same name in Claude Code history
    keys = {k for k in (key(nice_name(root)), key(Path(s.status_file).stem) if s.status_file else "")
            if len(k) >= 4}
    for cwd, _ in claude_history():
        r = project_root(cwd)
        if any(is_inside(r, f) for f in s.folders) or not os.path.isdir(r):
            continue
        if keys & {key(x) for x in Path(r).parts}:
            s.folders.append(r)
            s.notes.append(f"also used Claude in {r}")
        if len(s.folders) >= 4:
            break

    # chat links
    seen: set[str] = set()
    for f in [s.status_file, *(str(Path(d) / n) for d in s.folders[:2] for n in ("CLAUDE.md", "README.md"))]:
        for url in _urls(f):
            if url not in seen:
                seen.add(url)
                s.chat_links.append(url)
    if s.chat_links:
        s.notes.append(f"{len(s.chat_links)} claude.ai link(s)")
    return s


def apply(p, s: Suggestion) -> list[str]:
    """Merge a suggestion into a project, filling only what's missing. Returns what changed."""
    changed: list[str] = []
    before = list(p.folders)
    for f in s.folders:
        if any(is_inside(f, x) for x in before) or any(_norm(f) == _norm(x) for x in p.folders):
            continue
        p.folders.append(f)
        changed.append(f"folder {f}")
    if s.status_file and not p.status_file:
        p.status_file = s.status_file
        changed.append("status file")
    if not p.name:
        p.name = s.name
    for u in s.chat_links:
        if not any(u in line for line in p.chat_links):
            p.chat_links.append(u)
            changed.append("chat link")
    return changed


def _depth(p: str) -> int:
    return len(Path(p).parts)


def _urls(path: str | None) -> list[str]:
    if not path:
        return []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(200_000)
    except OSError:
        return []
    return [u.rstrip(".,;:") for u in URL_RE.findall(text)][:6]


def candidates(cfg, limit: int = 60) -> list[tuple[str, float, int]]:
    """Folders from Claude Code history no project covers yet: (root, last_used, sessions)."""
    roots: dict[str, list] = {}
    for cwd, t in claude_history():
        r = project_root(cwd)
        if not os.path.isdir(r) or _is_noise(r):
            continue
        k = _norm(r)
        if k in roots:
            roots[k][1] = max(roots[k][1], t)
            roots[k][2] += 1
        else:
            roots[k] = [r, t, 1]
    covered = [f for p in cfg.projects for f in p.folders]
    out = [tuple(v) for v in roots.values() if not any(is_inside(v[0], f) for f in covered)]
    return sorted(out, key=lambda x: -x[1])[:limit]


def _is_noise(path: str) -> bool:
    low = _norm(path)
    tmp = _norm(os.environ.get("TEMP", "")) if os.environ.get("TEMP") else ""
    home = _norm(str(Path.home()))
    return (low == home or (tmp and low.startswith(tmp)) or "\\appdata\\" in low
            or "scratch" in low or len(Path(path).parts) <= 1)


# ------------------------------------------------------------------ optional: ask Claude

ASK_PROMPT = """Look around this folder (README, CLAUDE.md, syllabus, docs, recent files) and describe
the project for a dashboard. Today is {today}. Reply with ONLY one JSON object, no prose:
{{"name": "short name, max 20 chars", "deadline": "YYYY-MM-DD of the next real deadline or null",
"importance": 1-3 (3 = graded/paid/urgent), "summary": "one line, max 80 chars"}}"""


def claude_cli() -> str | None:
    return shutil.which("claude")


def ask_claude_command(today: str) -> list[str]:
    """argv for a cheap, read-only, unsaved headless run. The env must set AGENT_PANEL_IGNORE=1
    so this run doesn't show up on the panel (the hook skips it)."""
    exe = claude_cli() or "claude"
    return [exe, "-p", ASK_PROMPT.format(today=today), "--output-format", "json",
            "--model", "haiku", "--allowedTools", "Read,Glob,Grep", "--no-session-persistence"]


def parse_claude_reply(stdout: str) -> dict:
    """Pull the JSON object out of `claude -p --output-format json` output."""
    text = stdout
    try:
        outer = json.loads(stdout)
        if isinstance(outer, dict):
            text = str(outer.get("result") or "")
    except ValueError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {}
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return {}
    out: dict = {}
    if isinstance(d.get("name"), str) and d["name"].strip():
        out["name"] = d["name"].strip()[:40]
    dl = d.get("deadline")
    if isinstance(dl, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dl.strip()):
        out["deadline"] = dl.strip()
    try:
        imp = int(d.get("importance"))
        if 1 <= imp <= 3:
            out["importance"] = imp
    except (TypeError, ValueError):
        pass
    if isinstance(d.get("summary"), str):
        out["summary"] = d["summary"].strip()[:120]
    return out


def ask_claude_env() -> dict:
    env = {k: v for k, v in os.environ.items()     # nothing inherited from a parent Claude session
           if not (k in ("CLAUDECODE", "CLAUDE_PID") or k.startswith(("CLAUDE_CODE_", "CLAUDE_AGENT_SDK")))}
    env["AGENT_PANEL_IGNORE"] = "1"
    return env


def ask_claude_blocking(folder: str, today: str, timeout: int = 150) -> dict:
    """Synchronous variant (tests / CLI). The UI uses QProcess with the same command."""
    r = subprocess.run(ask_claude_command(today), cwd=folder, env=ask_claude_env(),
                       capture_output=True, text=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return parse_claude_reply(r.stdout)
