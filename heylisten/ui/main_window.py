"""Always-on-top captions window (PySide6)."""

from __future__ import annotations

import html
import statistics

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QInputDialog, QLabel, QPushButton, QScrollArea, QSizeGrip,
    QVBoxLayout, QWidget,
)

from ..config import Config
from ..core.engine import Engine
from ..core.events import Caption, Event, SpeakerUpdate, Status
from . import theme

SOURCE_LABELS = {"mic": "Room mic", "system": "Meeting"}
SPEAKER_COL = 120
SPEAKER_COLORS = ["#9DBBF5", "#7FE0CF", "#C9A6F5", "#F5A6C1", "#A8D88A", "#F5C99D", "#8FD3F5"]


def speaker_color(speaker_id: int) -> str:
    return SPEAKER_COLORS[(speaker_id - 1) % len(SPEAKER_COLORS)]


class EngineBridge(QObject):
    """Moves engine events from worker threads onto the Qt UI thread."""

    event = Signal(object)

    def __call__(self, ev: Event) -> None:
        self.event.emit(ev)


class CaptionRow(QWidget):
    def __init__(self, caption: Caption, window: "MainWindow"):
        super().__init__()
        self.window_ = window
        self.speaker_id: int | None = None
        self.source = caption.source
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.speaker = QPushButton()
        self.speaker.setFixedWidth(SPEAKER_COL)
        self.speaker.clicked.connect(lambda: self.speaker_id is not None and window.ask_name(self.speaker_id))
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.speaker, 0, Qt.AlignTop)
        lay.addWidget(self.text, 1)
        self.update_caption(caption)

    def refresh_speaker(self) -> None:
        info = self.window_.speakers.get(self.speaker_id) if self.speaker_id is not None else None
        if info is None:
            text = SOURCE_LABELS.get(self.source, self.source) if not self.window_.speakers_on else "…"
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
        self.speaker.setText(text)
        self.speaker.setToolTip(tip)
        self.speaker.setStyleSheet(
            f"QPushButton{{{css}min-height:28px;padding:0 8px;border-radius:7px;font-size:13px;"
            f"background:transparent;text-align:left;}} QPushButton:hover{{background:{theme.SURFACE};}}")

    def update_caption(self, caption: Caption) -> None:
        if caption.speaker_id is not None or caption.final:
            self.speaker_id = caption.speaker_id
        self.refresh_speaker()
        body = html.escape(caption.text)
        if caption.final:
            self.text.setObjectName("Caption")
            self.text.setText(body)
        else:
            self.text.setObjectName("CaptionLive")
            self.text.setText(f'{body}<span style="color:{theme.ACCENT}"> ▍</span>')
        self.text.style().unpolish(self.text)
        self.text.style().polish(self.text)


