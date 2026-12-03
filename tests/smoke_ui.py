"""Offscreen UI smoke test: builds the panel from fake data and saves screenshots.

    QT_QPA_PLATFORM=offscreen python tests/smoke_ui.py <out_dir>
"""
import json
import os
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

out = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
out.mkdir(parents=True, exist_ok=True)
tmp = Path(tempfile.mkdtemp())
os.environ["AGENT_PANEL_HOME"] = str(tmp / "home")
os.environ["AGENT_PANEL_CONFIG"] = str(tmp / "projects.json")

from test_core import SAMPLE  # noqa: E402

status = tmp / "status"
(status / "Academic").mkdir(parents=True)
(status / "GradProject").mkdir()
(status / "Career").mkdir()
(status / "Academic" / "ML201.md").write_text(SAMPLE.replace("2026-12-05", (date.today() + timedelta(days=4)).isoformat()), encoding="utf-8")
(status / "GradProject" / "Thesis.md").write_text(SAMPLE, encoding="utf-8")
(status / "Career" / "job-search.md").write_text("---\narea: Job search\n---\n", encoding="utf-8")
for d in ("dev/surg", "docs/surg", "docs/ml201", "dev/apply"):
    (tmp / d).mkdir(parents=True)

today = date.today()
(tmp / "projects.json").write_text(json.dumps({"settings": {"status_root": str(status)}, "projects": [
    {"id": "surg", "name": "Thesis", "status_file": str(status / "GradProject" / "Thesis.md"),
     "folders": [str(tmp / "dev/surg"), str(tmp / "docs/surg")], "deadline": (today + timedelta(days=1)).isoformat(),
     "importance": 3, "chat_links": ["https://claude.ai/project/0198abc-thesis", "https://github.com/example/thesis"]},
    {"id": "academic-ml201", "name": "ML201", "status_file": str(status / "Academic" / "ML201.md"),
     "folders": [str(tmp / "docs/ml201")], "deadline": None, "importance": 2},
    {"id": "apply", "name": "ApplyPilot", "folders": [str(tmp / "dev/apply")], "deadline": None, "importance": 1},
]}), encoding="utf-8")

sdir = tmp / "home" / "state" / "sessions"
sdir.mkdir(parents=True)
now = time.time()


def sess(sid, cwd, state, ago, msg=None, **extra):
    (sdir / f"{sid}.json").write_text(json.dumps({**extra,
        "session_id": sid, "cwd": str(cwd), "state": state, "state_at": now - ago, "message": msg,
        "started_at": now - ago - 600, "last_event_at": now - ago, "last_event": "PostToolUse",
        "pid": os.getpid(), "pid_create_time": __import__("psutil").Process().create_time()}))


sess("s-surg-1", tmp / "dev/surg/src", "working", 5, source="terminal", title="add the PubMed retriever")
sess("s-surg-2", tmp / "dev/surg", "waiting", 20, "Claude needs your permission to use Bash")
sess("s-ml201", tmp / "docs/ml201", "done", 60)
(tmp / "elsewhere" / "side-tool").mkdir(parents=True)
sess("s-misc", tmp / "elsewhere" / "side-tool", "working", 3, source="app", title="why does the build fail on CI")

from PySide6.QtWidgets import QApplication  # noqa: E402

from agent_panel import app as app_mod  # noqa: E402
from agent_panel.widgets import STYLESHEET, mono_font  # noqa: E402

app = QApplication([])
app.setFont(mono_font())
app.setStyleSheet(STYLESHEET)
ctrl = app_mod.Controller(app)
ctrl.set_mode("normal")
ctrl.toggle_expanded("surg")
ctrl.toggle_expanded("__other__")
ctrl.normal.resize(460, 860)
for _ in range(10):
    app.processEvents()
ctrl.normal.grab().save(str(out / "normal.png"))

ids = [v.project.id for v in ctrl.views]
print("order:", ids)
print("statuses:", {v.project.id: (v.urgency, v.status, v.working_count) for v in ctrl.views})
cfg_ids = [p.id for p in ctrl.cfg.projects]
print("config projects (career auto-added untracked):", cfg_ids)

