"""Always-on-top meeting window (PySide6), laid out after the design mockup:
live captions with speaker names and a suggestion card on the left, terms to
know on the right."""

from __future__ import annotations

import html
import statistics
import sys
import threading

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QPushButton, QScrollArea,
    QSizeGrip, QVBoxLayout, QWidget,
)

from ..config import Config
from ..core.engine import Engine
from ..core.events import Caption, Event, Ideas, Notice, SpeakerUpdate, Status, Suggestion, Term
from ..osnames import HOTKEY_LABEL, ON_THIS_COMPUTER, SCREENSHOT_KEYS
from . import theme
from .rate import Thumbs

SOURCE_LABELS = {"mic": "Room", "system": "Meeting"}
SPEAKER_COL = 120
SPEAKER_COLORS = ["#9DBBF5", "#7FE0CF", "#C9A6F5", "#F5A6C1", "#A8D88A", "#F5C99D", "#8FD3F5"]
SOURCE_NAMES = {"glossary": "", "yours": "your glossary", "ollama": "local AI", "claude": "Claude",
                "wikipedia": "Wikipedia, check it fits"}
HOTKEY_ID = 1


def speaker_color(speaker_id: int) -> str:
    return SPEAKER_COLORS[(speaker_id - 1) % len(SPEAKER_COLORS)]


def label(text: str = "", name: str = "", wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


class EngineBridge(QObject):
    """Moves engine events from worker threads onto the Qt UI thread."""

    event = Signal(object)

    def __call__(self, ev: Event) -> None:
        self.event.emit(ev)


# ---- captions -----------------------------------------------------------------------

class CaptionRow(QWidget):
    def __init__(self, caption: Caption, window: "MainWindow"):
        super().__init__()
        self.window_ = window
        self.caption = caption
        self.speaker_id: int | None = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.speaker = QPushButton()
        self.speaker.setFixedWidth(SPEAKER_COL)
        self.speaker.clicked.connect(lambda: self.speaker_id is not None and window.speaker_menu(self))
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.text.linkActivated.connect(lambda href: window.show_term(href.removeprefix("term:")))
        self.text.setContextMenuPolicy(Qt.CustomContextMenu)
        self.text.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.speaker, 0, Qt.AlignTop)
        lay.addWidget(self.text, 1)
        self.update_caption(caption)

    def _menu(self, pos) -> None:
        word = self.text.selectedText().strip()
        menu = QMenu(self)
        if word:
            menu.addAction(f'Look up "{word[:40]}"', lambda: self.window_.engine.look_up(word))
        menu.addAction("Copy line", lambda: QApplication.clipboard().setText(self.caption.text))
        menu.exec(self.text.mapToGlobal(pos))

    def refresh_speaker(self) -> None:
        info = self.window_.speakers.get(self.speaker_id) if self.speaker_id is not None else None
        if info is None:
            text = SOURCE_LABELS.get(self.caption.source, self.caption.source) if not self.window_.speakers_on else "…"
            css = f"color:{theme.TEXT_MUTED};border:0;"
            tip = "Not enough speech yet to tell who this is"
        else:
            color = speaker_color(info.speaker_id)
            text = info.display
            if info.status == "named":
                css = f"color:{color};border:0;font-weight:600;"
                tip = {"voice": "Recognized by voice", "intro": "Introduced themselves",
                       "answered": "Answered twice when addressed", "you": "Named by you"}.get(info.source, "")
                tip += " · click to rename"
            elif info.status == "tentative":
                css = f"color:{color};border:1px dashed {color};font-weight:600;"
                tip = f"Guess: answered when {info.name} was addressed · click to confirm or fix"
            else:
                css = f"color:{theme.TEXT_BODY};border:1px dashed #5B6472;"
                tip = "Unknown voice · click to name"
        if self.caption.source == "system":
            tip += " · from meeting audio"
        if info is not None and info.name and len(text) > 14:
            tip = f"{info.name} · {tip}"
            text = text.split()[0] + ("?" if info.status == "tentative" and not text.split()[0].endswith("?") else "")
        self.speaker.setText(text)
        self.speaker.setToolTip(tip)
        self.speaker.setStyleSheet(
            f"QPushButton{{{css}min-height:28px;padding:0 8px;border-radius:7px;font-size:13px;"
            f"background:transparent;text-align:left;}} QPushButton:hover{{background:{theme.SURFACE};}}")

    def render_text(self) -> None:
        cap = self.caption
        known = self.window_.known_keys
        if not cap.final:
            self.text.setObjectName("CaptionLive")
            self.text.setText(f'{html.escape(cap.text)}<span style="color:{theme.ACCENT}"> ▍</span>')
        else:
            self.text.setObjectName("Caption")
            spans: list[tuple[int, int, str]] = []
            for surface, key in cap.terms:
                if key in known:
                    continue
                i = cap.text.find(surface)
                if i >= 0 and not any(i < e and s < i + len(surface) for s, e, _ in spans):
                    spans.append((i, i + len(surface), key))
            out, pos = [], 0
            for s, e, key in sorted(spans):
                out.append(html.escape(cap.text[pos:s]))
                out.append(f'<a href="term:{key}" style="color:{theme.TERM};text-decoration:underline">'
                           f"{html.escape(cap.text[s:e])}</a>")
                pos = e
            out.append(html.escape(cap.text[pos:]))
            self.text.setText("".join(out))
        self.text.style().unpolish(self.text)
        self.text.style().polish(self.text)

    def update_caption(self, caption: Caption) -> None:
        self.caption = caption
        if caption.speaker_id is not None or caption.final:
            self.speaker_id = caption.speaker_id
        self.refresh_speaker()
        self.render_text()


