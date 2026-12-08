"""Background app: a tray icon that watches your calendar, reminds you before
meetings (10, 5 and 1 minutes by default) with the agenda, and opens the
captions window when you start listening."""

from __future__ import annotations

import logging
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMenu, QPushButton, QSystemTrayIcon,
    QVBoxLayout, QWidget,
)

from ..config import Config, load_config
from ..core.calendar import CalendarService, reminder_due
from ..core.archive import JobArchive
from ..core.clickup import JobCatalog, send_todo
from ..core.work import Work
from ..core.coach import CoachHistory
from ..core.wrapup import JobBook, TodoList
from ..core.engine import Engine, build_sources
from ..core.knowledge import add_documents
from ..core.meeting import Meeting, type_names
from ..core.people import PeopleBook
from ..core.transcriber import WhisperRunner
from . import theme

log = logging.getLogger(__name__)


def app_icon(listening: bool = False) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(theme.ACCENT if listening else "#3A404A"))
    p.setPen(Qt.NoPen)
    p.drawEllipse(4, 4, 56, 56)
    p.setPen(QColor(theme.ON_ACCENT if listening else theme.TEXT))
    f = QFont("Helvetica Neue" if sys.platform == "darwin" else "Segoe UI", 22, QFont.Bold)
    p.setFont(f)
    p.drawText(QRect(0, 0, 64, 64), Qt.AlignCenter, "H")
    p.end()
    return QIcon(pm)


def tray_icon(listening: bool = False) -> QIcon:
    """The tray icon. On a Mac, the idle icon is a black-and-clear template that macOS tints
    for a light or dark menu bar; while listening it is the teal dot."""
    if sys.platform != "darwin" or listening:
        return app_icon(listening)
    pm = QPixmap(44, 44)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = p.pen()
    pen.setColor(QColor("black"))
    pen.setWidth(4)
    p.setPen(pen)
    p.drawEllipse(4, 4, 36, 36)
    p.setFont(QFont("Helvetica Neue", 17, QFont.Bold))
    p.drawText(QRect(0, 0, 44, 44), Qt.AlignCenter, "H")
    p.end()
    icon = QIcon(pm)
    icon.setIsMask(True)
    return icon


class DockIcon(QObject):
    """macOS: HeyListen lives in the menu bar. It shows in the Dock (and Cmd+Tab) only
    while one of its windows is open, like other menu bar apps."""

    def __init__(self, app: QApplication):
        super().__init__(app)
        self.app = app
        self.visible: bool | None = None
        self._timer = QTimer(self, singleShot=True, interval=150)
        self._timer.timeout.connect(self.update)
        app.installEventFilter(self)
        self.update()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.Hide, QEvent.Close) and isinstance(obj, QWidget) and obj.isWindow():
            self._timer.start()
        return False

    def update(self) -> None:
        from ..macos import set_dock_icon_visible

        want = any(w.isVisible() and w.windowType() not in (Qt.Tool, Qt.Popup, Qt.ToolTip, Qt.SplashScreen)
                   for w in self.app.topLevelWidgets())
        if want != self.visible:
            self.visible = want
            set_dock_icon_visible(want)


def minutes_until(m: Meeting, now: datetime) -> float:
    return (m.start - now).total_seconds() / 60


