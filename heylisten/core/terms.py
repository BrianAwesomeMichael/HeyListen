"""Terms to know: spot medical terms, acronyms and rare words in the live
transcript and show a short definition.

Where definitions come from, in order:
  1. glossary  - the built-in medical glossary (heylisten/data/medical_glossary.json)
  2. yours     - your glossary.json in the data folder (lookups you kept, edits, "I know this")
  3. ollama    - a local LLM, if configured            (nothing leaves this PC)
  4. claude    - Claude, if signed in and cloud is on  (sends only the word)
  5. wikipedia - first sentence of the article          (sends only the word)
"""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..config import CloudConfig, TermsConfig
from .events import Term

log = logging.getLogger(__name__)

SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "medical_glossary.json"

# Uppercase tokens that are everyday words or not worth defining.
COMMON_ACRONYMS = {
    "I", "OK", "TV", "US", "USA", "UK", "EU", "AM", "PM", "CEO", "CFO", "FYI", "ASAP", "AI", "IT", "PDF", "ID",
    "Q1", "Q2", "Q3", "Q4", "OKR", "KPI", "ETA", "FAQ", "LOL", "OMG", "BTW", "PS", "VP", "HQ", "PC", "IOS",
    "API", "URL", "NYC", "LA", "DC", "TBD", "N/A", "NA", "AV", "IRL", "DM", "MD", "DO", "RSVP", "EOD", "COB",
}


def norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _is_case_sensitive(form: str) -> bool:
    """All-caps short forms ("PE", "ER") only match in capitals, so the words
    "pe" or "er" never do. Mixed case ("eGFR", "HbA1c") matches any case."""
    letters = re.sub(r"[^A-Za-z]", "", form)
    return bool(letters) and letters.isupper() and len(letters) <= 6


def _pattern(form: str) -> re.Pattern:
    words = [re.escape(w) for w in re.split(r"[\s\-]+", form.strip()) if w]
    last = words[-1]
    if _is_case_sensitive(form):
        body = r"[\s\-]+".join(words[:-1] + [last + r"(?:s|'s)?"])
        return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])")
    # Light inflection: titrate/titrates/titrated/titrating, statin/statins.
    if last.endswith("e") and len(last) > 3:
        last = last[:-1] + r"(?:e|es|ed|ing)"
    else:
        last = last + r"(?:s|es|ed|ing)?"
    body = r"[\s\-]+".join(words[:-1] + [last])
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


@dataclass
class Entry:
    key: str
    term: str
    definition: str | None = None
    source: str = ""
    known: bool = False
    seen: int = 0
    aliases: list[str] = field(default_factory=list)
    from_seed: bool = False


class Glossary:
    def __init__(self, user_path: Path, seed_path: Path = SEED_PATH):
        self.user_path = user_path
        self.entries: dict[str, Entry] = {}
        self._matchers: list[tuple[re.Pattern, str]] = []
        self._lock = threading.RLock()
        if seed_path.exists():
            for t in json.loads(seed_path.read_text(encoding="utf-8")).get("terms", []):
                e = Entry(norm_key(t["term"]), t["term"], t.get("def"), "glossary",
                          aliases=list(t.get("aliases", [])), from_seed=True)
                self.entries[e.key] = e
        if user_path.exists():
            data = json.loads(user_path.read_text(encoding="utf-8"))
            for key, u in data.get("terms", {}).items():
                e = self.entries.get(key) or Entry(key, u.get("term", key))
                e.term = u.get("term", e.term)
                if u.get("definition"):
                    e.definition, e.source = u["definition"], u.get("source", "yours")
                e.known = bool(u.get("known", False))
                e.seen = int(u.get("seen", 0))
                e.aliases = list(dict.fromkeys(e.aliases + u.get("aliases", [])))
                self.entries[key] = e
        self._rebuild()

    def _rebuild(self) -> None:
        matchers = []
        for e in self.entries.values():
            for form in [e.term, *e.aliases]:
                if len(norm_key(form)) >= 2:
                    matchers.append((len(form), _pattern(form), e.key))
        matchers.sort(key=lambda m: -m[0])  # longest first: "beta blocker" before "beta"
        self._matchers = [(p, k) for _, p, k in matchers]

    def find(self, text: str) -> list[tuple[int, int, str]]:
        """Non-overlapping (start, end, key) glossary matches, longest first."""
        taken: list[tuple[int, int, str]] = []
        with self._lock:
            for pat, key in self._matchers:
                for m in pat.finditer(text):
                    s, e = m.span()
                    if not any(s < te and ts < e for ts, te, _ in taken):
                        taken.append((s, e, key))
        return sorted(taken)

    def get(self, key: str) -> Entry | None:
        return self.entries.get(key)

    def add(self, term: str) -> Entry:
        key = norm_key(term)
        with self._lock:
            e = self.entries.get(key)
            if e is None:
                e = Entry(key, term)
                self.entries[key] = e
                self._rebuild()
            return e

    def save(self) -> None:
        """Keep only what differs from the built-in glossary."""
        with self._lock:
            out = {}
            for e in self.entries.values():
                u: dict = {}
                if not e.from_seed or e.source not in ("glossary",):
                    u.update(term=e.term, definition=e.definition, source=e.source)
                if e.known:
                    u["known"] = True
                if e.seen:
                    u["seen"] = e.seen
                if u:
                    u.setdefault("term", e.term)
                    out[e.key] = u
            self.user_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.user_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"terms": out}, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.user_path)


