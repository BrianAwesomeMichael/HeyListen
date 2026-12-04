"""After the meeting: summary and to-dos, which client / type / job it belongs to,
how you did, and feedback on the suggestions you got. Or delete the meeting."""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QScrollArea, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ..core.feedback import VERDICTS
from ..core.meeting import type_names
from ..core.wrapup import Todo, WrapUp, make_wrapup, wrapup_markdown
from . import theme
from .review import ReviewPanel, engine_title

log = logging.getLogger(__name__)


class _Done(QObject):
    done = Signal(object)


class SuggestionRow(QFrame):
    def __init__(self, s: dict):
        super().__init__(objectName="TermCard")
        self.s = s
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(6)
        heard = s.get("heard") or []
        if heard:
            h = QLabel(f"{s.get('at', '')}  ·  Heard: “{heard[-1]}”", objectName="Subtitle")
            h.setWordWrap(True)
            lay.addWidget(h)
        t = QLabel(s["text"], objectName="SuggestText")
        t.setWordWrap(True)
        t.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(t)
        row = QHBoxLayout()
        self.verdict = QComboBox()
        self.verdict.addItem("How was this suggestion?", "")
        for key, text in VERDICTS.items():
            self.verdict.addItem(text, key)
        row.addWidget(self.verdict)
        self.better = QLineEdit(placeholderText="What I'd have said instead (optional)")
        row.addWidget(self.better, 1)
        lay.addLayout(row)


