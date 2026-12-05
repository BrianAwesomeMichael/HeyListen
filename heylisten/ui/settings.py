"""Settings window: writes config.local.toml (private, not in git)."""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .. import startup
from ..config import Config, dropbox_folder, documents_folder, save_local_settings
from ..core.credentials import KEYS_URL, check_key, delete_key, get_key, mask, set_key
from ..core.llm import Claude
from . import theme

log = logging.getLogger(__name__)

COACH_MODES =[("auto", "Review me automatically"), ("ask", "Ask me first"), ("off", "Never")]


class _Result(QObject):
    done = Signal(str, bool)


def _section(text: str) -> QLabel:
    lab = QLabel(text, objectName="SectionLabel")
    lab.setContentsMargins(0, 14, 0, 2)
    return lab


def _help(text: str) -> QLabel:
    lab = QLabel(text, objectName="Subtitle")
    lab.setWordWrap(True)
    lab.setTextInteractionFlags(Qt.TextBrowserInteraction)
    lab.setOpenExternalLinks(True)
    return lab


class ClaudeSignIn(QDialog):
    """Sign in without a command line: open the Console, create a key, paste it, done."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Sign in to Claude")
        self.setStyleSheet(theme.STYLESHEET)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setMinimumWidth(560)
        self._result = _Result()
        self._result.done.connect(self._checked)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(10)
        lay.addWidget(QLabel("Sign in to Claude", objectName="Heading"))
        lay.addWidget(_help(
            "HeyListen talks to Claude with a key from your Claude Console account (separate from a claude.ai "
            "subscription; usage is billed there, usually cents per meeting)."))
        lay.addWidget(_section("1.  GET A KEY"))
        lay.addWidget(_help("Sign in (or create an account), click <b>Create Key</b>, name it <i>HeyListen</i>, "
                            "and copy it."))
        open_btn = QPushButton("Open the Claude Console in my browser")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(KEYS_URL)))
        lay.addWidget(open_btn, 0, Qt.AlignLeft)
        lay.addWidget(_section("2.  PASTE IT HERE"))
        self.key = QLineEdit(placeholderText="sk-ant-…")
        self.key.setEchoMode(QLineEdit.Password)
        self.key.textChanged.connect(lambda: self.status.setText(""))
        lay.addWidget(self.key)
        self.status = _help("")
        lay.addWidget(self.status)
        lay.addWidget(_help("The key is stored in Windows Credential Manager on this PC, not in a file."))
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Connect", objectName="PrimaryButton")
        self.ok.clicked.connect(self._check)
        self.ok.setDefault(True)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok)
        lay.addLayout(buttons)

    def _check(self) -> None:
        key = "".join(self.key.text().split())
        if not key:
            self.status.setText("Paste the key first.")
            return
        self.ok.setEnabled(False)
        self.status.setStyleSheet("")
        self.status.setText("Checking with Claude…")
        def work():
            ok, text = check_key(key)
            self._result.done.emit(text, ok)

        threading.Thread(target=work, daemon=True).start()

    def _checked(self, text: str, ok: bool) -> None:
        self.ok.setEnabled(True)
        if ok:
            key = "".join(self.key.text().split())
            stored = set_key(key)
            if not stored:
                self.status.setText("Connected, but this PC has no password store: you'll need to sign in "
                                    "again next time.")
            self.accept()
            return
        self.status.setText("✗ " + text)
        self.status.setStyleSheet(f"color:{theme.ERROR};")


class SettingsDialog(QDialog):
    def __init__(self, config: Config, config_path: Path | None = None, parent=None, focus: str = ""):
        super().__init__(parent)
        self.config = config
        self.config_path = config_path
        self.setWindowTitle("HeyListen settings")
        self.setStyleSheet(theme.STYLESHEET)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.resize(640, 760)
        self._result = _Result()
        self._result.done.connect(self._show_test)
        self._cu_result = _Result()
        self._cu_result.done.connect(self._clickup_checked)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(24, 12, 24, 12)
        lay.setSpacing(6)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        cal = config.calendar
        lay.addWidget(_section("GOOGLE CALENDAR"))
        lay.addWidget(_help(
            "In Google Calendar (on the web): click ⚙ → <b>Settings</b> → click your calendar under "
            "<i>Settings for my calendars</i> → <b>Integrate calendar</b> → copy <b>Secret address in iCal "
            "format</b> and paste it here.<br>This does <b>not</b> make your calendar public: it is an unlisted "
            "private link that only works for whoever has it. It is kept only on this PC, in your private settings "
            "file, and you can reset it on that same Google page at any time."))
        row = QHBoxLayout()
        self.ics = QLineEdit(cal.ics_url, placeholderText="https://calendar.google.com/calendar/ical/…/basic.ics")
        self.ics.setEchoMode(QLineEdit.Password)
        row.addWidget(self.ics, 1)
        show = QPushButton("Show", checkable=True)
        show.toggled.connect(lambda on: self.ics.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        row.addWidget(show)
        self.test_btn = QPushButton("Test")
        self.test_btn.clicked.connect(self._test_calendar)
        row.addWidget(self.test_btn)
        lay.addLayout(row)
        self.test_label = _help("")
        lay.addWidget(self.test_label)
        if cal.google_credentials:
            lay.addWidget(_help(f"Also set up: Google sign-in (OAuth) with {cal.google_credentials}. "
                                "That is used instead of the address above."))

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        self.remind = QLineEdit(", ".join(str(m) for m in cal.remind_minutes), placeholderText="10, 5, 1")
        form.addRow("Remind me (minutes before)", self.remind)
        lay.addLayout(form)
        self.auto_listen = QCheckBox("Start listening by itself when a meeting starts")
        self.auto_listen.setChecked(cal.auto_listen)
        lay.addWidget(self.auto_listen)

        lay.addWidget(_section("YOU"))
        form = QFormLayout()
        self.my_name = QLineEdit(config.suggestions.my_name, placeholderText="e.g. Brian")
        form.addRow("Your name, as people say it", self.my_name)
        lay.addLayout(form)
        lay.addWidget(_help("Used to tell when a question is aimed at you, and which voice is you in reviews. "
                            "Click your own name on a caption once and HeyListen knows your voice from then on."))
        self.headset = QCheckBox("I use a headset on calls: everything on my mic is me")
        self.headset.setToolTip("Leave off for conference rooms or if anyone else might talk near your mic: "
                                "then voices on the mic are told apart, like voices on the call.")
        self.headset.setChecked(config.speakers.mic_is_me in ("auto", "always"))
        lay.addWidget(self.headset)

        lay.addWidget(_section("CLAUDE (SUGGESTED REPLIES AND PERFORMANCE REVIEWS)"))
        row = QHBoxLayout()
        self.claude_status = _help("")
        row.addWidget(self.claude_status, 1)
        self.sign_in = QPushButton("Sign in to Claude…")
        self.sign_in.clicked.connect(self._sign_in)
        self.sign_out = QPushButton("Sign out")
        self.sign_out.clicked.connect(self._sign_out)
        row.addWidget(self.sign_in)
        row.addWidget(self.sign_out)
        lay.addLayout(row)
        self._update_claude()
        local = config.suggestions.local_model
        self.local_only = QCheckBox(f"Use only the model on this PC{f' ({local})' if local else ''}: "
                                    "no Claude, no cost")
        self.local_only.setToolTip("Replies, the wrap-up summary and to-dos, the performance review and term "
                                   "definitions all run on the local model. Free and private, a little less "
                                   "polished. Takes effect from the next meeting.")
        self.local_only.setChecked(config.cloud.local_only)
        self.local_only.setEnabled(bool(local) or config.cloud.local_only)
        lay.addWidget(self.local_only)
        if not local:
            lay.addWidget(_help("Needs a local model first: set <i>local_model</i> under [suggestions] "
                                "(for example qwen3.5:9b with Ollama)."))
        lay.addWidget(_help("Rate answers with 👍 / 👎 as you go: both the local model and Claude learn your "
                            "style from your ratings."))
        form = QFormLayout()
        self.coach = QComboBox()
        for key, text in COACH_MODES:
            self.coach.addItem(text, key)
        self.coach.setCurrentIndex(max(0, [k for k, _ in COACH_MODES].index(config.coach.after_meeting)
                                       if config.coach.after_meeting in dict(COACH_MODES) else 0))
        form.addRow("Rate my performance after meetings", self.coach)
        lay.addLayout(form)
        row = QHBoxLayout()
        self.history_label = _help("")
        row.addWidget(self.history_label, 1)
        self.clear_history = QPushButton("Clear review history…")
        self.clear_history.clicked.connect(self._clear_history)
        row.addWidget(self.clear_history)
        lay.addLayout(row)
        self._update_history()

        lay.addWidget(_section("CLICKUP (JOBS AND TASKS)"))
        lay.addWidget(_help(
            "Your jobs come from ClickUp (one list per job, like <i>ACM101 - Lobby Video Wall</i>), so after a "
            "meeting you pick the job and its notes go in that client's folder. Your to-dos can be added there as "
            "tasks. To connect: in ClickUp click your avatar → <b>Settings</b> → <b>Apps</b> → <b>Generate</b> "
            "an API token, copy it and paste it here. It is kept in Windows' password store, not in a file. "
            "Only job names and the tasks you send go between ClickUp and this PC."))
        row = QHBoxLayout()
        from ..core import credentials
        self.cu_token = QLineEdit(placeholderText="pk_…  (paste your ClickUp API token)")
        self.cu_token.setEchoMode(QLineEdit.Password)
        row.addWidget(self.cu_token, 1)
        self.cu_connect = QPushButton("Connect")
        self.cu_connect.clicked.connect(self._connect_clickup)
        row.addWidget(self.cu_connect)
        lay.addLayout(row)
        row = QHBoxLayout()
        self.cu_status = _help("")
        row.addWidget(self.cu_status, 1)
        self.cu_open = QPushButton("Open ClickUp settings")
        self.cu_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(credentials.CLICKUP_TOKEN_URL)))
        row.addWidget(self.cu_open)
        self.cu_disconnect = QPushButton("Disconnect")
        self.cu_disconnect.clicked.connect(self._disconnect_clickup)
        row.addWidget(self.cu_disconnect)
        lay.addLayout(row)
        self._update_clickup()

        form = QFormLayout()
        self.cu_list = QLineEdit(config.clickup.my_list, placeholderText="Paste the link to your personal list")
        self.cu_list.setToolTip("In ClickUp open My Tasks > Personal List and copy the address from the browser. "
                                "Your to-dos go there under client ▸ job, like your projects.")
        form.addRow("My tasks go to", self.cu_list)
        lay.addLayout(form)

        lay.addWidget(_section("TO-DOS"))
        form = QFormLayout()
        self.due_days = QSpinBox()
        self.due_days.setRange(0, 30)
        self.due_days.setValue(config.todos.default_days)
        self.due_days.setSuffix(" working day(s) after the meeting")
        form.addRow("Due by default", self.due_days)
        lay.addLayout(form)
        lay.addWidget(_help("Used when nobody said a deadline. When someone does (\"by Friday\"), that date is used."))
        self.cu_add = QCheckBox("After a meeting, add my to-dos to my personal ClickUp list")
        self.cu_add.setChecked(config.clickup.add_my_todos)
        lay.addWidget(self.cu_add)

        lay.addWidget(_section("HOME WINDOW"))
        self.show_setup = QCheckBox("Show the \"Get set up\" list")
        self.show_setup.setChecked(not config.ui.hide_setup)
        lay.addWidget(self.show_setup)

        lay.addWidget(_section("NOTES"))
        row = QHBoxLayout()
        self.default_notes = (dropbox_folder() or documents_folder()) / "Meeting Notes"
        self.notes = QLineEdit(str(config.notes_path))
        row.addWidget(self.notes, 1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        lay.addLayout(row)
        lay.addWidget(_help("Each client gets its own folder inside this one, with a folder per job."))
        self.startup = QCheckBox("Start HeyListen when Windows starts (quietly, in the tray)")
        self.startup.setChecked((startup.startup_folder() / startup.SHORTCUT).exists()
                                if os.environ.get("APPDATA") else False)
        lay.addWidget(self.startup)
        lay.addStretch()

        buttons = QHBoxLayout()
        buttons.setContentsMargins(24, 10, 24, 16)
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save", objectName="PrimaryButton")
        save.clicked.connect(self.save)
        save.setDefault(True)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        outer.addLayout(buttons)

        target = {"calendar": self.ics, "name": self.my_name, "clickup": self.cu_token}.get(focus)
        if target is not None:
            target.setFocus()
        if focus == "claude" and not Claude(config.cloud).available()[0]:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self._sign_in)

    # ---- ClickUp ------------------------------------------------------------------------------
    def _update_clickup(self, text: str = "", ok: bool | None = None) -> None:
        from ..core import credentials
        saved = bool(credentials.get_secret(credentials.CLICKUP))
        if not text:
            text = "✓ Connected." if saved else "Not connected."
            ok = saved
        self.cu_status.setText(text)
        self.cu_status.setStyleSheet(f"color:{theme.ACCENT_TEXT if ok else theme.ERROR if text.startswith('✗') else theme.TEXT_MUTED};")
        self.cu_disconnect.setVisible(saved)
        self.cu_connect.setText("Change token" if saved else "Connect")

    def _connect_clickup(self) -> None:
        token = self.cu_token.text().strip()
        if not token:
            self.cu_token.setFocus()
            self._update_clickup("Paste the token first (ClickUp → Settings → Apps).", False)
            return
        self.cu_connect.setEnabled(False)
        self.cu_status.setText("Checking with ClickUp…")

        def work():
            from ..core.clickup import check_token
            ok, msg = check_token(token)
            if ok:
                from ..core import credentials
                if not credentials.set_secret(credentials.CLICKUP, token):
                    ok, msg = False, "Couldn't save the token in the Windows password store."
            self._cu_result.done.emit(("✓ " if ok else "✗ ") + msg, ok)

        threading.Thread(target=work, daemon=True).start()

    def _clickup_checked(self, text: str, ok: bool) -> None:
        self.cu_connect.setEnabled(True)
        if ok:
            self.cu_token.clear()
            tray = getattr(self.parent(), "tray", None)
            if tray is not None:
                tray.sync_jobs(force=True)
        self._update_clickup(text, ok)

    def _disconnect_clickup(self) -> None:
        from ..core import credentials
        credentials.delete_secret(credentials.CLICKUP)
        self._update_clickup()

    # ---- review history -------------------------------------------------------------------
    def _history(self):
        from ..core.coach import CoachHistory
        return CoachHistory(self.config.data_path / "coaching.json")

    def _update_history(self) -> None:
        n = len(self._history().reviews)
        self.history_label.setText(f"{n} saved review{'s' if n != 1 else ''} (scores, trend and goals)" if n
                                   else "No saved reviews.")
        self.clear_history.setEnabled(n > 0)

    def _clear_history(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(QMessageBox.Warning, "Clear review history?",
                          "Your scores, trend and goals start over. A backup copy is kept in the data folder.",
                          QMessageBox.Cancel, self)
        box.setStyleSheet(theme.STYLESHEET)
        yes = box.addButton("Clear", QMessageBox.DestructiveRole)
        box.exec()
        if box.clickedButton() is yes:
            self._history().clear()
            self._update_history()
            parent = self.parent()
            tray = getattr(parent, "tray", None)
            if tray is not None:
                tray.history.reviews.clear()

    # ---- Claude ------------------------------------------------------------------------
    def _update_claude(self) -> None:
        ok, why = Claude(self.config.cloud).available()
        saved = get_key()
        if ok and saved and os.environ.get("ANTHROPIC_API_KEY") == saved:
            why = f"Signed in with key {mask(saved)}"
        self.claude_status.setText(("✓ " if ok else "✗ ") + why.split(" (Settings")[0])
        self.claude_status.setStyleSheet(f"color:{theme.ACCENT_TEXT if ok else theme.TEXT_MUTED};")
        self.sign_in.setText("Change key…" if saved else "Sign in to Claude…")
        self.sign_out.setVisible(bool(saved))

    def _sign_in(self) -> None:
        if ClaudeSignIn(self).exec():
            self._update_claude()

    def _sign_out(self) -> None:
        delete_key()
        self._update_claude()

    # ---- actions -----------------------------------------------------------------------
    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Notes folder", self.notes.text())
        if folder:
            self.notes.setText(folder)

    def _test_calendar(self) -> None:
        url = self.ics.text().strip()
        if not url:
            self.test_label.setText("Paste the address first.")
            return
        self.test_btn.setEnabled(False)
        self.test_label.setText("Checking…")
        hours = self.config.calendar.lookahead_hours

        def work():
            from ..core.calendar import IcsCalendar
            try:
                now = datetime.now()
                meetings = IcsCalendar(url).fetch(now - timedelta(hours=2), now + timedelta(hours=hours))
                names = ", ".join(f"{m.start:%H:%M} {m.title}" for m in meetings[:4])
                self._result.done.emit(f"✓ Works: {len(meetings)} meeting(s) in the next {hours:.0f} hours"
                                       + (f": {names}" if names else ""), True)
            except Exception as exc:
                from ..core.errors import report
                self._result.done.emit("✗ " + report(log, exc, "calendar", "Calendar test"), False)

        threading.Thread(target=work, daemon=True).start()

    def _show_test(self, text: str, ok: bool) -> None:
        self.test_btn.setEnabled(True)
        self.test_label.setText(text)
        self.test_label.setStyleSheet(f"color:{theme.ACCENT_TEXT if ok else theme.ERROR};")

    def save(self) -> None:
        try:
            remind = sorted({int(x) for x in self.remind.text().replace(";", ",").split(",") if x.strip()},
                            reverse=True)
        except ValueError:
            self.remind.setFocus()
            self.remind.setStyleSheet(f"border-color:{theme.ERROR};")
            return
        notes = self.notes.text().strip()
        notes_value = "" if not notes or Path(notes) == self.default_notes else notes
        updates = {
            "calendar": {"ics_url": self.ics.text().strip(), "remind_minutes": remind or [10, 5, 1],
                         "auto_listen": self.auto_listen.isChecked()},
            "suggestions": {"my_name": self.my_name.text().strip()},
            "coach": {"after_meeting": self.coach.currentData()},
            "notes": {"folder": notes_value},
            "speakers": {"mic_is_me": "auto" if self.headset.isChecked() else "never"},
            "todos": {"default_days": self.due_days.value()},
            "clickup": {"add_my_todos": self.cu_add.isChecked(), "my_list": self.cu_list.text().strip()},
            "ui": {"hide_setup": not self.show_setup.isChecked()},
        }
        updates["cloud"] = {"local_only": self.local_only.isChecked()}
        if self.config.cloud.api_key and get_key():
            updates["cloud"]["api_key"] = ""     # moved to the password store: take it out of the file
        save_local_settings(updates, self.config_path)
        if os.environ.get("APPDATA"):
            installed = (startup.startup_folder() / startup.SHORTCUT).exists()
            try:
                if self.startup.isChecked():
                    startup.install()   # (re)write it, so an older shortcut gets the current options
                elif not self.startup.isChecked() and installed:
                    startup.uninstall()
            except Exception:
                pass
        self.accept()
