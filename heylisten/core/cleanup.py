"""Clean up finished lines before anyone sees them: echoes of the call heard
again by the mic, a sentence repeated after a split, names Whisper made up, and
misspelled attendee names."""

from __future__ import annotations

import difflib
import re

from .people import _sound

_WORD = re.compile(r"[a-z0-9']+")


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def coverage(part: list[str], whole: list[str]) -> float:
    """Share of `part`'s words that appear, in order, inside `whole`."""
    if not part or not whole:
        return 0.0
    sm = difflib.SequenceMatcher(None, part, whole, autojunk=False)
    matched = sum(b.size for b in sm.get_matching_blocks())
    return matched / len(part)


def is_echo(mic_words: list[str], call_texts: list[list[str]], threshold: float = 0.6) -> bool:
    """Is a mic line mostly a copy of what the call audio said around the same time?
    Short lines need a closer match, since "yeah" or "okay" is said by everyone."""
    if not mic_words:
        return False
    joined = [w for t in call_texts for w in t]
    need = threshold if len(mic_words) >= 4 else 0.99
    return coverage(mic_words, joined) >= need


def strip_repeat(prev: str, new: str, min_words: int = 2) -> str:
    """If `new` starts by repeating the end of `prev` (same speaker, just split), drop that part."""
    pw, nw = prev.split(), new.split()
    if not pw or not nw:
        return new
    norm = lambda ws: [re.sub(r"[^a-z0-9']", "", w.lower()) for w in ws]  # noqa: E731
    pn, nn = norm(pw), norm(nw)
    best = 0
    for k in range(min(len(pn), len(nn)), min_words - 1, -1):
        if pn[-k:] == nn[:k]:
            best = k
            break
    if best == 0 and len(nn) >= len(pn) >= min_words and nn[: len(pn)] == pn:
        best = len(pn)
    if best and best >= min_words:
        rest = " ".join(nw[best:]).lstrip(" ,.;:-")
        return rest[:1].upper() + rest[1:] if rest else ""
    return new


def name_tokens(names: list[str]) -> set[str]:
    return {w.lower() for n in names for w in n.split() if len(w) > 1}


def is_name_salad(text: str, tokens: set[str]) -> bool:
    """Whisper sometimes prints the list of expected names instead of speech."""
    ws = words(text)
    if len(ws) < 2 or not tokens:
        return False
    hits = sum(1 for w in ws if w in tokens)
    return hits >= 2 and hits / len(ws) >= 0.5


def remove_name_runs(text: str, full_names: list[str]) -> str:
    """Cut runs of two or more attendee full names in a row out of a longer line."""
    if not full_names:
        return text
    alt = "|".join(re.escape(n) for n in sorted(full_names, key=len, reverse=True))
    run = re.compile(rf"(?:\b(?:{alt})\b[ ,.]*){{2,}}")
    out = run.sub(" ", text)
    return re.sub(r"\s{2,}", " ", out).strip()


def fix_name_spelling(text: str, first_names: list[str]) -> str:
    """'Jordan' -> 'Jordyn' when Jordyn is in the meeting and no Jordan is."""
    if not first_names:
        return text
    exact = {n.lower() for n in first_names}
    by_sound: dict[str, list[str]] = {}
    for n in first_names:
        by_sound.setdefault(_sound(n), []).append(n)

    def repl(m: re.Match) -> str:
        w = m.group(0)
        if w.lower() in exact:
            return w
        cands = list(dict.fromkeys(by_sound.get(_sound(w), [])))
        if len(cands) == 1 and abs(len(cands[0]) - len(w)) <= 2 and cands[0][0].lower() == w[0].lower():
            return cands[0]
        return w

    return re.sub(r"\b[A-Z][a-z]{2,}\b", repl, text)


def plausible_name(name: str, known: list[str]) -> bool:
    """Is a guessed name worth using? It must be someone we know of (attendees, people
    met before, saved voices), or at least not an ordinary English word."""
    first = name.split()[0].lower()
    if any(first == k.split()[0].lower() or name.lower() == k.lower() for k in known if k):
        return True
    if known:
        return False   # we have a guest list and this name is not on it
    try:
        from wordfreq import zipf_frequency
        return zipf_frequency(first, "en") < 4.0
    except Exception:
        return True