class WrapUpWindow(QWidget):
    def __init__(self, tray, engine, review_mode: str = "auto"):
        super().__init__(None, Qt.Window)
        self.tray = tray
        self.engine = engine
        self.cfg = engine.config
        self.result = WrapUp()
        self.finished = False
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("HeyListen: meeting wrap-up")
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(900, 860)
        self._done = _Done()
        self._done.done.connect(self.show_wrapup)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 20, 28, 16)
        lay.setSpacing(10)
        lay.addWidget(QLabel("MEETING WRAP-UP", objectName="SuggestLabel"))
        when = f"{engine.started_at:%A %d %B · %H:%M}" if engine.started_at else ""
        head = QLabel(engine_title(engine), objectName="Heading")
        head.setWordWrap(True)
        lay.addWidget(head)
        if when:
            lay.addWidget(QLabel(when, objectName="Subtitle"))

        # Which client / type / job this belongs to.
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        self.client = QComboBox(editable=True)
        clients = [engine.client] + [c for c in tray.client_folders() if c != engine.client] + ["Internal", "Unsorted"]
        for c in dict.fromkeys(clients):
            self.client.addItem(c)
        self.kind = QComboBox(editable=True)
        for k in dict.fromkeys(([engine.kind] if engine.kind else []) + type_names(self.cfg.meeting_types or None)):
            self.kind.addItem(k)
        self.job = QComboBox(editable=True)
        self.job.addItem("")
        for j in tray.jobs.names(engine.client):
            self.job.addItem(j)
        self.job.lineEdit().setPlaceholderText("Which job or project? (ClickUp later)")
        row = QHBoxLayout()
        row.addWidget(self.client, 1)
        row.addWidget(QLabel("Type", objectName="Body"))
        row.addWidget(self.kind, 1)
        form.addRow("Client", row)
        form.addRow("Job", self.job)
        lay.addLayout(form)

        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)

        # Tab 1: summary and to-dos.
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(4, 12, 4, 4)
        self.summary = QTextBrowser()
        self.summary.setMaximumHeight(260)
        l1.addWidget(self.summary)
        l1.addWidget(QLabel("TO-DOS  ·  tick the ones to add to your list (double-click to edit)",
                            objectName="SectionLabel"))
        self.todos = QListWidget()
        self.todos.setStyleSheet(f"QListWidget{{background:{theme.SURFACE};border-radius:8px;padding:6px;}}"
                                 "QListWidget::item{padding:6px;}")
        l1.addWidget(self.todos, 1)
        self.add_todo = QLineEdit(placeholderText="Add a to-do for yourself and press Enter…")
        self.add_todo.returnPressed.connect(self._add_todo)
        l1.addWidget(self.add_todo)
        self.tabs.addTab(t1, "Summary && to-dos")

        # Tab 2: how you did.
        self.review = None
        if self.cfg.coach.after_meeting != "off":
            t2 = QWidget()
            l2 = QVBoxLayout(t2)
            l2.setContentsMargins(4, 12, 4, 4)
            self.review = ReviewPanel(tray, engine, auto=(review_mode == "auto"))
            l2.addWidget(self.review)
            self.tabs.addTab(t2, "How you did")

        # Tab 3: feedback on suggestions.
        self.sugg_rows: list[SuggestionRow] = []
        history = engine.suggester.history
        if history:
            t3 = QWidget()
            l3 = QVBoxLayout(t3)
            l3.setContentsMargins(4, 12, 4, 4)
            l3.addWidget(QLabel("Rate them so later suggestions fit you better. Misheard = the transcript was wrong, "
                                "not the suggestion.", objectName="Subtitle", wordWrap=True))
            inner = QWidget(objectName="Clear")
            il = QVBoxLayout(inner)
            il.setContentsMargins(0, 0, 6, 0)
            il.setSpacing(10)
            for s in history:
                r = SuggestionRow(s)
                self.sugg_rows.append(r)
                il.addWidget(r)
            il.addStretch()
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setWidget(inner)
            l3.addWidget(sc, 1)
            self.tabs.addTab(t3, f"Suggestions ({len(history)})")

        buttons = QHBoxLayout()
        delete = QPushButton("Delete this meeting", objectName="EndButton")
        delete.setToolTip("Delete the notes, screenshots and review of this meeting")
        delete.clicked.connect(self.delete_meeting)
        buttons.addWidget(delete)
        buttons.addStretch()
        self.status = QLabel("", objectName="Subtitle")
        buttons.addWidget(self.status)
        notes = QPushButton("Open notes")
        notes.clicked.connect(self.open_notes)
        notes.setEnabled(engine.notes is not None)
        save = QPushButton("Save && close", objectName="PrimaryButton")
        save.clicked.connect(self.save)
        buttons.addWidget(notes)
        buttons.addWidget(save)
        lay.addLayout(buttons)

        self.start_wrapup()

    # ---- summary ---------------------------------------------------------------------------
    def start_wrapup(self) -> None:
        ok, why = self.engine.claude.available()
        if not ok:
            self.summary.setMarkdown(f"_No summary: {why}. You can still add to-dos below._")
            return
        self.summary.setMarkdown("_Claude is writing the summary and finding the to-dos…_")
        e, cfg = self.engine, self.cfg
        me = e.my_display() if e.mic_is_me() else (e.guess_me() or cfg.suggestions.my_name)
        lines = e.review_lines(me or "")
        names = set(e.suggester.names) | ({cfg.suggestions.my_name} if cfg.suggestions.my_name else set())

        def work():
            self._done.done.emit(make_wrapup(lines, e.meeting, e.claude, e.redactor, names,
                                             cfg.suggestions.my_name, cfg.company.about))

        threading.Thread(target=work, name="wrapup", daemon=True).start()

    def show_wrapup(self, w: WrapUp) -> None:
        if not self.isVisible():
            return
        self.result = w
        if w.error:
            self.summary.setMarkdown(f"_No summary: {w.error}_")
            return
        self.summary.setMarkdown(w.summary or "_Nothing to summarize._")
        for t in w.todos:
            self._todo_item(t)
        if w.job and not self.job.currentText():
            self.job.setEditText(w.job)

    def _todo_item(self, t: Todo) -> None:
        text = t.text if t.mine or not t.owner else f"{t.text}   ({t.owner})"
        item = QListWidgetItem(("→  " if t.mine else "") + text)
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsEditable)
        item.setCheckState(Qt.Checked if t.mine else Qt.Unchecked)
        item.setData(Qt.UserRole, t)
        if t.mine:
            f = item.font()
            f.setBold(True)
            item.setFont(f)
        self.todos.addItem(item)

    def _add_todo(self) -> None:
        text = self.add_todo.text().strip()
        if text:
            self._todo_item(Todo(0, text, "Me", True))
            self.add_todo.clear()

    # ---- actions -----------------------------------------------------------------------------
    def chosen_todos(self) -> list[Todo]:
        out = []
        for i in range(self.todos.count()):
            item = self.todos.item(i)
            t: Todo = item.data(Qt.UserRole)
            t.text = item.text().removeprefix("→  ").split("   (")[0].strip()
            if item.checkState() == Qt.Checked:
                t.mine = True
                out.append(t)
        return out

    def save(self) -> None:
        if self.finished:
            return
        self.finished = True
        e = self.engine
        client = self.client.currentText().strip() or e.client
        kind = self.kind.currentText().strip()
        job = self.job.currentText().strip()
        title = engine_title(e)
        todos = self.chosen_todos()
        for t in todos:
            t.meeting, t.client, t.job = title, client, job
        if todos:
            self.tray.todos.add_many(todos)
        if job:
            self.tray.jobs.use(job, client)
        n = e.notes
        if n is not None and not e.off_record:
            n.kind, n.job = kind, job
            all_todos = [self.todos.item(i).data(Qt.UserRole) for i in range(self.todos.count())]
            md = wrapup_markdown(self.result, all_todos)
            n.extra_sections = [md] if md else []
            if client != e.client:
                n.move_to(self.cfg.notes_path / client)
                e.client = client
            else:
                n.write()
        fb = e.suggester.feedback
        for r in self.sugg_rows:
            verdict = r.verdict.currentData()
            if verdict and fb is not None:
                fb.add(r.s["text"], verdict, better=r.better.text().strip(), meeting=title, heard=r.s.get("heard"))
        self.tray.after_wrapup()
        self.close()

    def delete_meeting(self) -> None:
        box = QMessageBox(QMessageBox.Warning, "Delete this meeting?",
                          "This deletes the notes, screenshots and review of this meeting. It can't be undone.",
                          QMessageBox.Cancel, self)
        box.setStyleSheet(theme.STYLESHEET)
        yes = box.addButton("Delete", QMessageBox.DestructiveRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        self.engine.delete_meeting()
        if self.review is not None and self.review.saved is not None:
            self.tray.history.remove(self.review.saved)
        self.finished = True
        self.tray.after_wrapup()
        self.close()

    def open_notes(self) -> None:
        n = self.engine.notes
        if n is not None and n.path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(n.path)))

    def closeEvent(self, e):
        if not self.finished:
            self.save()          # closing the window keeps everything, like Save & close
        super().closeEvent(e)
