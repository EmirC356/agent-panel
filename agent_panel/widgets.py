"""Painted indicators, project cards and mini rows."""
from __future__ import annotations

import math
import os
import re
import time
import weakref
from datetime import datetime
from urllib.parse import urlparse

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from . import model

BG = "#000000"
FG = "#c8c8c8"
DIM = "#6b6b6b"
URGENCY_COLOR = {"HIGH": "#ff4d4d", "MED": "#ffd23f", "LOW": "#4a4a4a", "DONE": "#1f6e3a"}
URGENCY_NAME = {"HIGH": "high", "MED": "medium", "LOW": "low", "DONE": "done"}
AMBER = QColor("#ffb000")
AMBER_DIM = QColor("#4d3500")
CYAN = QColor("#00e5ff")
GREEN = QColor("#3dff6e")
GREEN_DIM = QColor("#0f5a24")
STATE_COLOR = {"waiting": "#ffb000", "done": "#00e5ff", "working": "#3dff6e", "idle": DIM}

MONO = ["Cascadia Mono", "Consolas", "Courier New", "monospace"]

STYLESHEET = f"""
* {{ font-family: "Cascadia Mono", "Consolas", "Courier New", monospace; font-size: 9.5pt; }}
QWidget {{ background: {BG}; color: {FG}; }}
QFrame#card {{ border: 1px solid #1e1e1e; }}
QFrame#card:hover {{ border-color: #333; }}
QToolButton, QPushButton {{ background: #0e0e0e; border: 1px solid #2c2c2c; padding: 1px 7px; color: {FG}; }}
QToolButton:hover, QPushButton:hover {{ border-color: #6b6b6b; color: #ffffff; }}
QToolButton:disabled, QPushButton:disabled {{ color: #3a3a3a; border-color: #1a1a1a; }}
QPushButton#link {{ border: none; background: transparent; text-align: left; color: #7fb4ff; padding: 0 2px; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QLineEdit, QPlainTextEdit, QDateEdit, QComboBox, QListWidget, QTableWidget {{
    background: #0b0b0b; border: 1px solid #2c2c2c; selection-background-color: #1f3a5a; }}
QHeaderView::section {{ background: #111; color: {DIM}; border: 0; border-bottom: 1px solid #2c2c2c; padding: 2px 4px; }}
QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: {BG}; width: 8px; }}
QScrollBar::handle:vertical {{ background: #2a2a2a; min-height: 20px; }}
QScrollBar:horizontal {{ background: {BG}; height: 8px; }}
QScrollBar::handle:horizontal {{ background: #2a2a2a; min-width: 20px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QTabWidget::pane {{ border: 1px solid #1e1e1e; }}
QTabBar::tab {{ background: #0b0b0b; color: {DIM}; border: 1px solid #1e1e1e; padding: 3px 10px; }}
QTabBar::tab:selected {{ color: {FG}; border-bottom-color: {BG}; }}
QListWidget::item {{ padding: 2px 0; }}
QStatusBar {{ color: {DIM}; }}
QToolTip {{ background: #111; color: {FG}; border: 1px solid #333; }}
QCheckBox::indicator, QTableWidget::indicator {{ width: 12px; height: 12px; border: 1px solid #555; background: #0b0b0b; }}
QCheckBox::indicator:checked, QTableWidget::indicator:checked {{ background: #3dff6e; border-color: #3dff6e; }}
"""


def mono_font(size: float = 9.5, bold: bool = False) -> QFont:
    f = QFont()
    f.setFamilies(MONO)
    f.setStyleHint(QFont.Monospace)
    f.setPointSizeF(size)
    f.setBold(bold)
    return f


def hhmm(ts: float, seconds: bool = False) -> str:
    if not ts:
        return "--:--"
    dt = datetime.fromtimestamp(ts)
    fmt = "%H:%M:%S" if seconds else "%H:%M"
    if dt.date() != datetime.now().date():
        fmt = "%b %d " + fmt
    return dt.strftime(fmt)


