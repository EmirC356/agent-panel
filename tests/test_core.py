import json
import re
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hooks"))

from agent_panel import model, paths, statusfile  # noqa: E402
from agent_panel.config import Config, PanelState, Project  # noqa: E402
import report  # noqa: E402

TODAY = date(2026, 12, 1)


@pytest.mark.parametrize("days,imp,expected", [
    (-3, 1, "HIGH"), (0, 1, "HIGH"), (1, 1, "HIGH"), (2, 1, "MED"), (3, 3, "HIGH"),
    (3, 2, "MED"), (4, 3, "MED"), (7, 1, "MED"), (8, 3, "LOW"),
])
def test_urgency(days, imp, expected):
    d = date.fromordinal(TODAY.toordinal() + days)
    assert model.urgency(d, imp, TODAY) == (expected, days)


def test_urgency_no_deadline():
    assert model.urgency(None, 3, TODAY) == ("LOW", None)


def test_transitions():
    t = report.transition
    s = t({}, "SessionStart", {"session_id": "a", "cwd": "/x", "source": "startup"}, 1)
    assert s["state"] == "idle"
    s = t(s, "UserPromptSubmit", {"session_id": "a"}, 2)
    assert s["state"] == "working" and s["state_at"] == 2
    s = t(s, "PostToolUse", {"session_id": "a"}, 3)
    assert s["state_at"] == 2 and s["last_event_at"] == 3     # still working since 2
    s = t(s, "Notification", {"session_id": "a", "message": "Claude needs your permission to use Bash"}, 4)
    assert s["state"] == "waiting" and "permission" in s["message"]
    s = t(s, "PostToolUse", {"session_id": "a"}, 5)
    assert s["state"] == "working" and s["state_at"] == 5
    s = t(s, "Stop", {"session_id": "a"}, 6)
    assert s["state"] == "done"
    s2 = t(s, "Notification", {"session_id": "a", "message": "Claude is waiting for your input"}, 70)
    assert s2["state"] == "done" and s2["state_at"] == 6        # idle ping doesn't re-alert
    s3 = t(s, "SessionStart", {"session_id": "a", "source": "compact"}, 7)
    assert s3["state"] == "done"
    assert t(s, "SessionEnd", {"session_id": "a"}, 8) is None


def run_hook(env, payload):
    r = subprocess.run([sys.executable, str(ROOT / "hooks" / "report.py")],
                       input=json.dumps(payload).encode(), capture_output=True, env=env, timeout=20)
    assert r.returncode == 0
    assert r.stdout == b""          # stdout would be injected into Claude's context
    return r


def test_hook_end_to_end(tmp_path):
    env = {**os.environ, "AGENT_PANEL_HOME": str(tmp_path)}
    sid = "abc-123"
    f = tmp_path / "state" / "sessions" / f"{sid}.json"
    run_hook(env, {"session_id": sid, "cwd": "/proj", "hook_event_name": "SessionStart", "source": "startup"})
    d = json.loads(f.read_text())
    assert d["state"] == "idle" and "pid" in d
    run_hook(env, {"session_id": sid, "cwd": "/proj", "hook_event_name": "UserPromptSubmit"})
    assert json.loads(f.read_text())["state"] == "working"
    run_hook(env, {"session_id": sid, "hook_event_name": "SessionEnd"})
    assert not f.exists()
    # garbage input must not crash or print
    r = subprocess.run([sys.executable, str(ROOT / "hooks" / "report.py")], input=b"not json",
                       capture_output=True, env=env, timeout=20)
    assert r.returncode == 0 and r.stdout == b""


def test_hook_is_fast(tmp_path):
    env = {**os.environ, "AGENT_PANEL_HOME": str(tmp_path)}
    run_hook(env, {"session_id": "s", "cwd": "/p", "hook_event_name": "UserPromptSubmit"})
    t0 = time.perf_counter()
    for _ in range(5):
        run_hook(env, {"session_id": "s", "cwd": "/p", "hook_event_name": "PostToolUse"})
    assert (time.perf_counter() - t0) / 5 < 0.5


