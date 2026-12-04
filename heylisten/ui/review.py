"""Rate my performance: a panel (used in the wrap-up window) and a window for past reviews."""

from __future__ import annotations

import logging
import re
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from ..core.coach import Review, compute_stats, quick_verdict, review_meeting, stats_lines
from ..core.engine import MIC_ME
from . import theme

log = logging.getLogger(__name__)


def review_markdown(r: Review) -> str:
    out = []
    if r.text:
        out.append(re.sub(r"^\s*Score:[^\n]*\n", "", r.text, count=1).strip())   # shown above already
    else:
        if r.quick:
            out += ["## Quick verdict (from the numbers)", ""] + [f"- {q}" for q in r.quick] + [""]
        else:
            out += ["## Quick verdict", "", "Nothing stood out in the numbers. That is not praise: the full "
                    "review needs Claude.", ""]
        if r.error:
            out += [f"_Full review unavailable: {r.error}_", ""]
    out += ["", "### The numbers", ""] + [f"- {s}" for s in r.stats]
    return "\n".join(out)


def engine_title(engine) -> str:
    if engine.notes_title:
        return engine.notes_title
    if engine.notes is not None:
        return engine.notes.title
    return f"Meeting at {engine.started_at:%H:%M}" if engine.started_at else "Meeting"


class _Done(QObject):
    done = Signal(object)


class ReviewPanel(QWidget):
    """Shows a saved review, or reviews a finished meeting (engine)."""

    def __init__(self, tray, engine=None, review: Review | None = None, auto: bool = False):
        super().__init__()
        self.tray = tray
        self.engine = engine
        self.reviewed = False
        self.saved: Review | None = None     # the review as saved to history (None if informal / not run)
        self.last: Review | None = None      # the latest review shown, saved or not
        self._done = _Done()
        self._done.done.connect(self.show_review)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        top = QHBoxLayout()
        self.score = QLabel("", objectName="BigScore")
        top.addWidget(self.score)
        self.headline = QLabel("", objectName="Title")
        self.headline.setWordWrap(True)
        top.addWidget(self.headline, 1)
        lay.addLayout(top)

        self.picker = None
        if engine is not None and review is None:
            row = QHBoxLayout()
            row.addWidget(QLabel("Which voice was you?", objectName="Body"))
            self.picker = QComboBox()
            for name, secs, _ in engine.voices():
                self.picker.addItem(f"{name}  ({secs / 60:.1f} min)", name)
            if any(src == "mic" for *_, src, _ in engine.transcript.values()):
                self.picker.addItem("Everything on my microphone", MIC_ME)
            guess = engine.guess_me()
            if guess is not None:
                self.picker.setCurrentIndex(max(0, self.picker.findData(guess)))
            self.picker.currentIndexChanged.connect(self.show_numbers)
            row.addWidget(self.picker, 1)
            self.go = QPushButton("Review me", objectName="PrimaryButton")
            self.go.clicked.connect(self.run)
            row.addWidget(self.go)
            lay.addLayout(row)
            self.informal = QCheckBox("Informal meeting: show me, but don't count it toward my scores and goals")
            self.informal.setToolTip("You can tick this before or after the review")
            self.informal.toggled.connect(self._informal_toggled)
            lay.addWidget(self.informal)

        self.body = QTextBrowser()
        self.body.setOpenExternalLinks(True)
        lay.addWidget(self.body, 1)
        self.status = QLabel("", objectName="Subtitle")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        if review is not None:
            self.show_review(review)
        else:
            self.show_numbers()
            if auto and engine.guess_me() is not None:
                self.run()
            elif engine.guess_me() is None:
                self.status.setText("Pick which voice was you, then Review me. (Set your name in Settings to skip this.)")

    def me(self) -> str:
        return self.picker.currentData() if self.picker is not None else ""

    def show_numbers(self) -> None:
        stats = compute_stats(self.engine.review_lines(self.me()))
        md = ["### The numbers", ""] + [f"- {s}" for s in stats_lines(stats)]
        quick = quick_verdict(stats)
        if quick:
            md = ["### At a glance", ""] + [f"- {q}" for q in quick] + [""] + md
        self.body.setMarkdown("\n".join(md))

    def run(self) -> None:
        if self.picker is not None:
            self.picker.setEnabled(False)
            self.go.setEnabled(False)
        self.status.setText("Claude is reading the whole meeting. This takes a minute or so…")
        self.score.setText("…")
        me = self.me()
        engine = self.engine
        cfg = engine.config
        lines = engine.review_lines(me)
        names = set(engine.suggester.names) | ({cfg.suggestions.my_name} if cfg.suggestions.my_name else set())
        names.discard(me)
        history = self.tray.history
        save = not self.informal.isChecked()
        self.tray.reviewed_engine = engine
        self.reviewed = True
        title = engine_title(engine)

        def work():
            try:
                r = review_meeting(lines, engine.meeting, engine.claude, history, cfg.coach, engine.redactor,
                                   names, cfg.suggestions.my_name or ("" if me == MIC_ME else me), title=title,
                                   save=save)
            except Exception as exc:
                from ..core.errors import report
                r = Review(when="", title=title, error=report(log, exc, context="Review"))
            self._done.done.emit(r)

        threading.Thread(target=work, name="coach", daemon=True).start()

    def show_review(self, r: Review) -> None:
        self.score.setText(f"{r.score:g}/10" if r.score is not None else "—")
        self.headline.setText(r.headline or "")
        self.body.setMarkdown(review_markdown(r))
        self.last = r
        if self.picker is not None:
            self._to_notes()
            self.saved = r if r in self.tray.history.reviews else None
            if self.informal.isChecked() and self.saved is not None:
                self._informal_toggled(True)     # ticked while Claude was still reading
            else:
                self._show_saved()
        if self.tray is not None and getattr(self.tray, "home", None) is not None:
            self.tray.home.refresh()


    def _to_notes(self) -> None:
        """Keep the review with the meeting's notes ("How I did"), counted or not."""
        from ..core.coach import notes_section
        e, r = self.engine, self.last
        n = e.notes if e is not None else None
        if r is None or n is None or e.off_record:
            return
        n.review_md = notes_section(r, counted=self.saved is not None or r in self.tray.history.reviews)
        n.write()
        if r.notes != str(n.path):
            r.notes = str(n.path)
            if r in self.tray.history.reviews:
                self.tray.history.save()

    def _show_saved(self) -> None:
        r = self.last
        if r is None:
            return
        self.status.setText("Not counted (informal meeting). Untick to count it." if self.saved is None else
                            "Saved. Your next review will check whether you did the three things above."
                            if r.text else "Saved (numbers only).")

    def _informal_toggled(self, on: bool) -> None:
        r = self.last
        if r is None:
            return                           # not reviewed yet: run() reads the box
        hist = self.tray.history
        if on and self.saved is not None:
            hist.remove(self.saved)
            self.saved = None
        elif not on and self.saved is None and not r.error:
            hist.add(r)
            self.saved = r
        self._show_saved()
        self._to_notes()
        if getattr(self.tray, "home", None) is not None:
            self.tray.home.refresh()


