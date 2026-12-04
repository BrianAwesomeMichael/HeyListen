"""Background app: a tray icon that watches your calendar, reminds you before
meetings (10, 5 and 1 minutes by default) with the agenda, and opens the
captions window when you start listening."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMenu, QPushButton, QSystemTrayIcon,
    QVBoxLayout, QWidget,
)

from ..config import PROJECT_ROOT, Config
from ..core.calendar import CalendarService, reminder_due
from ..core.engine import Engine, build_sources
from ..core.knowledge import add_documents
from ..core.meeting import Meeting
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
    f = QFont("Segoe UI", 22, QFont.Bold)
    p.setFont(f)
    p.drawText(QRect(0, 0, 64, 64), Qt.AlignCenter, "H")
    p.end()
    return QIcon(pm)


def minutes_until(m: Meeting, now: datetime) -> float:
    return (m.start - now).total_seconds() / 60


class ReminderCard(QWidget):
    """Bottom-right card: when, what, who, agenda, and Start listening / Join."""

    def __init__(self, tray: "TrayApp", meeting: Meeting, heading: str, auto_hide_s: int = 0):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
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


class TrayApp(QObject):
    refreshed = Signal()

    def __init__(self, app: QApplication, config: Config):
        super().__init__()
        self.app = app
        self.config = config
        self.calendar = CalendarService(config)
        self.people = PeopleBook(config.data_path / "people.json")
        self.runner = WhisperRunner(config.stt)       # loaded on first use, then reused
        self.engine: Engine | None = None
        self.window = None
        self.cards: list[ReminderCard] = []
        self.reminded: set[tuple[str, str]] = set()
        self._refreshing = False

        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip("HeyListen")
        self.menu = QMenu()
        self.menu.setStyleSheet(theme.STYLESHEET)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._activated)
        self.refreshed.connect(self.on_refreshed)
        self.build_menu()
        self.tray.show()

        self.tick = QTimer(self)
        self.tick.timeout.connect(self.check_reminders)
        self.tick.start(15_000)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.refresh_calendar)
        self.poll.start(int(max(1.0, config.calendar.poll_minutes) * 60_000))
        QTimer.singleShot(500, self.refresh_calendar)
        if not self.calendar.configured:
            self.tray.showMessage("HeyListen is running",
                                  "Calendar not connected yet. Right-click the tray icon > Settings to add it.",
                                  QSystemTrayIcon.Information, 8000)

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

    def remind(self, m: Meeting, heading: str, auto_hide_s: int = 0) -> None:
        log.info("Reminder: %s — %s", heading, m.title)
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
        self.menu.addAction("Add reference documents…", self.add_reference_docs)
        self.menu.addAction("Open notes folder", self.open_notes)
        self.menu.addAction("Refresh calendar", self.refresh_calendar)
        self.menu.addAction("Settings…", self.open_settings)
        self.menu.addSeparator()
        self.menu.addAction("Quit HeyListen", self.quit)

    def _activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.window is not None:
                self.show_window()
            else:
                m = self.calendar.current_or_next() or next(iter(self.calendar.upcoming()), None)
                if m is not None:
                    self.remind(m, f"{m.start:%A %H:%M}".upper())
                else:
                    self.tray.showMessage("HeyListen", self.calendar.status, QSystemTrayIcon.Information, 4000)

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
        self.tray.setIcon(app_icon(listening=True))
        self.build_menu()

    def on_window_closed(self) -> None:
        self.engine = None
        self.window = None
        self.tray.setIcon(app_icon())
        self.build_menu()

    def show_window(self) -> None:
        if self.window is not None:
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()

    # ---- files ----------------------------------------------------------------------------
    def client_folders(self) -> list[str]:
        names = [c.folder or c.name for c in self.config.clients]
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
        root = self.config.notes_path
        target = root / self.config.knowledge.folder_name if choice == everyone else \
            root / choice / self.config.knowledge.folder_name
        added = add_documents(files, target)
        self.tray.showMessage("Reference documents added", f"{len(added)} file(s) in {target}",
                              QSystemTrayIcon.Information, 5000)

    def open_notes(self) -> None:
        root = self.config.notes_path
        root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def open_settings(self) -> None:
        local = PROJECT_ROOT / "config.local.toml"
        if not local.exists():
            local.write_text(LOCAL_TEMPLATE, encoding="utf-8")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(local)))

    def quit(self) -> None:
        if self.window is not None:
            self.window.close()
        self.tray.hide()
        self.app.quit()


LOCAL_TEMPLATE = """# Your private HeyListen settings. This file is not committed to git.
# Restart HeyListen after editing (right-click the tray icon > Quit, then start it again).

[calendar]
# Google Calendar > Settings > (your calendar) > Integrate calendar > "Secret address in iCal format".
# Paste it between the quotes. Keep it secret: anyone with it can read your calendar.
ics_url = ""
remind_minutes = [10, 5, 1]
auto_listen = false

[suggestions]
my_name = ""          # your name as people say it, so questions to you trigger a suggestion
"""


def run_tray(config: Config) -> int:
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.error("No system tray available")
        return 1
    tray = TrayApp(app, config)   # noqa: F841  (kept alive by the event loop)
    return app.exec()