SAMPLE = """---
area: ML201 NLP (Instructor)
type: course
updated: 2026-11-28
keeping_up: 2
---
| Item | Due | Weight | Hours left (est) | Study needed? | Status | Next action (≤15 min) |
|------|-----|--------|------------------|---------------|--------|------------------------|
| Milestone report ✅ | 2026-11-23 | 10% | 0 | no | submitted | - |
| **Final report** | **2026-12-05 23:59** | 30% | ~8 | no | drafting | Open Overleaf and list missing sections |
| Quiz 3 | Dec 14–18 (TBA) | 5% | ? | **yes** | not started | Download week 8 slides |
| Exam | 2027-01-10 09:00 | 40% | ? | **yes** | not started | Find past exams |

Blocked / waiting on: TA reply about dataset
Notes: team of 4
"""


def test_statusfile(tmp_path):
    p = tmp_path / "Academic" / "ML201.md"
    p.parent.mkdir()
    p.write_text(SAMPLE, encoding="utf-8")
    rep = statusfile.parse(p)
    assert rep.area.startswith("ML201")
    assert len(rep.rows) == 4 and len(rep.open_rows) == 3
    assert rep.earliest_due() == date(2026, 12, 5)
    nn = dict(rep.now_next())
    assert nn["Now"].startswith("Final report")
    assert nn["Next"] == "Open Overleaf and list missing sections"
    assert nn["Blocked"] == "TA reply about dataset"
    found = statusfile.scan(tmp_path)
    assert [(d.id, d.name) for d in found] == [("academic-ml201", "ML201")]


def test_config_sync_and_views(tmp_path):
    (tmp_path / "status" / "Academic").mkdir(parents=True)
    (tmp_path / "status" / "Academic" / "ML201.md").write_text(SAMPLE, encoding="utf-8")
    cfg_path = tmp_path / "projects.json"
    cfg_path.write_text(json.dumps({"settings": {"status_root": str(tmp_path / "status")}, "projects": [
        {"id": "surg", "name": "Thesis", "folders": [str(tmp_path / "dev" / "surg")],
         "deadline": "2026-12-03", "importance": 3},
    ]}))
    cfg = Config(cfg_path)
    assert cfg.sync_status_folder() == 1 and cfg.sync_status_folder() == 0
    cs = cfg.get("academic-ml201")
    assert cs and not cs.tracked
    cs.tracked = True
    cs.folders = [str(tmp_path / "docs" / "ML201")]
    cfg.save()
    cfg = Config(cfg_path)

    sdir = tmp_path / "sessions"
    sdir.mkdir()

    def sess(sid, cwd, state, at):
        (sdir / f"{sid}.json").write_text(json.dumps(
            {"session_id": sid, "cwd": cwd, "state": state, "state_at": at, "started_at": at}))

    sess("s1", str(tmp_path / "dev" / "surg" / "src"), "working", 10)
    sess("s2", str(tmp_path / "dev" / "surg"), "waiting", 20)
    sess("s3", str(tmp_path / "docs" / "ML201"), "done", 30)
    sess("s4", str(tmp_path / "elsewhere"), "working", 40)
    sess("s5", str(tmp_path / "dev" / "surgery-other"), "working", 50)   # prefix, not inside

    acks: dict = {}
    views, other = model.build_views(cfg, model.load_sessions(sdir), lambda s: acks.get(s, 0),
                                     model.ReportCache(), TODAY)
    by = {v.project.id: v for v in views}
    assert [v.project.id for v in views] == ["surg", "academic-ml201"]   # HIGH before MED
    assert by["surg"].urgency == "HIGH" and by["surg"].status == "waiting"
    assert by["surg"].working_count == 1 and by["surg"].badge_session.id == "s2"
    assert by["academic-ml201"].deadline == date(2026, 12, 5)
    assert by["academic-ml201"].deadline_source == "status" and by["academic-ml201"].urgency == "MED"
    assert by["academic-ml201"].status == "done"
    assert {s.id for s in other} == {"s4", "s5"}

    acks["s2"] = 25   # opened after it started waiting -> badge clears, working dot remains
    acks["s3"] = 31
    views, _ = model.build_views(cfg, model.load_sessions(sdir), lambda s: acks.get(s, 0),
                                 model.ReportCache(), TODAY)
    by = {v.project.id: v for v in views}
    assert by["surg"].status == "working" and by["surg"].badge_session is None
    assert by["academic-ml201"].status == "idle"

    sess("s3", str(tmp_path / "docs" / "ML201"), "done", 40)  # new event after the ack -> back
    views, _ = model.build_views(cfg, model.load_sessions(sdir), lambda s: acks.get(s, 0),
                                 model.ReportCache(), TODAY)
    assert {v.project.id: v for v in views}["academic-ml201"].status == "done"

    cfg.remove("academic-ml201")
    assert cfg.sync_status_folder() == 0          # removed stays removed

    cfg.settings["status_root"] = None            # status folder is opt-in
    assert cfg.status_root is None and cfg.sync_status_folder() == 0


