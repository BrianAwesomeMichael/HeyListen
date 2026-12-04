"""Optional local model (Ollama, e.g. qwen3.5:9b) on this PC. Nothing leaves the PC.

- draft(): a quick first answer when you're asked something ("Asked: ... / Say: ..."),
  shown straight away and replaced by Claude's when that arrives.
- is_for_me(): decides whether an unclear line ("what do you think?") is asking you.

Off unless [suggestions] local_model is set. If Ollama isn't running it is skipped."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request

log = logging.getLogger(__name__)

JUDGE = """You watch a live work meeting transcript. The user is "Me"{name}.
Is the LAST line asking Me (not someone else, not everyone in general) to answer or do something?
Answer only YES or NO.

{lines}"""


class LocalModel:
    def __init__(self, model: str, url: str = "http://127.0.0.1:11434", my_name: str = ""):
        # "localhost" costs ~2 s per call on Windows (it tries IPv6 first): use the address itself.
        self.model, self.url, self.my_name = model, url.rstrip("/").replace("//localhost", "//127.0.0.1"), my_name
        self.failed_at = 0.0

    @property
    def usable(self) -> bool:
        return bool(self.model) and time.monotonic() - self.failed_at > 120   # retry a couple of minutes later

    def _chat(self, system: str, user: str, max_tokens: int, timeout: float) -> str:
        body = json.dumps({
            "model": self.model, "stream": False, "think": False, "keep_alive": "30m",
            "messages": ([{"role": "system", "content": system}] if system else []) +
                        [{"role": "user", "content": user}],
            "options": {"temperature": 0.3, "num_predict": max_tokens},
        }).encode()
        req = urllib.request.Request(self.url + "/api/chat", body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return (json.loads(r.read()).get("message") or {}).get("content", "").strip()
        except Exception as exc:
            log.info("Local model %s not answering (%s)", self.model, exc)
            self.failed_at = time.monotonic()
            raise

    def warm_up(self) -> None:
        """Load the model onto the graphics card in the background, so the first answer is quick."""
        if not self.usable:
            return

        def go():
            try:
                t0 = time.perf_counter()
                self._chat("", "Say OK.", 2, 120)
                log.info("Local model %s ready in %.1f s", self.model, time.perf_counter() - t0)
            except Exception:
                pass

        threading.Thread(target=go, name="local-warmup", daemon=True).start()

    def draft(self, system: str, prompt: str, timeout: float = 12.0) -> str:
        return self._chat(system, prompt, 220, timeout)

    def is_for_me(self, lines: list[tuple[str, str]]) -> bool:
        if not self.usable or not lines:
            return False
        text = "\n".join(f"{who}: {t}" for who, t in lines)
        try:
            answer = self._chat("", JUDGE.format(name=f" ({self.my_name})" if self.my_name else "", lines=text),
                                3, 2.0)
        except Exception:
            return False
        return answer.strip().upper().startswith("Y")


LocalJudge = LocalModel     # older name