# badge clears on open (no real window on linux -> resume path not taken since alive)
surg = next(v for v in ctrl.views if v.project.id == "surg")
ctrl.open_session(surg.badge_session)
surg = next(v for v in ctrl.views if v.project.id == "surg")
print("after open:", surg.status, surg.badge_session)
assert surg.status == "working"

ctrl.set_mode("mini")
for _ in range(10):
    app.processEvents()
ctrl.mini.grab().save(str(out / "mini.png"))
print("mini geometry:", ctrl.mini.geometry())

# closed session -> recent list
(sdir / "s-ml201.json").unlink()
ctrl.refresh()
print("recent:", [r["id"] for r in ctrl.pstate.data["recent"]])
assert ctrl.recent_for(ctrl.cfg.get("academic-ml201"))

from agent_panel.dialogs import ManageDialog, ProjectEditor  # noqa: E402
d = ManageDialog(ctrl)
d.show()
for _ in range(5):
    app.processEvents()
d.grab().save(str(out / "manage.png"))
e = ProjectEditor(ctrl.cfg, ctrl.cfg.get("surg"))
e.show()
for _ in range(5):
    app.processEvents()
e.grab().save(str(out / "editor.png"))

# folder-first add: picking a folder named like a status report fills name + status file
(tmp / "courses" / "ML201" / "hw").mkdir(parents=True)
e2 = ProjectEditor(ctrl.cfg, None, folder=str(tmp / "courses" / "ML201" / "hw"))
e2.show()
for _ in range(5):
    app.processEvents()
e2.grab().save(str(out / "add_from_folder.png"))
print("autofilled name:", e2.form.name.text(), "| status:", e2.form.status_file.text())
print("note:", e2.form.note.text())
assert e2.form.name.text() == "ML201"

# attach an unmatched agent's folder to a project
ctrl.attach_folder("apply", str(tmp / "elsewhere" / "side-tool"))
assert not any(v.project.id == "__other__" for v in ctrl.views)
print("after attach:", [(v.project.id, len(v.sessions)) for v in ctrl.views])
ctrl.save_state()
print("ok", out)

# ---------------------------------------------------------------- dialogs, operated (not just drawn)
from PySide6.QtCore import Qt  # noqa: E402
from agent_panel import autofill  # noqa: E402
from agent_panel.dialogs import DiscoverDialog  # noqa: E402


def row_of(dlg, pid):
    return next(i for i in range(dlg.list.count()) if dlg.list.item(i).data(Qt.UserRole) == pid)


m = ManageDialog(ctrl, select="surg")
m.show()
app.processEvents()
assert m.current == "surg"
m.form.links.setPlainText("planning https://claude.ai/chat/new-one")       # textChanged -> dirty
assert m.dirty
m.list.setCurrentRow(row_of(m, "apply"))                                    # switching saves
assert m.current == "apply" and ctrl.cfg.get("surg").chat_links == ["planning https://claude.ai/chat/new-one"]
Config_saved = json.loads((tmp / "projects.json").read_text(encoding="utf-8"))
assert any(p["id"] == "surg" and p["chat_links"] == ["planning https://claude.ai/chat/new-one"]
           for p in Config_saved["projects"])

# revert drops an unsaved change
m.form.importance.setCurrentIndex(2)
assert m.dirty and m.revert_btn.isEnabled()
m.revert_btn.click()
assert not m.dirty and m.form.importance.currentIndex() == ctrl.cfg.get("apply").importance - 1

# a filter that matches nothing must not lose a pending edit
m.form.links.setPlainText("https://claude.ai/chat/kept")
m.search.setText("zzz-no-match")
assert ctrl.cfg.get("apply").chat_links == ["https://claude.ai/chat/kept"] and not m.form.isVisible()
m.search.setText("")

# untick -> untracked, gone from the panel
m.list.item(row_of(m, "apply")).setCheckState(Qt.Unchecked)
assert not ctrl.cfg.get("apply").tracked and "apply" not in [v.project.id for v in ctrl.views]
ctrl.cfg.get("apply").tracked = True
m.done(0)

# discover: one folder joins an existing project (status-file name), one becomes a new project
cs_extra = tmp / "courses2" / "ML201" / "slides"
new_tool = tmp / "dev" / "brand-new-tool"
cs_extra.mkdir(parents=True)
new_tool.mkdir(parents=True)
autofill.claude_history = lambda *a, **k: [(str(cs_extra), time.time()), (str(new_tool), time.time() - 5)]
autofill._is_noise = lambda p: False      # test folders live in %TEMP%, which discover skips
dd = DiscoverDialog(ctrl)
assert dd.list.count() == 2, dd.list.count()
for i in range(dd.list.count()):
    dd.list.item(i).setCheckState(Qt.Checked)