class ReminderCard(QWidget):
    """Bottom-right card: when, what, who, agenda, and Start listening / Join."""

    def __init__(self, tray: "TrayApp", meeting: Meeting, heading: str, auto_hide_s: int = 0):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)   # macOS hides tool windows of apps not in front
        self.setAttribute(Qt.WA_TranslucentBackground)     # only the rounded card shows
        self.setStyleSheet(theme.STYLESHEET + f"#Card {{ background:{theme.BAR}; border:1px solid {theme.BORDER};"
                           f" border-radius:12px; }}")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QWidget(objectName="Card")
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(6)
        top = QHBoxLayout()
        when = QLabel(heading, objectName="SuggestLabel")
        top.addWidget(when)
        top.addStretch()
        close = QPushButton("✕", objectName="IconButton")
        close.clicked.connect(self.close)
        top.addWidget(close)
        lay.addLayout(top)
        title = QLabel(meeting.title, objectName="Title")
        title.setWordWrap(True)
        lay.addWidget(title)
        sub = f"{meeting.when()}"
        if meeting.client not in ("Unsorted", "Internal", "Other"):
            sub += f" · {meeting.client}"
        if meeting.external:
            sub += " · " + ", ".join(p.name for p in meeting.external[:4]) + (" …" if len(meeting.external) > 4 else "")
        info = QLabel(sub, objectName="Subtitle")
        info.setWordWrap(True)
        lay.addWidget(info)
        agenda = meeting.agenda
        if agenda:
            lay.addSpacing(4)
            lay.addWidget(QLabel("AGENDA", objectName="SectionLabel"))
            for item in agenda[:6]:
                a = QLabel(f"•  {item}", objectName="TermDef")
                a.setWordWrap(True)
                lay.addWidget(a)
            if len(agenda) > 6:
                lay.addWidget(QLabel(f"+ {len(agenda) - 6} more", objectName="Subtitle"))
        lay.addSpacing(6)
        buttons = QHBoxLayout()
        start = QPushButton("Start listening", objectName="PrimaryButton")
        start.clicked.connect(lambda: (tray.start_listening(meeting), self.close()))
        buttons.addWidget(start)
        if meeting.join_url:
            join = QPushButton("Join call")
            join.clicked.connect(lambda: (QDesktopServices.openUrl(QUrl(meeting.join_url)), tray.start_listening(meeting),
                                          self.close()))
            join.setToolTip("Open the meeting link and start listening")
            buttons.addWidget(join)
        buttons.addStretch()
        lay.addLayout(buttons)
        self.setFixedWidth(400)
        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.right() - self.width() - 16, screen.bottom() - self.height() - 16)
        if auto_hide_s:
            QTimer.singleShot(auto_hide_s * 1000, self.close)


class Toast(QWidget):
    """macOS: a short message card at the top right, where notifications appear. macOS drops
    notifications from a process that isn't an app bundle, and Python isn't one."""

    shown: list["Toast"] = []

    def __init__(self, title: str, message: str, warning: bool = False, ms: int = 6000):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(theme.STYLESHEET + f"#Card {{ background:{theme.BAR}; border:1px solid "
                           f"{theme.ERROR if warning else theme.BORDER}; border-radius:12px; }}")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QWidget(objectName="Card")
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(2)
        head = QLabel(title, objectName="Title")
        head.setWordWrap(True)
        lay.addWidget(head)
        if message:
            body = QLabel(message, objectName="Subtitle")
            body.setWordWrap(True)
            lay.addWidget(body)
        self.setFixedWidth(340)
        self.adjustSize()
        Toast.shown = [t for t in Toast.shown if _alive(t)]
        screen = QGuiApplication.primaryScreen().availableGeometry()
        y = screen.top() + 12 + sum(t.height() + 8 for t in Toast.shown)
        self.move(screen.right() - self.width() - 12, y)
        Toast.shown.append(self)
        QTimer.singleShot(max(2500, ms), self.close)

    def mousePressEvent(self, e):
        self.close()


class MacTrayIcon(QSystemTrayIcon):
    """The tray icon, with showMessage() as a Toast (see Toast)."""

    def showMessage(self, title, message="", icon=QSystemTrayIcon.Information, msecs=6000):
        try:
            warning = icon in (QSystemTrayIcon.Warning, QSystemTrayIcon.Critical)
        except TypeError:   # the QIcon overload
            warning = False
        Toast(title, message, warning, msecs).show()


