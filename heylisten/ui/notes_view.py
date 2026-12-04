"""Read your meeting notes inside HeyListen: a searchable list on the left, the
note (summary, to-dos, screenshots, transcript) on the right."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, unquote

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QTextCursor, QTextImageFormat
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSplitter, QTextBrowser,
    QVBoxLayout, QWidget,
)

from ..core.notelib import NoteInfo, all_notes
from . import theme
from .tasks import _clear


def fit_images(browser: QTextBrowser, max_w: int, folder: Path) -> None:
    """Screenshots are full-screen size: shrink them to the reading width."""
    from PySide6.QtGui import QImageReader

    doc = browser.document()
    cur = QTextCursor(doc)
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            fmt = frag.charFormat()
            if fmt.isImageFormat():
                img = fmt.toImageFormat()
                name = QUrl(img.name()).toLocalFile() or img.name()
                path = Path(name) if Path(name).is_absolute() else folder / name
                size = QImageReader(str(path)).size()
                w, h = size.width(), size.height()
                if w <= 0 or w > max_w:
                    new = QTextImageFormat(img)
                    new.setWidth(max_w)
                    if w > 0:
                        new.setHeight(h * max_w / w)
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.KeepAnchor)
                    cur.setCharFormat(new)
            it += 1
        block = block.next()


ORDER = ["Summary", "Decisions", "Action items", "Agenda", "Screenshots", "How I did", "Transcript", "Terms to know"]
FOLDED_BY_DEFAULT = {"How I did", "Transcript", "Terms to know"}


def split_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Markdown -> (everything before the first "## " heading, [(heading, body)])."""
    pre, sections, title, body = [], [], None, []
    for line in text.splitlines():
        if line.startswith("## "):
            if title is not None:
                sections.append((title, "\n".join(body).strip("\n")))
            title, body = line[3:].strip(), []
        elif title is None:
            pre.append(line)
        else:
            body.append(line)
    if title is not None:
        sections.append((title, "\n".join(body).strip("\n")))
    return "\n".join(pre).strip("\n"), sections