class MainWindow(QWidget):
    def __init__(self, config: Config, engine: Engine):
        super().__init__()
        self.config = config
        self.engine = engine
        self.rows: dict[int, CaptionRow] = {}
        self.latencies: list[float] = []
        self._drag_from: QPoint | None = None
        self._stick_to_bottom = True
        self.speakers: dict[int, SpeakerUpdate] = {}
        self.speakers_on = config.speakers.enabled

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
        root.addWidget(self._build_body(), 1)
        root.addWidget(self._build_footer())

        self.bridge = EngineBridge()
        self.bridge.event.connect(self.on_event)
        engine.subscribe(self.bridge)
        self.set_status(Status("loading", "Starting…"))

    # ---- layout ---------------------------------------------------------
    def _build_header(self) -> QWidget:
        header = QWidget(objectName="Header")
        header.setFixedHeight(64)
        lay = QHBoxLayout(header)
        lay.setContentsMargins(20, 0, 12, 0)
        lay.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addStretch()
        titles.addWidget(QLabel("Live captions", objectName="Title"))
        self.subtitle = QLabel("", objectName="Subtitle")
        titles.addWidget(self.subtitle)
        titles.addStretch()
        lay.addLayout(titles)
        lay.addStretch()

        self.status_pill = QLabel(objectName="StatusPill")
        self.status_pill.setFixedHeight(30)
        lay.addWidget(self.status_pill, 0, Qt.AlignVCenter)
        self.speakers_pill = QLabel(objectName="Pill")
        self.speakers_pill.setFixedHeight(30)
        self.speakers_pill.setVisible(self.speakers_on)
        lay.addWidget(self.speakers_pill, 0, Qt.AlignVCenter)
        self.update_speakers_pill()

        self.pin_btn = QPushButton("📌", objectName="IconButton", checkable=True)
        self.pin_btn.setChecked(self.config.ui.always_on_top)
        self.pin_btn.setToolTip("Keep on top")
        self.pin_btn.toggled.connect(self.set_on_top)
        min_btn = QPushButton("–", objectName="IconButton", toolTip="Minimize")
        min_btn.clicked.connect(self.showMinimized)
        close_btn = QPushButton("✕", objectName="IconButton", toolTip="Close")
        close_btn.clicked.connect(self.close)
        for b in (self.pin_btn, min_btn, close_btn):
            lay.addWidget(b)
        self._header = header
        return header

    def _build_body(self) -> QWidget:
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(24, 16, 16, 12)
        lay.setSpacing(12)
        lay.addWidget(QLabel("LIVE CAPTIONS", objectName="SectionLabel"))

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        self.rows_layout = QVBoxLayout(inner)
        self.rows_layout.setContentsMargins(0, 0, 8, 0)
        self.rows_layout.setSpacing(16)
        self.placeholder = QLabel("Captions appear here when someone speaks.", objectName="Subtitle")
        self.rows_layout.addWidget(self.placeholder)
        self.rows_layout.addStretch()
        self.scroll.setWidget(inner)
        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(lambda v: setattr(self, "_stick_to_bottom", v >= bar.maximum() - 4))
        bar.rangeChanged.connect(lambda _min, mx: self._stick_to_bottom and bar.setValue(mx))
        lay.addWidget(self.scroll, 1)
        return body

    def _build_footer(self) -> QWidget:
        footer = QWidget(objectName="Footer")
        footer.setFixedHeight(52)
        lay = QHBoxLayout(footer)
        lay.setContentsMargins(20, 0, 4, 0)
        self.stats = QLabel("", objectName="FooterText")
        lay.addWidget(self.stats, 1)
        seg = self.config.segmenter  # the transcriber reads these flags live
        live_btn = QPushButton("Live words", checkable=True, checked=seg.live_partials,
                               toolTip="Show words while the person is still talking")
        live_btn.toggled.connect(lambda on: setattr(seg, "live_partials", on))
        split_btn = QPushButton("Split sentences", checkable=True, checked=seg.split_sentences,
                                toolTip="New line when a sentence ends, even without a pause")
        split_btn.toggled.connect(lambda on: setattr(seg, "split_sentences", on))
        lay.addWidget(live_btn)
        lay.addWidget(split_btn)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self.clear)
        lay.addWidget(clear_btn)
        lay.addWidget(QSizeGrip(footer), 0, Qt.AlignBottom | Qt.AlignRight)
        return footer

    # ---- events ---------------------------------------------------------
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

    def update_speakers_pill(self) -> None:
        named = sum(1 for s in self.speakers.values() if s.status == "named")
        total = len(self.speakers)
        self.speakers_pill.setText(f"Speakers: {named} named" + (f" of {total}" if total > named else ""))

    def ask_name(self, speaker_id: int) -> None:
        info = self.speakers.get(speaker_id)
        current = info.name if info and info.name else ""
        names = self.engine.known_names()
        if current and current not in names:
            names.insert(0, current)
        label = info.label if info else f"Speaker {speaker_id}"
        dlg = QInputDialog(self)
        dlg.setWindowTitle("Name this voice")
        dlg.setLabelText(f"Who is {label}? Leave empty to clear the name.")
        dlg.setComboBoxItems(names or [""])
        dlg.setComboBoxEditable(True)
        dlg.setTextValue(current)
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if dlg.exec():
            self.engine.rename_speaker(speaker_id, dlg.textValue())

    def set_status(self, st: Status) -> None:
        styles = {
            "listening": (theme.ACCENT_BG, theme.ACCENT_TEXT, "●  Listening · on this PC only"),
            "loading": (theme.PILL, theme.TEXT_BODY, "◌  " + (st.message or "Loading…")),
            "stopped": (theme.PILL, theme.TEXT_MUTED, "○  Not listening"),
            "error": ("#3A1F1F", theme.ERROR, "!  " + st.message),
        }
        bg, fg, text = styles.get(st.state, styles["loading"])
        self.status_pill.setText(text)
        self.status_pill.setStyleSheet(f"background:{bg};color:{fg};")
        if st.state == "listening":
            self.subtitle.setText(st.message)
            self.model_desc = f"{st.model} on {st.device}"
            self.update_stats()
        elif st.state == "error":
            self.subtitle.setText("See the console for details")

    def show_caption(self, cap: Caption) -> None:
        self.placeholder.hide()
        row = self.rows.get(cap.id)
        if cap.final and not cap.text:
            if row:  # partial turned out to be noise
                row.deleteLater()
                del self.rows[cap.id]
            return
        if row is None:
            row = CaptionRow(cap, self)
            self.rows[cap.id] = row
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, row)
        else:
            row.update_caption(cap)
        if cap.final and cap.latency_ms is not None:
            self.latencies.append(cap.latency_ms)
            self.update_stats()

    def update_stats(self) -> None:
        parts = [getattr(self, "model_desc", "")]
        if self.latencies:
            parts.append(f"latency {self.latencies[-1]:.0f} ms (median {statistics.median(self.latencies):.0f} ms)")
        self.stats.setText("   ·   ".join(p for p in parts if p))

    def clear(self) -> None:
        for row in self.rows.values():
            row.deleteLater()
        self.rows.clear()
        self.placeholder.show()

    def set_on_top(self, on: bool) -> None:
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        self.show()

    # ---- frameless window dragging -----------------------------------------
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self._header.geometry().contains(e.position().toPoint()):
            self._drag_from = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag_from is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_from)

    def mouseReleaseEvent(self, e):
        self._drag_from = None

    def closeEvent(self, e):
        self.engine.stop()
        super().closeEvent(e)


def run_gui(config: Config, engine: Engine) -> int:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(config, engine)
    win.show()
    QTimer.singleShot(0, engine.start_async)  # load the model without freezing the window
    return app.exec()
