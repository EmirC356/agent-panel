"""Normal (resizable) window and mini (frameless, always-on-top) window."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QMainWindow,
                               QScrollArea, QToolButton, QVBoxLayout, QWidget)

from . import model
from .widgets import DIM, MiniRow, ProjectCard


class NormalWindow(QMainWindow):
    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        self.setWindowTitle("agent-panel")
        self.resize(460, 640)
        self.setMinimumWidth(340)
        self.cards: dict[str, ProjectCard] = {}
        self._order: list[str] = []

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 4)
        root.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.mode_btn = QToolButton()
        self.mode_btn.setText("▭ mini")
        self.mode_btn.setToolTip("Switch to mini mode")
        self.mode_btn.clicked.connect(lambda: ctrl.set_mode("mini"))
        add_btn = QToolButton()
        add_btn.setText("+ add project")
        add_btn.clicked.connect(ctrl.add_project)
        edit_btn = QToolButton()
        edit_btn.setText("edit")
        edit_btn.setToolTip("Tick projects to track, edit, rename, remove, settings")
        edit_btn.clicked.connect(ctrl.manage_projects)
        settings_btn = QToolButton()
        settings_btn.setText("⚙")
        settings_btn.setToolTip("Settings: order, mini mode, notifications, status folder")
        settings_btn.clicked.connect(ctrl.open_settings)
        bar.addWidget(self.mode_btn)
        bar.addWidget(add_btn)
        bar.addWidget(edit_btn)
        bar.addStretch(1)
        bar.addWidget(settings_btn)
        root.addLayout(bar)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        self.list = QVBoxLayout(holder)
        self.list.setContentsMargins(0, 0, 2, 0)
        self.list.setSpacing(6)
        self.hint = QLabel("No tracked projects yet.\n\n[+ add project] → pick a folder; the rest\n"
                           "is filled in. Or [edit] → discover, to pick\nfrom folders you've used Claude Code in.")
        self.hint.setStyleSheet(f"color: {DIM}; padding: 20px;")
        self.list.addWidget(self.hint)
        self.list.addStretch(1)
        self.scroll.setWidget(holder)
        root.addWidget(self.scroll, 1)
        self.setCentralWidget(central)
        self.statusBar().setSizeGripEnabled(True)

        # drag-to-reorder: a line shows where the card will land (not in the layout)
        self._drag_card: ProjectCard | None = None
        self.drop_line = QFrame(holder)
        self.drop_line.setFixedHeight(2)
        self.drop_line.setStyleSheet("background: #7fb4ff;")
        self.drop_line.hide()

    # ---------------------------------------------------------------- reorder by dragging
    def _movable(self) -> list[str]:
        return [pid for pid in self._order if pid != model.OTHER_ID and pid in self.cards]

    def _drop_index(self, global_pos: QPoint) -> int:
        y = self.scroll.widget().mapFromGlobal(global_pos).y()
        return sum(1 for pid in self._movable() if self.cards[pid].geometry().center().y() < y)

    def begin_drag(self, card) -> None:
        self._drag_card = card
        fx = QGraphicsOpacityEffect(card)
        fx.setOpacity(0.45)
        card.setGraphicsEffect(fx)

    def drag_to(self, global_pos: QPoint) -> None:
        if self._drag_card is None:
            return
        vp = self.scroll.viewport()
        vy = vp.mapFromGlobal(global_pos).y()
        sb = self.scroll.verticalScrollBar()
        if vy < 24:
            sb.setValue(sb.value() - 14)
        elif vy > vp.height() - 24:
            sb.setValue(sb.value() + 14)
        movable = self._movable()
        if not movable:
            return
        i = self._drop_index(global_pos)
        if i < len(movable):
            y = self.cards[movable[i]].geometry().top() - 4
        else:
            y = self.cards[movable[-1]].geometry().bottom() + 3
        holder = self.scroll.widget()
        self.drop_line.setGeometry(0, max(0, y), holder.width() - 2, 2)
        self.drop_line.show()
        self.drop_line.raise_()

    def end_drag(self, global_pos: QPoint) -> None:
        card, self._drag_card = self._drag_card, None
        self.drop_line.hide()
        if card is None:
            return
        card.setGraphicsEffect(None)
        movable = self._movable()
        if card.pid not in movable:
            return
        i = self._drop_index(global_pos)
        old = movable.index(card.pid)
        new = [p for p in movable if p != card.pid]
        new.insert(i - 1 if i > old else i, card.pid)
        if new != movable:
            self.ctrl.reorder(new)

    def update_views(self, views: list[model.ProjectView]) -> None:
        ids = [v.project.id for v in views]
        for pid in [p for p in self.cards if p not in ids]:
            w = self.cards.pop(pid)
            self.list.removeWidget(w)
            w.hide()
            w.deleteLater()
        for v in views:
            card = self.cards.get(v.project.id)
            if card is None:
                card = self.cards[v.project.id] = ProjectCard(self.ctrl, v.project.id)
            card.set_view(v, self.ctrl.is_expanded(v.project.id), self.ctrl.recent_for(v.project))
        if ids != self._order:
            for pid in ids:
                self.list.removeWidget(self.cards[pid])
            for i, pid in enumerate(ids):
                self.list.insertWidget(i, self.cards[pid])
            self._order = ids
        self.hint.setVisible(not views)

    def scroll_to(self, pid: str) -> None:
        card = self.cards.get(pid)
        if card:
            QTimer.singleShot(50, lambda: self.scroll.ensureWidgetVisible(card, 0, 40))

    def flash(self, msg: str, ms: int = 6000) -> None:
        self.statusBar().showMessage(msg, ms)

    def save_geometry(self) -> str:
        return bytes(self.saveGeometry().toBase64()).decode()

    def restore_geometry(self, b64: str | None) -> None:
        if b64:
            self.restoreGeometry(QByteArray.fromBase64(b64.encode()))

    def closeEvent(self, e):
        self.ctrl.quit()
        e.accept()


def _alpha(ctrl) -> int:
    """Mini-mode background alpha from the opacity setting (10-100 %). Never 0: a fully
    transparent pixel of a layered window doesn't take clicks, so the strip must stay > 0."""
    return round(255 * ctrl.cfg.int_setting("mini_opacity", 10, 100) / 100)