def ordered(sections: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Summary and to-dos first, then screenshots and the transcript; terms last (older notes had them first)."""
    def key(item):
        i, (title, _) = item
        if title in ORDER:
            return (ORDER.index(title), i)
        return (ORDER.index("Screenshots") - 0.5, i)          # anything else: after the wrap-up
    return [s for _, s in sorted(enumerate(sections), key=key)]


def _count(title: str, body: str) -> str:
    if title == "Transcript":
        n = sum(1 for l in body.splitlines() if l.startswith("**"))
        return f"{n} part{'s' if n != 1 else ''}"
    if title == "Screenshots":
        n = body.count("![") + body.count("▶")
        return f"{n}"
    n = sum(1 for l in body.splitlines() if l.lstrip().startswith(("- ", "* ")))
    return f"{n}" if n else ""


def note_markdown(path: Path, folded: set[str]) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"_Couldn't open this note: {exc}_"
    text = text.replace("_Saved automatically by HeyListen. Machine transcript: check before relying on it._", "")
    pre, sections = split_sections(text)
    out = [pre, ""]
    for title, body in ordered(sections):
        href = "fold:" + quote(title)
        if title in folded:
            n = _count(title, body)
            out += [f"## [▸ {title}]({href})" + (f" <small>({n})</small>" if n else ""), ""]
        else:
            out += [f"## [▾ {title}]({href})", "", body, ""]
    return "\n".join(out)


class NotesView(QWidget):
    def __init__(self, tray, select: str = ""):
        super().__init__(objectName="Clear")
        self.tray = tray
        self.root = tray.config.notes_path
        self.notes: list[NoteInfo] = []
        self.current: NoteInfo | None = None
        self.folded: set[str] = set(FOLDED_BY_DEFAULT)   # click a heading to fold / unfold; kept while open
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(1)
        lay.addWidget(split)

        left = QWidget(objectName="Clear")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 10, 0)
        ll.setSpacing(8)
        self.search = QLineEdit(placeholderText="Search notes…")
        self.search.textChanged.connect(lambda: self._timer.start(250))
        ll.addWidget(self.search)
        self.client = QComboBox()
        self.client.currentIndexChanged.connect(self.fill_list)
        ll.addWidget(self.client)
        inner = QWidget(objectName="Clear")
        self.list_lay = QVBoxLayout(inner)
        self.list_lay.setContentsMargins(0, 0, 4, 0)
        self.list_lay.setSpacing(2)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setWidget(inner)
        ll.addWidget(sc, 1)
        split.addWidget(left)

        right = QWidget(objectName="Clear")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 0, 0, 0)
        top = QHBoxLayout()
        self.where = QLabel("", objectName="Subtitle", wordWrap=True)
        top.addWidget(self.where, 1)
        self.move_btn = QPushButton("Move to another job…", objectName="SmallButton")
        self.move_btn.setToolTip("This meeting belongs to a different job: move its notes and screenshots there")
        self.move_btn.clicked.connect(self._move_to_job)
        top.addWidget(self.move_btn)
        self.folder_btn = QPushButton("Show in folder", objectName="SmallButton")
        self.folder_btn.clicked.connect(self._show_folder)
        top.addWidget(self.folder_btn)
        rl.addLayout(top)
        self.reader = QTextBrowser()
        self.reader.setOpenLinks(False)          # headings fold; other links open outside
        self.reader.anchorClicked.connect(self._link)
        rl.addWidget(self.reader, 1)
        split.addWidget(right)
        split.setSizes([300, 700])

        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.fill_list)
        self.group = QButtonGroup(self)
        self.reload(select)

    def reload(self, select: str = "") -> None:
        self.notes = all_notes(self.root)
        current = self.client.currentData()
        self.client.blockSignals(True)
        self.client.clear()
        self.client.addItem("All clients", "")
        for c in dict.fromkeys(n.client for n in self.notes if n.client):
            self.client.addItem(c, c)
        self.client.setCurrentIndex(max(0, self.client.findData(current)))
        self.client.blockSignals(False)
        if select:
            self.current = next((n for n in self.notes if str(n.path) == str(select)), None)
        self.fill_list()
        if self.current is None and self.notes:
            self.open(self.notes[0])
        elif self.current is not None:
            self.open(self.current)
        elif not self.notes:
            self.reader.setMarkdown("_No notes yet. They're saved here automatically while HeyListen listens._")

    def _matches(self, n: NoteInfo) -> bool:
        c = self.client.currentData()
        if c and n.client != c:
            return False
        q = self.search.text().strip().lower()
        if not q:
            return True
        hay = " ".join([n.title, n.client, n.job, " ".join(n.people), " ".join(n.summary)]).lower()
        if all(w in hay for w in q.split()):
            return True
        try:
            return q in n.path.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            return False

    def fill_list(self) -> None:
        _clear(self.list_lay)
        for b in self.group.buttons():
            self.group.removeButton(b)
        shown = [n for n in self.notes if self._matches(n)]
        if not shown:
            self.list_lay.addWidget(QLabel("No notes match.", objectName="Subtitle"))
        for n in shown[:200]:
            when = f"{n.when:%a %d %b · %H:%M}" if n.when else ""
            sub = "  ·  ".join(x for x in (when, n.client, n.job.split(" - ")[0] if n.job else "") if x)
            b = QPushButton(f"{n.label}\n{sub}", objectName="NoteItem", checkable=True)
            b.setChecked(self.current is not None and n.path == self.current.path)
            b.setToolTip("\n".join(n.summary[:4]) or str(n.path.name))
            b.clicked.connect(lambda _=False, n=n: self.open(n))
            self.group.addButton(b)
            self.list_lay.addWidget(b)
        self.list_lay.addStretch()

    def open(self, n: NoteInfo) -> None:
        self.current = n
        for b in self.group.buttons():
            b.setChecked(b.text().startswith(n.label + "\n"))
        self.where.setText("  ·  ".join(x for x in (n.client, n.job, n.kind) if x) or str(n.path.parent))
        self.reader.setSearchPaths([str(n.path.parent)])
        self.reader.document().setBaseUrl(QUrl.fromLocalFile(str(n.path.parent) + "/"))
        self._render(keep_scroll=False)

    def _render(self, keep_scroll: bool = True) -> None:
        n = self.current
        if n is None:
            return
        pos = self.reader.verticalScrollBar().value()
        self.reader.setMarkdown(note_markdown(n.path, self.folded))
        fit_images(self.reader, max(300, min(900, self.reader.viewport().width() - 40)), n.path.parent)
        self.reader.verticalScrollBar().setValue(pos if keep_scroll else 0)

    def _link(self, url: QUrl) -> None:
        s = url.toString()
        if s.startswith("fold:"):
            title = unquote(s[5:])
            self.folded.symmetric_difference_update({title})
            self._render()
            return
        if url.isRelative() and self.current is not None:
            url = QUrl.fromLocalFile(str(self.current.path.parent / unquote(url.path())))
        QDesktopServices.openUrl(url)         # web links, and screen recordings / screenshots full size

    def _move_to_job(self) -> None:
        n = self.current
        if n is None:
            return
        tray = self.tray
        live = getattr(tray, "engine", None)
        if live is not None and live.notes is not None and live.notes.path == n.path:
            self.where.setText("This meeting is still going: move it after you end it.")
            return
        from ..core.clickup import code_in
        job = tray.pick_job("Move this meeting to another job", n.client, exclude=code_in(n.job), parent=self)
        if job is None:
            return
        try:
            target = tray.archive.move_note_to_job(n.path, job, tray.todos, client=n.client)
        except OSError as exc:
            self.where.setText(f"Couldn't move it: {exc}")
            return
        tray.todos_changed()
        self.reload(str(target))

    def _show_folder(self) -> None:
        target = self.current.path.parent if self.current else self.root
        self.root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))


class NotesWindow(QWidget):
    def __init__(self, tray, select: str = ""):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("HeyListen: meeting notes")
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(1180, 800)
        from .tray import app_icon
        self.setWindowIcon(app_icon())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.addWidget(QLabel("Meeting notes", objectName="Heading"))
        self.view = NotesView(tray, select)
        lay.addWidget(self.view, 1)

    def select(self, path: str) -> None:
        self.view.reload(path)
