"""Home window.

Left: today's meetings, and tabs for the selected meeting's agenda (with a short
recap of the last meetings with the same people) and your recent notes.
Right, collapsible: to-dos and how you're doing, with the "Get set up" list on top
until it is done or closed."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QTabWidget, QVBoxLayout,
    QWidget,
)

from .. import startup
from ..config import save_local_settings
from ..core.knowledge import reference_folders
from ..core.llm import Claude
from ..core.meeting import Meeting
from ..core.notelib import NoteInfo, all_notes, related_notes
from . import theme
from .tasks import TaskList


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
    lab.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)   # never squeezed to nothing: scroll instead
    return lab


def card(title: str = "") -> tuple[QWidget, QVBoxLayout]:
    w = QWidget(objectName="Card")
    w.setAttribute(Qt.WA_StyledBackground, True)
    lay = QVBoxLayout(w)
    lay.setContentsMargins(18, 14, 18, 16)
    lay.setSpacing(8)
    if title:
        lay.addWidget(QLabel(title, objectName="SectionLabel"))
    return w, lay


def _scroll(inner: QWidget) -> QScrollArea:
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sc.setWidget(inner)
    return sc


def _tab_page() -> tuple[QWidget, QVBoxLayout]:
    inner = QWidget(objectName="Clear")
    lay = QVBoxLayout(inner)
    lay.setContentsMargins(4, 12, 10, 8)
    lay.setSpacing(8)
    return inner, lay


class HomeWindow(QWidget):
    def __init__(self, tray):
        super().__init__(None, Qt.Window)
        self.tray = tray
        self.selected_id: str | None = None
        self._notes: list[NoteInfo] = []
        self.setWindowTitle("HeyListen")
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(1180, 760)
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
        tasks_btn = QPushButton("Tasks")
        tasks_btn.clicked.connect(tray.show_tasks)
        notes_btn = QPushButton("Notes")
        notes_btn.clicked.connect(lambda: tray.show_notes())
        settings_btn = QPushButton("Settings")
        settings_btn.clicked.connect(lambda: tray.open_settings())
        for b in (self.listen_btn, tasks_btn, notes_btn, settings_btn):
            h.addWidget(b)
        root.addWidget(header)

        body = QHBoxLayout()
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(16)

        # ---- left: today, then Agenda | Notes ----
        left = QVBoxLayout()
        left.setSpacing(16)
        self.closed_card, self.closed_lay = card()
        left.addWidget(self.closed_card)
        self.today_card, self.today_lay = card("TODAY")
        left.addWidget(self.today_card)
        main_card, main_lay = card()
        main_lay.setContentsMargins(14, 6, 14, 10)
        self.main_tabs = QTabWidget()
        self.agenda_inner, self.agenda_lay = _tab_page()
        self.main_tabs.addTab(_scroll(self.agenda_inner), "Agenda")
        self.notes_inner, self.notes_lay = _tab_page()
        self.main_tabs.addTab(_scroll(self.notes_inner), "Notes")
        self.work_inner, self.work_lay = _tab_page()
        self.main_tabs.addTab(_scroll(self.work_inner), "My work")
        main_lay.addWidget(self.main_tabs)
        left.addWidget(main_card, 1)
        body.addLayout(left, 3)

        # ---- right: collapsible side panel ----
        self.side = QWidget(objectName="Sidebar")
        side = QVBoxLayout(self.side)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(12)
        self.setup_card, self.setup_lay = card()
        side.addWidget(self.setup_card)
        side_card, side_lay = card()
        side_lay.setContentsMargins(14, 6, 14, 10)
        top = QHBoxLayout()
        self.side_tabs = QTabWidget()
        self.task_list = TaskList(tray, compact=True)
        todo_page = QWidget(objectName="Clear")
        tl = QVBoxLayout(todo_page)
        tl.setContentsMargins(0, 10, 0, 4)
        tl.addWidget(self.task_list, 1)
        open_tasks = QPushButton("Open the task manager", objectName="SmallButton")
        open_tasks.clicked.connect(tray.show_tasks)
        tl.addWidget(open_tasks, 0, Qt.AlignLeft)
        self.side_tabs.addTab(todo_page, "To-dos")
        self.coach_inner, self.coach_lay = _tab_page()
        self.side_tabs.addTab(_scroll(self.coach_inner), "How you're doing")
        collapse = QPushButton("⟩", objectName="IconButton")
        collapse.setToolTip("Hide this panel")
        collapse.clicked.connect(lambda: self.set_sidebar(False))
        self.side_tabs.setCornerWidget(collapse, Qt.TopRightCorner)
        top.addWidget(self.side_tabs)
        side_lay.addLayout(top, 1)
        side.addWidget(side_card, 1)
        self.setup_link = QPushButton("", objectName="LinkButton")
        self.setup_link.clicked.connect(lambda: self.set_setup_hidden(False))
        side.addWidget(self.setup_link, 0, Qt.AlignLeft)
        body.addWidget(self.side, 2)

        # When collapsed: a thin strip to bring it back.
        self.strip = QWidget(objectName="Clear")
        st = QVBoxLayout(self.strip)
        st.setContentsMargins(0, 0, 0, 0)
        expand = QPushButton("⟨", objectName="IconButton")
        expand.setToolTip("Show to-dos and how you're doing")
        expand.clicked.connect(lambda: self.set_sidebar(True))
        st.addWidget(expand)
        self.strip_count = QLabel("", objectName="Subtitle")
        self.strip_count.setAlignment(Qt.AlignHCenter)
        st.addWidget(self.strip_count)
        st.addStretch()
        body.addWidget(self.strip, 0)
        root.addLayout(body, 1)
        self._apply_sidebar()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(60_000)
        self.refresh()

    # ---- layout state ------------------------------------------------------------------------
    def _apply_sidebar(self) -> None:
        on = self.tray.config.ui.sidebar
        self.side.setVisible(on)
        self.strip.setVisible(not on)

    def set_sidebar(self, on: bool) -> None:
        self.tray.config.ui.sidebar = on
        self._save_ui(sidebar=on)
        self._apply_sidebar()

    def set_setup_hidden(self, hidden: bool) -> None:
        self.tray.config.ui.hide_setup = hidden
        self._save_ui(hide_setup=hidden)
        self._fill_setup()

    def _save_ui(self, **values) -> None:
        try:
            save_local_settings({"ui": values}, self.tray.config_path)
        except OSError:
            pass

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
        self._notes = all_notes(self.tray.config.notes_path, limit=200)
        self._fill_closed()
        self._fill_today(meetings, now)
        self._fill_setup()
        self.refresh_tasks()
        self._fill_coach()
        self._fill_notes()
        self._fill_work()

    def _fill_closed(self) -> None:
        """Jobs closed in ClickUp whose notes were just archived: what to do with them."""
        lay = self.closed_lay
        _clear(lay)
        items = self.tray.archive.pending()
        self.closed_card.setVisible(bool(items))
        if not items:
            return
        lay.addWidget(QLabel("CLOSED IN CLICKUP", objectName="SectionLabel"))
        root = self.tray.config.notes_path
        for item in items:
            lay.addWidget(_label(item.name, "Title"))
            try:
                where = "  ›  ".join((root.name,) + Path(item.path).relative_to(root).parts)
            except ValueError:
                where = item.path
            bits = []
            if item.notes:
                bits.append(f"{item.notes} meeting{'s' if item.notes != 1 else ''} moved to {where}")
            if item.todos:
                bits.append(f"{item.todos} open to-do{'s' if item.todos != 1 else ''} put away")
            lay.addWidget(_label(". ".join(bits) + ".", "Body"))
            lay.addWidget(_label("Nothing else in HeyListen uses them now: it's OK to delete that folder or move it "
                                 "to long-term storage. If the work carries on under another job, move them there.",
                                 "Subtitle"))
            row = QHBoxLayout()
            b = QPushButton("Open the folder", objectName="SmallButton")
            b.clicked.connect(lambda _=False, i=item: self.tray.open_archive(i))
            row.addWidget(b)
            b = QPushButton("Move to a new job…", objectName="SmallButton")
            b.clicked.connect(lambda _=False, i=item: self.tray.transfer_job(i))
            row.addWidget(b)
            b = QPushButton("OK, got it", objectName="SmallButton")
            b.clicked.connect(lambda _=False, i=item: self.tray.archive_seen(i))
            row.addWidget(b)
            row.addStretch()
            lay.addLayout(row)

    def refresh_tasks(self) -> None:
        self.task_list.refresh()
        mine = self.tray.todos.open_mine()
        today = datetime.now().date().isoformat()
        late = sum(1 for t in mine if t.due and t.due < today)
        self.side_tabs.setTabText(0, f"To-dos ({len(mine)})" if mine else "To-dos")
        self.strip_count.setText(f"{len(mine)}\nto-do" + ("s" if len(mine) != 1 else "") +
                                 (f"\n{late} late" if late else "") if mine else "")

    def _fill_today(self, meetings: list[Meeting], now: datetime) -> None:
        _clear(self.today_lay)
        self.today_lay.addWidget(QLabel("TODAY", objectName="SectionLabel"))
        if not self.tray.calendar.configured:
            self.today_lay.addWidget(_label("Your calendar is not connected yet, so there is nothing to show here."))
            b = QPushButton("Connect Google Calendar", objectName="PrimaryButton")
            b.clicked.connect(lambda: self.tray.open_settings("calendar"))
            self.today_lay.addWidget(b, 0, Qt.AlignLeft)
            self._fill_agenda(None)
            return
        if not meetings:
            self.today_lay.addWidget(_label("No meetings on your calendar for the rest of today.", "Subtitle"))
            self._fill_agenda(None)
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
        self._fill_agenda(sel)

    def _select(self, m: Meeting) -> None:
        self.selected_id = m.id
        self._fill_agenda(m)
        self.main_tabs.setCurrentIndex(0)

    def _fill_agenda(self, m: Meeting | None) -> None:
        lay = self.agenda_lay
        _clear(lay)
        if m is None:
            lay.addWidget(_label("Pick a meeting to see its agenda, who is coming, and what happened last time.",
                                 "Subtitle"))
            lay.addStretch()
            return
        lay.addWidget(_label(m.title, "Title"))
        sub = m.when() + (f"  ·  {m.client}" if m.client not in ("Unsorted", "Other") else "") + \
            (f"  ·  {m.kind}" if m.kind else "")
        lay.addWidget(_label(sub, "Subtitle"))
        if m.external:
            lay.addWidget(_label("With: " + ", ".join(p.name for p in m.external)))
        if m.internal:
            lay.addWidget(_label("Us: " + ", ".join(p.name for p in m.internal), "Subtitle"))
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
        lay.addLayout(row)
        lay.addSpacing(6)
        lay.addWidget(QLabel("AGENDA", objectName="SectionLabel"))
        if m.agenda:
            for a in m.agenda:
                lay.addWidget(_label(f"•  {a}"))
        else:
            lay.addWidget(_label("No agenda in the invite. Decide what you need out of this meeting before it "
                                 "starts.", "Subtitle"))

        # Catch up: what happened the last times with these people.
        related = related_notes(self._notes, m, limit=3, me=self.tray.config.suggestions.my_name)
        lay.addSpacing(8)
        lay.addWidget(QLabel("LAST TIME WITH THEM", objectName="SectionLabel"))
        if not related:
            lay.addWidget(_label("No earlier notes with these people yet.", "Subtitle"))
        for n in related:
            when = f"{n.when:%a %d %b}" if n.when else ""
            head = QPushButton(f"{n.label}   ·   {when}" + (f"   ·   {n.job.split(' - ')[0]}" if n.job else ""),
                               objectName="NoteLink")
            head.setToolTip("Read these notes")
            head.clicked.connect(lambda _=False, n=n: self.tray.show_notes(str(n.path)))
            lay.addWidget(head)
            for s in n.summary[:3]:
                lay.addWidget(_label(f"•  {s}", "Subtitle"))
            if n.actions:
                lay.addWidget(_label("To-dos then: " + "; ".join(a.split(" _(")[0] for a in n.actions[:3]),
                                     "Subtitle"))
            if not n.summary and not n.actions:
                lay.addWidget(_label("(no summary saved for this one)", "Subtitle"))

        goals = self._goals()
        if goals:
            lay.addSpacing(8)
            lay.addWidget(QLabel("YOUR GOALS FROM LAST REVIEW", objectName="SectionLabel"))
            for g in goals:
                lay.addWidget(_label(f"→  {g}"))
        lay.addStretch()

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
        cu = self.tray.catalog
        return [
            (cal_ok, "Connect your Google Calendar",
             cal.status if cal.configured else "For reminders, agendas and who's who", lambda: self.tray.open_settings("calendar")),
            (bool(cfg.suggestions.my_name), "Tell it your name",
             "So it knows which voice is you and when you're asked something", lambda: self.tray.open_settings("name")),
            (claude_ok, "Connect Claude",
             "For suggested replies and your performance reviews" if not claude_ok else claude_why,
             lambda: self.tray.open_settings("claude")),
            (cu.connected, "Connect ClickUp",
             f"{len([j for j in cu.jobs if not j.closed])} jobs" if cu.connected and cu.jobs
             else "Pick jobs after meetings, file notes by job, send to-dos as tasks",
             lambda: self.tray.open_settings("clickup")),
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
        items = self._setup_items()
        todo = [i for i in items if not i[0]]
        hidden = self.tray.config.ui.hide_setup
        self.setup_card.setVisible(bool(todo) and not hidden)
        self.setup_link.setVisible(bool(todo) and hidden)
        self.setup_link.setText(f"Finish setting up ({len(todo)} left)")
        if not todo or hidden:
            return
        top = QHBoxLayout()
        top.addWidget(QLabel(f"GET SET UP  ·  {len(todo)} left", objectName="SectionLabel"))
        top.addStretch()
        close = QPushButton("✕", objectName="IconButton")
        close.setToolTip("Hide this list (bring it back from the link below the panel, or Settings)")
        close.clicked.connect(lambda: self.set_setup_hidden(True))
        top.addWidget(close)
        self.setup_lay.addLayout(top)
        for done, title, detail, action in todo:      # only what's left: done items just take room
            row = QHBoxLayout()
            row.addWidget(QLabel("○", objectName="Todo"), 0, Qt.AlignTop)
            texts = QVBoxLayout()
            texts.setSpacing(0)
            texts.addWidget(_label(title, "Title"))
            texts.addWidget(_label(detail, "Subtitle"))
            row.addLayout(texts, 1)
            b = QPushButton("Set up", objectName="SmallButton")
            b.clicked.connect(action)
            row.addWidget(b, 0, Qt.AlignVCenter)
            self.setup_lay.addLayout(row)

    def _fill_coach(self) -> None:
        lay = self.coach_lay
        _clear(lay)
        hist = self.tray.history.reviews
        last = self.tray.last_engine
        if last is not None and last.transcript and last is not self.tray.reviewed_engine:
            b = QPushButton("Rate my last meeting", objectName="PrimaryButton")
            b.clicked.connect(self.tray.review_last)
            lay.addWidget(b, 0, Qt.AlignLeft)
        if not hist:
            lay.addWidget(_label(
                "No reviews yet. After your next meeting you'll get an honest score and three things to fix. "
                "It will not be kind.", "Subtitle"))
            lay.addStretch()
            return
        r = hist[-1]
        row = QHBoxLayout()
        row.addWidget(QLabel(f"{r.score:g}" if r.score is not None else "—", objectName="BigScore"), 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.addWidget(_label(r.headline or "Numbers only (no Claude review)", "Title"))
        texts.addWidget(_label(f"{r.title}  ·  {r.when.replace('T', ' ')}", "Subtitle"))
        row.addLayout(texts, 1)
        lay.addLayout(row)
        scores = [x.score for x in hist[-6:] if x.score is not None]
        if len(scores) >= 2:
            trend = "  →  ".join(f"{s:g}" for s in scores)
            delta = scores[-1] - scores[-2]
            word = "up" if delta > 0 else "down" if delta < 0 else "flat"
            lay.addWidget(_label(f"Last {len(scores)}: {trend}   ({word})", "Subtitle"))
        if r.goals:
            lay.addWidget(QLabel("NEXT MEETING, DO THIS", objectName="SectionLabel"))
            for g in r.goals[:3]:
                lay.addWidget(_label(f"→  {g}"))
        b = QPushButton("Open the full review", objectName="SmallButton")
        b.clicked.connect(lambda: self.tray.show_review(r))
        lay.addWidget(b, 0, Qt.AlignLeft)
        lay.addStretch()

    def _fill_work(self) -> None:
        """ClickUp: what's assigned to you, and the projects you lead with their next due steps."""
        from datetime import date as _date

        from ..core.work import due_in

        lay = self.work_lay
        _clear(lay)
        cu = self.tray.catalog
        board = self.tray.work.board
        if not cu.connected:
            lay.addWidget(_label("Connect ClickUp (Settings) to see your tasks and the projects you lead here.",
                                 "Subtitle"))
            b = QPushButton("Connect ClickUp", objectName="SmallButton")
            b.clicked.connect(lambda: self.tray.open_settings("clickup"))
            lay.addWidget(b, 0, Qt.AlignLeft)
            lay.addStretch()
            return
        today = _date.today()
        late_n = sum(1 for w in board.assigned if w.due and w.due < today.isoformat())
        self.main_tabs.setTabText(2, "My work" + (f" ({late_n} late)" if late_n else ""))

        def due_label(due: str) -> QLabel:
            n = (_date.fromisoformat(due) - today).days if due else 99
            lab = QLabel(due_in(due, today), objectName="Overdue" if n < 0 else "DueSoon" if n <= 3 else "DueLater")
            return lab

        def link(text: str, url: str, name: str = "NoteLink") -> QPushButton:
            b = QPushButton(text, objectName=name)
            b.setToolTip("Open in ClickUp")
            b.setCursor(Qt.PointingHandCursor)
            if url:
                b.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            return b

        lay.addWidget(QLabel("ASSIGNED TO ME", objectName="SectionLabel"))
        if not board.assigned:
            lay.addWidget(_label("Nothing open is assigned to you in ClickUp.", "Subtitle"))
        for w in board.assigned[:15]:
            row = QHBoxLayout()
            texts = QVBoxLayout()
            texts.setSpacing(0)
            texts.addWidget(link(w.name, w.url))
            sub = "  ·  ".join(x for x in (w.job, w.status) if x)
            if sub:
                texts.addWidget(_label(sub, "Subtitle"))
            row.addLayout(texts, 1)
            row.addWidget(due_label(w.due), 0, Qt.AlignTop)
            lay.addLayout(row)

        lay.addSpacing(10)
        lay.addWidget(QLabel("PROJECTS I'M LEADING", objectName="SectionLabel"))
        if not board.projects:
            lay.addWidget(_label("No open projects list you as PM, Lead or CD/AD.", "Subtitle"))
        for p in board.projects:
            head = QHBoxLayout()
            title = link(p.name, p.url)
            title.setStyleSheet("font-weight:600; font-size:14px;")
            head.addWidget(title, 1)
            tags = " · ".join(x for x in ("/".join(p.roles), p.health, f"{p.late} late" if p.late else "") if x)
            tl = QLabel(tags, objectName="Overdue" if p.late or p.health in ("Critical",) else "Subtitle")
            head.addWidget(tl, 0, Qt.AlignVCenter)
            lay.addLayout(head)
            lay.addWidget(_label(p.client, "Subtitle"))
            if not p.next:
                lay.addWidget(_label("No open steps with due dates.", "Subtitle"))
            for s in p.next[:3]:
                row = QHBoxLayout()
                row.addSpacing(12)
                row.addWidget(link(f"{s.name}" + (f"  ({s.who})" if s.who else ""), s.url), 1)
                row.addWidget(due_label(s.due), 0, Qt.AlignVCenter)
                lay.addLayout(row)
            lay.addSpacing(6)
        when = board.synced.replace("T", " ")[:16]
        foot = QHBoxLayout()
        foot.addWidget(_label((f"From ClickUp, {when}" if when else "Not loaded yet") +
                              (f"  ·  {board.error}" if board.error else ""), "Subtitle"), 1)
        b = QPushButton("Refresh", objectName="SmallButton")
        b.clicked.connect(lambda: self.tray.sync_jobs(force=True))
        foot.addWidget(b)
        lay.addLayout(foot)
        lay.addStretch()

    def _fill_notes(self) -> None:
        lay = self.notes_lay
        _clear(lay)
        if not self._notes:
            lay.addWidget(_label("Notes from your meetings will show up here.", "Subtitle"))
            lay.addStretch()
            return
        for n in self._notes[:15]:
            when = f"{n.when:%a %d %b · %H:%M}" if n.when else ""
            sub = "  ·  ".join(x for x in (when, n.client, n.job.split(" - ")[0] if n.job else "") if x)
            b = QPushButton(n.label, objectName="NoteLink")
            b.setToolTip("Read these notes")
            b.clicked.connect(lambda _=False, n=n: self.tray.show_notes(str(n.path)))
            lay.addWidget(b)
            lay.addWidget(_label(sub, "Subtitle"))
            if n.summary:
                lay.addWidget(_label("•  " + n.summary[0], "Body"))
            lay.addSpacing(4)
        more = QPushButton("All notes…", objectName="SmallButton")
        more.clicked.connect(lambda: self.tray.show_notes())
        lay.addWidget(more, 0, Qt.AlignLeft)
        lay.addStretch()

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
        if getattr(self.tray, "quitting", False):
            e.accept()
            return
        e.ignore()
        self.hide()   # keep running in the tray
        self.tray.hidden_home()