# ---- spotting words that are not in the glossary ------------------------------

_TOKEN = re.compile(r"(?<![\w'])[A-Za-z][A-Za-z0-9]*(?:[\-'][A-Za-z0-9]+)*")


def _zipf(word: str) -> float | None:
    try:
        from wordfreq import zipf_frequency
    except ImportError:
        return None
    return zipf_frequency(word, "en")


def rare_candidates(text: str, taken: list[tuple[int, int, str]], cfg: TermsConfig,
                    ignore: set[str]) -> list[str]:
    """Acronyms and uncommon words worth defining, outside glossary matches."""
    out: list[str] = []
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if any(s <= m.start() < e for s, e, _ in taken) or tok.lower() in ignore:
            continue
        letters = re.sub(r"[^A-Za-z]", "", tok)
        caps = sum(c.isupper() for c in letters)
        if 2 <= len(tok) <= 7 and caps >= 2 and caps >= len(letters) - 2:
            if tok.upper() not in COMMON_ACRONYMS and not tok.endswith("'s"):
                out.append(tok)                       # acronym-like: CABG, HbA1c, SpO2
            continue
        if not cfg.detect_rare_words or not tok.islower() or len(tok) < cfg.min_word_length:
            continue                                  # capitalized words are usually names
        z = _zipf(tok)
        if z is None:
            continue
        base = re.sub(r"(ing|ed|es|s)$", "", tok)
        if z < cfg.rare_zipf and (_zipf(base) or 0) < cfg.rare_zipf + 0.5:
            out.append(tok)
    return list(dict.fromkeys(out))


# ---- definitions ---------------------------------------------------------------

DEFINE_SYSTEM = (
    "You define words heard in a healthcare team meeting for a listener who is not a clinician. "
    "Reply with one plain-English sentence of at most 25 words giving the most likely clinical meaning. "
    "For an acronym, start with what it stands for. No preamble, no quotes. "
    "If it is not a real term, reply exactly: UNKNOWN"
)


