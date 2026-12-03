"""Controller, tray, single-instance guard and entry point."""
from __future__ import annotations

import getpass
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from . import autofill, model, paths, statusfile, winutil
from .config import Config, PanelState, Project
from .dialogs import ManageDialog, ProjectEditor, SettingsDialog
from .widgets import STYLESHEET, mono_font
from .windows import MiniWindow, NormalWindow

REFRESH_MS = 1000       # state files -> UI (acceptance: visible within 2 s)
LIVENESS_MS = 5000      # dead processes -> removed (acceptance: within 10 s)
RECENT_KEEP = 30
RECENT_DAYS = 14


def make_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#000"))
    p.setPen(QColor("#3a3a3a"))
    p.drawRoundedRect(QRectF(2, 2, 60, 60), 10, 10)
    p.setPen(Qt.NoPen)
    for i, c in enumerate(("#ff4d4d", "#ffd23f", "#4a4a4a")):
        p.setBrush(QColor(c))
        p.drawRect(QRectF(12, 14 + i * 13, 5, 9))
        p.setBrush(QColor("#c8c8c8"))
        p.drawRect(QRectF(21, 17 + i * 13, 22, 3))
    p.setBrush(QColor("#3dff6e"))
    p.drawEllipse(QRectF(46, 13, 9, 9))
    p.end()
    return QIcon(pm)