class ReviewWindow(QWidget):
    """A past review, opened from the home window."""

    def __init__(self, tray, engine=None, review: Review | None = None, auto: bool = False):
        super().__init__(None, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("HeyListen: how you did")
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(760, 820)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 18)
        lay.setSpacing(10)
        lay.addWidget(QLabel("RATE MY PERFORMANCE", objectName="SuggestLabel"))
        title = review.title if review else engine_title(engine)
        when = review.when.replace("T", " ") if review else ""
        head = QLabel(title + (f"  ·  {when}" if when else ""), objectName="Heading")
        head.setWordWrap(True)
        lay.addWidget(head)
        self.panel = ReviewPanel(tray, engine, review, auto)
        lay.addWidget(self.panel, 1)
        buttons = QHBoxLayout()
        if review is not None and tray is not None:
            delete = QPushButton("Delete this review", objectName="EndButton")
            delete.setToolTip("Remove it from your scores, trend and goals")
            delete.clicked.connect(lambda: (tray.history.remove(review), tray.home and tray.home.refresh(),
                                            self.close()))
            buttons.addWidget(delete)
        if review is not None and review.notes and tray is not None:
            notes = QPushButton("Read the meeting notes")
            notes.clicked.connect(lambda: tray.show_notes(review.notes))
            buttons.addWidget(notes)
        buttons.addStretch()
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.panel.body.toPlainText()))
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        buttons.addWidget(copy)
        buttons.addWidget(close)
        lay.addLayout(buttons)