# ---- terms -----------------------------------------------------------------------------

class TermCard(QFrame):
    def __init__(self, term: Term, window: "MainWindow"):
        super().__init__()
        self.window_ = window
        self.key = term.key
        self.setObjectName("TermCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 6)
        lay.setSpacing(4)
        self.title = label("", "TermTitle")
        self.definition = label("", "TermDef", wrap=True)
        self.definition.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.source = label("", "TermSource")
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        self.liked = term.liked
        self.like_btn = QPushButton("👍  Helpful", objectName="TermKnown")
        self.like_btn.setToolTip("Helpful: keep showing it, and flag more words like it")
        self.like_btn.clicked.connect(lambda: window.engine.like_term(self.key, not self.liked))
        self.retry_btn = QPushButton("Look up again", objectName="LinkButton")
        self.retry_btn.clicked.connect(lambda: window.engine.look_up(self.title.text()))
        self.wrong_btn = QPushButton("More ▾", objectName="LinkButton")
        self.wrong_btn.setToolTip("I know this · wrong meaning · hide it")
        self.wrong_btn.clicked.connect(self._wrong_menu)
        row.addWidget(self.like_btn)
        row.addStretch()
        row.addWidget(self.retry_btn)
        row.addWidget(self.wrong_btn)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.title, 1)
        close = QPushButton("✕", objectName="IconButton")
        close.setToolTip("Hide for today (it comes back tomorrow). More options under More ▾")
        close.clicked.connect(lambda: window.engine.hide_term(self.key, 1))
        top.addWidget(close, 0, Qt.AlignTop)
        lay.addLayout(top)
        lay.addWidget(self.definition)
        lay.addWidget(self.source)
        lay.addLayout(row)
        self.can_retry = term.can_retry
        self.update_term(term)

    def _wrong_menu(self) -> None:
        w, key = self.window_, self.key
        menu = QMenu(self)
        menu.addAction("✓  I know this: stop showing it", lambda: w.engine.set_term_known(key, True))
        menu.addSeparator()
        menu.addSection("Wrong meaning?")
        nxt = menu.addAction("Next meaning", lambda: w.engine.wrong_term(key))
        nxt.setEnabled(self.can_retry)
        if not self.can_retry:
            nxt.setToolTip("Needs Claude (Settings > Sign in to Claude)")
        menu.addAction("I'll type the right meaning…", lambda: w.type_meaning(key, self.title.text()))
        menu.addSeparator()
        menu.addAction("Hide for a week", lambda: w.engine.hide_term(key, 7))
        menu.addAction("Not a term: never show it", lambda: w.engine.ignore_term(key))
        menu.exec(self.wrong_btn.mapToGlobal(self.wrong_btn.rect().bottomLeft()))

    def update_term(self, t: Term) -> None:
        self.title.setText(t.term)
        if t.definition:
            self.definition.setText(t.definition)
        elif t.status == "looking":
            self.definition.setText("Looking up…")
        else:
            self.definition.setText("No meaning found. Use More ▸ I'll type the right meaning, or ✕ to hide it.")
        src = SOURCE_NAMES.get(t.source, t.source)
        self.source.setText(f"From {src}" if src else "")
        self.source.setVisible(bool(src))
        self.can_retry = t.can_retry
        self.retry_btn.setVisible(t.status == "missing" and not t.can_retry)
        self.liked = t.liked
        self.like_btn.setText("👍  Helpful ✓" if t.liked else "👍  Helpful")
        self.like_btn.setStyleSheet(f"color:{theme.ACCENT_TEXT};" if t.liked else "")

    def flash(self) -> None:
        self.setStyleSheet(f"#TermCard{{border:1px solid {theme.TERM};}}")
        QTimer.singleShot(1200, lambda: self.setStyleSheet(""))


class KnownRow(QWidget):
    def __init__(self, term: Term, window: "MainWindow"):
        super().__init__()
        self.key = term.key
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 4, 0)
        tick = label("✓", "KnownTick")
        tick.setFixedSize(20, 20)
        tick.setAlignment(Qt.AlignCenter)
        self.name = label(term.term, "KnownName")
        again = QPushButton("Show again", objectName="LinkButton")
        again.clicked.connect(lambda: window.engine.set_term_known(self.key, False))
        lay.addWidget(tick)
        lay.addWidget(self.name, 1)
        lay.addWidget(again)


# ---- suggestion card -------------------------------------------------------------------