class Controller(QObject):
    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        self.cfg = Config()
        if self.cfg.sync_status_folder() or not self.cfg.path.exists():
            self.cfg.save()
        self.pstate = PanelState()
        self.reports = model.ReportCache()
        self.sessions: list[model.Session] = []
        self.views: list[model.ProjectView] = []
        self._known_ids: set[str] | None = None
        self._notified: dict[str, tuple[str, float]] = {}
        self._first_refresh = True
        self._last_alert: model.Session | None = None

        self.icon = make_icon()
        app.setWindowIcon(self.icon)
        self.normal = NormalWindow(self)
        self.normal.setWindowIcon(self.icon)
        self.normal.restore_geometry(self.pstate.data.get("normal_geometry"))
        self.mini = MiniWindow(self)
        self.mini.set_anchor(self.pstate.data.get("mini"))
        self._setup_tray()

        self.refresh()
        self.t_refresh = QTimer(self, interval=REFRESH_MS, timeout=self.refresh)
        self.t_live = QTimer(self, interval=LIVENESS_MS, timeout=self.check_liveness)
        self.t_refresh.start()
        self.t_live.start()
        QTimer.singleShot(300, self.check_liveness)
        self.set_mode(self.pstate.data.get("mode", "normal"), save=False)

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        sessions = model.load_sessions(paths.sessions_dir())
        ids = {s.id for s in sessions}
        if self._known_ids is not None:
            prev = [s for s in self.sessions if s.id not in ids]
            # A file that still exists but failed to read was caught mid-write: keep the old copy.
            flicker = [s for s in prev if s.path.exists()]
            sessions += flicker
            ids |= {s.id for s in flicker}
            gone = [s for s in prev if not s.path.exists()]
            if gone:
                self._remember_closed(gone)
        self._known_ids = ids
        self.sessions = sessions
        recent = self.pstate.data.get("recent", [])
        if any(r["id"] in ids for r in recent):   # resumed -> live again
            self.pstate.data["recent"] = [r for r in recent if r["id"] not in ids]

        views, other = model.build_views(self.cfg, sessions, self.pstate.ack_time, self.reports)
        ov = model.other_view(other, self.pstate.ack_time)
        self.views = views + ([ov] if ov else [])
        self._notify(sessions)
        self.normal.update_views(self.views)
        self.mini.update_views(self.views)

    def check_liveness(self) -> None:
        _, dead = model.reap_dead(model.load_sessions(paths.sessions_dir()))
        if dead:
            self.refresh()
        self.pstate.prune_acks({s.id for s in self.sessions})

    def _remember_closed(self, sessions: list[model.Session]) -> None:
        now = time.time()
        recent = [r for r in self.pstate.data.get("recent", []) if now - r.get("ended_at", 0) < RECENT_DAYS * 86400]
        for s in sessions:
            if s.cwd:
                recent.insert(0, {"id": s.id, "cwd": s.cwd, "started_at": s.started_at, "ended_at": now})
        self.pstate.data["recent"] = recent[:RECENT_KEEP]
        self.save_state()

    def recent_for(self, project: Project) -> list[dict]:
        if project.id == model.OTHER_ID:
            return []
        return [r for r in self.pstate.data.get("recent", [])
                if model.match_project(r.get("cwd", ""), [project])]

    # ------------------------------------------------------------------ notifications
    def _notify(self, sessions: list[model.Session]) -> None:
        for s in sessions:
            if s.state not in model.BADGE_STATES or self.pstate.ack_time(s.id) >= s.state_at:
                continue
            key = (s.state, s.state_at)
            if self._notified.get(s.id) == key:
                continue
            self._notified[s.id] = key
            if not self._first_refresh:   # don't replay old badges on startup
                self._alert(s)
        self._first_refresh = False

    def _alert(self, s: model.Session) -> None:
        setting = "notify_waiting" if s.state == "waiting" else "notify_done"
        if not self.cfg.settings.get(setting):
            return
        proj = model.match_project(s.cwd, [p for p in self.cfg.projects if p.tracked])
        name = proj.name if proj else (s.cwd.rstrip("\\/").split("\\")[-1].split("/")[-1] or "agent")
        title = f"{name}: needs you" if s.state == "waiting" else f"{name}: done, check the result"
        body = s.message or s.cwd
        self._last_alert = s
        if self.tray and self.tray.isVisible():
            icon = QSystemTrayIcon.Warning if s.state == "waiting" else QSystemTrayIcon.Information
            self.tray.showMessage(title, body, icon, 8000)
        if self.cfg.settings.get("sound"):
            winutil.play_alert()

    def _setup_tray(self) -> None:
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.icon, self)
        self.tray.setToolTip("agent-panel")
        menu = QMenu()
        menu.addAction("Normal mode", lambda: self.set_mode("normal"))
        menu.addAction("Mini mode", lambda: self.set_mode("mini"))
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self._tray_menu = menu
        self.tray.activated.connect(lambda r: self.raise_current() if r == QSystemTrayIcon.Trigger else None)
        self.tray.messageClicked.connect(self._alert_clicked)
        self.tray.show()

    def _alert_clicked(self) -> None:
        s = self._last_alert
        if s and any(x.id == s.id for x in self.sessions):
            self.open_session(next(x for x in self.sessions if x.id == s.id))

    # ------------------------------------------------------------------ actions
    def open_session(self, s: model.Session) -> None:
        """[Open]: focus the live terminal, else resume the session in a new one."""
        self.pstate.ack(s.id)          # the badge clears as soon as you open it
        self.refresh()
        alive = winutil.process_alive(s.pid, s.pid_create_time)
        hwnd = s.hwnd if winutil.window_exists(s.hwnd) else None
        if alive and not hwnd and s.pid:
            hwnd = winutil.window_for_pid(int(s.pid))
        if alive is not False and hwnd:
            if not winutil.focus_window(hwnd):
                self.flash("That window is busy or Windows kept it behind; its taskbar button is flashing.")
            elif s.source in ("app", "vscode"):
                where = "Claude app" if s.source == "app" else "VS Code"
                what = f"“{s.title}”" if s.title else os.path.basename(s.cwd.rstrip("\\/"))
                self.flash(f"Opened the {where}; the session is {what} (it can't be selected from outside).")
            return
        if alive:
            self.flash("That agent is running, but its terminal window wasn't found.")
            return
        if alive is None:
            self.flash("No process recorded for this session; not resuming (it may still be running).")
            return
        proj = model.match_project(s.cwd, self.cfg.projects)
        self._resume(s.id, s.cwd, proj)

    def resume_recent(self, r: dict, project: Project) -> None:
        self._resume(r["id"], r["cwd"], project)

    def _resume(self, sid: str, cwd: str, project: Project | None) -> None:
        name = f"agent-panel-{project.id}" if project else "agent-panel"
        try:
            winutil.resume_in_terminal(cwd, sid, name, project.name if project else "claude")
            self.flash(f"Resuming {sid[:8]}… in a new terminal")
        except Exception as e:
            self.flash(f"Couldn't resume: {e}")

    def open_path(self, path: str) -> None:
        try:
            winutil.open_path(path)
        except Exception as e:
            self.flash(f"Couldn't open {path}: {e}")

    def open_url(self, url: str) -> None:
        winutil.open_url(url)

    def flash(self, msg: str) -> None:
        self.normal.flash(msg)
        if self.mini.isVisible() and self.tray:
            self.tray.showMessage("agent-panel", msg, QSystemTrayIcon.Information, 4000)

    # ------------------------------------------------------------------ projects
    def add_project(self) -> None:
        """[+ add project]: pick a folder, everything else is filled in from it."""
        from PySide6.QtWidgets import QFileDialog
        path = QFileDialog.getExistingDirectory(self.normal, "Project folder (code or docs)", str(Path.home()))
        if path:
            self.add_from_folder(os.path.normpath(path), parent=self.normal)

    def add_from_folder(self, folder: str, parent=None, interactive: bool = True) -> str | None:
        """New project from a folder, or add it to the project it obviously belongs to.
        Returns the project id, or None if cancelled."""
        s = autofill.suggest(folder, self.cfg)
        owner = self.cfg.get(s.existing_id) if s.existing_id else None
        if owner and interactive:
            why = "; ".join(n for n in s.notes if not n.startswith("also used")) or "same folder"
            box = QMessageBox(QMessageBox.Question, "Add folder",
                              f"This looks like “{owner.name}” ({why}).\n\nAdd the folder to that project?",
                              QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, parent)
            box.button(QMessageBox.Yes).setText(f"add to {owner.name}")
            box.button(QMessageBox.No).setText("new project")
            ans = box.exec()
            if ans == QMessageBox.Cancel:
                return None
            if ans == QMessageBox.No:
                owner = None
                s.existing_id = None
        if owner:
            autofill.apply(owner, s)
            owner.tracked = True
            self.cfg.save()
            self.refresh()
            self.flash(f"Added {folder} to {owner.name}")
            return owner.id
        if interactive:
            ed = ProjectEditor(self.cfg, None, parent, folder=folder)
            if not ed.exec():
                return None
            p = ed.project
        else:
            p = Project(id=self.cfg.unique_id(statusfile.slugify(s.name)), name=s.name, tracked=True)
            autofill.apply(p, s)
            self.cfg.projects.append(p)
        self.cfg.save()
        self.refresh()
        return p.id

    def attach_folder(self, project_id: str, cwd: str) -> None:
        """An agent outside every project: put its (repo) folder into a project."""
        p = self.cfg.get(project_id)
        if not p:
            return
        root = autofill.project_root(cwd)
        if not any(autofill.is_inside(root, f) for f in p.folders):
            p.folders.append(root)
        p.tracked = True
        self.cfg.save()
        self.refresh()
        self.flash(f"{root} → {p.name}")

    def manage_projects(self, select: str | None = None) -> None:
        ManageDialog(self, self.normal, select=select).exec()
        self.cfg.save()
        self.refresh()

    def open_settings(self) -> None:
        SettingsDialog(self, self.normal).exec()

    def settings_changed(self) -> None:
        """Called by the settings form on every edit: save, then re-apply live."""
        self.cfg.save()
        self.mini.apply_settings()
        self.refresh()

    def reorder(self, ids: list[str]) -> None:
        """Cards were dragged: from now on the panel uses this order instead of urgency."""
        was_manual = self.cfg.settings.get("order") == "manual"
        self.cfg.reorder(ids)
        self.cfg.save()
        self.refresh()
        if not was_manual:
            self.flash("Now using your own order. Settings → order brings back sorting by urgency.")

    def set_urgency(self, project_id: str, value: str | None) -> None:
        p = self.cfg.get(project_id)
        if p:
            p.urgency = value
            self.cfg.save()
            self.refresh()

    def untrack(self, project_id: str) -> None:
        p = self.cfg.get(project_id)
        if p:
            p.tracked = False
            self.cfg.save()
            self.refresh()

    # ------------------------------------------------------------------ modes
    def is_expanded(self, pid: str) -> bool:
        return pid in self.pstate.data["expanded"]

    def toggle_expanded(self, pid: str) -> None:
        exp = self.pstate.data["expanded"]
        exp.remove(pid) if pid in exp else exp.append(pid)
        self.save_state()
        self.refresh()

    def expand_from_mini(self, pid: str) -> None:
        if pid not in self.pstate.data["expanded"]:
            self.pstate.data["expanded"].append(pid)
        self.set_mode("normal")
        self.refresh()
        self.normal.scroll_to(pid)

    def set_mode(self, mode: str, save: bool = True) -> None:
        self.pstate.data["mode"] = "mini" if mode == "mini" else "normal"
        if mode == "mini":
            self.normal.hide()
            self.mini.show()
            self.mini.raise_()
        else:
            self.mini.hide()
            self.normal.show()
            self.normal.raise_()
            self.normal.activateWindow()
        if save:
            self.save_state()

    def raise_current(self) -> None:
        self.set_mode(self.pstate.data.get("mode", "normal"), save=False)

    def save_state(self) -> None:
        self.pstate.data["normal_geometry"] = self.normal.save_geometry()
        self.pstate.data["mini"] = self.mini.anchor()
        try:
            self.pstate.save()
        except OSError:
            pass

    def quit(self) -> None:
        self.save_state()
        if self.tray:
            self.tray.hide()
        self.app.quit()