def _paint_bg(w: QWidget, alpha: int) -> None:
    p = QPainter(w)
    p.setPen(QColor(42, 42, 42, max(alpha, 60)))
    p.setBrush(QColor(0, 0, 0, alpha))
    p.drawRect(QRectF(0.5, 0.5, w.width() - 1, w.height() - 1))


TRANSPARENT_CHILDREN = "QWidget { background: transparent; }"   # only our paintEvent fills


class MiniHandle(QWidget):
    """The strip above the mini rows: always takes the mouse, even when the rows let clicks through.
    Drag it (or double-click and hold) to move the mini panel; ⤢ opens the big panel."""
    HEIGHT = 18

    def __init__(self, mini: "MiniWindow"):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.mini = mini
        self.setWindowTitle("agent-panel (mini handle)")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(TRANSPARENT_CHILDREN)
        self.setFixedSize(mini.WIDTH, self.HEIGHT)
        self.setCursor(Qt.SizeAllCursor)
        self.setToolTip("Drag to move · ⤢ big panel")
        self._drag: QPoint | None = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(5, 0, 2, 0)
        t = QLabel("≡ agents")
        t.setStyleSheet(f"color: {DIM}; font-size: 8pt;")
        self.btn = QToolButton()
        self.btn.setText("⤢")
        self.btn.setToolTip("Big panel")
        self.btn.setFixedSize(18, 16)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setStyleSheet("padding: 0; border: none;")
        self.btn.clicked.connect(lambda: mini.ctrl.set_mode("normal"))
        lay.addWidget(t)
        lay.addStretch(1)
        lay.addWidget(self.btn)

    def paintEvent(self, _):
        _paint_bg(self, _alpha(self.mini.ctrl))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseDoubleClickEvent(self, e):   # double-click and hold: same as a press
        self.mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            top_left = e.globalPosition().toPoint() - self._drag
            self.mini.move(top_left.x(), top_left.y() + self.HEIGHT)
            e.accept()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.mini.commit_position()
            e.accept()


