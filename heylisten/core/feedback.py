"""Your ratings of suggested replies, kept so later suggestions learn from them.

Nothing is "trained": the most recent pieces of feedback (what was suggested,
what was wrong with it, what you would have said) are added to the prompt for
the next suggestions. Kept in suggestion_feedback.json in the private data folder.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

VERDICTS = {
    "good": "Good",
    "misheard": "Misheard: the transcript was wrong",
    "wrong": "Wrong facts or off topic",
    "style": "Not how I'd say it",
    "bad": "This sucks",
}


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
            heard: list[str] | None = None) -> None:
        with self._lock:
            self.items.append({"when": time.strftime("%Y-%m-%d %H:%M"), "meeting": meeting, "suggestion": suggestion,
                               "verdict": verdict, "note": note, "better": better, "heard": heard or []})
            self.items = self.items[-300:]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps({"items": self.items}, indent=1, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.path)
            except OSError:
                log.exception("Could not save %s", self.path)

    def lessons(self, n: int = 8) -> list[dict]:
        """Recent useful feedback: anything that was not just "misheard" (that is the transcript's fault)."""
        with self._lock:
            useful = [i for i in self.items if i["verdict"] != "misheard" and (i["verdict"] != "good" or i["better"])]
            return useful[-n:]

    def prompt_block(self, redact=lambda t: t, n: int = 8) -> str:
        items = self.lessons(n)
        if not items:
            return ""
        lines = []
        for i in items:
            line = f'- Suggested: "{redact(i["suggestion"])}" -> Me: {VERDICTS.get(i["verdict"], i["verdict"])}'
            if i.get("note"):
                line += f' ("{redact(i["note"])}")'
            if i.get("better"):
                line += f'. Me would have said: "{redact(i["better"])}"'
            lines.append(line)
        return ("Me's feedback on earlier suggestions (learn Me's style and avoid these mistakes):\n"
                + "\n".join(lines))
