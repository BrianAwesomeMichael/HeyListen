"""Home window: what to set up, today's meetings and agenda, recent notes, and
how you're doing (your last performance review)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .. import startup
from ..core.knowledge import reference_folders
from ..core.llm import Claude
from ..core.meeting import Meeting
from . import theme


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            item.widget().hide()          # deleteLater only happens on the next event loop pass
            item.widget().deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


def _label(text: str, name: str = "Body", wrap: bool = True) -> QLabel:
    lab = QLabel(text, objectName=name)
    lab.setWordWrap(wrap)
    return lab


def card(title: str) -> tuple[QWidget, QVBoxLayout]:
    w = QWidget(objectName="Card")
    w.setAttribute(Qt.WA_StyledBackground, True)
    lay = QVBoxLayout(w)
    lay.setContentsMargins(18, 14, 18, 16)
    lay.setSpacing(8)
    lay.addWidget(QLabel(title, objectName="SectionLabel"))
    return w, lay


def recent_notes(root: Path, limit: int = 6) -> list[Path]:
    if not root.exists():
        return []
    files = list(root.glob("*.md")) + [p for p in root.glob("*/*.md") if not p.parent.name.startswith("_")]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:limit]


class HomeWindow(QWidget):
    def __init__(self, tray):
        super().__init__(None, Qt.Window)
        self.tray = tray
        self.selected_id: str | None = None
        self.setWindowTitle("HeyListen")
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(1120, 720)
        from .tray import app_icon
        self.setWindowIcon(app_icon())

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget(objectName="Header")
        header.setAttribute(Qt.WA_StyledBackground, True)
        header.setFixedHeight(76)
        h = QHBoxLayout(header)
        h.setContentsMargins(24, 0, 20, 0)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addStretch()
        titles.addWidget(QLabel("HeyListen", objectName="Heading"))
        self.subtitle = QLabel("", objectName="Subtitle")
        titles.addWidget(self.subtitle)
        titles.addStretch()
        h.addLayout(titles)
        h.addStretch()
        self.listen_btn = QPushButton("Start listening now", objectName="PrimaryButton")
        self.listen_btn.clicked.connect(self._listen_now)
        notes_btn = QPushButton("Notes folder")
        notes_btn.clicked.connect(tray.open_notes)
        settings_btn = QPushButton("Settings")
        settings_btn.clicked.connect(lambda: tray.open_settings())
        for b in (self.listen_btn, notes_btn, settings_btn):
            h.addWidget(b)
        root.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(16)

        # Left: today's meetings and the selected meeting's agenda.
        left = QVBoxLayout()
        left.setSpacing(16)
        self.today_card, self.today_lay = card("TODAY")
        left.addWidget(self.today_card)
        self.detail_card, self.detail_lay = card("AGENDA")
        left.addWidget(self.detail_card, 1)
        body.addLayout(left, 3)

        # Right: setup, coaching, notes.
        right_w = QWidget(objectName="Clear")
        right = QVBoxLayout(right_w)
        right.setContentsMargins(0, 0, 6, 0)
        right.setSpacing(16)
        self.setup_card, self.setup_lay = card("GET SET UP")
        right.addWidget(self.setup_card)
        self.todo_card, self.todo_lay = card("MY TO-DOS")
        right.addWidget(self.todo_card)
        self.coach_card, self.coach_lay = card("HOW YOU'RE DOING")
        right.addWidget(self.coach_card)
        self.notes_card, self.notes_lay = card("RECENT NOTES")
        right.addWidget(self.notes_card)
        right.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(right_w)
        body.addWidget(scroll, 2)
        root.addLayout(body, 1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(60_000)
        self.refresh()

    # ---- content -------------------------------------------------------------------------
    def refresh(self) -> None:
        now = datetime.now()
        cal = self.tray.calendar
        meetings = [m for m in cal.meetings if m.start.date() == now.date() or m.end > now]
        listening = self.tray.engine is not None
        self.listen_btn.setText("Show captions" if listening else "Start listening now")
        n_left = sum(1 for m in meetings if m.end > now)
        bits = [f"{now:%A %d %B}"]
        if cal.configured:
            bits.append(f"{n_left} meeting{'s' if n_left != 1 else ''} left today" if n_left else "No more meetings today")
            bits.append(cal.status.replace("Calendar: ", "calendar "))
        if listening:
            bits.append("listening now")
        self.subtitle.setText("  ·  ".join(bits))
        self._fill_today(meetings, now)
        self._fill_setup()
        self._fill_todos()
        self._fill_coach()
        self._fill_notes()

    def _fill_today(self, meetings: list[Meeting], now: datetime) -> None:
        _clear(self.today_lay)
        self.today_lay.addWidget(QLabel("TODAY", objectName="SectionLabel"))
        if not self.tray.calendar.configured:
            self.today_lay.addWidget(_label("Your calendar is not connected yet, so there is nothing to show here."))
            b = QPushButton("Connect Google Calendar", objectName="PrimaryButton")
            b.clicked.connect(lambda: self.tray.open_settings("calendar"))
            self.today_lay.addWidget(b, 0, Qt.AlignLeft)
            self._fill_detail(None)
            return
        if not meetings:
            self.today_lay.addWidget(_label("No meetings on your calendar for the rest of today.", "Subtitle"))
            self._fill_detail(None)
            return
        group = QButtonGroup(self.today_card)
        group.setExclusive(True)
        ids = [m.id for m in meetings]
        if self.selected_id not in ids:
            current = self.tray.calendar.current_or_next(now)
            nxt = next((m for m in meetings if m.end > now), None)
            self.selected_id = (current or nxt or meetings[0]).id
        for m in meetings:
            past = m.end <= now
            client = f"   ·   {m.client}" if m.client not in ("Unsorted", "Internal", "Other") else ""
            tag = "   ·   now" if m.start <= now < m.end else ""
            b = QPushButton(f"{m.start:%H:%M}–{m.end:%H:%M}    {m.title}{client}{tag}",
                            objectName="MeetingPast" if past else "MeetingRow", checkable=True)
            b.setChecked(m.id == self.selected_id)
            b.clicked.connect(lambda _=False, m=m: self._select(m))
            group.addButton(b)
            self.today_lay.addWidget(b)
        sel = next((m for m in meetings if m.id == self.selected_id), None)
        self._fill_detail(sel)

    def _select(self, m: Meeting) -> None:
        self.selected_id = m.id
        self._fill_detail(m)

    def _fill_detail(self, m: Meeting | None) -> None:
        _clear(self.detail_lay)
        if m is None:
            self.detail_lay.addWidget(QLabel("AGENDA", objectName="SectionLabel"))
            self.detail_lay.addWidget(_label("Pick a meeting to see its agenda and who is coming.", "Subtitle"))
            self.detail_lay.addStretch()
            return
        self.detail_lay.addWidget(QLabel(m.title, objectName="Title", wordWrap=True))
        sub = m.when() + (f"  ·  {m.client}" if m.client not in ("Unsorted", "Other") else "") + \
            (f"  ·  {m.kind}" if m.kind else "")
        self.detail_lay.addWidget(_label(sub, "Subtitle"))
        if m.external:
            self.detail_lay.addWidget(_label("With: " + ", ".join(p.name for p in m.external)))
        if m.internal:
            self.detail_lay.addWidget(_label("Us: " + ", ".join(p.name for p in m.internal), "Subtitle"))
        self.detail_lay.addSpacing(6)
        self.detail_lay.addWidget(QLabel("AGENDA", objectName="SectionLabel"))
        if m.agenda:
            for a in m.agenda:
                self.detail_lay.addWidget(_label(f"•  {a}"))
        else:
            self.detail_lay.addWidget(_label("No agenda in the invite. Decide what you need out of this meeting "
                                             "before it starts.", "Subtitle"))
        goals = self._goals()
        if goals:
            self.detail_lay.addSpacing(6)
            self.detail_lay.addWidget(QLabel("YOUR GOALS FROM LAST REVIEW", objectName="SectionLabel"))
            for g in goals:
                self.detail_lay.addWidget(_label(f"→  {g}"))
        self.detail_lay.addStretch()
        row = QHBoxLayout()
        start = QPushButton("Start listening", objectName="PrimaryButton")
        start.clicked.connect(lambda: self.tray.start_listening(m))
        start.setEnabled(self.tray.engine is None and m.end > datetime.now())
        row.addWidget(start)
        if m.join_url:
            join = QPushButton("Join call")
            join.clicked.connect(lambda: (QDesktopServices.openUrl(QUrl(m.join_url)), self.tray.start_listening(m)))
            row.addWidget(join)
        row.addStretch()
        self.detail_lay.addLayout(row)

    def _goals(self) -> list[str]:
        r = self.tray.history.latest()
        return r.goals[:3] if r else []

    def _setup_items(self) -> list[tuple[bool, str, str, callable]]:
        cfg = self.tray.config
        cal = self.tray.calendar
        cal_ok = cal.configured and not cal.status.startswith("Calendar error")
        claude_ok, claude_why = Claude(cfg.cloud).available()
        try:
            boot = (startup.startup_folder() / startup.SHORTCUT).exists()
        except KeyError:
            boot = True
        refs = any(f.is_dir() and any(f.iterdir())
                   for f in reference_folders(cfg.notes_path, "", cfg.knowledge.folder_name) if f.exists())
        return [
            (cal_ok, "Connect your Google Calendar",
             cal.status if cal.configured else "For reminders, agendas and who's who", lambda: self.tray.open_settings("calendar")),
            (bool(cfg.suggestions.my_name), "Tell it your name",
             "So it knows which voice is you and when you're asked something", lambda: self.tray.open_settings("name")),
            (claude_ok, "Connect Claude",
             "For suggested replies and your performance reviews" if not claude_ok else claude_why,
             lambda: self.tray.open_settings("claude")),
            (boot, "Start with Windows", "So reminders work without you starting it", self._install_startup),
            (refs, "Add reference documents (optional)", "Talking points, product facts: used in suggestions",
             self.tray.add_reference_docs),
        ]

    def _install_startup(self) -> None:
        try:
            startup.install()
        finally:
            self.refresh()

    def _fill_setup(self) -> None:
        _clear(self.setup_lay)
        self.setup_lay.addWidget(QLabel("GET SET UP", objectName="SectionLabel"))
        items = self._setup_items()
        todo = [i for i in items if not i[0]]
        self.setup_card.setVisible(bool(todo))
        for done, title, detail, action in items:
            row = QHBoxLayout()
            row.addWidget(QLabel("✓" if done else "○", objectName="Done" if done else "Todo"), 0, Qt.AlignTop)
            texts = QVBoxLayout()
            texts.setSpacing(0)
            texts.addWidget(_label(title, "Title" if not done else "Body"))
            texts.addWidget(_label(detail, "Subtitle"))
            row.addLayout(texts, 1)
            if not done:
                b = QPushButton("Set up")
                b.clicked.connect(action)
                row.addWidget(b, 0, Qt.AlignVCenter)
            self.setup_lay.addLayout(row)

    def _fill_todos(self) -> None:
        _clear(self.todo_lay)
        self.todo_lay.addWidget(QLabel("MY TO-DOS", objectName="SectionLabel"))
        items = self.tray.todos.open_mine()
        self.todo_card.setVisible(bool(items))
        for t in items[-12:]:
            row = QHBoxLayout()
            box = QCheckBox(t.text)
            box.setToolTip(f"From {t.meeting}" + (f" · {t.job}" if t.job else "") + (f" · {t.created}" if t.created else "")
                           + "\nTick when done")
            box.toggled.connect(lambda on, i=t.id: (self.tray.todos.set_done(i, on), QTimer.singleShot(600, self.refresh)))
            row.addWidget(box, 1)
            sub = " · ".join(x for x in (t.client if t.client not in ("Internal", "Unsorted") else "", t.job) if x)
            if sub:
                row.addWidget(QLabel(sub, objectName="Subtitle"))
            self.todo_lay.addLayout(row)

    def _fill_coach(self) -> None:
        _clear(self.coach_lay)
        self.coach_lay.addWidget(QLabel("HOW YOU'RE DOING", objectName="SectionLabel"))
        hist = self.tray.history.reviews
        last = self.tray.last_engine
        if last is not None and last.transcript and last is not self.tray.reviewed_engine:
            b = QPushButton("Rate my last meeting", objectName="PrimaryButton")
            b.clicked.connect(self.tray.review_last)
            self.coach_lay.addWidget(b, 0, Qt.AlignLeft)
        if not hist:
            self.coach_lay.addWidget(_label(
                "No reviews yet. After your next meeting you'll get an honest score and three things to fix. "
                "It will not be kind.", "Subtitle"))
            return
        r = hist[-1]
        row = QHBoxLayout()
        row.addWidget(QLabel(f"{r.score:g}" if r.score is not None else "—", objectName="BigScore"), 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.addWidget(_label(r.headline or "Numbers only (no Claude review)", "Title"))
        texts.addWidget(_label(f"{r.title}  ·  {r.when.replace('T', ' ')}", "Subtitle"))
        row.addLayout(texts, 1)
        self.coach_lay.addLayout(row)
        scores = [x.score for x in hist[-6:] if x.score is not None]
        if len(scores) >= 2:
            trend = "  →  ".join(f"{s:g}" for s in scores)
            delta = scores[-1] - scores[-2]
            word = "up" if delta > 0 else "down" if delta < 0 else "flat"
            self.coach_lay.addWidget(_label(f"Last {len(scores)}: {trend}   ({word})", "Subtitle"))
        if r.goals:
            self.coach_lay.addWidget(QLabel("NEXT MEETING, DO THIS", objectName="SectionLabel"))
            for g in r.goals[:3]:
                self.coach_lay.addWidget(_label(f"→  {g}"))
        b = QPushButton("Open the full review")
        b.clicked.connect(lambda: self.tray.show_review(r))
        self.coach_lay.addWidget(b, 0, Qt.AlignLeft)

    def _fill_notes(self) -> None:
        _clear(self.notes_lay)
        self.notes_lay.addWidget(QLabel("RECENT NOTES", objectName="SectionLabel"))
        files = recent_notes(self.tray.config.notes_path)
        if not files:
            self.notes_lay.addWidget(_label("Notes from your meetings will show up here.", "Subtitle"))
            return
        for p in files:
            when = datetime.fromtimestamp(p.stat().st_mtime)
            folder = p.parent.name if p.parent != self.tray.config.notes_path else ""
            b = QPushButton(f"{p.stem}" + (f"   ·   {folder}" if folder else ""), objectName="NoteLink")
            b.setToolTip(f"{p}\nSaved {when:%d %b %H:%M}")
            b.clicked.connect(lambda _=False, p=p: QDesktopServices.openUrl(QUrl.fromLocalFile(str(p))))
            self.notes_lay.addWidget(b)

    # ---- actions ---------------------------------------------------------------------------
    def _listen_now(self) -> None:
        if self.tray.engine is not None:
            self.tray.show_window()
        else:
            self.tray.start_listening(self.tray.calendar.current_or_next())

    def bring_up(self) -> None:
        self.refresh()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        e.ignore()
        self.hide()   # keep running in the tray
        self.tray.hidden_home()