class MiniWindow(QWidget):
    """Rows of projects. Grows upward from its bottom edge; MiniHandle sits on top of it."""
    WIDTH = 220
    MARGIN = 8

    def __init__(self, ctrl):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.ctrl = ctrl
        self.setWindowTitle("agent-panel (mini)")
        self.setFixedWidth(self.WIDTH)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(TRANSPARENT_CHILDREN)
        self.rows: dict[str, MiniRow] = {}
        self._order: list[str] = []
        self._drag: QPoint | None = None
        self._anchor: tuple[int, int] | None = None   # (x, bottom): grows upward from the bottom
        self._click_through = False
        self.handle = MiniHandle(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 3, 2, 4)
        lay.setSpacing(0)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(1)
        lay.addLayout(self.rows_box)
        self.more = QLabel()
        self.more.setTextFormat(Qt.RichText)
        self.more.setStyleSheet("font-size: 8pt;")
        self.more.hide()
        lay.addWidget(self.more)
        self.empty = QLabel("no tracked projects")
        self.empty.setStyleSheet("color: #444;")
        lay.addWidget(self.empty)
        self.apply_settings()

    # ---------------------------------------------------------------- settings
    def apply_settings(self) -> None:
        """Opacity repaints; click-through needs the native window re-created (hide/show)."""
        ct = bool(self.ctrl.cfg.settings.get("mini_click_through"))
        if ct != self._click_through:
            self._click_through = ct
            visible = self.isVisible()
            self.setWindowFlag(Qt.WindowTransparentForInput, ct)   # hides the window
            if visible:
                self.show()
        self.update()
        self.handle.update()

    # ---------------------------------------------------------------- content
    def update_views(self, views: list[model.ProjectView]) -> None:
        limit = self.ctrl.cfg.int_setting("mini_rows", 0, 999)
        shown, hidden = (views[:limit], views[limit:]) if limit else (views, [])
        ids = [v.project.id for v in shown]
        for pid in [p for p in self.rows if p not in ids]:
            w = self.rows.pop(pid)
            self.rows_box.removeWidget(w)
            w.hide()
            w.deleteLater()
        for v in shown:
            row = self.rows.get(v.project.id)
            if row is None:
                row = self.rows[v.project.id] = MiniRow(self.ctrl, v.project.id)
            row.set_view(v)
        self.empty.setVisible(not views)
        relayout = ids != self._order
        more = self._more_text(hidden)
        if more != self.more.text() or bool(hidden) == self.more.isHidden():
            self.more.setText(more)
            self.more.setVisible(bool(hidden))
            relayout = True
        if relayout:
            for pid in ids:
                self.rows_box.removeWidget(self.rows[pid])
            for pid in ids:
                self.rows_box.addWidget(self.rows[pid])
            self._order = ids
            QTimer.singleShot(0, self._fit)

    @staticmethod
    def _more_text(hidden: list[model.ProjectView]) -> str:
        """'+3 more', plus what needs you among them (they'd be invisible otherwise)."""
        if not hidden:
            return ""
        text = f"<span style='color:{DIM}'>&nbsp;+{len(hidden)} more</span>"
        waiting = sum(v.status == "waiting" for v in hidden)
        done = sum(v.status == "done" for v in hidden)
        if waiting:
            text += f" <span style='color:#ffb000'>· {waiting} need{'s' if waiting == 1 else ''} you</span>"
        if done:
            text += f" <span style='color:#00e5ff'>· {done} done</span>"
        return text

    def _fit(self) -> None:
        self.adjustSize()
        self.setFixedHeight(self.sizeHint().height())
        self.place()

    def paintEvent(self, _):
        _paint_bg(self, _alpha(self.ctrl))

    # ---------------------------------------------------------------- position
    def set_anchor(self, anchor: dict | None) -> None:
        self._anchor = (int(anchor["x"]), int(anchor["bottom"])) if anchor else None

    def anchor(self) -> dict | None:
        return {"x": self._anchor[0], "bottom": self._anchor[1]} if self._anchor else None

    def place(self) -> None:
        h = self.height()
        top = MiniHandle.HEIGHT
        if self._anchor and self._on_screen(self._anchor[0], self._anchor[1] - h - top):
            x, bottom = self._anchor
        else:  # default: bottom-right, just above the taskbar
            screen = QGuiApplication.primaryScreen().availableGeometry()
            x = screen.right() - self.WIDTH - self.MARGIN
            bottom = screen.bottom() - self.MARGIN
            self._anchor = None
        self.move(x, bottom - h)

    def _on_screen(self, x: int, y: int) -> bool:
        pt = QPoint(x + self.WIDTH // 2, y + 8)
        return any(s.availableGeometry().contains(pt) for s in QGuiApplication.screens())

    def commit_position(self) -> None:
        g = self.frameGeometry()
        self._anchor = (g.x(), g.y() + g.height())
        self.ctrl.save_state()

    def moveEvent(self, e):
        super().moveEvent(e)
        self.handle.move(self.x(), self.y() - MiniHandle.HEIGHT)

    def showEvent(self, e):
        super().showEvent(e)
        self.handle.move(self.x(), self.y() - MiniHandle.HEIGHT)
        self.handle.show()
        self.handle.raise_()
        QTimer.singleShot(0, self._fit)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.handle.hide()

    # ---------------------------------------------------------------- dragging (rows not click-through)
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
            e.accept()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.commit_position()
            e.accept()