# ------------------------------------------------------------------ animation

class Pulse(QObject):
    """One timer drives every blinking/pulsing indicator (cheap custom paint, no stylesheets)."""
    _instance: "Pulse | None" = None

    def __init__(self) -> None:
        super().__init__()
        self.widgets: "weakref.WeakSet[QWidget]" = weakref.WeakSet()
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    @classmethod
    def get(cls) -> "Pulse":
        if cls._instance is None:
            cls._instance = Pulse()
        return cls._instance

    def _tick(self) -> None:
        for w in list(self.widgets):
            if getattr(w, "animating", False) and w.isVisible():
                w.update()


class Dot(QWidget):
    """Pulsing green dot while an agent is working."""

    def __init__(self, size: int = 9, parent=None):
        super().__init__(parent)
        self._d = size
        self.setFixedSize(size + 6, size + 6)
        self.animating = False
        Pulse.get().widgets.add(self)

    def set_on(self, on: bool) -> None:
        if on != self.animating:
            self.animating = on
            self.setToolTip("agent working" if on else "")
            self.update()

    def paintEvent(self, _):
        if not self.animating:
            return
        k = (math.sin(time.monotonic() * 2 * math.pi / 1.4) + 1) / 2
        c = QColor(
            int(GREEN_DIM.red() + (GREEN.red() - GREEN_DIM.red()) * k),
            int(GREEN_DIM.green() + (GREEN.green() - GREEN_DIM.green()) * k),
            int(GREEN_DIM.blue() + (GREEN.blue() - GREEN_DIM.blue()) * k),
        )
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        glow = QColor(c)
        glow.setAlpha(int(70 * k))
        p.setBrush(glow)
        p.drawEllipse(QRectF(0, 0, self.width(), self.height()))
        p.setBrush(c)
        o = (self.width() - self._d) / 2
        p.drawEllipse(QRectF(o, o, self._d, self._d))


class Badge(QWidget):
    """Amber blinking (waiting) or cyan (done) badge. Clickable: opens the agent behind it."""
    clicked = Signal()

    def __init__(self, with_text: bool = True, parent=None):
        super().__init__(parent)
        self.with_text = with_text
        self.status: str | None = None
        self.text = ""
        self.animating = False
        self._font = mono_font(8, bold=True)   # painted explicitly: the app stylesheet overrides setFont
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        Pulse.get().widgets.add(self)
        self._resize()

    def set(self, status: str | None, text: str = "", tooltip: str = "") -> None:
        status = status if status in model.BADGE_STATES else None
        if (status, text) != (self.status, self.text):
            self.status, self.text = status, text
            self.animating = status == "waiting"
            self.setCursor(Qt.PointingHandCursor if status else Qt.ArrowCursor)
            self._resize()
            self.update()
        self.setToolTip(tooltip)

    def _resize(self) -> None:
        if not self.status:
            self.setFixedSize(0 if self.with_text else 14, 14)
        elif self.with_text:
            self.setFixedSize(QFontMetrics(self._font).horizontalAdvance(self.text) + 12, 16)
        else:
            self.setFixedSize(14, 14)

    def mousePressEvent(self, e):
        if self.status and e.button() == Qt.LeftButton:
            self.clicked.emit()
            e.accept()
        else:
            super().mousePressEvent(e)

    def paintEvent(self, _):
        if not self.status:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        if self.status == "waiting":
            on = int(time.monotonic() * 2) % 2 == 0
            fill, fg = (AMBER, QColor("#000")) if on else (AMBER_DIM, AMBER)
            p.setPen(AMBER)
        else:
            fill, fg = CYAN, QColor("#000")
            p.setPen(Qt.NoPen)
        p.setBrush(fill)
        if self.with_text:
            p.drawRoundedRect(r, 3, 3)
            p.setFont(self._font)
            p.setPen(fg)
            p.drawText(r, Qt.AlignCenter, self.text)
        else:
            p.drawRoundedRect(QRectF(2, 3, 10, 8), 2, 2)


