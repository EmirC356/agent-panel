"""Project form (folder first, auto-filled), the project manager and the discover list."""
from __future__ import annotations

import os
import threading
import time
from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QPushButton, QSlider, QSpinBox, QSplitter, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from . import autofill, statusfile
from .config import Config, Project
from .widgets import DIM

WARN = "#c98a00"
URGENCY_ITEMS = [(None, "auto (from the deadline)"), ("HIGH", "high"), ("MED", "medium"),
                 ("LOW", "low"), ("DONE", "done (all finished)")]


def _hint(text: str = "") -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet(f"color: {DIM};")
    lab.setWordWrap(True)
    return lab


def _small(text: str, fn, tip: str = "") -> QToolButton:
    b = QToolButton()
    b.setText(text)
    b.setToolTip(tip)
    b.clicked.connect(fn)
    return b


class ProjectForm(QWidget):
    """Folders first; everything else can be filled from them. Edits a copy until apply()."""
    changed = Signal()

    def __init__(self, cfg: Config, show_tracked: bool = True, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._loading = False
        self._auto_name = ""          # name we filled in ourselves (safe to replace)
        self._ask: dict | None = None  # running ask-Claude job

        self.name = QLineEdit()
        self.name.setPlaceholderText("project name")
        self.tracked = QCheckBox("on panel")
        self.tracked.setVisible(show_tracked)
        name_row = QHBoxLayout()
        name_row.addWidget(self.name, 1)
        name_row.addWidget(self.tracked)

        self.folders = QListWidget()
        self.folders.setFixedHeight(66)
        self.folders.setTextElideMode(Qt.ElideMiddle)
        self.folders.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.folders.setToolTip("Agents whose working folder is inside one of these belong to this project")
        f_btns = QHBoxLayout()
        f_btns.setSpacing(4)
        f_btns.addWidget(_small("+ folder", self._add_folder))
        f_btns.addWidget(_small("remove", self._remove_folder))
        f_btns.addStretch(1)
        self.fill_btn = _small("auto-fill", self.autofill, "Fill empty fields from the folders: status "
                               "file, related folders, claude.ai links. Instant, nothing leaves your PC.")
        self.ask_btn = _small("ask Claude", self.ask_claude, "Run a short read-only `claude -p` (Haiku) in "
                              "the first folder to guess name, deadline and importance")
        self.ask_btn.setEnabled(bool(autofill.claude_cli()))
        f_btns.addWidget(self.fill_btn)
        f_btns.addWidget(self.ask_btn)
        f_box = QVBoxLayout()
        f_box.setSpacing(3)
        f_box.addWidget(self.folders)
        f_box.addLayout(f_btns)

        self.has_deadline = QCheckBox()
        self.has_deadline.setToolTip("Unticked: the status file's earliest open Due is used")
        self.deadline = QDateEdit()
        self.deadline.setCalendarPopup(True)
        self.deadline.setDisplayFormat("yyyy-MM-dd")
        self.has_deadline.toggled.connect(self.deadline.setEnabled)
        self.dl_hint = _hint()
        self.importance = QComboBox()
        self.importance.addItems(["low", "normal", "high"])
        dl_row = QHBoxLayout()
        dl_row.addWidget(self.has_deadline)
        dl_row.addWidget(self.deadline)
        dl_row.addSpacing(10)
        dl_row.addWidget(QLabel("importance"))
        dl_row.addWidget(self.importance)
        dl_row.addStretch(1)
        self.urgency = QComboBox()
        self.urgency.addItems([label for _, label in URGENCY_ITEMS])
        self.urgency.setToolTip("auto: from the deadline and importance. Set it by hand when the date "
                                "doesn't tell the truth any more (e.g. everything is handed in).")
        urg_row = QHBoxLayout()
        urg_row.addWidget(self.urgency)
        urg_row.addStretch(1)

        self.links = QPlainTextEdit()
        self.links.setPlaceholderText("one per line, optional label first:\nplanning chat https://claude.ai/chat/…")
        self.links.setFixedHeight(58)

        # rarely touched: behind "more"
        self.more_btn = QToolButton()
        self.more_btn.setCheckable(True)
        self.more_btn.setText("▸ more")
        self.more_btn.setStyleSheet("border: none; color: %s;" % DIM)
        self.more = QWidget()
        mf = QFormLayout(self.more)
        mf.setContentsMargins(0, 0, 0, 0)
        sf_row = QHBoxLayout()
        self.status_file = QLineEdit()
        self.status_file.setPlaceholderText("status report (.md) for Now/Next and deadlines")
        sf_row.addWidget(self.status_file, 1)
        sf_row.addWidget(_small("…", self._pick_status))
        mf.addRow("status file", sf_row)
        self.more.hide()
        self.more_btn.toggled.connect(lambda on: (self.more.setVisible(on),
                                                  self.more_btn.setText("▾ more" if on else "▸ more")))

        self.note = _hint()

        form = QFormLayout()
        form.setVerticalSpacing(6)
        form.addRow("name", name_row)
        form.addRow("folders", f_box)
        form.addRow("deadline", dl_row)
        form.addRow("", self.dl_hint)
        form.addRow("urgency", urg_row)
        form.addRow("chats", self.links)
        form.addRow(self.more_btn, self.more)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(form)
        lay.addWidget(self.note)
        lay.addStretch(1)

        for sig in (self.name.textEdited, self.tracked.toggled, self.has_deadline.toggled,
                    self.deadline.dateChanged, self.importance.currentIndexChanged,
                    self.urgency.currentIndexChanged,
                    self.links.textChanged, self.status_file.textChanged):
            sig.connect(self._emit)
        self.status_file.textChanged.connect(self._update_dl_hint)
        self.has_deadline.toggled.connect(self._update_dl_hint)
        self.load(Project(id="", name=""))

    # ---------------------------------------------------------------- load / apply
    def load(self, p: Project, tracked_default: bool = True) -> None:
        self._loading = True
        self.name.setText(p.name)
        self._auto_name = ""
        self.tracked.setChecked(p.tracked if p.id else tracked_default)
        self.folders.clear()
        self.folders.addItems(p.folders)
        d = p.deadline_date
        self.deadline.setDate(QDate(d.year, d.month, d.day) if d else QDate.currentDate().addDays(7))
        self.has_deadline.setChecked(d is not None)
        self.deadline.setEnabled(d is not None)
        self.importance.setCurrentIndex(p.importance - 1)
        self.urgency.setCurrentIndex(next((i for i, (v, _) in enumerate(URGENCY_ITEMS) if v == p.urgency), 0))
        self.links.setPlainText("\n".join(p.chat_links))
        self.status_file.setText(p.status_file or "")
        if p.status_file and not self.more_btn.isChecked():
            pass  # keep it folded; the hint line shows where deadlines come from
        self.note.setText("" if p.folders else
                          "Add a folder: agents running inside it show up here, and auto-fill finds the rest.")
        self._loading = False
        self._update_dl_hint()

    def apply(self, p: Project) -> None:
        p.name = self.name.text().strip()
        p.tracked = self.tracked.isChecked()
        p.importance = self.importance.currentIndex() + 1
        p.urgency = URGENCY_ITEMS[self.urgency.currentIndex()][0]
        p.deadline = self.deadline.date().toString("yyyy-MM-dd") if self.has_deadline.isChecked() else None
        p.status_file = self.status_file.text().strip() or None
        p.folders = self.folder_list()
        p.chat_links = [l.strip() for l in self.links.toPlainText().splitlines() if l.strip()]

    def folder_list(self) -> list[str]:
        return [self.folders.item(i).text() for i in range(self.folders.count())]

    def _emit(self, *_):
        if not self._loading:
            self.changed.emit()

    def _update_dl_hint(self, *_):
        text = ""
        if not self.has_deadline.isChecked():
            sf = self.status_file.text().strip()
            due = statusfile.parse(Path(sf)).earliest_due() if sf and os.path.isfile(sf) else None
            if due and self.cfg.settings.get("deadline_from_status"):
                text = f"none set → using the status file's next Due: {due.isoformat()}"
            else:
                text = "no deadline (urgency LOW)"
        self.dl_hint.setText(text)
        self.dl_hint.setVisible(bool(text))

    # ---------------------------------------------------------------- folders + auto-fill
    def _add_folder(self) -> None:
        start = self.folders.item(self.folders.count() - 1).text() if self.folders.count() else str(Path.home())
        path = QFileDialog.getExistingDirectory(self, "Project folder", start)
        if path:
            self.add_folder(os.path.normpath(path))

    def add_folder(self, path: str, fill: bool = True) -> None:
        if path not in self.folder_list():
            self.folders.addItem(path)
            self._emit()
        if fill:
            self.autofill()

    def _remove_folder(self) -> None:
        for i in self.folders.selectedItems():
            self.folders.takeItem(self.folders.row(i))
        self._emit()

    def autofill(self) -> None:
        folders = self.folder_list()
        if not folders:
            self.note.setText("Add a folder first.")
            return
        s = autofill.suggest(folders[0], self.cfg)
        current = self.name.text().strip()
        tmp = Project(id="", name=current or "-", folders=folders,
                      status_file=self.status_file.text().strip() or None,
                      chat_links=[l for l in self.links.toPlainText().splitlines() if l.strip()])
        changes = autofill.apply(tmp, s)
        self._loading = True
        if not current or current == self._auto_name:
            self.name.setText(s.name)
            self._auto_name = s.name
        for f in tmp.folders:
            if f not in self.folder_list():
                self.folders.addItem(f)
        self.status_file.setText(tmp.status_file or "")
        self.links.setPlainText("\n".join(tmp.chat_links))
        self._loading = False
        self._update_dl_hint()
        found = [n for n in s.notes if not n.startswith(("already inside", "matches existing"))]
        self.note.setText(("found: " + " · ".join(found)) if found or changes else "nothing more found")
        self._emit()

    def ask_claude(self) -> None:
        folders = [f for f in self.folder_list() if os.path.isdir(f)]
        if not folders or self._ask:
            return
        job = {"result": None, "error": None}
        self._ask = job

        def run():
            try:
                job["result"] = autofill.ask_claude_blocking(folders[-1] if len(folders) > 1 else folders[0],
                                                             date.today().isoformat())
            except Exception as e:  # timeout, not logged in, ...
                job["error"] = str(e) or type(e).__name__

        threading.Thread(target=run, daemon=True).start()
        self.ask_btn.setEnabled(False)
        self.ask_btn.setText("asking…")
        self.note.setText("Claude is reading the folder (read-only, ~30 s)…")
        self._poll = QTimer(self, interval=400, timeout=self._ask_poll)
        self._poll.start()

    def _ask_poll(self) -> None:
        job = self._ask
        if not job or (job["result"] is None and job["error"] is None):
            return
        self._poll.stop()
        self._ask = None
        self.ask_btn.setEnabled(True)
        self.ask_btn.setText("ask Claude")
        if job["error"] or not job["result"]:
            self.note.setText(f"Claude didn't give a usable answer{': ' + job['error'] if job['error'] else ''}.")
            return
        r = job["result"]
        self._loading = True
        if r.get("name") and (not self.name.text().strip() or self.name.text() == self._auto_name):
            self.name.setText(r["name"])
            self._auto_name = r["name"]
        if r.get("deadline"):
            y, m, d = map(int, r["deadline"].split("-"))
            self.deadline.setDate(QDate(y, m, d))
            self.has_deadline.setChecked(True)
        if r.get("importance"):
            self.importance.setCurrentIndex(r["importance"] - 1)
        self._loading = False
        self._update_dl_hint()
        self.note.setText("Claude: " + (r.get("summary") or "filled in") + "  (check before saving)")
        self._emit()

    def _pick_status(self) -> None:
        start = self.status_file.text() or str(self.cfg.status_root or Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Status report", start, "Markdown (*.md)")
        if path:
            self.status_file.setText(os.path.normpath(path))
            if not self.name.text().strip():
                self.name.setText(Path(path).stem)


class ProjectEditor(QDialog):
    """Add or edit one project in a dialog."""

    def __init__(self, cfg: Config, project: Project | None = None, parent=None,
                 folder: str | None = None):
        super().__init__(parent)
        self.cfg = cfg
        self.project = project
        self.setWindowTitle("Edit project" if project else "Add project")
        self.setMinimumWidth(560)
        self.form = ProjectForm(cfg, show_tracked=True)
        self.form.load(project or Project(id="", name=""))
        if folder:
            self.form.add_folder(folder)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.form)
        lay.addWidget(buttons)

    def _accept(self) -> None:
        name = self.form.name.text().strip()
        if not name:
            QMessageBox.warning(self, "Missing name", "Give the project a name.")
            return
        p = self.project or Project(id=self.cfg.unique_id(statusfile.slugify(name)), name=name)
        self.form.apply(p)
        if self.project is None:
            self.cfg.projects.append(p)
        self.project = p
        self.accept()


class ManageDialog(QDialog):
    """Projects tab: list on the left, the selected project on the right. Settings tab."""

    def __init__(self, ctrl, parent=None, select: str | None = None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.cfg: Config = ctrl.cfg
        self.current: str | None = None
        self.dirty = False
        self.setWindowTitle("Projects")
        self.resize(820, 520)

        tabs = QTabWidget()
        tabs.addTab(self._projects_tab(), "projects")
        tabs.addTab(self._settings_tab(), "settings")
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs, 1)
        lay.addWidget(close)
        self._fill(select)

    # ---------------------------------------------------------------- projects tab
    def _projects_tab(self) -> QWidget:
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 4, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("filter…")
        self.search.textChanged.connect(lambda _: self._fill(self.current))
        self.show_all = QCheckBox()
        self.show_all.toggled.connect(lambda _: self._fill(self.current))
        self.list = QListWidget()
        self.list.itemChanged.connect(self._item_changed)
        self.list.currentItemChanged.connect(self._selected)
        row1 = QHBoxLayout()
        row1.addWidget(_small("+ from folder", self._add_from_folder, "Pick a folder; the rest is filled in"))
        row1.addWidget(_small("discover", self._discover, "Folders you've used Claude Code in"))
        row1.addStretch(1)
        row1.addWidget(_small("remove", self._remove))
        ll.addWidget(self.search)
        ll.addWidget(self.show_all)
        ll.addWidget(self.list, 1)
        ll.addLayout(row1)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        self.form = ProjectForm(self.cfg, show_tracked=False)
        self.form.changed.connect(self._mark_dirty)
        self.empty = _hint("Select a project on the left, or add one from a folder.")
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.revert_btn = QPushButton("revert")
        self.revert_btn.clicked.connect(lambda: self._selected(self.list.currentItem(), None, save=False))
        self.save_btn = QPushButton("save")
        self.save_btn.clicked.connect(self._save_current)
        btns.addWidget(self.revert_btn)
        btns.addWidget(self.save_btn)
        rl.addWidget(self.empty)
        rl.addWidget(self.form, 1)
        rl.addLayout(btns)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([240, 560])
        return split

    def _fill(self, select: str | None = None) -> None:
        self._save_current()          # the list may come back empty (filter): keep pending edits
        flt = self.search.text().strip().lower()
        untracked = [p for p in self.cfg.projects if not p.tracked]
        self.show_all.setText(f"show untracked ({len(untracked)})")
        self.list.blockSignals(True)
        self.list.clear()
        show = sorted((p for p in self.cfg.projects if p.tracked or self.show_all.isChecked() or flt),
                      key=lambda p: (not p.tracked, p.name.lower()))
        sel_row = 0
        for p in show:
            if flt and flt not in p.name.lower():
                continue
            label = p.name + ("" if p.folders else "   · no folders")
            it = QListWidgetItem(label)
            it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            it.setCheckState(Qt.Checked if p.tracked else Qt.Unchecked)
            it.setData(Qt.UserRole, p.id)
            it.setToolTip("tick = show on the panel\n" + "\n".join(filter(None, [p.status_file, *p.folders])))
            if not p.tracked:
                it.setForeground(Qt.gray)
            elif not p.folders:
                it.setForeground(Qt.yellow)
            self.list.addItem(it)
            if p.id == select:
                sel_row = self.list.count() - 1
        self.list.blockSignals(False)
        if self.list.count():
            self.list.setCurrentRow(sel_row)
            self._selected(self.list.currentItem(), None, save=False)
        else:
            self._show_form(False)

    def _show_form(self, on: bool) -> None:
        self.form.setVisible(on)
        self.save_btn.setVisible(on)
        self.revert_btn.setVisible(on)
        self.empty.setVisible(not on)
        if not on:
            self.current = None

    def _mark_dirty(self) -> None:
        self.dirty = True
        self.save_btn.setEnabled(True)
        self.revert_btn.setEnabled(True)

    def _selected(self, item, _prev, save: bool = True) -> None:
        if save:
            self._save_current()
        p = self.cfg.get(item.data(Qt.UserRole)) if item else None
        if not p:
            self._show_form(False)
            return
        self.current = p.id
        self.form.load(p)
        self.dirty = False
        self.save_btn.setEnabled(False)
        self.revert_btn.setEnabled(False)
        self._show_form(True)

    def _save_current(self) -> None:
        p = self.cfg.get(self.current or "")
        if not (p and self.dirty):
            return
        if not self.form.name.text().strip():
            self.form.name.setText(p.name)
        self.form.tracked.setChecked(p.tracked)   # tracking is the list's checkbox
        self.form.apply(p)
        self.dirty = False
        self.save_btn.setEnabled(False)
        self.revert_btn.setEnabled(False)
        self._changed()
        it = self.list.currentItem()
        if it and it.data(Qt.UserRole) == p.id:
            self.list.blockSignals(True)
            it.setText(p.name + ("" if p.folders else "   · no folders"))
            self.list.blockSignals(False)

    def _changed(self) -> None:
        self.cfg.save()
        self.ctrl.refresh()

    def _item_changed(self, item: QListWidgetItem) -> None:
        p = self.cfg.get(item.data(Qt.UserRole))
        if p:
            p.tracked = item.checkState() == Qt.Checked
            self.list.blockSignals(True)
            item.setForeground(Qt.gray if not p.tracked else Qt.yellow if not p.folders
                               else self.list.palette().text().color())
            self.list.blockSignals(False)
            self._changed()

    def _add_from_folder(self) -> None:
        self._save_current()
        path = QFileDialog.getExistingDirectory(self, "Project folder", str(Path.home()))
        if path:
            pid = self.ctrl.add_from_folder(os.path.normpath(path), parent=self)
            if pid:
                self._fill(pid)

    def _discover(self) -> None:
        self._save_current()
        d = DiscoverDialog(self.ctrl, self)
        if d.exec() and d.added:
            self._fill(d.added[-1])

    def _remove(self) -> None:
        p = self.cfg.get(self.current or "")
        if not p:
            return
        extra = ("\n\nIts status file stays where it is; it just won't be listed here again."
                 if p.status_file else "")
        if QMessageBox.question(self, "Remove project", f"Remove “{p.name}” from the panel?{extra}") \
                == QMessageBox.Yes:
            self.dirty = False
            self.cfg.remove(p.id)
            self._changed()
            self._fill()

    # ---------------------------------------------------------------- settings tab
    def _settings_tab(self) -> QWidget:
        return SettingsForm(self.ctrl, on_rescan=lambda: self._fill(self.current))

    def done(self, r: int) -> None:   # close / Esc: keep edits
        self._save_current()
        super().done(r)


class SettingsForm(QWidget):
    """Every setting, applied as you change it. Used by [⚙ settings] and the manage dialog's tab."""

    def __init__(self, ctrl, on_rescan=None, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.cfg: Config = ctrl.cfg
        self.on_rescan = on_rescan
        sf = QFormLayout(self)
        sf.setVerticalSpacing(7)

        # panel
        self.order = QComboBox()
        self.order.addItems(["by urgency (deadline, or urgency set by hand)", "my order (drag the cards)"])
        self.order.setCurrentIndex(1 if self.cfg.settings.get("order") == "manual" else 0)
        self.order.currentIndexChanged.connect(self._save)
        sf.addRow("order", self.order)
        sf.addRow("", _hint("drag a card by its name to reorder · right-click → urgency"))

        # mini mode
        sf.addRow(_section("mini mode"))
        op_row = QHBoxLayout()
        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(10, 100)
        self.opacity.setSingleStep(5)
        self.opacity.setPageStep(10)
        self.opacity.setValue(self.cfg.int_setting("mini_opacity", 10, 100))
        self.opacity_lab = QLabel()
        self.opacity_lab.setFixedWidth(40)
        op_row.addWidget(self.opacity, 1)
        op_row.addWidget(self.opacity_lab)
        self.opacity.valueChanged.connect(self._save)
        sf.addRow("background", op_row)
        self.click_through = QCheckBox("let clicks go through to the windows below")
        self.click_through.setChecked(bool(self.cfg.settings.get("mini_click_through")))
        self.click_through.setToolTip("Only the ≡ agents strip on top takes the mouse: drag it to move, "
                                      "⤢ opens the big panel. Badges and rows can't be clicked then.")
        self.click_through.toggled.connect(self._save)
        sf.addRow("", self.click_through)
        self.rows = QSpinBox()
        self.rows.setRange(0, 50)
        self.rows.setSpecialValueText("all")
        self.rows.setValue(self.cfg.int_setting("mini_rows", 0, 50))
        self.rows.valueChanged.connect(self._save)
        self.rows.setMinimumWidth(70)
        self.rows.setToolTip("Hidden projects that need you are counted under the last row")
        rows_row = QHBoxLayout()
        rows_row.addWidget(self.rows)
        rows_row.addWidget(_hint("from the top of the order"), 1)
        sf.addRow("projects", rows_row)

        # notifications
        sf.addRow(_section("notifications"))
        self.checks = {}
        for key, label in (("notify_waiting", "notify when a project needs me"),
                           ("notify_done", "notify when an agent finishes"),
                           ("sound", "play a sound with notifications")):
            self.checks[key] = self._check(sf, key, label)

        # status reports
        sf.addRow(_section("status reports"))
        root_row = QHBoxLayout()
        self.root = QLineEdit(self.cfg.settings.get("status_root") or "")
        self.root.setPlaceholderText("not set (optional)")
        self.root.editingFinished.connect(self._save)
        root_row.addWidget(self.root, 1)
        root_row.addWidget(_small("…", self._pick_root))
        root_row.addWidget(_small("rescan", self._rescan, "Look for new status reports"))
        sf.addRow("status folder", root_row)
        sf.addRow("", _hint("optional: each <Area>\\<name>.md becomes a project (see README)"))
        self.checks["deadline_from_status"] = self._check(
            sf, "deadline_from_status", "no deadline set → use the status file's earliest Due")
        self._update_labels()

    def _check(self, form, key: str, label: str) -> QCheckBox:
        cb = QCheckBox(label)
        cb.setChecked(bool(self.cfg.settings.get(key)))
        cb.toggled.connect(self._save)
        form.addRow("", cb)
        return cb

    def _update_labels(self) -> None:
        self.opacity_lab.setText(f"{self.opacity.value()}%")

    def _save(self, *_) -> None:
        st = self.cfg.settings
        st["order"] = "manual" if self.order.currentIndex() == 1 else "urgency"
        st["mini_opacity"] = self.opacity.value()
        st["mini_click_through"] = self.click_through.isChecked()
        st["mini_rows"] = self.rows.value()
        st["status_root"] = self.root.text().strip() or None
        for key, cb in self.checks.items():
            st[key] = cb.isChecked()
        self._update_labels()
        self.ctrl.settings_changed()

    def _rescan(self) -> None:
        if self.cfg.status_root is None:
            QMessageBox.information(self, "Status folder", "No status folder set.")
            return
        if not self.cfg.status_root.is_dir():
            QMessageBox.warning(self, "Status folder", f"Not found:\n{self.cfg.status_root}")
            return
        n = self.cfg.sync_status_folder()
        self.ctrl.settings_changed()
        if self.on_rescan:
            self.on_rescan()
        QMessageBox.information(self, "Status folder", f"{n} new status report(s). "
                                "New ones start unticked: [edit] → show untracked.")

    def _pick_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Status folder", str(self.cfg.status_root or Path.home()))
        if path:
            self.root.setText(os.path.normpath(path))
            self._save()
            self._rescan()


class SettingsDialog(QDialog):
    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(600)
        self.form = SettingsForm(ctrl)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(self.form)
        lay.addWidget(_hint("Changes apply right away."))
        lay.addWidget(close)


def _section(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet("color: #8a8a8a; font-weight: bold; padding-top: 6px;")
    return lab


class DiscoverDialog(QDialog):
    """Folders you've run Claude Code in that no project covers yet. Tick → tracked projects."""

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.added: list[str] = []
        self.setWindowTitle("Discover projects")
        self.resize(640, 460)
        self.list = QListWidget()
        cands = autofill.candidates(ctrl.cfg)
        for root, last, _n in cands:
            s = autofill.suggest(root, ctrl.cfg)
            owner = ctrl.cfg.get(s.existing_id) if s.existing_id else None
            target = f"→ add to {owner.name}" if owner else f"→ new “{s.name}”"
            it = QListWidgetItem(f"{root}\n    {time.strftime('%b %d', time.localtime(last))} · {target}")
            it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            it.setCheckState(Qt.Unchecked)
            it.setData(Qt.UserRole, root)
            self.list.addItem(it)
        lay = QVBoxLayout(self)
        lay.addWidget(_hint("Folders you've used Claude Code in (from ~/.claude/projects) that aren't part of "
                            "a project yet. Ticked ones are added and shown on the panel; folders that match "
                            "a status report join that project."))
        if not cands:
            lay.addWidget(_hint("Nothing new found."))
        lay.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("add ticked")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _accept(self) -> None:
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.Checked:
                pid = self.ctrl.add_from_folder(it.data(Qt.UserRole), parent=None, interactive=False)
                if pid:
                    self.added.append(pid)
        self.accept()
