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

import dataclasses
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

DATA = Path(__file__).resolve().parent.parent / "data"
SEED_PATH = DATA / "medical_glossary.json"
STUDIO_PATH = DATA / "studio_glossary.json"   # loaded second: wins where the letters mean something else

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
    auto: bool = True              # False: everyday studio word, only shown when you look it up
    hidden_until: str = ""         # "YYYY-MM-DD": closed with ✕, don't show until after this day
    ignored: bool = False          # "Not a term": never flag it
    rejected: list[str] = field(default_factory=list)   # meanings you marked wrong
    context: str = ""              # the (redacted) line it was last heard in, to pick the right meaning
    liked: bool = False            # 👍 helpful: keep showing it, and words like it

    def hidden(self, today: str | None = None) -> bool:
        today = today or time.strftime("%Y-%m-%d")
        return self.ignored or bool(self.hidden_until and self.hidden_until >= today)


class Glossary:
    def __init__(self, user_path: Path, seed_path: Path | list[Path] = (SEED_PATH, STUDIO_PATH)):
        self.user_path = user_path
        self.entries: dict[str, Entry] = {}
        self._matchers: list[tuple[re.Pattern, str]] = []
        self._lock = threading.RLock()
        for seed in [seed_path] if isinstance(seed_path, Path) else seed_path:
            if not seed.exists():
                continue
            for t in json.loads(seed.read_text(encoding="utf-8")).get("terms", []):
                e = Entry(norm_key(t["term"]), t["term"], t.get("def"), "glossary",
                          aliases=list(t.get("aliases", [])), from_seed=True, auto=t.get("auto", True))
                self.entries[e.key] = e
        if user_path.exists():
            data = json.loads(user_path.read_text(encoding="utf-8"))
            for key, u in data.get("terms", {}).items():
                e = self.entries.get(key) or Entry(key, u.get("term", key))
                e.term = u.get("term", e.term)
                looked_up = u.get("source") in ("claude", "wikipedia", "ollama")
                if u.get("definition") and not (e.from_seed and looked_up):   # a built-in meaning beats an old lookup
                    e.definition, e.source = u["definition"], u.get("source", "yours")
                e.known = bool(u.get("known", False))
                e.seen = int(u.get("seen", 0))
                e.aliases = list(dict.fromkeys(e.aliases + u.get("aliases", [])))
                e.hidden_until = u.get("hidden_until", "")
                e.ignored = bool(u.get("ignored", False))
                e.rejected = list(u.get("rejected", []))
                e.liked = bool(u.get("liked", False))
                if u.get("auto") is not None:
                    e.auto = bool(u["auto"])
                self.entries[key] = e
        self._rebuild()

    def _rebuild(self) -> None:
        matchers = []
        for e in self.entries.values():
            if not e.auto:
                continue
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
                if e.hidden_until:
                    u["hidden_until"] = e.hidden_until
                if e.ignored:
                    u["ignored"] = True
                if e.rejected:
                    u["rejected"] = e.rejected[-5:]
                if e.liked:
                    u["liked"] = True
                if not e.from_seed and not e.auto:
                    u["auto"] = False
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
    "You define a word or acronym heard in a work meeting, for the listener. Where the listener works: {about}. "
    "Give the meaning most likely in that line of work and in the sentence it was heard in (if given), not a "
    "clinical meaning unless the sentence is clinical. Reply with one plain-English sentence of at most 25 "
    "words. For an acronym, start with what it stands for. No preamble, no quotes. "
    "If it is an everyday word any professional knows (like 'messaged', 'refocus', 'nitpicky'), or a name, "
    "reply exactly: COMMON. If it is not a real term, reply exactly: UNKNOWN"
)

DEFAULT_ABOUT = ("a design, 3D, motion graphics and video studio whose clients are medical device companies "
                 "(so both studio/business terms and medtech terms come up)")