class DefinitionLookup:
    def __init__(self, terms: TermsConfig, cloud: CloudConfig, claude=None):
        self.terms = terms
        self.cloud = cloud
        self.claude = claude

    def providers(self) -> list[str]:
        out = []
        if self.terms.ollama_model:
            out.append("ollama")
        if self.cloud.enabled and self.claude is not None and self.claude.available()[0]:
            out.append("claude")
        if self.cloud.enabled and self.terms.web_lookup:
            out.append("wikipedia")
        return out

    def define(self, term: str) -> tuple[str | None, str]:
        for name in self.providers():
            try:
                text = getattr(self, f"_{name}")(term)
            except Exception as exc:
                log.warning("%s lookup for %r failed: %s", name, term, exc)
                continue
            text = (text or "").strip().strip('"').strip()
            if text and text.upper() != "UNKNOWN":
                return text, name
        return None, ""

    def _ollama(self, term: str) -> str:
        body = json.dumps({"model": self.terms.ollama_model, "system": DEFINE_SYSTEM,
                           "prompt": f"Term: {term}", "stream": False}).encode()
        req = urllib.request.Request(self.terms.ollama_url.rstrip("/") + "/api/generate", body,
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())["response"]

    def _claude(self, term: str) -> str:
        return self.claude.complete(DEFINE_SYSTEM, f"Term: {term}", max_tokens=1024)

    def _wikipedia(self, term: str) -> str | None:
        url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(term.replace(" ", "_"))
        req = urllib.request.Request(url, headers={"User-Agent": "HeyListen/0.1 (meeting glossary)"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
        if data.get("type") != "standard" or not data.get("extract"):
            return None  # disambiguation pages etc.: too unreliable
        extract = data["extract"].replace("\xa0", " ")
        first = re.split(r"(?<=[a-z0-9)])\.\s", extract, maxsplit=1)[0].rstrip(".") + "."
        first = re.sub(r"\s*\([^)]*\)", "", first)            # drop "(FSGS)", pronunciations, etc.
        first = re.sub(r",? sold under the brand names? [^,]+,( among others,)?", "", first)
        return first if len(first) <= 170 else first[:167].rsplit(" ", 1)[0].rstrip(",;") + "…"


# ---- service -------------------------------------------------------------------

class TermsService:
    def __init__(self, cfg: TermsConfig, glossary: Glossary, lookup: DefinitionLookup,
                 publish: Callable[[Term], None]):
        self.cfg = cfg
        self.glossary = glossary
        self.lookup = lookup
        self.publish = publish
        self.session_keys: list[str] = []          # terms heard this meeting, in order
        self._q: queue.Queue[str] = queue.Queue()
        self._pending: set[str] = set()
        self._lock = threading.RLock()
        threading.Thread(target=self._worker, name="term-lookup", daemon=True).start()

    def event(self, e: Entry) -> Term:
        status = "found" if e.definition else ("looking" if e.key in self._pending else "missing")
        return Term(e.key, e.term, e.definition, e.source, e.known, status, e.seen)

    def scan(self, text: str, ignore: Iterable[str] = ()) -> tuple[tuple[str, str], ...]:
        """Find terms in a finished caption. Returns (text as said, key) for every
        term found, and publishes Term events."""
        ignore_set = {w.lower() for name in ignore for w in name.split()}
        spans: list[tuple[str, str]] = []
        with self._lock:
            found = self.glossary.find(text)
            hits: list[tuple[str, str]] = [(text[s:e], k) for s, e, k in found]
            new = 0
            for tok in rare_candidates(text, found, self.cfg, ignore_set):
                if new >= self.cfg.max_new_per_line:
                    break
                key = norm_key(tok)
                if self.glossary.get(key) is None:
                    new += 1
                hits.append((tok, self.glossary.add(tok).key))
            changed = False
            for surface, key in hits:
                e = self.glossary.get(key)
                e.seen += 1
                changed = True
                if key not in self.session_keys:
                    self.session_keys.append(key)
                spans.append((surface, key))
                if not e.definition and key not in self._pending and self.lookup.providers():
                    self._pending.add(key)
                    self._q.put(key)
                self.publish(self.event(e))
            if changed:
                self.glossary.save()
        return tuple(dict.fromkeys(spans))

    def look_up(self, word: str) -> None:
        """Manual lookup from the UI: always (re)asks the providers unless it is a glossary term."""
        word = word.strip()
        if not word:
            return
        with self._lock:
            e = self.glossary.add(word)
            if e.key not in self.session_keys:
                self.session_keys.append(e.key)
            e.known = False
            if e.source != "glossary" and e.key not in self._pending and self.lookup.providers():
                self._pending.add(e.key)
                self._q.put(e.key)
            self.glossary.save()
            self.publish(self.event(e))

    def set_known(self, key: str, known: bool) -> None:
        with self._lock:
            e = self.glossary.get(key)
            if e is None:
                return
            e.known = known
            self.glossary.save()
            self.publish(self.event(e))

    def session_terms(self) -> list[Entry]:
        return [self.glossary.get(k) for k in self.session_keys if self.glossary.get(k)]

    def _worker(self) -> None:
        while True:
            key = self._q.get()
            e = self.glossary.get(key)
            if e is None:
                continue
            t0 = time.perf_counter()
            definition, source = self.lookup.define(e.term)
            log.info("Defined %r via %s in %.0f ms", e.term, source or "nothing", (time.perf_counter() - t0) * 1000)
            with self._lock:
                if definition:
                    e.definition, e.source = definition, source
                self._pending.discard(key)
                self.glossary.save()
                self.publish(self.event(e))