class SuggestionCard(QFrame):
    def __init__(self, window: "MainWindow"):
        super().__init__()
        self.window_ = window
        self.setObjectName("SuggestCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)
        top = QHBoxLayout()
        self.head = label("SUGGESTED RESPONSE · CLAUDE", "SuggestLabel")
        top.addWidget(self.head)
        top.addStretch()
        self.reason = label("", "Subtitle")
        top.addWidget(self.reason)
        close = QPushButton("✕", objectName="IconButton", toolTip="Dismiss")
        close.clicked.connect(self.hide)
        top.addWidget(close)
        self.ask = label("", "AskText", wrap=True)          # what they're asking you, in a few words
        self.ask.setTextFormat(Qt.RichText)
        self.ask.hide()
        self.text = label("", "SuggestText", wrap=True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        buttons = QHBoxLayout()
        self.copy_btn = QPushButton("Copy", objectName="PrimaryButton")
        self.copy_btn.clicked.connect(self.copy)
        self.shorter_btn = QPushButton("Shorter")
        self.shorter_btn.clicked.connect(lambda: window.engine.suggest("shorter", "Shorter"))
        self.question_btn = QPushButton("Ask a question instead")
        self.question_btn.clicked.connect(lambda: window.engine.suggest("question", "Question instead"))
        for b in (self.copy_btn, self.shorter_btn, self.question_btn):
            buttons.addWidget(b)
        buttons.addStretch()
        self.current: Suggestion | None = None
        self.thumbs = Thumbs(self._rate, "this answer")
        self.thumbs.hide()
        buttons.addWidget(self.thumbs)
        lay.addLayout(top)
        lay.addWidget(self.ask)
        lay.addWidget(self.text)
        lay.addLayout(buttons)
        self.hide()

    def copy(self) -> None:
        QApplication.clipboard().setText(self.text.text())
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copy"))

    def _rate(self, verdict: str, note: str, better: str) -> None:
        s = self.current
        if s is not None:
            self.window_.engine.rate("reply", s.text, verdict, s.source, note, better,
                                     heard=[s.ask] if s.ask else None)

    def show_suggestion(self, s: Suggestion) -> None:
        self.reason.setText(s.reason)
        if s.status == "ready" and (self.current is None or self.current.text != s.text):
            self.thumbs.reset()          # a new answer (or Claude's replacing the quick one): not rated yet
        self.current = s if s.status == "ready" else None
        self.thumbs.setVisible(s.status == "ready")
        self.head.setText(f"QUICK ANSWER · {ON_THIS_COMPUTER.upper()}" if s.source == "local" else "SUGGESTED RESPONSE · CLAUDE")
        ready = s.status == "ready"
        for b in (self.copy_btn, self.shorter_btn, self.question_btn):
            b.setVisible(ready or s.status in ("thinking", "listening"))
            b.setEnabled(ready)
        if s.status == "listening":
            # Heard your name: show it now, while they're still talking.
            self.ask.setText(f"🔔 <b>{html.escape(s.reason)}</b>")
            self.ask.show()
            self.text.setText(f"“…{html.escape(s.heard)}”")
            self.text.setStyleSheet(f"color:{theme.TEXT_MUTED};")
            self.show()
            return
        if ready and s.ask:
            self.ask.setText(f"<b>Asked:</b> {html.escape(s.ask)}")
            self.ask.show()
        elif s.status != "thinking":
            self.ask.hide()
        if s.status == "thinking":
            self.text.setText("Thinking…")
            self.text.setStyleSheet(f"color:{theme.TEXT_MUTED};")
        elif ready:
            self.text.setText(s.text)
            self.text.setStyleSheet("")
        else:
            if s.status == "off" and "Not signed in" in s.error:
                msg = "Suggestions need Claude: Settings ▸ <b>Sign in to Claude</b>."
            else:
                msg = html.escape(s.error)
            self.text.setText(msg)
            self.text.setStyleSheet(f"color:{theme.TEXT_MUTED};")
        self.show()


class IdeasCard(QFrame):
    """"You could say": a question, a point to add, or small talk, so you take part."""

    COLORS = {"Ask": theme.SPEAKER, "Add": theme.ACCENT_TEXT, "Small talk": theme.TERM}

    def __init__(self, window: "MainWindow"):
        super().__init__(objectName="SuggestCard")
        self.window_ = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 10, 18, 10)
        lay.setSpacing(6)
        top = QHBoxLayout()
        self.head = label("YOU COULD SAY", "SuggestLabel")
        top.addWidget(self.head)
        top.addStretch()
        self.reason = label("", "Subtitle")
        top.addWidget(self.reason)
        close = QPushButton("✕", objectName="IconButton", toolTip="Dismiss")
        close.clicked.connect(self.hide)
        top.addWidget(close)
        lay.addLayout(top)
        self.items = QVBoxLayout()
        self.items.setSpacing(4)
        lay.addLayout(self.items)
        self.hide()

    def show_ideas(self, ev: Ideas) -> None:
        while self.items.count():
            w = self.items.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.reason.setText(ev.reason + (f" · {ON_THIS_COMPUTER}" if ev.source == "local" else ""))
        if ev.error:
            self.items.addWidget(label(ev.error, "Subtitle", wrap=True))
        for kind, text in ev.items:
            color = self.COLORS.get(kind, theme.TEXT_BODY)
            row = QWidget(objectName="Clear")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            lab = QLabel(f'<span style="color:{color};font-weight:600">{html.escape(kind)}</span>'
                         f'&nbsp;&nbsp;{html.escape(text)}', objectName="SuggestText")
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lab.setStyleSheet("font-size:14px;")
            rl.addWidget(lab, 1)
            rl.addWidget(Thumbs(lambda v, n, b, t=f"{kind}: {text}", src=ev.source:
                                self.window_.engine.rate("idea", t, v, src, n, b), "this idea"))
            self.items.addWidget(row)
        self.show()


# ---- main window -----------------------------------------------------------------------

class AgendaItem(QLabel):
    """An agenda line; click to strike it through as done."""

    def __init__(self, text: str):
        super().__init__(html.escape(text), objectName="AgendaItem")
        self.raw = text
        self.done = False
        self.setWordWrap(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click to mark done")

    def mousePressEvent(self, e):
        self.done = not self.done
        self.setText(f"<s>{html.escape(self.raw)}</s>" if self.done else html.escape(self.raw))
        self.setStyleSheet(f"color:{theme.TEXT_MUTED};" if self.done else "")


class AgendaPanel(QWidget):
    """Left column (mockup): agenda from the calendar, people, reference documents."""

    def __init__(self, window: "MainWindow"):
        super().__init__(objectName="AgendaPanel")
        m = window.engine.meeting
        self.setFixedWidth(280)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 16, 14)
        lay.setSpacing(10)
        lay.addWidget(label("AGENDA · GOOGLE CALENDAR", "SectionLabel"))
        if m.agenda:
            for item in m.agenda:
                lay.addWidget(AgendaItem(item))
        else:
            lay.addWidget(label("No agenda in the invite.", "Subtitle"))
        lay.addSpacing(8)
        if m.external:
            lay.addWidget(label(f"{m.client.upper()}" if m.client not in ("Other", "Unsorted") else "GUESTS",
                                "SectionLabel"))
            for p in m.external[:10]:
                w = label(p.name, "PersonName")
                w.setToolTip(p.email)
                lay.addWidget(w)
        if m.internal:
            lay.addSpacing(4)
            lay.addWidget(label(window.config.company.name.upper(), "SectionLabel"))
            lay.addWidget(label(", ".join(p.first_name for p in m.internal), "Subtitle", wrap=True))
        lay.addStretch()
        k = window.engine.knowledge
        n = len(k.files()) if k else 0
        lay.addWidget(label(f"{n} reference document{'s' if n != 1 else ''} for suggestions", "Subtitle", wrap=True))


class MainWindow(QWidget):
    def __init__(self, config: Config, engine: Engine, on_closed=None):
        super().__init__()
        self.config = config
        self.engine = engine
        self.on_closed = on_closed
        self.rows: dict[int, CaptionRow] = {}
        self.latencies: list[float] = []
        self.speakers: dict[int, SpeakerUpdate] = {}
        self.speakers_on = config.speakers.enabled
        self.terms: dict[str, Term] = {}
        self.term_cards: dict[str, TermCard] = {}
        self.known_rows: dict[str, KnownRow] = {}
        self.known_keys: set[str] = set()
        self.show_known = False
        self.notes_path = ""
        self.model_desc = ""
        self._drag_from: QPoint | None = None
        self._stick_to_bottom = True
        self._hotkey_ok = False
        self._mac_hotkey = None          # macOS: a Carbon hotkey (heylisten.macos.GlobalHotkey)
        self.view = "full"
        self._full_size = None
        self.agenda_panel = None
        self.watch_clipboard = True      # Win+Shift+S / PrtScn during the meeting -> saved with the notes
        self._last_clip = None

        self.setWindowTitle("HeyListen")
        flags = Qt.FramelessWindowHint | Qt.Window
        if config.ui.always_on_top:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.resize(config.ui.width, config.ui.height)
        self.setStyleSheet(theme.STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())
        body = QHBoxLayout()
        body.setSpacing(0)
        if engine.meeting is not None:
            self.agenda_panel = AgendaPanel(self)
            body.addWidget(self.agenda_panel)
            self.resize(config.ui.width + 280, config.ui.height)
        body.addWidget(self._build_captions(), 1)
        self.terms_panel = self._build_terms()
        self.terms_panel.setVisible(config.ui.show_terms and config.terms.enabled)
        body.addWidget(self.terms_panel)
        root.addLayout(body, 1)
        self.footer = self._build_footer()
        root.addWidget(self.footer)

        self.bridge = EngineBridge()
        self.bridge.event.connect(self.on_event)
        engine.subscribe(self.bridge)
        self.set_status(Status("loading", "Starting…"))
        QApplication.clipboard().dataChanged.connect(self._clipboard_changed)
        self.status_extra()

    # ---- layout -----------------------------------------------------------------------
    def _build_header(self) -> QWidget:
        header = QWidget(objectName="Header")
        header.setFixedHeight(64)
        lay = QHBoxLayout(header)
        lay.setContentsMargins(20, 0, 12, 0)
        lay.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addStretch()
        self.title = label(self.engine.notes_title or "Live captions", "Title")
        titles.addWidget(self.title)
        self.subtitle = label("", "Subtitle")
        m = self.engine.meeting
        if m is not None:
            bits = [f"From Google Calendar · {m.when()}", f"{len(m.attendees)} attendees"]
            if m.client not in ("Unsorted", "Other"):
                bits.append(m.client)
            self.subtitle.setText(" · ".join(bits))
        titles.addWidget(self.subtitle)
        titles.addStretch()
        lay.addLayout(titles)
        lay.addStretch()

        self.status_pill = label("", "StatusPill")
        self.speakers_pill = label("", "Pill")
        self.speakers_pill.setVisible(self.speakers_on)
        self.cloud_pill = label("Claude: …", "Pill")
        self.flags_pill = label("", "Pill")
        self.flags_pill.setStyleSheet(f"color:{theme.TERM};")
        for pill in (self.flags_pill, self.status_pill, self.speakers_pill, self.cloud_pill):
            pill.setFixedHeight(30)
            lay.addWidget(pill, 0, Qt.AlignVCenter)
        self.update_speakers_pill()

        self.view_btn = QPushButton("View ▾", toolTip="Full, captions only, or a small strip")
        self.view_btn.clicked.connect(self._view_menu)
        self.more_btn = QPushButton("⋯", toolTip="Screenshot, don't save this meeting, record audio")
        self.more_btn.setFixedWidth(44)
        self.more_btn.clicked.connect(self._more_menu)
        self.end_btn = QPushButton("End meeting", objectName="EndButton",
                                   toolTip="Stop listening, save the notes, and wrap up (to-dos, how you did)")
        self.end_btn.clicked.connect(self.close)
        for b in (self.view_btn, self.more_btn, self.end_btn):
            lay.addWidget(b, 0, Qt.AlignVCenter)
        self.pin_btn = QPushButton("📌", objectName="IconButton", checkable=True, toolTip="Keep on top")
        self.pin_btn.setChecked(self.config.ui.always_on_top)
        self.pin_btn.toggled.connect(self.set_on_top)
        min_btn = QPushButton("–", objectName="IconButton", toolTip="Minimize (keeps listening)")
        min_btn.clicked.connect(self.showMinimized)
        for b in (self.pin_btn, min_btn):
            lay.addWidget(b)
        self._header = header
        return header

    # ---- views and the ⋯ menu ---------------------------------------------------------------
    def _view_menu(self) -> None:
        menu = QMenu(self)
        for key, text in (("full", "Full: agenda, captions, terms"), ("captions", "Captions only"),
                          ("compact", "Compact strip: last few lines")):
            a = menu.addAction(text, lambda k=key: self.set_view(k))
            a.setCheckable(True)
            a.setChecked(self.view == key)
        menu.exec(self.view_btn.mapToGlobal(self.view_btn.rect().bottomLeft()))

    def set_view(self, view: str) -> None:
        if self.view == "full":
            self._full_size = self.size()
        self.view = view
        full = view == "full"
        if self.agenda_panel is not None:
            self.agenda_panel.setVisible(full)
        self.terms_panel.setVisible(full and self.config.terms.enabled)
        self.footer.setVisible(view != "compact")
        self.subtitle.setVisible(view != "compact")
        self.suggest_btn.setVisible(view != "compact" and self.config.suggestions.enabled)
        for b in (self.idea_btn, self.chat_btn):
            b.setVisible(view != "compact" and self.config.suggestions.enabled and self.config.suggestions.ideas)
        self.section_label.setVisible(view != "compact")
        self._apply_compact()
        if view == "compact":
            self.resize(760, 300)
        elif view == "captions":
            self.resize(820, self.height() if self.height() > 400 else 560)
        elif self._full_size is not None:
            self.resize(self._full_size)

    def _apply_compact(self) -> None:
        rows = list(self.rows.values())
        keep = 3 if self.view == "compact" else len(rows)
        for i, r in enumerate(rows):
            r.setVisible(i >= len(rows) - keep)

    def _more_menu(self) -> None:
        menu = QMenu(self)
        menu.addAction("Take a screenshot (saved with the notes)", self.take_screenshot)
        a = menu.addAction(f"Save screenshots I copy ({SCREENSHOT_KEYS})")
        a.setCheckable(True)
        a.setChecked(self.watch_clipboard)
        a.toggled.connect(lambda on: setattr(self, "watch_clipboard", on))
        menu.addSeparator()
        off = menu.addAction("Don't save this meeting")
        off.setCheckable(True)
        off.setChecked(self.engine.off_record)
        off.setToolTip("Notes and screenshots are deleted and no review is made. Captions still show.")
        off.toggled.connect(self.set_off_record)
        rec = menu.addAction("Record audio for testing")
        rec.setCheckable(True)
        rec.setChecked(self.engine.recorder is not None)
        rec.toggled.connect(self.set_recording)
        menu.exec(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))

    def set_off_record(self, on: bool) -> None:
        self.engine.set_off_record(on)
        if on:
            self.notes_label.setText("Not saving this meeting (notes and screenshots deleted)")
        else:
            self.notes_label.setText(f"Notes auto-save to {self.notes_path}" if self.notes_path else "Notes: saving")
        self.status_extra()

    def set_recording(self, on: bool) -> None:
        folder = self.engine.set_recording(on)
        self.status_extra()
        if not on and folder:
            self.subtitle.setText(f"Audio saved for testing: {folder}")

    def status_extra(self) -> None:
        bits = []
        if self.engine.off_record:
            bits.append("NOT SAVING")
        if self.engine.recorder is not None:
            bits.append("● REC (test)")
        self.flags_pill.setText("  ·  ".join(bits))
        self.flags_pill.setVisible(bool(bits))

    # ---- screenshots -------------------------------------------------------------------------
    def take_screenshot(self) -> None:
        """Hide this window for a moment and capture the screen it is on."""
        self.setWindowOpacity(0.0)
        QTimer.singleShot(250, self._grab_screen)

    def _grab_screen(self) -> None:
        try:
            screen = self.screen() or QApplication.primaryScreen()
            pix = screen.grabWindow(0)
        finally:
            self.setWindowOpacity(1.0)
        self.save_shot(pix.toImage(), "Screenshot")

    def _clipboard_changed(self) -> None:
        if not self.watch_clipboard:
            return
        md = QApplication.clipboard().mimeData()
        if md is None or not md.hasImage():
            return
        img = QApplication.clipboard().image()
        if img.isNull():
            return
        key = img.cacheKey()
        if key == self._last_clip:
            return
        self._last_clip = key
        self.save_shot(img, "Copied screenshot")

    def save_shot(self, img, what: str) -> None:
        path = self.engine.screenshot_path()
        if path is None:
            self.subtitle.setText("Screenshot not saved: notes are off for this meeting")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if img.save(str(path), "PNG"):
            self.engine.add_screenshot(path)
            self.subtitle.setText(f"{what} saved with the notes ({path.name})")
        else:
            self.subtitle.setText("Could not save the screenshot")

    def _build_captions(self) -> QWidget:
        col = QWidget()
        lay = QVBoxLayout(col)
        lay.setContentsMargins(24, 16, 16, 14)
        lay.setSpacing(12)
        top = QHBoxLayout()
        self.section_label = label("LIVE CAPTIONS", "SectionLabel")
        top.addWidget(self.section_label)
        top.addStretch()
        self.suggest_btn = QPushButton("Suggest a reply", toolTip=f"Ask Claude about the last minute ({HOTKEY_LABEL})")
        self.suggest_btn.clicked.connect(lambda: self.engine.suggest("reply", "Asked by you"))
        self.suggest_btn.setVisible(self.config.suggestions.enabled)
        top.addWidget(self.suggest_btn)
        self.idea_btn = QPushButton("Give me an idea", toolTip="Something you could ask or add right now")
        self.idea_btn.clicked.connect(lambda: self.engine.ideas_now("join in"))
        self.chat_btn = QPushButton("Small talk", toolTip="Something light to chat about (start of a meeting)")
        self.chat_btn.clicked.connect(lambda: self.engine.ideas_now("small talk"))
        for b in (self.idea_btn, self.chat_btn):
            b.setVisible(self.config.suggestions.enabled and self.config.suggestions.ideas)
            top.insertWidget(top.count() - 1, b)
        lay.addLayout(top)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        self.rows_layout = QVBoxLayout(inner)
        self.rows_layout.setContentsMargins(0, 0, 8, 0)
        self.rows_layout.setSpacing(16)
        self.placeholder = label("Captions appear here when someone speaks.", "Subtitle")
        self.rows_layout.addWidget(self.placeholder)
        self.rows_layout.addStretch()
        self.scroll.setWidget(inner)
        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(lambda v: setattr(self, "_stick_to_bottom", v >= bar.maximum() - 4))
        bar.rangeChanged.connect(lambda _min, mx: self._stick_to_bottom and bar.setValue(mx))
        lay.addWidget(self.scroll, 1)

        self.ideas = IdeasCard(self)
        lay.addWidget(self.ideas)
        self.suggestion = SuggestionCard(self)
        lay.addWidget(self.suggestion)
        return col

    def _build_terms(self) -> QWidget:
        panel = QWidget(objectName="TermsPanel")
        panel.setFixedWidth(360)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(20, 16, 14, 14)
        lay.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(label("TERMS TO KNOW", "SectionLabel"))
        top.addStretch()
        self.new_count = label("", "NewCount")
        top.addWidget(self.new_count)
        lay.addLayout(top)

        self.lookup = QLineEdit(placeholderText="Look up a word…")
        self.lookup.returnPressed.connect(self._lookup_typed)
        lay.addWidget(self.lookup)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        self.cards_layout = QVBoxLayout(inner)
        self.cards_layout.setContentsMargins(0, 0, 6, 0)
        self.cards_layout.setSpacing(10)
        self.terms_placeholder = label("Medical terms, acronyms and uncommon words you hear will show up here "
                                       "with a short definition.", "Subtitle", wrap=True)
        self.cards_layout.addWidget(self.terms_placeholder)
        self.known_toggle = QPushButton("", objectName="KnownToggle")
        self.known_toggle.clicked.connect(self._toggle_known)
        self.cards_layout.addWidget(self.known_toggle)
        self.known_box = QWidget()
        self.known_layout = QVBoxLayout(self.known_box)
        self.known_layout.setContentsMargins(0, 0, 0, 0)
        self.known_layout.setSpacing(2)
        self.cards_layout.addWidget(self.known_box)
        self.cards_layout.addStretch()
        scroll.setWidget(inner)
        self.terms_scroll = scroll
        lay.addWidget(scroll, 1)
        self.update_terms_header()
        return panel

    def _build_footer(self) -> QWidget:
        footer = QWidget(objectName="Footer")
        footer.setFixedHeight(64)
        lay = QHBoxLayout(footer)
        lay.setContentsMargins(20, 0, 4, 0)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addStretch()
        self.notes_label = label("Notes: starting…" if self.config.notes.enabled else "Notes are off", "FooterMain")
        self.stats = label("", "FooterText")
        texts.addWidget(self.notes_label)
        texts.addWidget(self.stats)
        texts.addStretch()
        lay.addLayout(texts, 1)
        seg = self.config.segmenter  # the transcriber reads these flags live
        live_btn = QPushButton("Live words", checkable=True, checked=seg.live_partials,
                               toolTip="Show words while the person is still talking")
        live_btn.toggled.connect(lambda on: setattr(seg, "live_partials", on))
        split_btn = QPushButton("Split sentences", checkable=True, checked=seg.split_sentences,
                                toolTip="New line when a sentence ends, even without a pause")
        split_btn.toggled.connect(lambda on: setattr(seg, "split_sentences", on))
        terms_btn = QPushButton("Terms", checkable=True, checked=self.terms_panel.isVisible(),
                                toolTip="Show or hide the terms panel")
        terms_btn.toggled.connect(self.terms_panel.setVisible)
        notes_btn = QPushButton("Open notes", toolTip="Open the notes file saved so far")
        notes_btn.clicked.connect(self.open_notes)
        notes_btn.setVisible(self.config.notes.enabled)
        for b in (live_btn, split_btn, terms_btn, notes_btn):
            lay.addWidget(b)
        lay.addWidget(QSizeGrip(footer), 0, Qt.AlignBottom | Qt.AlignRight)
        return footer

    # ---- events -------------------------------------------------------------------------
    def on_event(self, ev: Event) -> None:
        if isinstance(ev, Status):
            self.set_status(ev)
        elif isinstance(ev, Caption):
            self.show_caption(ev)
        elif isinstance(ev, SpeakerUpdate):
            self.speakers[ev.speaker_id] = ev
            for row in self.rows.values():
                if row.speaker_id == ev.speaker_id:
                    row.refresh_speaker()
            self.update_speakers_pill()
        elif isinstance(ev, Term):
            self.show_term_event(ev)
        elif isinstance(ev, Suggestion):
            self.suggestion.show_suggestion(ev)
        elif isinstance(ev, Ideas):
            self.ideas.show_ideas(ev)
        elif isinstance(ev, Notice):
            self.show_notice(ev)

    def show_notice(self, n: Notice) -> None:
        if n.kind == "notes":
            self.notes_path = n.detail
            self.notes_label.setText(n.message)
            self.notes_label.setToolTip(n.detail)
        elif n.kind == "cloud":
            on = n.detail == "on"
            self.cloud_pill.setText("Claude: on" if on else "Claude: off")
            self.cloud_pill.setToolTip(n.message)
            self.cloud_pill.setStyleSheet(f"color:{theme.ACCENT_TEXT};background:{theme.ACCENT_BG};" if on else "")
        else:
            self.subtitle.setText(n.message)
            self.subtitle.setStyleSheet(f"color:{theme.ERROR};")

    def set_status(self, st: Status) -> None:
        styles = {
            "listening": (theme.ACCENT_BG, theme.ACCENT_TEXT, f"●  Listening · {ON_THIS_COMPUTER} only"),
            "loading": (theme.PILL, theme.TEXT_BODY, "◌  " + (st.message or "Loading…")),
            "stopped": (theme.PILL, theme.TEXT_MUTED, "○  Not listening"),
            "error": ("#3A1F1F", theme.ERROR, "!  " + st.message[:80]),
        }
        bg, fg, text = styles.get(st.state, styles["loading"])
        self.status_pill.setText(text)
        self.status_pill.setStyleSheet(f"background:{bg};color:{fg};")
        if st.state == "listening":
            if not self.subtitle.text():
                self.subtitle.setText(st.message)
            self.model_desc = f"{st.model} on {st.device}"
            self.update_stats()
        elif st.state == "error":
            self.status_pill.setToolTip(st.message)
            self.subtitle.setText("Details are in heylisten.log in the HeyListen data folder")

    def show_caption(self, cap: Caption) -> None:
        row = self.rows.get(cap.id)
        if cap.final and not cap.text:
            if row:  # partial turned out to be noise, or an echo of the meeting audio
                row.deleteLater()
                del self.rows[cap.id]
            return
        self.placeholder.hide()
        if row is None:
            row = CaptionRow(cap, self)
            self.rows[cap.id] = row
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, row)
            if self.view == "compact":
                self._apply_compact()
        else:
            row.update_caption(cap)
        if cap.final and cap.latency_ms is not None:
            self.latencies.append(cap.latency_ms)
            self.update_stats()

    def update_stats(self) -> None:
        parts = [self.model_desc]
        if self.latencies:
            parts.append(f"latency {self.latencies[-1]:.0f} ms (median {statistics.median(self.latencies):.0f} ms)")
        if self.config.suggestions.enabled:
            parts.append(f"{HOTKEY_LABEL} asks Claude about the last minute" if self._hotkey_ok
                         else "Hotkey unavailable; use Suggest a reply")
        self.stats.setText("   ·   ".join(p for p in parts if p))

    # ---- speakers -----------------------------------------------------------------------
    def update_speakers_pill(self) -> None:
        named = sum(1 for s in self.speakers.values() if s.status == "named")
        total = len(self.speakers)
        self.speakers_pill.setText(f"Speakers: {named} named" + (f" of {total}" if total > named else ""))

    def speaker_menu(self, row) -> None:
        """Name the whole voice, or say just this line is someone else (voices on a call sound alike)."""
        info = self.speakers.get(row.speaker_id)
        who = info.display if info else f"Speaker {row.speaker_id}"
        if not row.caption.final:
            self.ask_name(row.speaker_id)
            return
        menu = QMenu(self)
        menu.addAction(f"Name this voice ({who}, all its lines)…", lambda: self.ask_name(row.speaker_id))
        menu.addAction("This line is someone else…", lambda: self.ask_line(row))
        menu.exec(row.speaker.mapToGlobal(row.speaker.rect().bottomLeft()))

    def ask_line(self, row) -> None:
        names = self.engine.known_names()
        dlg = QInputDialog(self)
        dlg.setWindowTitle("Who said this?")
        dlg.setLabelText(f"“{row.caption.text[:90]}”\n\nWho said this line? Lines that sound like it move too, "
                         "and HeyListen learns this voice.")
        dlg.setComboBoxItems(names or [""])
        dlg.setComboBoxEditable(True)
        dlg.setTextValue("")
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if dlg.exec() and dlg.textValue().strip():
            n = self.engine.split_line(row.caption.id, dlg.textValue().strip())
            self.subtitle.setText(f"Moved {n} line{'s' if n != 1 else ''} to {dlg.textValue().strip()}")

    def ask_name(self, speaker_id: int) -> None:
        info = self.speakers.get(speaker_id)
        current = info.name if info and info.name else ""
        names = self.engine.known_names()
        if current and current not in names:
            names.insert(0, current)
        dlg = QInputDialog(self)
        dlg.setWindowTitle("Name this voice")
        dlg.setLabelText(f"Who is {info.label if info else f'Speaker {speaker_id}'}? Leave empty to clear the name.")
        dlg.setComboBoxItems(names or [""])
        dlg.setComboBoxEditable(True)
        dlg.setTextValue(current)
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if dlg.exec():
            self.engine.rename_speaker(speaker_id, dlg.textValue())

    # ---- terms --------------------------------------------------------------------------
    def type_meaning(self, key: str, term: str) -> None:
        current = self.terms.get(key)
        dlg = QInputDialog(self)
        dlg.setWindowTitle(f"What does {term} mean?")
        dlg.setLabelText(f"What {term} means for you (used from now on):")
        dlg.setTextValue(current.definition if current and current.source == "yours" and current.definition else "")
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        dlg.resize(480, 120)
        if dlg.exec() and dlg.textValue().strip():
            self.engine.set_term_definition(key, dlg.textValue())

    def show_term_event(self, t: Term) -> None:
        was_known = t.key in self.known_keys
        self.terms[t.key] = t
        if t.hidden:
            for store in (self.term_cards, self.known_rows):
                w = store.pop(t.key, None)
                if w:
                    w.deleteLater()
            self.known_keys.add(t.key)      # no underline in the captions either
            for r in self.rows.values():
                if any(k == t.key for _, k in r.caption.terms):
                    r.render_text()
            self.update_terms_header()
            return
        if t.known:
            self.known_keys.add(t.key)
            card = self.term_cards.pop(t.key, None)
            if card:
                card.deleteLater()
            if t.key not in self.known_rows:
                row = KnownRow(t, self)
                self.known_rows[t.key] = row
                self.known_layout.insertWidget(0, row)
        else:
            self.known_keys.discard(t.key)
            row = self.known_rows.pop(t.key, None)
            if row:
                row.deleteLater()
            card = self.term_cards.get(t.key)
            if card is None:
                card = TermCard(t, self)
                self.term_cards[t.key] = card
                self.cards_layout.insertWidget(1, card)   # newest at the top, under the placeholder
            else:
                card.update_term(t)
        if was_known != t.known:
            for r in self.rows.values():
                if any(k == t.key for _, k in r.caption.terms):
                    r.render_text()
        self.update_terms_header()

    def update_terms_header(self) -> None:
        n_new, n_known = len(self.term_cards), len(self.known_rows)
        self.new_count.setText(f"{n_new} new" if n_new else "")
        self.terms_placeholder.setVisible(n_new == 0)
        self.known_toggle.setVisible(n_known > 0)
        self.known_toggle.setText(f"{'Hide' if self.show_known else 'Show'} {n_known} marked as known")
        self.known_box.setVisible(self.show_known)

    def _toggle_known(self) -> None:
        self.show_known = not self.show_known
        self.update_terms_header()

    def _lookup_typed(self) -> None:
        word = self.lookup.text().strip()
        if word:
            self.engine.look_up(word)
            self.lookup.clear()

    def show_term(self, key: str) -> None:
        """A highlighted term in the captions was clicked."""
        card = self.term_cards.get(key)
        if card is not None:
            self.terms_panel.show()
            self.terms_scroll.ensureWidgetVisible(card)
            card.flash()

    def open_notes(self) -> None:
        from pathlib import Path

        path = Path(self.notes_path) if self.notes_path else self.config.notes_path
        target = path if path.exists() else path.parent if path.parent.exists() else None
        if target is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def clear(self) -> None:
        for row in self.rows.values():
            row.deleteLater()
        self.rows.clear()
        self.placeholder.show()

    # ---- window: always on top, hotkey, dragging -------------------------------------------
    def set_on_top(self, on: bool) -> None:
        self.unregister_hotkey()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        self.show()   # changing flags recreates the native window
        self.register_hotkey()

    def register_hotkey(self) -> None:
        """Ctrl+Shift+Space (⌃⇧Space on a Mac) works even when another app (the meeting) has focus."""
        if not self.config.suggestions.enabled:
            return
        if sys.platform == "darwin":
            from ..macos import GlobalHotkey
            if self._mac_hotkey is None:
                self._mac_hotkey = GlobalHotkey(lambda: self.engine.suggest("reply", HOTKEY_LABEL))
            self._hotkey_ok = self._mac_hotkey.register()
            self.update_stats()
            return
        if sys.platform != "win32":
            return
        import ctypes

        MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT, VK_SPACE = 0x2, 0x4, 0x4000, 0x20
        self._hotkey_ok = bool(ctypes.windll.user32.RegisterHotKey(
            int(self.winId()), HOTKEY_ID, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE))
        self.update_stats()

    def unregister_hotkey(self) -> None:
        if self._mac_hotkey is not None:
            self._mac_hotkey.unregister()
            self._hotkey_ok = False
        if sys.platform == "win32" and self._hotkey_ok:
            import ctypes
            ctypes.windll.user32.UnregisterHotKey(int(self.winId()), HOTKEY_ID)
            self._hotkey_ok = False

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and bytes(event_type) == b"windows_generic_MSG":
            import ctypes.wintypes
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam == HOTKEY_ID:   # WM_HOTKEY
                self.engine.suggest("reply", "Ctrl+Shift+Space")
                return True, 0
        return super().nativeEvent(event_type, message)

    def showEvent(self, e):
        super().showEvent(e)
        if not self._hotkey_ok:
            self.register_hotkey()
        if sys.platform == "darwin":
            from ..macos import float_over_fullscreen
            float_over_fullscreen(int(self.winId()), bool(self.windowFlags() & Qt.WindowStaysOnTopHint))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self._header.geometry().contains(e.position().toPoint()):
            self._drag_from = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag_from is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_from)

    def mouseReleaseEvent(self, e):
        self._drag_from = None

    def closeEvent(self, e):
        self.unregister_hotkey()
        try:
            QApplication.clipboard().dataChanged.disconnect(self._clipboard_changed)
        except (RuntimeError, TypeError):
            pass
        threading.Thread(target=self.engine.stop, name="engine-stop", daemon=False).start()
        super().closeEvent(e)
        if self.on_closed is not None:
            self.on_closed()


def run_gui(config: Config, engine: Engine) -> int:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(config, engine)
    win.show()
    QTimer.singleShot(0, engine.start_async)  # load the models without freezing the window
    return app.exec()
