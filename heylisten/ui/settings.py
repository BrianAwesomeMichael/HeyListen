"""Settings window: writes config.local.toml (private, not in git)."""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from .. import startup
from ..config import Config, dropbox_folder, documents_folder, save_local_settings
from ..core.llm import Claude
from . import theme

COACH_MODES = [("auto", "Review me automatically"), ("ask", "Ask me first"), ("off", "Never")]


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
            "format</b> and paste it here. Anyone with this address can read your calendar, so it is stored "
            "only in your private settings file."))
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
        lay.addWidget(_help("Used to tell when a question is aimed at you, and which voice is you in reviews."))

        lay.addWidget(_section("CLAUDE (SUGGESTED REPLIES AND PERFORMANCE REVIEWS)"))
        ok, why = Claude(config.cloud).available()
        self.claude_status = _help(("✓ " if ok else "✗ ") + why)
        lay.addWidget(self.claude_status)
        row = QHBoxLayout()
        self.api_key = QLineEdit(config.cloud.api_key, placeholderText="sk-ant-…  (leave empty if you used ant auth login)")
        self.api_key.setEchoMode(QLineEdit.Password)
        row.addWidget(self.api_key, 1)
        lay.addLayout(row)
        lay.addWidget(_help(
            'Sign in with the <code>ant</code> command line tool (<code>ant auth login</code>), or paste an API key '
            'from <a href="https://console.anthropic.com/settings/keys" style="color:#9DBBF5">the Claude Console</a>. '
            "A pasted key is kept in your private settings file."))
        form = QFormLayout()
        self.coach = QComboBox()
        for key, text in COACH_MODES:
            self.coach.addItem(text, key)
        self.coach.setCurrentIndex(max(0, [k for k, _ in COACH_MODES].index(config.coach.after_meeting)
                                       if config.coach.after_meeting in dict(COACH_MODES) else 0))
        form.addRow("Rate my performance after meetings", self.coach)
        lay.addLayout(form)

        lay.addWidget(_section("NOTES"))
        row = QHBoxLayout()
        self.default_notes = (dropbox_folder() or documents_folder()) / "Meeting Notes"
        self.notes = QLineEdit(str(config.notes_path))
        row.addWidget(self.notes, 1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        lay.addLayout(row)
        lay.addWidget(_help("Each client gets its own folder inside this one."))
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

        target = {"calendar": self.ics, "name": self.my_name, "claude": self.api_key}.get(focus)
        if target is not None:
            target.setFocus()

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
                self._result.done.emit(f"✗ Could not read it: {exc}", False)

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
        key = self.api_key.text().strip()
        updates = {
            "calendar": {"ics_url": self.ics.text().strip(), "remind_minutes": remind or [10, 5, 1],
                         "auto_listen": self.auto_listen.isChecked()},
            "suggestions": {"my_name": self.my_name.text().strip()},
            "cloud": {"api_key": key},
            "coach": {"after_meeting": self.coach.currentData()},
            "notes": {"folder": notes_value},
        }
        save_local_settings(updates, self.config_path)
        old = self.config.cloud.api_key
        if key:
            os.environ["ANTHROPIC_API_KEY"] = key
        elif old and os.environ.get("ANTHROPIC_API_KEY") == old:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        if os.environ.get("APPDATA"):
            installed = (startup.startup_folder() / startup.SHORTCUT).exists()
            try:
                if self.startup.isChecked() and not installed:
                    startup.install()
                elif not self.startup.isChecked() and installed:
                    startup.uninstall()
            except Exception:
                pass
        self.accept()