def _dim(text: str, color: str = DIM) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet(f"color: {color};")
    return lab


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


def parse_link(line: str) -> tuple[str, str]:
    """'planning chat https://claude.ai/chat/x' -> ('planning chat', url). The label is optional."""
    m = re.search(r"https?://\S+", line)
    if not m:
        return "", line.strip()
    return line[:m.start()].strip(" -|:·\t"), m.group(0)


SOURCE_COLOR = {"app": "#c9a0ff", "term": "#7fb4ff", "vscode": "#4fc1ff", "claude": DIM}
SOURCE_NAME = {"app": "Claude desktop app", "term": "terminal", "vscode": "VS Code"}


def link_label(url: str) -> str:
    u = urlparse(url)
    tail = u.path.rstrip("/").split("/")[-1] if u.path.strip("/") else ""
    host = u.netloc.removeprefix("www.")
    s = f"{host}/…/{tail}" if tail else host or url
    return s if len(s) <= 40 else s[:39] + "…"


# ------------------------------------------------------------------ normal-mode card

class ProjectCard(QFrame):
    def __init__(self, ctrl, project_id: str, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.pid = project_id
        self.view: model.ProjectView | None = None
        self._sig = None
        self.setObjectName("card")

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.bar = QFrame()
        self.bar.setFixedWidth(4)
        outer.addWidget(self.bar)
        body = QVBoxLayout()
        body.setContentsMargins(8, 5, 6, 6)
        body.setSpacing(2)
        outer.addLayout(body, 1)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.name = QLabel()
        self.name.setStyleSheet("font-size: 10.5pt; font-weight: bold;")
        self.name.setTextInteractionFlags(Qt.NoTextInteraction)
        self.badge = Badge(with_text=True)
        self.badge.clicked.connect(self._open_badge)
        self.dot = Dot()
        self.expand_btn = QToolButton()
        self.expand_btn.setToolTip("Details")
        self.expand_btn.clicked.connect(lambda: self.ctrl.toggle_expanded(self.pid))
        self.folder_btn = QToolButton()
        self.folder_btn.setText("📁")
        self.folder_btn.clicked.connect(self._open_first_folder)
        row.addWidget(self.name, 1)
        row.addWidget(self.badge)
        row.addWidget(self.dot)
        row.addWidget(self.expand_btn)
        row.addWidget(self.folder_btn)
        body.addLayout(row)

        self.meta = QLabel()
        self.meta.setTextFormat(Qt.RichText)
        self.meta.setTextInteractionFlags(Qt.NoTextInteraction)   # presses reach the card (drag)
        self.meta.setWordWrap(True)
        self._press = None        # drag-to-reorder state
        self._dragging = False
        body.addWidget(self.meta)

        self.details = QWidget()
        self.dl = QVBoxLayout(self.details)
        self.dl.setContentsMargins(0, 6, 0, 0)
        self.dl.setSpacing(3)
        self.details.hide()
        body.addWidget(self.details)

    # ---------------------------------------------------------------- update
    def set_view(self, v: model.ProjectView, expanded: bool, recent: list[dict]) -> None:
        self.view = v
        p = v.project
        other = p.id == model.OTHER_ID
        color = URGENCY_COLOR[v.urgency] if not other else "#222"
        self.bar.setStyleSheet(f"background: {color};")
        self.bar.setToolTip(f"urgency: {URGENCY_NAME[v.urgency]}"
                            + (" (set by hand; right-click to change)" if v.urgency_set else " (from the deadline)"))
        self.name.setText(p.name)
        for w in (self.name, self.bar, self.meta):   # the parts you can grab to reorder
            w.setCursor(Qt.ArrowCursor if other else Qt.OpenHandCursor)

        if other:
            meta = f"<span style='color:{DIM}'>agents outside every tracked folder</span>"
        else:
            dl = v.deadline_text
            if v.deadline_source == "status" and not v.urgency_set:
                dl += " (status file)"
            stars = "★" * p.importance + "☆" * (3 - p.importance)
            tone = {"LOW": DIM, "DONE": "#3dff6e"}.get(v.urgency, color)
            meta = (f"<span style='color:{tone}'>{dl}</span>"
                    f"&nbsp;&nbsp;<span style='color:{DIM}'>{stars}</span>")
        if not other and not p.folders:
            meta += "&nbsp;&nbsp;<span style='color:#c98a00'>no folders · right-click → edit</span>"
        if v.working_count:
            meta += f"&nbsp;&nbsp;<span style='color:#3dff6e'>{v.working_count} working</span>"
        elif v.sessions:
            meta += f"&nbsp;&nbsp;<span style='color:{DIM}'>{len(v.sessions)} agent(s)</span>"
        self.meta.setText(meta)

        tip = ""
        if v.badge_session:
            tip = (v.badge_session.message or "") + "\nClick to open this agent"
        self.badge.set(v.status, v.needs_text, tip.strip())
        self.dot.set_on(v.working_count > 0)

        self.expand_btn.setText("▴" if expanded else "▾")
        existing = [f for f in p.folders if os.path.isdir(f)]
        self.folder_btn.setVisible(not other)
        self.folder_btn.setEnabled(bool(existing))
        self.folder_btn.setToolTip(existing[0] if existing else "No folders set (edit the project)")

        self.details.setVisible(expanded)
        if expanded:
            sig = self._signature(v, recent)
            if sig != self._sig:
                self._sig = sig
                self._build_details(v, recent)
        else:
            self._sig = None

    def _signature(self, v, recent):
        ack = self.ctrl.pstate.ack_time
        return (
            tuple((s.id, s.state, s.shown_state(ack(s.id)), int(s.last_event_at), s.message, s.started_at,
                   s.title, s.source) for s in v.sessions),
            tuple((p.id, p.name, p.tracked) for p in self.ctrl.cfg.projects)
            if v.project.id == model.OTHER_ID else (),
            tuple(r["id"] for r in recent),
            tuple(v.report.now_next()) if v.report else (),
            tuple(v.project.chat_links), tuple(v.project.folders),
            tuple(os.path.isdir(f) for f in v.project.folders),
        )

    def _build_details(self, v: model.ProjectView, recent: list[dict]) -> None:
        _clear(self.dl)
        ack = self.ctrl.pstate.ack_time
        other = v.project.id == model.OTHER_ID
        self.dl.addWidget(_dim("agents"))
        if not v.sessions:
            self.dl.addWidget(_dim("  none running", "#444"))
        for s in v.sessions:
            shown = s.shown_state(ack(s.id))
            row = QHBoxLayout()
            row.setSpacing(6)
            state = s.state.upper() + (" (seen)" if shown != s.state else "")
            src = s.source_label
            lab = QLabel(
                f"<span style='color:{SOURCE_COLOR.get(src, DIM)}'>{src}</span> {hhmm(s.started_at)} "
                f"<span style='color:{STATE_COLOR.get(s.state, FG)}'>{state}</span> "
                f"<span style='color:{DIM}'>last {hhmm(s.last_event_at, True)}</span>")
            lab.setToolTip(f"{SOURCE_NAME.get(src, src)}\n{s.cwd}\nsession {s.id}\nlast event: {s.last_event}")
            lab.setWordWrap(True)
            btn = QPushButton("Open")
            btn.setToolTip("Bring its window to the front"
                           + (" (the Claude app; the session itself is picked there)" if src == "app" else ""))
            btn.clicked.connect(lambda _=False, s=s: self.ctrl.open_session(s))
            row.addWidget(lab, 1)
            if other:
                row.addWidget(self._attach_button(s))
            row.addWidget(btn)
            self.dl.addLayout(row)
            # what it's about: first prompt; for unmatched agents also where it runs
            sub = s.title
            if other or not sub:
                folder = short_path(s.cwd) if s.cwd else ""
                sub = " · ".join(x for x in (folder, s.title) if x)
            if sub:
                t = _dim("   " + sub, "#8a8a8a")
                t.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # clip, don't widen the card
                t.setToolTip(s.cwd)
                self.dl.addWidget(t)
            if s.state == "waiting" and s.message:
                m = _dim("   " + s.message, "#c98a00")
                m.setWordWrap(True)
                m.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # long paths: don't widen
                self.dl.addWidget(m)
        for r in recent[:3]:
            row = QHBoxLayout()
            lab = _dim(f"closed  {hhmm(r.get('started_at', 0))} → {hhmm(r.get('ended_at', 0))}", "#555")
            lab.setToolTip(f"{r.get('cwd')}\nsession {r['id']}")
            btn = QPushButton("Resume")
            btn.clicked.connect(lambda _=False, r=r: self.ctrl.resume_recent(r, self.view.project))
            row.addWidget(lab, 1)
            row.addWidget(btn)
            self.dl.addLayout(row)

        if v.project.chat_links:
            self.dl.addWidget(_dim("chats"))
            for line in v.project.chat_links:
                label, url = parse_link(line)
                b = QPushButton("↗ " + (label or link_label(url)))
                b.setObjectName("link")
                b.setToolTip(url)
                b.setCursor(Qt.PointingHandCursor)
                b.clicked.connect(lambda _=False, u=url: self.ctrl.open_url(u))
                self.dl.addWidget(b)

        if v.report is not None:
            lines = v.report.now_next()
            upd = f" · updated {v.report.updated}" if v.report.updated else ""
            self.dl.addWidget(_dim("status" + upd))
            if not lines:
                self.dl.addWidget(_dim("  no open items", "#444"))
            for key, text in lines:
                color = {"Now": FG, "Next": "#3dff6e", "Blocked": "#ff8a5c"}.get(key, DIM)
                pad = key.ljust(8).replace(" ", "&nbsp;")
                lab = QLabel(f"<span style='color:{DIM}'>{pad}</span>"
                             f"<span style='color:{color}'>{_esc(text)}</span>")
                lab.setWordWrap(True)
                lab.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # long paths: don't widen
                self.dl.addWidget(lab)

        if v.project.folders:
            self.dl.addWidget(_dim("folders"))
            row = QHBoxLayout()
            row.setSpacing(4)
            for f in v.project.folders:
                leaf = os.path.basename(f.rstrip("\\/")) or f
                b = QPushButton("📁 " + (leaf if len(leaf) <= 22 else leaf[:21] + "…"))
                b.setToolTip(f)
                b.setEnabled(os.path.isdir(f))
                b.clicked.connect(lambda _=False, f=f: self.ctrl.open_path(f))
                row.addWidget(b)
            row.addStretch(1)
            self.dl.addLayout(row)

    # ---------------------------------------------------------------- actions
    def _attach_button(self, s: model.Session) -> QToolButton:
        """(other folders) agents: put their folder into a project so they're matched from now on."""
        b = QToolButton()
        b.setText("+")
        b.setToolTip("Add this agent's folder to a project")
        b.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(b)
        m.addAction("New project from this folder…",
                    lambda: self.ctrl.add_from_folder(s.cwd, parent=self.window()))
        m.addSeparator()
        projects = sorted(self.ctrl.cfg.projects, key=lambda p: (not p.tracked, p.name.lower()))
        for p in projects[:30]:
            m.addAction(f"Add to {p.name}" + ("" if p.tracked else "  (untracked)"),
                        lambda pid=p.id: self.ctrl.attach_folder(pid, s.cwd))
        b.setMenu(m)
        return b

    def contextMenuEvent(self, e):
        m = self.menu()
        if m:
            m.exec(e.globalPos())

    def menu(self) -> QMenu | None:
        if not self.view or self.view.project.id == model.OTHER_ID:
            return None
        pid = self.view.project.id
        m = QMenu(self)
        m.addAction("Edit project…", lambda: self.ctrl.manage_projects(select=pid))
        m.addAction("Open folder", self._open_first_folder)
        um = m.addMenu("Urgency")
        current = self.view.project.urgency
        for value, label in ((None, "auto (from the deadline)"), ("HIGH", "high"), ("MED", "medium"),
                             ("LOW", "low"), ("DONE", "done (all finished)")):
            a = um.addAction(label, lambda _=False, v=value: self.ctrl.set_urgency(pid, v))
            a.setCheckable(True)
            a.setChecked(value == current)
        m.addSeparator()
        m.addAction("Hide from panel", lambda: self.ctrl.untrack(pid))
        return m

    def _open_badge(self) -> None:
        if self.view and self.view.badge_session:
            self.ctrl.open_session(self.view.badge_session)

    # drag to reorder: press on the card (not a button), move, release over the new place
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.pid != model.OTHER_ID:
            self._press = e.globalPosition().toPoint()
            self._dragging = False
            e.accept()
        else:
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        start = getattr(self, "_press", None)
        if start is None or not e.buttons() & Qt.LeftButton:
            return super().mouseMoveEvent(e)
        pos = e.globalPosition().toPoint()
        if not self._dragging and (pos - start).manhattanLength() >= QApplication.startDragDistance():
            self._dragging = True
            self.window().begin_drag(self)
        if self._dragging:
            self.window().drag_to(pos)
        e.accept()

    def mouseReleaseEvent(self, e):
        if getattr(self, "_press", None) is not None and e.button() == Qt.LeftButton:
            if self._dragging:
                self.window().end_drag(e.globalPosition().toPoint())
            self._press, self._dragging = None, False
            e.accept()
        else:
            super().mouseReleaseEvent(e)

    def _open_first_folder(self) -> None:
        if self.view:
            for f in self.view.project.folders:
                if os.path.isdir(f):
                    self.ctrl.open_path(f)
                    return


def short_path(f: str) -> str:
    parts = [x for x in re.split(r"[\\/]", f) if x]
    return "\\".join(parts[-2:]) if len(parts) >= 2 else f


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------ mini-mode row

class MiniRow(QWidget):
    NAME_W = 158

    def __init__(self, ctrl, project_id: str, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.pid = project_id
        self.view: model.ProjectView | None = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 1, 4, 1)
        lay.setSpacing(5)
        self.bar = QFrame()
        self.bar.setFixedSize(4, 16)
        self.name = QLabel()
        self.name.setFixedWidth(self.NAME_W)
        self.dot = Dot(8)
        self.badge = Badge(with_text=False)
        self.badge.clicked.connect(self._open_badge)
        lay.addWidget(self.bar)
        lay.addWidget(self.name)
        lay.addStretch(1)
        lay.addWidget(self.dot)
        lay.addWidget(self.badge)

    def set_view(self, v: model.ProjectView) -> None:
        self.view = v
        other = v.project.id == model.OTHER_ID
        self.bar.setStyleSheet(f"background: {'#222' if other else URGENCY_COLOR[v.urgency]};")
        fm = QFontMetrics(self.name.font())
        self.name.setText(fm.elidedText(v.project.name, Qt.ElideRight, self.NAME_W))
        self.name.setStyleSheet(f"color: {DIM if other else FG};")
        self.dot.set_on(v.working_count > 0)
        tip = v.project.name
        if v.needs_text:
            tip += f" · {v.needs_text}"
        if v.badge_session and v.badge_session.message:
            tip += f"\n{v.badge_session.message}"
        self.setToolTip(tip + "\nDouble-click for details")
        self.badge.set(v.status, "", tip)

    def _open_badge(self) -> None:
        if self.view and self.view.badge_session:
            self.ctrl.open_session(self.view.badge_session)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.ctrl.expand_from_mini(self.pid)
            e.accept()