class DefinitionLookup:
    def __init__(self, terms: TermsConfig, cloud: CloudConfig, claude=None, about: str = ""):
        self.terms = terms
        self.cloud = cloud
        self.claude = claude
        self.system = DEFINE_SYSTEM.format(about=about or DEFAULT_ABOUT)
        self.taste = lambda: ([], [])     # (words you found helpful, words you don't need): what you like to know

    def providers(self) -> list[str]:
        out = []
        if self.terms.ollama_model:
            out.append("ollama")
        if (self.cloud.enabled and self.claude is not None and not getattr(self.claude, "is_local", False)
                and self.claude.available()[0]):
            out.append("claude")
        if self.cloud.enabled and self.terms.web_lookup:
            out.append("wikipedia")
        return out

    def llm_providers(self) -> list[str]:
        return [p for p in self.providers() if p != "wikipedia"]

    def define(self, term: str, context: str = "", rejected: list[str] | None = None) -> tuple[str | None, str]:
        """(definition, source). source "common" means: an everyday word, don't show it."""
        rejected = rejected or []
        providers = self.llm_providers() if rejected else self.providers()   # Wikipedia has only one meaning
        for name in providers:
            try:
                if name == "ollama" and not rejected and term.islower() and self._ollama_common(term, context):
                    return None, "common"     # the local model defines everything; ask it this first
                fn = getattr(self, f"_{name}")
                text = fn(term) if name == "wikipedia" else fn(self.prompt(term, context, rejected, *self.taste()))
            except Exception as exc:
                log.warning("%s lookup for %r failed: %s", name, term, exc)
                continue
            text = (text or "").strip().strip('"').strip()
            if text.upper().rstrip(".") == "COMMON":
                return None, "common"
            if text and text.upper().rstrip(".") != "UNKNOWN" and text not in rejected:
                return text, name
        return None, ""

    @staticmethod
    def prompt(term: str, context: str, rejected: list[str], liked: list[str] = (), skipped: list[str] = ()) -> str:
        out = f"Term: {term}"
        if context:
            out += f'\nHeard in: "{context}"'
        if rejected:
            out += ("\nThese meanings are WRONG here, give the next most likely one (or UNKNOWN):\n"
                    + "\n".join(f"- {r}" for r in rejected))
        if liked or skipped:
            out += "\nWhat this listener likes to know (decide COMMON the same way):"
            if liked:
                out += "\n- found these helpful: " + ", ".join(liked)
            if skipped:
                out += "\n- already knew or didn't need: " + ", ".join(skipped)
        return out

    def _ollama(self, prompt: str) -> str:
        body = json.dumps({"model": self.terms.ollama_model, "system": self.system, "prompt": prompt,
                           "stream": False, "think": False, "keep_alive": "30m",
                           "options": {"temperature": 0.2, "num_predict": 120}}).encode()
        url = self.terms.ollama_url.rstrip("/").replace("//localhost", "//127.0.0.1")   # localhost is ~2 s slower
        req = urllib.request.Request(url + "/api/generate", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())["response"]

    def _ollama_common(self, term: str, context: str) -> bool:
        """Is this an everyday word any professional knows? (Small models define words like "messaged" otherwise.)"""
        liked, skipped = self.taste()
        if term in liked:
            return False
        q = (f'In a work meeting at {self.system.split("Where the listener works: ")[-1].split(". ")[0]}, someone said: '
             f'"{context or term}".\nIs "{term}" an everyday English word that any professional already knows '
             '(not a technical, medical, software or industry term)? Answer only YES or NO.')
        body = json.dumps({"model": self.terms.ollama_model, "prompt": q, "stream": False, "think": False,
                           "keep_alive": "30m", "options": {"temperature": 0, "num_predict": 3}}).encode()
        url = self.terms.ollama_url.rstrip("/").replace("//localhost", "//127.0.0.1")
        req = urllib.request.Request(url + "/api/generate", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())["response"].strip().upper().startswith("Y")

    def _claude(self, prompt: str) -> str:
        return self.claude.complete(self.system, prompt, max_tokens=1024)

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
                 publish: Callable[[Term], None], redact: Callable[[str], str] | None = None):
        self.cfg = cfg
        self.glossary = glossary
        self.lookup = lookup
        self.publish = publish
        self.redact = redact or (lambda t: t)      # context lines go to the lookup without names
        self.session_keys: list[str] = []          # terms heard this meeting, in order
        self._q: queue.Queue[str] = queue.Queue()
        self._pending: set[str] = set()
        self._lock = threading.RLock()
        lookup.taste = self.taste
        threading.Thread(target=self._worker, name="term-lookup", daemon=True).start()

    def taste(self, n: int = 15) -> tuple[list[str], list[str]]:
        """Your 👍 words and the ones you marked known / not a term (most recent last, not built-ins)."""
        es = list(self.glossary.entries.values())
        liked = [e.term for e in es if e.liked][-n:]
        skipped = [e.term for e in es if (e.known or e.ignored) and not e.liked and not e.from_seed][-n:]
        return liked, skipped

    def like(self, key: str, on: bool = True) -> None:
        """👍 Helpful: keep showing it (not "I know this"), and look for more words like it."""
        with self._lock:
            e = self.glossary.get(key)
            if e is None:
                return
            e.liked = on
            if on:
                e.known, e.ignored, e.hidden_until = False, False, ""
            self.glossary.save()
            self.publish(self.event(e))

    def event(self, e: Entry) -> Term:
        status = "found" if e.definition else ("looking" if e.key in self._pending else "missing")
        return Term(e.key, e.term, e.definition, e.source, e.known, status, e.seen, hidden=e.hidden(),
                    can_retry=bool(self.lookup.llm_providers()), liked=e.liked)

    def _queue(self, e: Entry) -> None:
        if e.key not in self._pending and self.lookup.providers():
            self._pending.add(e.key)
            self._q.put(e.key)

    def scan(self, text: str, ignore: Iterable[str] = ()) -> tuple[tuple[str, str], ...]:
        """Find terms in a finished caption. Returns (text as said, key) for every
        term found, and publishes Term events."""
        ignore_set = {w.lower() for name in ignore for w in name.split()}
        spans: list[tuple[str, str]] = []
        with self._lock:
            found = self.glossary.find(text)
            hits: list[tuple[str, str]] = [(text[s:e], k) for s, e, k in found]
            new = 0
            # Without a local LLM or Claude to tell "nitpicky" from "nephrotomy", only acronyms are flagged.
            cfg = self.cfg if self.lookup.llm_providers() else dataclasses.replace(self.cfg, detect_rare_words=False)
            for tok in rare_candidates(text, found, cfg, ignore_set):
                if new >= self.cfg.max_new_per_line:
                    break
                key = norm_key(tok)
                if self.glossary.get(key) is None:
                    new += 1
                hits.append((tok, self.glossary.add(tok).key))
            changed = False
            context = None
            for surface, key in hits:
                e = self.glossary.get(key)
                if e.hidden():
                    continue          # closed for now, or "not a term"
                e.seen += 1
                changed = True
                if key not in self.session_keys:
                    self.session_keys.append(key)
                spans.append((surface, key))
                if not e.definition:
                    if context is None:
                        context = self.redact(text)
                    e.context = context
                    self._queue(e)
                self.publish(self.event(e))
            if changed:
                self.glossary.save()
        return tuple(dict.fromkeys(spans))

    # ---- your corrections -----------------------------------------------------------
    def hide(self, key: str, days: int = 1) -> None:
        """✕ on a card: don't show this term again until after `days` days (1 = rest of today)."""
        with self._lock:
            e = self.glossary.get(key)
            if e is None:
                return
            e.hidden_until = time.strftime("%Y-%m-%d", time.localtime(time.time() + (days - 1) * 86400))
            self.glossary.save()
            self.publish(self.event(e))

    def ignore(self, key: str) -> None:
        """Not a term at all: never flag it again."""
        with self._lock:
            e = self.glossary.get(key)
            if e is None:
                return
            e.ignored = True
            self.glossary.save()
            self.publish(self.event(e))

    def wrong(self, key: str) -> bool:
        """This meaning is wrong here: look for the next one. False if nothing can (no LLM)."""
        with self._lock:
            e = self.glossary.get(key)
            if e is None:
                return False
            if e.definition and e.definition not in e.rejected:
                e.rejected.append(e.definition)
            e.definition, e.source = None, ""
            if self.lookup.llm_providers():
                self._pending.add(e.key)
                self._q.put(e.key)
                ok = True
            else:
                ok = False
            self.glossary.save()
            self.publish(self.event(e))
            return ok

    def set_definition(self, key: str, definition: str) -> None:
        """You typed the right meaning: it is used from now on."""
        with self._lock:
            e = self.glossary.get(key)
            if e is None:
                return
            e.definition, e.source = definition.strip(), "yours"
            e.known = False
            self.glossary.save()
            self.publish(self.event(e))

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
            e.hidden_until, e.ignored = "", False      # you asked for it, so show it
            if e.source != "glossary" and e.source != "yours":
                self._queue(e)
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
            definition, source = self.lookup.define(e.term, e.context, e.rejected)
            log.info("Defined %r via %s in %.0f ms", e.term, source or "nothing", (time.perf_counter() - t0) * 1000)
            with self._lock:
                if definition:
                    e.definition, e.source = definition, source
                elif source == "common" and not e.from_seed and not e.liked:
                    e.ignored = True      # an everyday word: stop flagging it
                self._pending.discard(key)
                self.glossary.save()
                self.publish(self.event(e))