class TrayApp(QObject):
    refreshed = Signal()
    jobs_synced = Signal(str)
    todo_sent = Signal(int, bool, str, str, str)

    def __init__(self, app: QApplication, config: Config, config_path: Path | None = None, start: str = "show"):
        super().__init__()
        self.app = app
        self.config = config
        self.config_path = config_path
        self.calendar = CalendarService(config)
        self.people = PeopleBook(config.data_path / "people.json")
        self.history = CoachHistory(config.data_path / "coaching.json")
        self.todos = TodoList(config.data_path / "todos.json")
        self.jobs = JobBook(config.data_path / "jobs.json")
        self.catalog = JobCatalog(config.clickup, config.data_path)   # jobs from ClickUp (cached)
        self.archive = JobArchive(config.data_path, config.notes_path)  # closed jobs' notes
        self.work = Work(config.data_path)                               # your ClickUp tasks and projects
        self.tasks_window = None
        self.notes_window = None
        self._syncing = False
        self._told_archived: set[str] = set()
        self.quitting = False
        self.runner = WhisperRunner(config.stt)       # loaded on first use, then reused
        self.engine: Engine | None = None
        self.last_engine: Engine | None = None        # the meeting that just ended, for "Rate my last meeting"
        self.reviewed_engine: Engine | None = None
        self.window = None
        self.home = None
        self.extra_windows: list[QWidget] = []
        self.cards: list[ReminderCard] = []
        self.reminded: set[tuple[str, str]] = set()
        self._refreshing = False
        self._listen_when_ready = start == "listen"
        self._told_hidden = False

        self.tray = (MacTrayIcon if sys.platform == "darwin" else QSystemTrayIcon)(tray_icon(), self)
        self.tray.setToolTip("HeyListen")
        self.menu = QMenu()
        self.menu.setStyleSheet(theme.STYLESHEET)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._activated)
        self.refreshed.connect(self.on_refreshed)
        self.jobs_synced.connect(self._jobs_synced)
        self.todo_sent.connect(self._todo_sent)
        self.build_menu()
        self.tray.show()

        self.tick = QTimer(self)
        self.tick.timeout.connect(self.check_reminders)
        self.tick.start(15_000)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.refresh_calendar)
        self.poll.start(int(max(1.0, config.calendar.poll_minutes) * 60_000))
        QTimer.singleShot(300, self.refresh_calendar)
        self.job_timer = QTimer(self)
        self.job_timer.timeout.connect(self.sync_jobs)
        self.job_timer.start(10 * 60_000)
        QTimer.singleShot(2000, self.sync_jobs)
        if start == "show":
            QTimer.singleShot(0, self.show_home)
        elif start == "settings":
            QTimer.singleShot(0, self.show_home)
            QTimer.singleShot(200, self.open_settings)
        elif start == "listen" and not self.calendar.configured:
            QTimer.singleShot(0, lambda: self.start_listening(None))
        elif start == "background" and not self.calendar.configured:
            self.tray.showMessage("HeyListen is running",
                                  "Calendar not connected yet. Click the tray icon to set it up.",
                                  QSystemTrayIcon.Information, 8000)

    def on_message(self, msg: str) -> None:
        """Another launch of HeyListen asked us to do something (we are the only copy)."""
        log.info("Request from another launch: %s", msg)
        if msg == "listen":
            if self.engine is None:
                self.start_listening(self.calendar.current_or_next())
            else:
                self.show_window()
        elif msg == "settings":
            self.show_home()
            self.open_settings()
        elif msg == "show":
            if self.engine is not None:
                self.show_window()
            self.show_home()

    # ---- windows ------------------------------------------------------------------------
    def show_home(self) -> None:
        from .home import HomeWindow

        if self.home is None:
            self.home = HomeWindow(self)
        self.home.bring_up()

    def hidden_home(self) -> None:
        if not self._told_hidden:
            self._told_hidden = True
            self.tray.showMessage("HeyListen is still running",
                                  "It will remind you before meetings. Click the tray icon to open it again; "
                                  "right-click > Quit to stop it.", QSystemTrayIcon.Information, 6000)

    def _keep(self, w: QWidget) -> None:
        self.extra_windows = [x for x in self.extra_windows if _alive(x)] + [w]

    def show_review(self, review) -> None:
        from .review import ReviewWindow

        w = ReviewWindow(self, review=review)
        self._keep(w)
        w.show()

    def review_last(self, auto: bool = False) -> None:
        from .review import ReviewWindow

        if self.last_engine is None:
            return
        w = ReviewWindow(self, engine=self.last_engine, auto=auto)
        self._keep(w)
        w.show()
        w.raise_()
        w.activateWindow()

    def show_tasks(self) -> None:
        from .tasks import TasksWindow

        if self.tasks_window is None or not _exists(self.tasks_window):
            self.tasks_window = TasksWindow(self)
        self.tasks_window.refresh()
        self.tasks_window.showNormal()
        self.tasks_window.raise_()
        self.tasks_window.activateWindow()

    def show_notes(self, path: str = "") -> None:
        from .notes_view import NotesWindow

        if self.notes_window is None or not _exists(self.notes_window):
            self.notes_window = NotesWindow(self, path)
        else:
            self.notes_window.select(path)
        self.notes_window.showNormal()
        self.notes_window.raise_()
        self.notes_window.activateWindow()

    def todos_changed(self) -> None:
        """A to-do was added, ticked or changed somewhere: update every place that shows them."""
        if self.home is not None and self.home.isVisible():
            self.home.refresh_tasks()
            self.home._fill_work()
        if self.tasks_window is not None and _alive(self.tasks_window):
            self.tasks_window.refresh()

    # ---- ClickUp -----------------------------------------------------------------------------
    def sync_jobs(self, force: bool = False) -> None:
        if self._syncing or not self.catalog.connected or \
                not (force or self.catalog.due_for_sync() or self.work.due_for_sync()):
            return
        self._syncing = True

        def work():
            try:
                msg = ""
                if force or self.catalog.due_for_sync() or not self.catalog.jobs:
                    msg = self.catalog.sync()
                    if not self.catalog.error and self.config.clickup.archive_closed and self.engine is None:
                        self.archive.root = self.config.notes_path
                        self.archive.archive_closed(self.catalog.jobs, self.todos)
                if not self.catalog.error and (force or self.work.due_for_sync()):
                    msg = (msg + "; " if msg else "") + self.work.sync(self.catalog)
            except Exception:
                log.exception("ClickUp sync / archive failed")
                msg = "ClickUp sync failed (details in the log)"
            finally:
                self._syncing = False
            self.jobs_synced.emit(msg)

        threading.Thread(target=work, name="clickup", daemon=True).start()

    def _jobs_synced(self, msg: str) -> None:
        log.info("ClickUp sync: %s", msg)
        new = [i for i in self.archive.pending() if i.code not in self._told_archived]
        if new:
            self._told_archived.update(i.code for i in new)
            names = ", ".join(i.code for i in new)
            self.tray.showMessage("Closed jobs archived" if len(new) > 1 else f"{new[0].name} was closed",
                                  f"{names}: notes moved to Meeting Notes\\_Archive. Open HeyListen to delete, "
                                  "store or move them to a new job.", QSystemTrayIcon.Information, 10000)
            self.todos_changed()
        if self.home is not None and self.home.isVisible():
            self.home.refresh()

    # ---- closed jobs ---------------------------------------------------------------------------------
    def open_archive(self, item=None) -> None:
        from pathlib import Path as _P
        target = _P(item.path) if item is not None and _P(item.path).exists() else \
            self.config.notes_path / "_Archive"
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def archive_seen(self, item) -> None:
        self.archive.seen(item.code)
        if self.home is not None:
            self.home.refresh()

    def pick_job(self, title: str, client: str = "", exclude: str = "", parent=None):
        """Ask which job (open ClickUp jobs, this client's first). Returns a Job or None."""
        from ..core.clickup import Job, code_in
        jobs = [j for j in self.catalog.for_client(client) if j.code != exclude]
        names = [f"{j.name}   ·   {j.client}" for j in jobs]
        if not names:
            text, ok = QInputDialog.getText(parent, title, "Job (code and name, like ACM101 - Lobby Video Wall):")
            names_ok = ok and text.strip()
            if not names_ok:
                return None
            code = code_in(text)
            return Job("", code, text.split(" - ", 1)[-1].strip() if code else text.strip(), client)
        choice, ok = QInputDialog.getItem(parent, title, "Move to this job:", names, 0, True)
        if not ok or not choice.strip():
            return None
        found = self.catalog.find(choice.split("   ·   ")[0])
        if found is None:
            code = code_in(choice)
            found = Job("", code, choice.split(" - ", 1)[-1].strip() if code else choice.strip(), client)
        return found

    def transfer_job(self, item) -> None:
        job = self.pick_job(f"Move {item.code} to a new job", item.client, exclude=item.code, parent=self.home)
        if job is None:
            return
        try:
            n = self.archive.transfer(item, job, self.todos)
        except OSError as exc:
            from ..core.errors import report
            self.tray.showMessage("Couldn't move the notes", report(log, exc, context="Job transfer"),
                                  QSystemTrayIcon.Warning, 8000)
            return
        self.tray.showMessage("Moved to the new job", f"{n} meeting(s) from {item.code} are now under {job.name}.",
                              QSystemTrayIcon.Information, 6000)
        self.todos_changed()
        if self.home is not None:
            self.home.refresh()

    def send_todos(self, todos: list) -> None:
        """Add to-dos to ClickUp in the background; the to-do list remembers each task's link."""
        todos = [t for t in todos if not t.clickup_id]
        if not todos or not self.catalog.connected:
            return

        def work():
            cache: dict = {}           # one look at your personal list per batch
            for t in todos:
                ok, msg, tid, url = send_todo(self.catalog, t, cache)
                self.todo_sent.emit(t.id, ok, msg, tid, url)

        threading.Thread(target=work, name="clickup-send", daemon=True).start()

    def _todo_sent(self, todo_id: int, ok: bool, msg: str, tid: str, url: str) -> None:
        if ok:
            self.todos.update(todo_id, clickup_id=tid, clickup_url=url)
            self.todos_changed()
        else:
            self.tray.showMessage("Couldn't add to ClickUp", msg, QSystemTrayIcon.Warning, 6000)

    def reload_config(self) -> None:
        self.config = load_config(self.config_path)
        self.calendar = CalendarService(self.config)
        self.catalog.cfg = self.config.clickup
        self.archive.root = self.config.notes_path
        self.sync_jobs()
        self.poll.start(int(max(1.0, self.config.calendar.poll_minutes) * 60_000))
        self.build_menu()
        self.refresh_calendar()
        if self.home is not None:
            self.home.refresh()

    # ---- calendar -----------------------------------------------------------------
    def refresh_calendar(self) -> None:
        if self._refreshing or not self.calendar.configured:
            return
        self._refreshing = True

        def work():
            try:
                self.calendar.refresh()
                for m in self.calendar.meetings:
                    self.people.add_meeting(m)
            finally:
                self._refreshing = False
                self.refreshed.emit()

        threading.Thread(target=work, name="calendar", daemon=True).start()

    def on_refreshed(self) -> None:
        self.build_menu()
        self.check_reminders()
        if self.home is not None and self.home.isVisible():
            self.home.refresh()
        if self._listen_when_ready:
            self._listen_when_ready = False
            self.start_listening(self.calendar.current_or_next())

    def check_reminders(self, now: datetime | None = None) -> None:
        now = now or datetime.now()
        for m in self.calendar.upcoming(now):
            mins = minutes_until(m, now)
            due = reminder_due(m.id, mins, self.config.calendar.remind_minutes, self.reminded)
            if due is None:
                continue
            if due != "start":
                self.remind(m, f"IN {max(1, round(mins))} MIN" if due != "1" else "STARTING IN 1 MIN",
                            auto_hide_s=45 if due != "1" else 0)
                self.tray.showMessage(f"{m.title} in {max(1, round(mins))} min", m.when(),
                                      QSystemTrayIcon.Information, 5000)
            else:
                if self.config.calendar.auto_listen and self.engine is None:
                    self.start_listening(m)
                    self.tray.showMessage(m.title, "Started listening (auto)", QSystemTrayIcon.Information, 5000)
                elif self.engine is None:
                    self.remind(m, "STARTING NOW")
        self.update_tooltip(now)

    def warm_up(self) -> None:
        """A meeting is coming: load the speech model and the local model now, not when it starts."""
        if self.engine is not None:
            return
        threading.Thread(target=lambda: self._safe(lambda: self.runner.load(lambda s: None)),
                         name="whisper-warmup", daemon=True).start()
        s = self.config.suggestions
        if s.local_model:
            from ..core.local_llm import LocalModel
            if getattr(self, "_local", None) is None:
                self._local = LocalModel(s.local_model, s.local_url, s.my_name)
            self._local.warm_up()

    @staticmethod
    def _safe(fn) -> None:
        try:
            fn()
        except Exception:
            log.exception("Warm-up failed")

    def remind(self, m: Meeting, heading: str, auto_hide_s: int = 0) -> None:
        log.info("Reminder: %s — %s", heading, m.title)
        self.warm_up()
        for c in list(self.cards):
            try:
                c.close()
            except RuntimeError:
                pass
        card = ReminderCard(self, m, heading, auto_hide_s)
        self.cards = [card]
        card.show()

    def update_tooltip(self, now: datetime) -> None:
        nxt = next((m for m in self.calendar.upcoming(now) if m.start > now), None)
        tip = "HeyListen"
        if self.engine is not None:
            tip += " · listening"
        if nxt:
            tip += f"\nNext: {nxt.title} at {nxt.start:%H:%M}"
        tip += f"\n{self.calendar.status}"
        self.tray.setToolTip(tip)

    # ---- menu -------------------------------------------------------------------------
    def build_menu(self) -> None:
        self.menu.clear()
        now = datetime.now()
        upcoming = self.calendar.upcoming(now)
        today = [m for m in upcoming if m.start.date() == now.date() or m.start < now + timedelta(hours=12)]
        home = self.menu.addAction("Open HeyListen", self.show_home)
        f = home.font()
        f.setBold(True)
        home.setFont(f)
        if self.engine is not None:
            act = self.menu.addAction("Show captions window")
            act.triggered.connect(self.show_window)
        else:
            current = self.calendar.current_or_next(now)
            label = f"Start listening: {current.title}" if current else "Start listening now"
            act = self.menu.addAction(label)
            act.triggered.connect(lambda: self.start_listening(self.calendar.current_or_next()))
        self.menu.addSeparator()
        if not self.calendar.configured:
            a = self.menu.addAction("Calendar not connected (see Settings)")
            a.setEnabled(False)
        elif not today:
            a = self.menu.addAction("No more meetings today")
            a.setEnabled(False)
        for m in today[:10]:
            client = f" · {m.client}" if m.client not in ("Unsorted", "Internal", "Other") else ""
            a = self.menu.addAction(f"{m.start:%H:%M}  {m.title}{client}")
            a.triggered.connect(lambda _=False, m=m: self.remind(m, f"{m.start:%A %H:%M}".upper()))
        self.menu.addSeparator()
        if self.last_engine is not None and self.last_engine.transcript:
            self.menu.addAction("Rate my last meeting…", self.review_last)
        self.menu.addAction("Tasks…", self.show_tasks)
        self.menu.addAction("Meeting notes…", lambda: self.show_notes())
        self.menu.addAction("Add reference documents…", self.add_reference_docs)
        self.menu.addAction("Refresh calendar", self.refresh_calendar)
        self.menu.addAction("Settings…", lambda: self.open_settings())
        self.menu.addSeparator()
        self.menu.addAction("Quit HeyListen", self.quit)

    def _activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.window is not None:
                self.show_window()
            else:
                self.show_home()

    # ---- listening ----------------------------------------------------------------------
    def start_listening(self, meeting: Meeting | None) -> None:
        if self.engine is not None:
            self.show_window()
            return
        from .main_window import MainWindow

        self.engine = Engine(self.config, build_sources(self.config), meeting=meeting, runner=self.runner,
                             people=self.people)
        self.window = MainWindow(self.config, self.engine, on_closed=self.on_window_closed)
        self.window.show()
        self.engine.start_async()
        self.tray.setIcon(tray_icon(listening=True))
        self.build_menu()

    def on_window_closed(self) -> None:
        ended = self.engine
        self.engine = None
        self.window = None
        self.tray.setIcon(tray_icon())
        if ended is not None and ended.transcript:
            self.last_engine = ended
        self.build_menu()
        if self.home is not None and self.home.isVisible():
            self.home.refresh()
        if ended is not None and ended.transcript:
            self.after_meeting(ended)

    def after_meeting(self, engine: Engine) -> None:
        """The wrap-up window: summary, to-dos, client/job, how you did, suggestion feedback."""
        if engine.off_record:
            self.tray.showMessage("Meeting not saved", "Nothing was kept from that meeting.",
                                  QSystemTrayIcon.Information, 4000)
            return
        from .wrapup import WrapUpWindow

        mode = self.config.coach.after_meeting
        me = engine.guess_me()
        if mode == "auto" and me is not None:
            words = sum(len(l.text.split()) for l in engine.review_lines(me) if l.is_me)
            if words < self.config.coach.min_my_words:
                log.info("Not reviewing automatically: only %d words from you", words)
                mode = "ask"
        try:
            w = WrapUpWindow(self, engine, review_mode=mode)
        except Exception as exc:
            from ..core.errors import report
            msg = report(log, exc, context="Wrap-up window")
            self.tray.showMessage("Couldn't open the wrap-up", f"{msg} Your notes are saved.",
                                  QSystemTrayIcon.Warning, 8000)
            return
        self._keep(w)
        w.show()
        w.raise_()
        w.activateWindow()

    def after_wrapup(self) -> None:
        self.build_menu()
        if self.home is not None:
            self.home.refresh()

    def show_window(self) -> None:
        if self.window is not None:
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()

    # ---- files ----------------------------------------------------------------------------
    def client_folders(self) -> list[str]:
        names = [c.folder or c.name for c in self.config.clients] + self.catalog.clients()
        root = self.config.notes_path
        if root.exists():
            names += [p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))]
        names += [m.client for m in self.calendar.meetings]
        return list(dict.fromkeys(n for n in names if n not in ("Unsorted", "Other")))

    def add_reference_docs(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(None, "Reference documents for suggestions", str(Path.home()),
                                                "Documents (*.pdf *.docx *.md *.txt)")
        if not files:
            return
        everyone = "All clients"
        current = self.calendar.current_or_next()
        options = [everyone] + self.client_folders()
        default = options.index(current.client) if current and current.client in options else 0
        choice, ok = QInputDialog.getItem(None, "Which client?", "Use these documents for:", options, default, True)
        if not ok:
            return
        any_kind = "Any kind of meeting"
        kinds = [any_kind] + type_names(self.config.meeting_types or None)
        kind, ok = QInputDialog.getItem(None, "Which kind of meeting?",
                                        "Use them for (from the meeting title, e.g. \"discovery\"):", kinds, 0, False)
        if not ok:
            return
        root = self.config.notes_path
        target = root / self.config.knowledge.folder_name if choice == everyone else \
            root / choice / self.config.knowledge.folder_name
        if kind != any_kind:
            target = target / kind
        added = add_documents(files, target)
        self.tray.showMessage("Reference documents added", f"{len(added)} file(s) in {target}",
                              QSystemTrayIcon.Information, 5000)

    def open_notes(self) -> None:
        root = self.config.notes_path
        root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def open_settings(self, focus: str = "") -> None:
        from .settings import SettingsDialog

        parent = self.home if self.home is not None and self.home.isVisible() else None
        dlg = SettingsDialog(self.config, self.config_path, parent, focus=focus)
        dlg.raise_()
        dlg.activateWindow()
        saved = dlg.exec()
        self.history = CoachHistory(self.config.data_path / "coaching.json")   # it may have been cleared
        if saved:
            self.reload_config()
            self.tray.showMessage("Settings saved", self.calendar.status if self.calendar.configured
                                  else "Calendar not connected", QSystemTrayIcon.Information, 4000)
        elif self.home is not None:
            self.home.refresh()   # e.g. signed in to Claude, then cancelled the rest

    def quit(self) -> None:
        self.quitting = True          # the home window hides on close; when quitting it really closes
        if self.window is not None:
            self.window.close()
        self.tray.hide()
        self.app.exit(0)              # Qt 6's quit() asks windows first, and the home window says no


def _exists(w: QWidget) -> bool:
    try:
        w.isVisible()
        return True
    except RuntimeError:   # already deleted
        return False


def _alive(w: QWidget) -> bool:
    try:
        return w.isVisible()
    except RuntimeError:   # already deleted
        return False


def run_tray(config: Config, config_path: Path | None = None, start: str = "show", single=None) -> int:
    """start: show (open the home window), background (tray only), listen, settings."""
    if sys.platform == "darwin":
        from ..macos import set_app_name
        set_app_name("HeyListen")      # before Qt starts Cocoa: the menu bar shows this name
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("HeyListen")
    app.setWindowIcon(app_icon())
    if sys.platform == "darwin":
        from ..macos import set_dock_name
        set_dock_name("HeyListen")
        app._dock_icon = DockIcon(app)   # kept alive with the app
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.error("No system tray available")
        return 1
    tray = TrayApp(app, config, config_path, start)
    if single is not None:
        single.listen(tray.on_message)
    return app.exec()
