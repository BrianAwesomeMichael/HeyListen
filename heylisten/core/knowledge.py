"""Reference documents: your own notes, product sheets, talking points.

Drop files into `_Reference` folders next to your notes:

    Meeting Notes/_Reference/            used for every meeting
    Meeting Notes/Boston/_Reference/     used only for Boston meetings

Supported: .txt .md .pdf .docx. When Claude suggests a reply, the passages that
best match the last minute of the meeting (and the agenda) are sent with it, so
suggestions can use your wording and facts. Nothing is trained or uploaded in
bulk: only the few matching passages go with each suggestion.
"""

from __future__ import annotations

import logging
import math
import re
import shutil
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}
CHUNK_CHARS = 900
STOP = set("""a an and are as at be been but by can could do does for from had has have he her his i if in into is it
its me my no not of on or our she so than that the their them then there these they this to too us was we were what
when where which who will with would you your yes ok okay just about also get got going like know think want need""".split())


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9\-]+", text.lower()) if w not in STOP]


def read_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".txt", ".md"):
        return path.read_text(encoding="utf-8", errors="replace")
    if ext == ".pdf":
        from pypdf import PdfReader
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    if ext == ".docx":
        import docx
        d = docx.Document(str(path))
        parts = [p.text for p in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text for c in row.cells))
        return "\n".join(parts)
    return ""


def chunk(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Split on paragraphs, packing them into chunks of about `size` characters."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > size:                   # a very long paragraph: cut at sentence ends
            cut = p.rfind(". ", 0, size)
            cut = cut + 1 if cut > size // 3 else size
            out.append((cur + "\n" + p[:cut]).strip() if cur else p[:cut].strip())
            cur, p = "", p[cut:].strip()
        if len(cur) + len(p) > size and cur:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


@dataclass
class Passage:
    source: str        # file name
    text: str
    words: Counter


class Knowledge:
    """A small BM25 search over the reference passages for one meeting.

    Inside a _Reference folder, files directly in it (and in any folder of your
    own) are always used; a folder named after a meeting type ("Discovery",
    "Kickoff") is only used for that type of meeting."""

    def __init__(self, folders: list[Path], kind: str = "", kinds: list[str] | None = None):
        self.folders = [f for f in folders if f]
        self.kind = kind.lower()
        self.kinds = {k.lower() for k in (kinds or [])}
        self.passages: list[Passage] = []
        self._loaded: dict[Path, float] = {}
        self._lock = threading.Lock()
        self.reload()

    def _wanted(self, path: Path, folder: Path) -> bool:
        parts = [p.lower() for p in path.relative_to(folder).parts[:-1]]
        return not parts or parts[0] == self.kind or parts[0] not in self.kinds

    def files(self) -> list[Path]:
        out = []
        for folder in self.folders:
            if folder.exists():
                out += [p for p in sorted(folder.rglob("*")) if p.suffix.lower() in EXTENSIONS and p.is_file()
                        and not p.name.startswith(("~$", ".")) and self._wanted(p, folder)]
        return out

    def reload(self) -> None:
        """Read new or changed files (cheap to call often)."""
        files = self.files()
        current = {p: p.stat().st_mtime for p in files}
        if current == self._loaded:
            return
        passages = []
        for p in files:
            try:
                for piece in chunk(read_text(p)):
                    passages.append(Passage(p.name, piece, Counter(_words(piece))))
            except Exception as exc:
                log.warning("Could not read reference file %s: %s", p, exc)
        with self._lock:
            self.passages = passages
            self._loaded = current
        log.info("Reference documents: %d files, %d passages", len(files), len(passages))

    def search(self, query: str, max_chars: int = 3000, k: int = 4) -> list[Passage]:
        q = set(_words(query))
        with self._lock:
            passages = list(self.passages)
        if not q or not passages:
            return []
        n = len(passages)
        avg = sum(sum(p.words.values()) for p in passages) / n
        df = Counter(w for p in passages for w in set(p.words) if w in q)
        scored = []
        for p in passages:
            length = sum(p.words.values()) or 1
            score = 0.0
            for w in q:
                tf = p.words.get(w, 0)
                if tf:
                    idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                    score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / avg))
            if score > 0:
                scored.append((score, p))
        scored.sort(key=lambda s: -s[0])
        out, used = [], 0
        for _, p in scored[:k]:
            if used + len(p.text) > max_chars:
                break
            out.append(p)
            used += len(p.text)
        return out


def reference_folders(notes_root: Path, client: str, folder_name: str = "_Reference") -> list[Path]:
    folders = [notes_root / folder_name]
    if client:
        folders.append(notes_root / client / folder_name)
    return folders


def add_documents(paths: list[str], target: Path) -> list[Path]:
    """Copy files into a reference folder (the UI's "Add reference documents")."""
    target.mkdir(parents=True, exist_ok=True)
    out = []
    for p in map(Path, paths):
        if p.suffix.lower() in EXTENSIONS and p.is_file():
            dest = target / p.name
            shutil.copy2(p, dest)
            out.append(dest)
    return out
