"""After the meeting: summary and to-dos, which client / type / job it belongs to,
how you did, and feedback on the suggestions you got. Or delete the meeting."""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QScrollArea, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ..core.clickup import Job, code_in
from ..core.feedback import VERDICTS
from ..core.meeting import type_names
from ..core.wrapup import Todo, WrapUp, make_wrapup, wrapup_markdown
from . import theme
from .rate import Thumbs
from .review import ReviewPanel, engine_title
from .tasks import default_due, pick_date
from ..osnames import ON_THIS_COMPUTER

log = logging.getLogger(__name__)


class _Done(QObject):
    done = Signal(object)


class SuggestionRow(QFrame):
    def __init__(self, s: dict, rated: dict | None = None):
        super().__init__(objectName="TermCard")
        self.s = s
        self.rated = rated              # already rated during the meeting (👍 / 👎 on the card)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(6)
        heard = s.get("heard") or []
        if heard:
            who = {"local": ON_THIS_COMPUTER, "claude": "Claude"}.get(s.get("source", ""), "")
            h = QLabel(f"{s.get('at', '')}{'  ·  ' + who if who else ''}  ·  Heard: “{heard[-1]}”",
                       objectName="Subtitle")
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
        if rated:
            self.verdict.setCurrentIndex(max(0, self.verdict.findData(rated.get("verdict", ""))))
            self.better.setText(rated.get("better", ""))

    def changed(self) -> bool:
        if not self.verdict.currentData():
            return False
        r = self.rated or {}
        return (self.verdict.currentData(), self.better.text().strip()) != (r.get("verdict"), r.get("better", ""))
        lay.addLayout(row)


class TodoRow(QFrame):
    """One to-do in the wrap-up: keep it?, the text, whose it is, and when it's due."""

    def __init__(self, win: "WrapUpWindow", t: Todo):
        super().__init__(objectName="TaskRow")
        self.win, self.t = win, t
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 3, 6, 3)
        lay.setSpacing(8)
        self.keep = QCheckBox()
        self.keep.setChecked(True)
        self.keep.setToolTip("Keep this to-do (untick to drop it)")
        lay.addWidget(self.keep)
        self.text = QLineEdit(t.text)
        lay.addWidget(self.text, 1)
        self.owner = QComboBox(editable=True)
        self.owner.setMinimumWidth(150)
        for name in win.owner_names(t.owner):
            self.owner.addItem(name)
        self.owner.setCurrentText("Me" if t.mine else (t.owner or "Me"))
        self.owner.currentTextChanged.connect(lambda _: QTimer.singleShot(0, win.regroup))
        lay.addWidget(self.owner)
        self.due = QPushButton(objectName="SmallButton")
        self.due.clicked.connect(self._pick)
        lay.addWidget(self.due)
        self._show_due()

    @property
    def mine(self) -> bool:
        return self.owner.currentText().strip().lower() in ("me", "", self.win.my_first)

    def _show_due(self) -> None:
        d = self.t.due
        self.due.setText((f"Due {date.fromisoformat(d):%a %d %b}" if d else "No date") + (" ★" if self.t.due_said else ""))
        self.due.setToolTip("Said in the meeting" if self.t.due_said else "Default turnaround; click to change")

    def _pick(self) -> None:
        d = pick_date(self, self.t.due)
        if d is not None:
            self.t.due, self.t.due_said = d, False
            self._show_due()

    def todo(self) -> Todo:
        t = self.t
        t.text = self.text.text().strip()
        owner = self.owner.currentText().strip()
        t.mine = self.mine
        t.owner = "Me" if t.mine else owner
        return t


