"""Task manager: your to-dos from meetings with due dates (one working day by
default, or the deadline said in the meeting), what you're waiting on from others,
and sending them to ClickUp."""

from __future__ import annotations

import threading
import time
from datetime import date, timedelta

from PySide6.QtCore import QDate, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCalendarWidget, QCheckBox, QComboBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..core.clickup import due_group, due_text, send_todo, working_days_after
from ..core.wrapup import Todo
from . import theme

GROUPS = ["Overdue", "Today", "Tomorrow", "This week", "Later", "No date"]


def default_due(cfg, start: date | None = None) -> str:
    return working_days_after(start or date.today(), cfg.todos.default_days, cfg.todos.skip_weekends).isoformat()


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


class _Sent(QObject):
    done = Signal(int, bool, str, str, str)


def pick_date(parent, current: str) -> str | None:
    """A small calendar. Returns YYYY-MM-DD, "" for no date, or None if cancelled."""
    dlg = QDialog(parent)
    dlg.setWindowTitle("Due date")
    dlg.setStyleSheet(theme.STYLESHEET)
    lay = QVBoxLayout(dlg)
    cal = QCalendarWidget()
    cal.setGridVisible(False)
    if current:
        cal.setSelectedDate(QDate.fromString(current, "yyyy-MM-dd"))
    lay.addWidget(cal)
    result: list = [None]
    cal.activated.connect(lambda d: (result.__setitem__(0, d.toString("yyyy-MM-dd")), dlg.accept()))
    row = QHBoxLayout()
    none = QPushButton("No date")
    none.clicked.connect(lambda: (result.__setitem__(0, ""), dlg.accept()))
    ok = QPushButton("Set", objectName="PrimaryButton")
    ok.clicked.connect(lambda: (result.__setitem__(0, cal.selectedDate().toString("yyyy-MM-dd")), dlg.accept()))
    row.addWidget(none)
    row.addStretch()
    row.addWidget(ok)
    lay.addLayout(row)
    dlg.exec()
    return result[0]