def _migrate_panel_state() -> None:
    """Carry window positions, acks and recent sessions over from the old %LOCALAPPDATA% home."""
    new = paths.panel_state_path()
    if new.exists() or os.environ.get("AGENT_PANEL_HOME"):
        return
    roots = paths.legacy_state_roots()
    olds = [p for p in (r / "state" / "panel.json" for r in roots) if p.is_file()]
    try:
        if olds:
            newest = max(olds, key=lambda p: p.stat().st_mtime)
            new.write_bytes(newest.read_bytes())
        # Agents already running keep their file; dead ones are reaped within seconds anyway.
        for r in roots:
            for f in (r / "state" / "sessions").glob("*.json"):
                dst = paths.sessions_dir() / f.name
                if not dst.exists() or dst.stat().st_mtime < f.stat().st_mtime:
                    dst.write_bytes(f.read_bytes())
    except OSError:
        pass


def _log_crashes() -> None:
    """The panel runs without a console, so uncaught errors go to <state>\\panel.log."""
    def hook(etype, value, tb):
        try:
            import traceback
            p = paths.state_root() / "panel.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as f:
                f.write(time.strftime("\n%Y-%m-%d %H:%M:%S ") + "".join(traceback.format_exception(etype, value, tb)))
        except Exception:
            pass
        sys.__excepthook__(etype, value, tb)
    sys.excepthook = hook