def test_reap_dead(tmp_path):
    alive_f, dead_f, nopid_f = tmp_path / "a.json", tmp_path / "d.json", tmp_path / "n.json"
    me = __import__("psutil").Process()
    alive_f.write_text(json.dumps({"session_id": "a", "pid": me.pid, "pid_create_time": me.create_time()}))
    dead_f.write_text(json.dumps({"session_id": "d", "pid": me.pid, "pid_create_time": 1.0}))  # reused PID
    nopid_f.write_text(json.dumps({"session_id": "n", "last_event_at": time.time()}))
    alive, dead = model.reap_dead(model.load_sessions(tmp_path))
    assert {s.id for s in alive} == {"a", "n"} and [s.id for s in dead] == ["d"]
    assert not dead_f.exists() and alive_f.exists()


def test_panel_state_acks(tmp_path):
    ps = PanelState(tmp_path / "panel.json")
    ps.ack("x")
    assert PanelState(tmp_path / "panel.json").ack_time("x") > 0
    ps.prune_acks(set())
    assert ps.ack_time("x") == 0


def test_project_from_dict_tolerant():
    p = Project.from_dict({"name": "Foo Bar", "importance": "9", "folders": ["", "C:/x"]})
    assert p.id == "foo-bar" and p.importance == 3 and p.folders == ["C:/x"]
    assert p.urgency is None
    assert Project.from_dict({"name": "a", "urgency": "done"}).urgency == "DONE"
    assert Project.from_dict({"name": "a", "urgency": "urgent!"}).urgency is None


def _views(cfg):
    return model.build_views(cfg, [], lambda s: 0, model.ReportCache(), TODAY)[0]


def test_urgency_override_and_manual_order(tmp_path):
    cfg = Config(tmp_path / "projects.json")
    cfg.projects = [Project(id="late", name="Late", deadline="2026-11-30", importance=3),   # 2d overdue
                    Project(id="soon", name="Soon", deadline="2026-12-07"),
                    Project(id="hidden", name="Hidden", tracked=False),
                    Project(id="free", name="Free")]
    by = {v.project.id: v for v in _views(cfg)}
    assert by["late"].urgency == "HIGH" and "overdue" in by["late"].deadline_text
    assert [v.project.id for v in _views(cfg)] == ["late", "soon", "free"]

    cfg.get("late").urgency = "DONE"                    # handed in: no more "overdue", sorts last
    v = {v.project.id: v for v in _views(cfg)}["late"]
    assert v.urgency == "DONE" and v.urgency_set and v.deadline_text == "✓ done"
    assert [v.project.id for v in _views(cfg)] == ["soon", "free", "late"]
    cfg.get("late").urgency = "LOW"
    assert "overdue" not in {v.project.id: v for v in _views(cfg)}["late"].deadline_text

    cfg.reorder(["free", "late", "soon"])               # dragged: manual order wins over urgency
    assert cfg.settings["order"] == "manual"
    assert [v.project.id for v in _views(cfg)] == ["free", "late", "soon"]
    assert [p.id for p in cfg.projects] == ["free", "late", "hidden", "soon"]   # untracked keeps its slot
    cfg.save()
    assert [v.project.id for v in _views(Config(cfg.path))] == ["free", "late", "soon"]
    cfg.settings["order"] = "urgency"                   # late is LOW by hand now, dated before free
    assert [v.project.id for v in _views(cfg)] == ["soon", "late", "free"]


