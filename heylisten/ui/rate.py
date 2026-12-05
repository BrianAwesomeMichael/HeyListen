"""👍 / 👎 buttons: rate a reply, an idea or a summary, so later ones fit you better.

👍 = good (click again to take it back). 👎 opens a short menu: what was wrong, or what
you'd have said instead. The rating goes to Engine.rate() (suggestion_feedback.json).
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtWidgets import QHBoxLayout, QInputDialog, QMenu, QPushButton, QWidget

from . import theme

DOWN = [("wrong", "Wrong facts or off topic"), ("style", "Not how I'd say it"),
        ("misheard", "Misheard (the transcript was wrong)"), ("bad", "Just not useful")]


class Thumbs(QWidget):
    """on_rate(verdict, note, better): verdict good | wrong | style | misheard | bad, or "" (taken back)."""

    def __init__(self, on_rate: Callable[[str, str, str], None], what: str = "this", ask_note: bool = False,
                 parent=None):
        super().__init__(parent)
        self.on_rate, self.what, self.ask_note = on_rate, what, ask_note
        self.verdict = ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.up = QPushButton("👍", objectName="IconButton", toolTip=f"Good: more like {what}")
        self.down = QPushButton("👎", objectName="IconButton", toolTip=f"Not good: tell it what was wrong with {what}")
        self.up.clicked.connect(self._up)
        self.down.clicked.connect(self._down)
        lay.addWidget(self.up)
        lay.addWidget(self.down)

    def reset(self, verdict: str = "") -> None:
        self.verdict = verdict
        self.up.setStyleSheet(f"background:{theme.ACCENT_BG};" if verdict == "good" else "")
        self.down.setStyleSheet(f"background:#3A2326;" if verdict and verdict != "good" else "")

    def _up(self) -> None:
        verdict = "" if self.verdict == "good" else "good"
        self.reset(verdict)
        self.on_rate(verdict, "", "")

    def _down(self) -> None:
        if self.verdict and self.verdict != "good":
            self.reset("")
            self.on_rate("", "", "")
            return
        if self.ask_note:       # a summary: what should be different next time?
            note, ok = QInputDialog.getText(self, "What should be different?",
                                            f"What was wrong with {self.what}? (e.g. too long, missed the "
                                            "deadlines, wrong owner). Used for every wrap-up from now on.")
            if ok:
                self.reset("bad")
                self.on_rate("bad", note.strip(), "")
            return
        menu = QMenu(self)
        for key, text in DOWN:
            menu.addAction(text, lambda k=key: self._pick(k))
        menu.addSeparator()
        menu.addAction("What I'd have said instead…", self._better)
        menu.exec(self.down.mapToGlobal(self.down.rect().bottomLeft()))

    def _pick(self, verdict: str) -> None:
        self.reset(verdict)
        self.on_rate(verdict, "", "")

    def _better(self) -> None:
        text, ok = QInputDialog.getText(self, "What would you have said?",
                                        "Your words: later suggestions learn your style from them.")
        if ok and text.strip():
            self.reset("style")
            self.on_rate("style", "", text.strip())