def _clean_env() -> None:
    """Started from inside a Claude Code session? Then we inherited its CLAUDE_* variables, and
    every terminal we open (Resume) would pass them on and confuse the new session's hooks."""
    for k in list(os.environ):
        if k in ("AGENT_PANEL_ATTACHED", "CLAUDECODE", "CLAUDE_PID") or k.startswith(("CLAUDE_CODE_", "CLAUDE_AGENT_SDK")):
            os.environ.pop(k, None)


def main() -> int:
    _clean_env()
    _log_crashes()
    if sys.platform == "win32":
        try:  # own taskbar identity instead of python.exe's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("agent-panel")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("agent-panel")
    app.setQuitOnLastWindowClosed(False)
    app.setFont(mono_font())
    app.setStyleSheet(STYLESHEET)

    # Single instance: if one is running, ask it to show itself and exit.
    server_name = f"agent-panel-{getpass.getuser()}"
    sock = QLocalSocket()
    sock.connectToServer(server_name)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return 0
    QLocalServer.removeServer(server_name)   # clean up after a crashed instance
    server = QLocalServer()
    if not server.listen(server_name):
        QMessageBox.warning(None, "agent-panel", f"Single-instance lock failed: {server.errorString()}")

    paths.sessions_dir().mkdir(parents=True, exist_ok=True)
    _migrate_panel_state()
    ctrl = Controller(app)

    def on_connection():
        c = server.nextPendingConnection()
        if c:
            c.disconnected.connect(c.deleteLater)
        ctrl.raise_current()

    server.newConnection.connect(on_connection)
    return app.exec()