def test_int_setting_clamps(tmp_path):
    cfg = Config(tmp_path / "projects.json")
    assert cfg.int_setting("mini_opacity", 10, 100) == 50 and cfg.int_setting("mini_rows", 0, 50) == 0
    cfg.settings["mini_opacity"] = 0
    cfg.settings["mini_rows"] = "x"
    assert cfg.int_setting("mini_opacity", 10, 100) == 10 and cfg.int_setting("mini_rows", 0, 50) == 0


def test_install_hooks_merge_and_uninstall(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import install_hooks as ih
    existing = {"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python other_hook.py"}]}]}}
    cmd = ih.hook_command(Path("C:\\dev\\tools\\agent-panel\\.venv\\Scripts\\python.exe"))
    assert "\\" not in cmd
    s = ih.apply(json.loads(json.dumps(existing)), cmd)
    s = ih.apply(s, cmd)                                   # idempotent
    assert len(s["hooks"]["Stop"]) == 2 and s["model"] == "opus"
    assert all(len(s["hooks"][e]) >= 1 for e in ih.EVENTS)
    assert s["hooks"]["PostToolUse"][0]["matcher"] == "*"
    assert ih.apply(s, None) == existing                   # uninstall restores the original


# ------------------------------------------------------------------ v0.2: sources, auto-fill

def test_hook_source_title_and_ignore(tmp_path):
    t = report.transition
    env = {"CLAUDE_CODE_ENTRYPOINT": "claude-desktop", "CLAUDE_CODE_HOST_SESSION_ID": "local_x"}
    s = t({}, "UserPromptSubmit", {"session_id": "a", "prompt": "<pasted_content id=\"1\">\n\n  fix the   login bug\nmore"}, 1, env)
    assert s["source"] == "app" and s["host_session_id"] == "local_x" and s["title"] == "fix the login bug"
    s = t(s, "UserPromptSubmit", {"session_id": "a", "prompt": "second prompt"}, 2, {"CLAUDE_CODE_ENTRYPOINT": "cli"})
    assert s["title"] == "fix the login bug" and s["source"] == "terminal"
    assert report.source_from_env({}) is None
    assert report.source_from_env({"CLAUDE_CODE_ENTRYPOINT": "something-new"}) == "something-new"
    wt = "<system-reminder>\nYou are operating in a git worktree.\nWorktree path: C:\\x\n</system-reminder>\n\nadd a frontend"
    assert report.prompt_title(wt) == "add a frontend"
    # the panel's own ask-Claude runs are skipped entirely
    env2 = {**os.environ, "AGENT_PANEL_HOME": str(tmp_path), "AGENT_PANEL_IGNORE": "1"}
    run_hook(env2, {"session_id": "z", "cwd": "/p", "hook_event_name": "UserPromptSubmit"})
    assert not (tmp_path / "state" / "sessions" / "z.json").exists()


def test_state_root_outside_appdata(monkeypatch):
    # MSIX apps (the Claude desktop app) get AppData writes redirected; keep state out of it
    monkeypatch.delenv("AGENT_PANEL_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", "C:/Users/x/AppData/Local")
    root = paths.state_root()
    assert "AppData" not in str(root) and root.name == ".agent-panel"


def test_session_reads_new_fields(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"session_id": "s", "source": "app", "title": "hi"}))
    s = model.Session.load(f)
    assert s.source_label == "app" and s.title == "hi"
    f.write_text(json.dumps({"session_id": "s"}))
    assert model.Session.load(f).source_label == "claude"