dd._accept()
cs = ctrl.cfg.get("academic-ml201")
assert any(autofill.is_inside(str(cs_extra), f) for f in cs.folders), cs.folders
newp = next(p for p in ctrl.cfg.projects if p.name == "brand-new-tool")
assert newp.tracked and newp.folders == [str(new_tool)]
assert sorted(dd.added) == sorted(["academic-ml201", newp.id])
print("dialogs operated ok; discover added:", dd.added)

# ---------------------------------------------------------------- settings, urgency, reorder, mini limits
from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from agent_panel.dialogs import SettingsDialog  # noqa: E402

ctrl.set_mode("normal")
def urgency_action(label):
    um = next(a.menu() for a in ctrl.normal.cards["surg"].menu().actions() if a.text() == "Urgency")
    return next(a for a in um.actions() if a.text().startswith(label))


urgency_action("done").trigger()                       # the real right-click menu action
assert ctrl.cfg.get("surg").urgency == "DONE"
assert next(v for v in ctrl.views if v.project.id == "surg").deadline_text == "✓ done"
assert json.loads((tmp / "projects.json").read_text(encoding="utf-8"))["projects"][0]["urgency"] == "DONE"
urgency_action("auto").trigger()
assert ctrl.cfg.get("surg").urgency is None


def mouse(widget, kind, gpos, buttons):
    local = widget.mapFromGlobal(gpos)
    btn = Qt.LeftButton if kind != QMouseEvent.MouseMove else Qt.NoButton
    app.sendEvent(widget, QMouseEvent(kind, QPointF(local), QPointF(gpos), btn, buttons, Qt.NoModifier))


for _ in range(5):
    app.processEvents()
before = [pid for pid in ctrl.normal._order if pid != "__other__"]
first, last = ctrl.normal.cards[before[0]], ctrl.normal.cards[before[-1]]
start = first.mapToGlobal(first.rect().center())
end = last.mapToGlobal(last.rect().bottomLeft()) + __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(20, -2)
mouse(first.name, QMouseEvent.MouseButtonPress, start, Qt.LeftButton)   # press on the name label
mouse(first, QMouseEvent.MouseButtonPress, start, Qt.LeftButton)
mouse(first, QMouseEvent.MouseMove, start + __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, 30), Qt.LeftButton)
mouse(first, QMouseEvent.MouseMove, end, Qt.LeftButton)
assert ctrl.normal.drop_line.isVisible()
ctrl.normal.grab().save(str(out / "dragging.png"))
mouse(first, QMouseEvent.MouseButtonRelease, end, Qt.NoButton)
after = [pid for pid in ctrl.normal._order if pid != "__other__"]
print("drag:", before, "->", after)
assert after == before[1:] + before[:1] and ctrl.cfg.settings["order"] == "manual"

sd = SettingsDialog(ctrl)
sd.show()
for _ in range(5):
    app.processEvents()
sd.grab().save(str(out / "settings.png"))
sd.form.rows.setValue(1)
sd.form.opacity.setValue(30)
assert ctrl.cfg.settings["mini_rows"] == 1 and ctrl.cfg.settings["mini_opacity"] == 30
assert json.loads((tmp / "projects.json").read_text(encoding="utf-8"))["settings"]["mini_rows"] == 1
sd.form.order.setCurrentIndex(0)
assert ctrl.cfg.settings["order"] == "urgency"
sd.done(0)

ctrl.set_mode("mini")
for _ in range(10):
    app.processEvents()
assert len(ctrl.mini._order) == 1 and ctrl.mini.more.isVisible()
print("mini more:", ctrl.mini.more.text())
ctrl.mini.grab().save(str(out / "mini_limited.png"))
ctrl.mini.handle.grab().save(str(out / "mini_handle.png"))
assert ctrl.mini.handle.isVisible() and ctrl.mini.handle.y() + ctrl.mini.handle.height() == ctrl.mini.y()
print("settings/reorder/mini ok")
