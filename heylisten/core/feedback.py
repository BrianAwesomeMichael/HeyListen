"""Your ratings (👍 / 👎) of what HeyListen suggested, kept so later ones learn from them.

Nothing is "trained": your recent ratings are shown to the model (the local one and
Claude alike) as examples with every new request: what you liked, what you didn't and
why, what you'd have said instead. Kinds:

- reply:   the "you were asked" card (rated live, or in the wrap-up's Suggestions tab)
- idea:    a "You could say" line (question, point to add, small talk)
- summary: the wrap-up summary and to-dos (with a note on what should be different)

Kept in suggestion_feedback.json in the private data folder; never in the repo.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from ..osnames import ON_THIS_COMPUTER

log = logging.getLogger(__name__)

VERDICTS = {
    "good": "Good",
    "misheard": "Misheard: the transcript was wrong",
    "wrong": "Wrong facts or off topic",
    "style": "Not how I'd say it",
    "bad": "This sucks",
}

SOURCES = {"local": ON_THIS_COMPUTER, "claude": "Claude"}


class SuggestionFeedback:
    def __init__(self, path: Path):
        self.path = path
        self.items: list[dict] = []
        self._lock = threading.Lock()
        try:
            self.items = json.loads(path.read_text(encoding="utf-8")).get("items", [])
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("Could not read %s", path)

    def add(self, suggestion: str, verdict: str, note: str = "", better: str = "", meeting: str = "",
            heard: list[str] | None = None, kind: str = "reply", source: str = "") -> None:
        """Rate something. Rating the same thing again (👍 then 👎, or again in the wrap-up) replaces it."""
        with self._lock:
            item = {"when": time.strftime("%Y-%m-%d %H:%M"), "meeting": meeting, "suggestion": suggestion,
                    "verdict": verdict, "note": note, "better": better, "heard": heard or [], "kind": kind,
                    "source": source}
            for i, old in enumerate(self.items[-60:], start=max(0, len(self.items) - 60)):
                if old.get("suggestion") == suggestion and old.get("kind", "reply") == kind:
                    item["source"] = source or old.get("source", "")
                    item["heard"] = heard or old.get("heard", [])
                    item["better"] = better or (old.get("better", "") if verdict == old["verdict"] else "")
                    self.items[i] = item
                    break
            else:
                self.items.append(item)
            self.items = self.items[-300:]
            self._save()

    def remove(self, suggestion: str, kind: str = "reply") -> None:
        """Take a rating back (the 👍 clicked again)."""
        with self._lock:
            self.items = [i for i in self.items if not (i.get("suggestion") == suggestion
                                                        and i.get("kind", "reply") == kind)]
            self._save()

    def verdict_of(self, suggestion: str, kind: str = "reply") -> dict | None:
        with self._lock:
            for i in reversed(self.items):
                if i.get("suggestion") == suggestion and i.get("kind", "reply") == kind:
                    return i
        return None

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"items": self.items}, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            log.exception("Could not save %s", self.path)

    def _of(self, kind: str) -> list[dict]:
        with self._lock:
            return [i for i in self.items if i.get("kind", "reply") == kind]

    def counts(self) -> dict[str, dict[str, int]]:
        """{source: {"up": n, "down": n}}: how the local model and Claude are doing, by your ratings."""
        out: dict[str, dict[str, int]] = {}
        with self._lock:
            for i in self.items:
                if i["verdict"] == "misheard":
                    continue
                c = out.setdefault(i.get("source") or "claude", {"up": 0, "down": 0})
                c["up" if i["verdict"] == "good" else "down"] += 1
        return out

    # ---- what goes into the prompts ---------------------------------------------------------
    def lessons(self, n: int = 8, kind: str = "reply") -> list[dict]:
        """Recent useful feedback: not "misheard" (that is the transcript's fault), and not a bare 👍."""
        useful = [i for i in self._of(kind) if i["verdict"] != "misheard" and (i["verdict"] != "good" or i["better"])]
        return useful[-n:]

    def liked(self, n: int = 4, kind: str = "reply") -> list[dict]:
        return [i for i in self._of(kind) if i["verdict"] == "good" and not i.get("better")][-n:]

    def prompt_block(self, redact=lambda t: t, n: int = 8, kind: str = "reply") -> str:
        """Replies: examples Me liked, and mistakes to avoid."""
        out = []
        good = self.liked(4, kind)
        if good:
            out.append("Replies Me liked (match this style and length):\n" +
                       "\n".join(f'- "{redact(i["suggestion"])}"' for i in good))
        items = self.lessons(n, kind)
        if items:
            lines = []
            for i in items:
                line = f'- Suggested: "{redact(i["suggestion"])}" -> Me: {VERDICTS.get(i["verdict"], i["verdict"])}'
                if i.get("note"):
                    line += f' ("{redact(i["note"])}")'
                if i.get("better"):
                    line += f'. Me would have said: "{redact(i["better"])}"'
                lines.append(line)
            out.append("Me's feedback on earlier suggestions (learn Me's style and avoid these mistakes):\n"
                       + "\n".join(lines))
        return "\n\n".join(out)

    def ideas_block(self, redact=lambda t: t, n: int = 6) -> str:
        """Ideas: the kind of lines Me liked and didn't."""
        items = [i for i in self._of("idea") if i["verdict"] != "misheard"]
        good = [i for i in items if i["verdict"] == "good"][-n:]
        bad = [i for i in items if i["verdict"] != "good"][-n:]
        out = []
        if good:
            out.append("Ideas Me liked before (more like these):\n" +
                       "\n".join(f'- "{redact(i["suggestion"])}"' for i in good))
        if bad:
            out.append("Ideas Me didn't like (avoid lines like these):\n" +
                       "\n".join(f'- "{redact(i["suggestion"])}"' +
                                 (f' ({redact(i["note"])})' if i.get("note") else "") for i in bad))
        return "\n\n".join(out)

    def summary_block(self, n: int = 6) -> str:
        """Wrap-ups: Me's notes on earlier summaries ("too long", "missed the deadlines")."""
        notes = [i["note"] for i in self._of("summary") if i.get("note")][-n:]
        if not notes:
            return ""
        return "Me's notes on earlier wrap-ups (follow them):\n" + "\n".join(f"- {t}" for t in notes)