def test_project_root_and_status_match(tmp_path):
    from agent_panel import autofill
    repo = tmp_path / "Fall" / "CS301" / "Project_CS301" / "team3"
    wt = repo / ".claude" / "worktrees" / "fix-abc" / "src"
    wt.mkdir(parents=True)
    (repo / ".git").mkdir()
    assert autofill.project_root(str(wt)) == str(repo)
    assert autofill.project_root(str(repo / "sub")) == str(repo)
    st = [Path("/s/Academic/CS301.md"), Path("/s/Academic/CS101.md"), Path("/s/X/ab.md")]
    f, idx = autofill.match_status(str(repo), st)
    assert f.stem == "CS301" and Path(*repo.parts[:idx + 1]).name == "CS301"   # exact part beats 'contains'
    assert autofill.match_status(str(tmp_path / "other"), st) == (None, -1)


def test_suggest_attaches_to_existing_status_project(tmp_path, monkeypatch):
    from agent_panel import autofill
    monkeypatch.setattr(autofill, "claude_history", lambda *a, **k: [])
    status = tmp_path / "status" / "Academic"
    status.mkdir(parents=True)
    (status / "ML201.md").write_text(SAMPLE + "\nchat: https://claude.ai/chat/abc-123.\n", encoding="utf-8")
    code = tmp_path / "courses" / "ML201" / "hw-repo"
    code.mkdir(parents=True)
    (code / ".git").mkdir()
    (code / "README.md").write_text("see https://claude.ai/project/p1", encoding="utf-8")
    cfg_path = tmp_path / "projects.json"
    cfg_path.write_text(json.dumps({"settings": {"status_root": str(tmp_path / "status")}}))
    cfg = Config(cfg_path)
    cfg.sync_status_folder()
    s = autofill.suggest(str(code / "src"), cfg)
    assert s.existing_id == "academic-ml201" and s.name == "ML201"
    assert s.folders == [str(tmp_path / "courses" / "ML201"), str(code)]
    assert s.chat_links == ["https://claude.ai/chat/abc-123", "https://claude.ai/project/p1"]
    p = cfg.get("academic-ml201")
    autofill.apply(p, s)
    assert p.folders == s.folders and "https://claude.ai/chat/abc-123" in p.chat_links
    assert autofill.apply(p, s) == []                          # idempotent
    # a folder nobody owns -> plain new-project suggestion named after the repo
    other = tmp_path / "dev" / "my-tool"
    other.mkdir(parents=True)
    s2 = autofill.suggest(str(other), cfg)
    assert s2.existing_id is None and s2.name == "my-tool" and s2.folders == [str(other)]


@pytest.mark.skipif(os.name != "nt", reason="decodes Windows drive paths")
def test_decode_project_dir(tmp_path):
    from agent_panel import autofill
    target = tmp_path / "Résumé" / "01_Academic" / "my project.v2"
    target.mkdir(parents=True)
    name = re.sub(r"[^A-Za-z0-9]", "-", str(target))
    assert autofill.decode_project_dir(name).lower() == str(target).lower()
    assert autofill.decode_project_dir(name + "-gone") is None


def test_parse_claude_reply():
    from agent_panel import autofill
    out = json.dumps({"type": "result", "result": 'Sure:\n```json\n{"name": "Thesis", "deadline": "2026-12-20", '
                                                  '"importance": 3, "summary": "RAG over surgical papers"}\n```'})
    assert autofill.parse_claude_reply(out) == {"name": "Thesis", "deadline": "2026-12-20",
                                                "importance": 3, "summary": "RAG over surgical papers"}
    assert autofill.parse_claude_reply('{"result": "{\\"deadline\\": \\"soon\\", \\"importance\\": 7}"}') == {}
    assert autofill.parse_claude_reply("garbage") == {}


def test_parse_link():
    from agent_panel.widgets import parse_link
    assert parse_link("planning chat https://claude.ai/chat/x") == ("planning chat", "https://claude.ai/chat/x")
    assert parse_link("https://claude.ai/chat/x") == ("", "https://claude.ai/chat/x")