class TaskRow(QWidget):
    def __init__(self, view: "TaskList", t: Todo, compact: bool):
        super().__init__(objectName="TaskRow")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.view, self.t = view, t
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 4, 4)
        lay.setSpacing(8)
        box = QCheckBox()
        box.setChecked(t.done)
        box.setToolTip("Done")
        box.toggled.connect(lambda on: view.set_done(t.id, on))
        lay.addWidget(box, 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        text = QLabel(t.text, objectName="Body")
        text.setWordWrap(True)
        if t.done:
            text.setStyleSheet(f"color:{theme.TEXT_MUTED}; text-decoration: line-through;")
        texts.addWidget(text)
        meta = []
        if t.job:
            meta.append(t.job if not compact else t.job.split(" - ")[0])
        elif t.client and t.client not in ("Internal", "Unsorted"):
            meta.append(t.client)
        if not compact and t.meeting:
            meta.append(f"from {t.meeting}")
        if t.clickup_id:
            meta.append("in ClickUp")
        if t.archived:
            meta.append("job closed")
        if meta:
            texts.addWidget(QLabel("  ·  ".join(meta), objectName="Subtitle", wordWrap=True))
        lay.addLayout(texts, 1)
        today = date.today()
        group = due_group(t.due, today)
        due = QPushButton(due_text(t.due, today) + (" ★" if t.due_said else ""),
                          objectName="Overdue" if group == "Overdue" else
                          "DueSoon" if t.due and (date.fromisoformat(t.due) - today).days < 3 else "DueLater")
        due.setStyleSheet("border:0; min-height:24px; padding:0 6px;")
        due.setToolTip("Deadline said in the meeting" if t.due_said else "Click to change the due date")
        due.setCursor(Qt.PointingHandCursor)
        due.clicked.connect(lambda: view.due_menu(t, due))
        lay.addWidget(due, 0, Qt.AlignTop)
        more = QPushButton("⋯", objectName="IconButton")
        more.clicked.connect(lambda: view.row_menu(t, more))
        lay.addWidget(more, 0, Qt.AlignTop)


class TaskList(QWidget):
    """compact=True: the home window's side panel (your open to-dos only)."""

    changed = Signal()

    def __init__(self, tray, compact: bool = False):
        super().__init__(objectName="Clear")
        self.tray = tray
        self.compact = compact
        self.show_done = False
        self.job_filter = ""
        self._sent = _Sent()
        self._sent.done.connect(self._on_sent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget(objectName="Clear")
        self.lay = QVBoxLayout(inner)
        self.lay.setContentsMargins(0, 0, 6, 0)
        self.lay.setSpacing(2)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setWidget(inner)
        outer.addWidget(sc, 1)
        self.status = QLabel("", objectName="Subtitle", wordWrap=True)
        outer.addWidget(self.status)
        self.refresh()

    # ---- content ---------------------------------------------------------------------
    def _items(self) -> list[Todo]:
        items = list(self.tray.todos.items)
        if not self.show_done:
            items = [t for t in items if not t.done and not t.archived]
        if self.job_filter:
            items = [t for t in items if (t.job or t.client) == self.job_filter]
        return items

    def refresh(self) -> None:
        _clear(self.lay)
        items = self._items()
        mine = [t for t in items if t.mine]
        today = date.today()
        if not mine:
            self.lay.addWidget(QLabel("Nothing on your list. To-dos from your meetings show up here, due the next "
                                      "working day unless a deadline was said.", objectName="Subtitle",
                                      wordWrap=True))
        for g in GROUPS:
            rows = sorted((t for t in mine if due_group(t.due, today) == g), key=lambda t: (t.due, t.id))
            if not rows:
                continue
            self.lay.addWidget(QLabel(f"{g.upper()}  ({len(rows)})", objectName="GroupLabel"))
            for t in rows:
                self.lay.addWidget(TaskRow(self, t, self.compact))
        if not self.compact:
            others = [t for t in items if not t.mine]
            if others:
                self.lay.addSpacing(12)
                self.lay.addWidget(QLabel("WAITING ON OTHERS", objectName="SectionLabel"))
                for owner in dict.fromkeys(t.owner or "Someone" for t in others):
                    rows = sorted((t for t in others if (t.owner or "Someone") == owner),
                                  key=lambda t: (t.due or "9999", t.id))
                    self.lay.addWidget(QLabel(f"{owner}  ({len(rows)})", objectName="GroupLabel"))
                    for t in rows:
                        self.lay.addWidget(TaskRow(self, t, self.compact))
        self.lay.addStretch()

    def _changed(self) -> None:
        self.changed.emit()
        QTimer.singleShot(0, self.tray.todos_changed)

    # ---- actions ----------------------------------------------------------------------
    def set_done(self, todo_id: int, done: bool) -> None:
        self.tray.todos.set_done(todo_id, done)
        QTimer.singleShot(500, self._changed)

    def due_menu(self, t: Todo, anchor: QWidget) -> None:
        m = QMenu(self)
        today = date.today()
        nxt = working_days_after(today, 1)
        monday = today + timedelta(days=(7 - today.weekday()) or 7)
        for label, value in (("Today", today.isoformat()), (f"Next working day ({nxt:%a})", nxt.isoformat()),
                             (f"Next week ({monday:%a %d %b})", monday.isoformat())):
            m.addAction(label, lambda v=value: self._set_due(t, v))
        m.addAction("Pick a date…", lambda: self._pick_due(t))
        m.addAction("No date", lambda: self._set_due(t, ""))
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _pick_due(self, t: Todo) -> None:
        d = pick_date(self, t.due)
        if d is not None:
            self._set_due(t, d)

    def _set_due(self, t: Todo, due: str) -> None:
        self.tray.todos.update(t.id, due=due, due_said=False)
        self._changed()

    def row_menu(self, t: Todo, anchor: QWidget) -> None:
        m = QMenu(self)
        cat = self.tray.catalog
        if t.clickup_url:
            m.addAction("Open in ClickUp", lambda: QDesktopServices.openUrl(QUrl(t.clickup_url)))
        elif cat.connected:
            m.addAction("Send to ClickUp", lambda: self.send([t]))
        m.addAction("Edit…", lambda: self._edit(t))
        m.addAction("Choose the job…", lambda: self._choose_job(t))
        if t.mine:
            m.addAction("It's someone else's…", lambda: self._owner(t))
        else:
            m.addAction("Make it mine", lambda: (self.tray.todos.update(t.id, mine=True, owner="Me"), self._changed()))
        if t.notes:
            m.addAction("Read the meeting notes", lambda: self.tray.show_notes(t.notes))
        m.addSeparator()
        m.addAction("Delete", lambda: (self.tray.todos.remove(t.id), self._changed()))
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _edit(self, t: Todo) -> None:
        text, ok = QInputDialog.getText(self, "Edit to-do", "To-do:", text=t.text)
        if ok and text.strip():
            self.tray.todos.update(t.id, text=text.strip())
            self._changed()

    def _owner(self, t: Todo) -> None:
        names = self.tray.todos.owners()
        name, ok = QInputDialog.getItem(self, "Whose is it?", "Waiting on:", names or [""], 0, True)
        if ok and name.strip():
            self.tray.todos.update(t.id, mine=False, owner=name.strip())
            self._changed()

    def _choose_job(self, t: Todo) -> None:
        jobs = [j.name for j in self.tray.catalog.for_client(t.client)] or self.tray.jobs.names(t.client)
        current = jobs.index(t.job) if t.job in jobs else 0
        name, ok = QInputDialog.getItem(self, "Which job?", "Job:", jobs or [""], current, True)
        if not ok:
            return
        job = self.tray.catalog.find(name)
        self.tray.todos.update(t.id, job=job.name if job else name.strip(), job_id=job.id if job else "",
                               client=job.client if job and job.client else t.client)
        self._changed()

    def send(self, todos: list[Todo]) -> None:
        self.status.setText("Sending to ClickUp…")
        cat = self.tray.catalog

        def work():
            cache: dict = {}           # one look at your personal list per batch
            for t in todos:
                ok, msg, tid, url = send_todo(cat, t, cache)
                self._sent.done.emit(t.id, ok, msg, tid, url)

        threading.Thread(target=work, name="clickup-send", daemon=True).start()

    def _on_sent(self, todo_id: int, ok: bool, msg: str, tid: str, url: str) -> None:
        if ok:
            self.tray.todos.update(todo_id, clickup_id=tid, clickup_url=url)
            self._changed()
        try:
            self.status.setText(msg)
        except RuntimeError:
            pass


class TasksWindow(QWidget):
    def __init__(self, tray):
        super().__init__(None, Qt.Window)
        self.tray = tray
        self.setWindowTitle("HeyListen: tasks")
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(820, 760)
        from .tray import app_icon
        self.setWindowIcon(app_icon())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 14)
        lay.setSpacing(10)
        top = QHBoxLayout()
        top.addWidget(QLabel("Tasks", objectName="Heading"))
        top.addStretch()
        self.filter = QComboBox()
        self.filter.currentIndexChanged.connect(self._filter)
        top.addWidget(self.filter)
        self.done_box = QCheckBox("Show done and closed jobs")
        self.done_box.toggled.connect(self._show_done)
        top.addWidget(self.done_box)
        lay.addLayout(top)
        days = tray.config.todos.default_days
        lay.addWidget(QLabel(f"Due {days} working day{'s' if days != 1 else ''} after the meeting unless a deadline "
                             "was said (★). Click a date to change it. Settings changes the default.",
                             objectName="Subtitle", wordWrap=True))
        add = QHBoxLayout()
        self.new = QLineEdit(placeholderText="Add a task and press Enter…")
        self.new.returnPressed.connect(self._add)
        add.addWidget(self.new, 1)
        self.send_all = QPushButton("Send my open tasks to ClickUp")
        self.send_all.clicked.connect(self._send_all)
        add.addWidget(self.send_all)
        lay.addLayout(add)
        self.list = TaskList(tray)
        lay.addWidget(self.list, 1)
        self.refresh()

    def refresh(self) -> None:
        current = self.filter.currentData()
        self.filter.blockSignals(True)
        self.filter.clear()
        self.filter.addItem("All jobs", "")
        for key in dict.fromkeys(t.job or t.client for t in self.tray.todos.items if (t.job or t.client)):
            self.filter.addItem(key, key)
        i = self.filter.findData(current)
        self.filter.setCurrentIndex(max(0, i))
        self.filter.blockSignals(False)
        pending = [t for t in self.tray.todos.open_mine() if not t.clickup_id]
        self.send_all.setVisible(self.tray.catalog.connected and bool(pending))
        self.send_all.setText(f"Send {len(pending)} to ClickUp")
        self.list.refresh()

    def _filter(self) -> None:
        self.list.job_filter = self.filter.currentData() or ""
        self.list.refresh()

    def _show_done(self, on: bool) -> None:
        self.list.show_done = on
        self.list.refresh()

    def _add(self) -> None:
        text = self.new.text().strip()
        if not text:
            return
        job = self.list.job_filter
        found = self.tray.catalog.find(job) if job else None
        self.tray.todos.add_many([Todo(0, text, "Me", True, meeting="", job=found.name if found else job,
                                       job_id=found.id if found else "",
                                       client=found.client if found else "",
                                       due=default_due(self.tray.config),
                                       created=time.strftime("%Y-%m-%d %H:%M"))])
        self.new.clear()
        self.tray.todos_changed()

    def _send_all(self) -> None:
        pending = [t for t in self.tray.todos.open_mine() if not t.clickup_id]
        if not self.tray.config.clickup.my_list:
            self.list.status.setText("Set your personal ClickUp list first: Settings > ClickUp > My tasks go to.")
            return
        if pending:
            self.list.send(pending)        # your personal list; the job's code goes in the name