class WrapUpWindow(QWidget):
    def __init__(self, tray, engine, review_mode: str = "auto"):
        super().__init__(None, Qt.Window)
        self.tray = tray
        self.engine = engine
        self.cfg = engine.config
        self.catalog = tray.catalog
        self.result = WrapUp()
        self.finished = False
        self.rows: list[TodoRow] = []
        me = self.cfg.suggestions.my_name.strip()
        self.my_first = me.split()[0].lower() if me else "me"
        self.meeting_day = (engine.started_at or datetime.now()).date()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("HeyListen: meeting wrap-up")
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(940, 860)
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
        clients = [engine.client] + self.catalog.clients() + \
            [c for c in tray.client_folders() if c != engine.client] + ["Internal", "Unsorted"]
        for c in dict.fromkeys(c for c in clients if c):
            self.client.addItem(c)
        self.kind = QComboBox(editable=True)
        for k in dict.fromkeys(([engine.kind] if engine.kind else []) + type_names(self.cfg.meeting_types or None)):
            self.kind.addItem(k)
        self.job = QComboBox(editable=True)
        self._fill_jobs(engine.client)
        self.job.lineEdit().setPlaceholderText("Which job? Type its code (like ACM101) or pick one" if self.catalog.jobs
                                               else "Which job? (connect ClickUp in Settings to pick from your jobs)")
        self.where = QLabel("", objectName="Subtitle")
        self.job.currentTextChanged.connect(self._job_changed)
        guess = self.catalog.guess(engine_title(engine), engine.client)
        if guess is not None:
            self._set_job(guess.name)
        row = QHBoxLayout()
        row.addWidget(self.client, 1)
        row.addWidget(QLabel("Type", objectName="Body"))
        row.addWidget(self.kind, 1)
        form.addRow("Client", row)
        form.addRow("Job", self.job)
        form.addRow("", self.where)
        self.client.currentTextChanged.connect(lambda _: self._show_where())
        lay.addLayout(form)
        self._show_where()

        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)

        # Tab: summary.
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(4, 12, 4, 4)
        self.summary = QTextBrowser()
        l1.addWidget(self.summary, 1)
        rate_row = QHBoxLayout()
        rate_row.addStretch()
        rate_row.addWidget(QLabel("How was this summary?", objectName="Subtitle"))
        self.summary_thumbs = Thumbs(self._rate_summary, "this summary", ask_note=True)
        self.summary_thumbs.setEnabled(False)
        rate_row.addWidget(self.summary_thumbs)
        l1.addLayout(rate_row)
        self.tabs.addTab(t1, "Summary")

        # Tab: to-dos, yours and other people's.
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(4, 12, 4, 4)
        days = self.cfg.todos.default_days
        l2.addWidget(QLabel(f"Due {days} working day{'s' if days != 1 else ''} after the meeting unless a deadline "
                            "was said (★). Change whose it is with the name box; untick to drop one.",
                            objectName="Subtitle", wordWrap=True))
        inner = QWidget(objectName="Clear")
        self.todo_lay = QVBoxLayout(inner)
        self.todo_lay.setContentsMargins(0, 0, 6, 0)
        self.todo_lay.setSpacing(2)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(inner)
        l2.addWidget(sc, 1)
        self.add_todo = QLineEdit(placeholderText="Add a to-do for yourself and press Enter…")
        self.add_todo.returnPressed.connect(self._add_todo)
        l2.addWidget(self.add_todo)
        self.to_clickup = QCheckBox("Add my to-dos to my personal ClickUp list (under client ▸ job)")
        self.to_clickup.setChecked(self.cfg.clickup.add_my_todos)
        self.to_clickup.setVisible(self.catalog.connected)
        l2.addWidget(self.to_clickup)
        self.todo_tab = self.tabs.addTab(t2, "To-dos")
        self.regroup()

        # Tab: how you did.
        self.review = None
        if self.cfg.coach.after_meeting != "off":
            t3 = QWidget()
            l3 = QVBoxLayout(t3)
            l3.setContentsMargins(4, 12, 4, 4)
            self.review = ReviewPanel(tray, engine, auto=(review_mode == "auto"))
            l3.addWidget(self.review)
            self.tabs.addTab(t3, "How you did")

        # Tab: feedback on suggestions.
        self.sugg_rows: list[SuggestionRow] = []
        history = engine.suggester.history
        if history:
            t4 = QWidget()
            l4 = QVBoxLayout(t4)
            l4.setContentsMargins(4, 12, 4, 4)
            l4.addWidget(QLabel("Rate them so later suggestions fit you better. Misheard = the transcript was wrong, "
                                "not the suggestion.", objectName="Subtitle", wordWrap=True))
            inner4 = QWidget(objectName="Clear")
            il = QVBoxLayout(inner4)
            il.setContentsMargins(0, 0, 6, 0)
            il.setSpacing(10)
            fb = engine.suggester.feedback
            for s in history:
                r = SuggestionRow(s, fb.verdict_of(s["text"]) if fb is not None else None)
                self.sugg_rows.append(r)
                il.addWidget(r)
            il.addStretch()
            sc4 = QScrollArea()
            sc4.setWidgetResizable(True)
            sc4.setWidget(inner4)
            l4.addWidget(sc4, 1)
            self.tabs.addTab(t4, f"Suggestions ({len(history)})")

        buttons = QHBoxLayout()
        delete = QPushButton("Delete this meeting", objectName="EndButton")
        delete.setToolTip("Delete the notes, screenshots and review of this meeting")
        delete.clicked.connect(self.delete_meeting)
        buttons.addWidget(delete)
        buttons.addStretch()
        self.status = QLabel("", objectName="Subtitle")
        buttons.addWidget(self.status)
        notes = QPushButton("Read the notes")
        notes.clicked.connect(self.open_notes)
        notes.setEnabled(engine.notes is not None)
        save = QPushButton("Save && close", objectName="PrimaryButton")
        save.clicked.connect(self.save)
        buttons.addWidget(notes)
        buttons.addWidget(save)
        lay.addLayout(buttons)

        self.start_wrapup()

    # ---- job and client ------------------------------------------------------------------
    def _fill_jobs(self, client: str) -> None:
        current = self.job.currentText()
        self.job.blockSignals(True)
        self.job.clear()
        self.job.addItem("")
        jobs = self.catalog.for_client(client)
        for j in jobs:
            self.job.addItem(f"{j.name}   ·   {j.client}" if j.client and j.client != client else j.name, j.name)
        for name in self.tray.jobs.names(client):
            if not self.catalog.find(name):
                self.job.addItem(name, name)
        self.job.setEditText(current)
        self.job.blockSignals(False)

    def _set_job(self, name: str) -> None:
        i = self.job.findData(name)
        if i >= 0:
            self.job.setCurrentIndex(i)
        else:
            self.job.setEditText(name)
        self._job_changed()

    def job_name(self) -> str:
        text = self.job.currentText().split("   ·   ")[0].strip()
        found = self.catalog.find(text)
        return found.name if found else text

    def _job_changed(self, *_):
        name = self.job_name()
        client = self.catalog.client_of(name) if name else ""
        if client and self.client.currentText() != client:
            self.client.setCurrentText(client)       # a job's code says which client it is
        self._show_where()

    def _target_folder(self):
        client = self.client.currentText().strip() or self.engine.client
        folder = self.cfg.notes_path / client
        job = self.catalog.find(self.job_name())
        if job is not None:
            folder = folder / job.folder
        elif self.job_name() and code_in(self.job_name()):
            folder = folder / Job("", code_in(self.job_name()), "", client).folder
        return folder

    def _show_where(self) -> None:
        target = self._target_folder()
        try:
            parts = (self.cfg.notes_path.name,) + target.relative_to(self.cfg.notes_path).parts
        except ValueError:
            parts = target.parts
        self.where.setText("Notes go in:  " + "  ›  ".join(parts))

    # ---- summary ---------------------------------------------------------------------------
    def start_wrapup(self) -> None:
        ok, why = self.engine.claude.available()
        if not ok:
            self.summary.setMarkdown(f"_No summary: {why}. You can still add to-dos on the To-dos tab._")
            return
        writer = "The local model" if getattr(self.engine.claude, "is_local", False) else "Claude"
        self.summary.setMarkdown(f"_{writer} is writing the summary and finding the to-dos…_")
        e, cfg = self.engine, self.cfg
        me = e.my_display() if e.mic_is_me() else (e.guess_me() or cfg.suggestions.my_name)
        lines = e.review_lines(me or "")
        names = set(e.suggester.names) | ({cfg.suggestions.my_name} if cfg.suggestions.my_name else set())

        def work():
            fb = e.suggester.feedback
            self._done.done.emit(make_wrapup(lines, e.meeting, e.claude, e.redactor, names,
                                             cfg.suggestions.my_name, cfg.company.about, when=e.started_at,
                                             guidance=fb.summary_block() if fb is not None else ""))

        threading.Thread(target=work, name="wrapup", daemon=True).start()

    def show_wrapup(self, w: WrapUp) -> None:
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            return
        self.result = w
        if w.error:
            self.summary.setMarkdown(f"_No summary: {w.error}_")
            return
        self.summary.setMarkdown(w.summary or "_Nothing to summarize._")
        self.summary_thumbs.setEnabled(bool(w.summary))
        for t in w.todos:
            if not t.due:
                t.due = default_due(self.cfg, self.meeting_day)
            self.rows.append(TodoRow(self, t))
        self.regroup()
        if w.job and not self.job_name():
            guess = self.catalog.guess(engine_title(self.engine), self.client.currentText(), w.job)
            self._set_job(guess.name if guess else w.job)

    # ---- to-dos -------------------------------------------------------------------------------
    def owner_names(self, extra: str = "") -> list[str]:
        e = self.engine
        names = ["Me"] + ([extra] if extra and extra.lower() != "me" else [])
        if e.meeting is not None:
            names += [p.name for p in e.meeting.attendees if p.name]
        names += [v[0] for v in e.voices() if not v[0].startswith(("Speaker ", "Room", "Meeting"))]
        me = self.cfg.suggestions.my_name.strip().lower()
        return [n for n in dict.fromkeys(names) if n == "Me" or not me or n.lower().split()[0] != me.split()[0]]

    def regroup(self) -> None:
        lay = self.todo_lay
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None and not isinstance(w, TodoRow):
                w.hide()
                w.deleteLater()
        mine = [r for r in self.rows if r.mine]
        others = [r for r in self.rows if not r.mine]
        lay.addWidget(QLabel(f"YOURS  ({len(mine)})", objectName="GroupLabel"))
        if not mine:
            lay.addWidget(QLabel("Nothing for you yet." if self.result.summary or self.result.error
                                 else "Waiting for the summary…", objectName="Subtitle"))
        for r in mine:
            lay.addWidget(r)
        if others:
            for owner in dict.fromkeys(r.owner.currentText().strip() or "Someone" for r in others):
                group = [r for r in others if (r.owner.currentText().strip() or "Someone") == owner]
                lay.addWidget(QLabel(f"{owner.upper()}  ({len(group)})", objectName="GroupLabel"))
                for r in group:
                    lay.addWidget(r)
        lay.addStretch()
        self.tabs.setTabText(self.todo_tab, f"To-dos ({len(mine)} yours" + (f", {len(others)} others)" if others else ")"))

    def _add_todo(self) -> None:
        text = self.add_todo.text().strip()
        if text:
            self.rows.append(TodoRow(self, Todo(0, text, "Me", True, due=default_due(self.cfg, self.meeting_day))))
            self.add_todo.clear()
            self.regroup()

    def chosen_todos(self) -> list[Todo]:
        return [r.todo() for r in self.rows if r.keep.isChecked() and r.text.text().strip()]

    # ---- actions -----------------------------------------------------------------------------
    def save(self) -> None:
        if self.finished:
            return
        self.finished = True
        e = self.engine
        client = self.client.currentText().strip() or e.client
        kind = self.kind.currentText().strip()
        job_name = self.job_name()
        job = self.catalog.find(job_name)
        title = engine_title(e)
        n = e.notes
        target = self._target_folder()
        if n is not None and not e.off_record:
            n.kind, n.job = kind, job_name
            todos_all = self.chosen_todos()
            md = wrapup_markdown(self.result, todos_all)
            n.extra_sections = [md] if md else []
            try:
                if target != n.folder:
                    n.move_to(target)
                else:
                    n.write()
            except OSError:
                log.exception("Could not move the notes to %s", target)
                n.write()
            e.client = client
            saved = self.review.saved if self.review is not None else None
            if saved is not None and saved.notes != str(n.path):
                saved.notes = str(n.path)          # the notes moved to the job's folder
                self.tray.history.save()
        todos = self.chosen_todos()
        for t in todos:
            t.meeting, t.client, t.job = title, client, job_name
            t.job_id = job.id if job else ""
            t.notes = str(n.path) if n is not None and not e.off_record else ""
            t.due = t.due or default_due(self.cfg, self.meeting_day)
        if todos:
            self.tray.todos.add_many(todos)
        if job_name:
            self.tray.jobs.use(job_name, client)
        fb = e.suggester.feedback
        for r in self.sugg_rows:
            verdict = r.verdict.currentData()
            if fb is not None and r.changed():
                fb.add(r.s["text"], verdict, better=r.better.text().strip(), meeting=title, heard=r.s.get("heard"),
                       source=r.s.get("source", "claude"))
        if self.catalog.connected and self.to_clickup.isChecked():
            self.tray.send_todos([t for t in todos if t.mine])
        self.tray.after_wrapup()
        self.close()

    def _rate_summary(self, verdict: str, note: str, better: str) -> None:
        w = self.result
        if w is not None and w.summary:
            src = "local" if getattr(self.engine.claude, "is_local", False) else "claude"
            self.engine.rate("summary", w.summary.strip()[:600], verdict, src, note, better)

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
        if n is not None:
            n.write()
            self.tray.show_notes(str(n.path))

    def closeEvent(self, e):
        if not self.finished:
            self.save()          # closing the window keeps everything, like Save & close
        super().closeEvent(e)
