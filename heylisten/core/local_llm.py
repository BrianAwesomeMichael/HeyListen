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

from ..osnames import THIS_COMPUTER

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
        self.warming = False

    @property
    def usable(self) -> bool:
        return bool(self.model) and time.monotonic() - self.failed_at > 120   # retry a couple of minutes later

    def _chat(self, system: str, user: str, max_tokens: int, timeout: float, num_ctx: int = 0) -> str:
        options = {"temperature": 0.3, "num_predict": max_tokens}
        if num_ctx:
            options["num_ctx"] = num_ctx          # long prompts (a whole meeting): a bigger window
        body = json.dumps({
            "model": self.model, "stream": False, "think": False, "keep_alive": "30m",
            "messages": ([{"role": "system", "content": system}] if system else []) +
                        [{"role": "user", "content": user}],
            "options": options,
        }).encode()
        req = urllib.request.Request(self.url + "/api/chat", body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return (json.loads(r.read()).get("message") or {}).get("content", "").strip()
        except Exception as exc:
            if "timed out" in str(exc).lower() or isinstance(exc, TimeoutError):
                log.info("Local model %s slow: no answer in %.0f s (graphics card busy?)", self.model, timeout)
            else:
                log.info("Local model %s not answering (%s)", self.model, exc)
                self.failed_at = time.monotonic()      # Ollama not running: try again in a couple of minutes
            raise

    def warm_up(self) -> None:
        """Load the model onto the graphics card in the background, so the first answer is quick."""
        if not self.usable or self.warming:
            return
        self.warming = True

        def go():
            try:
                t0 = time.perf_counter()
                self._chat("", "Say OK.", 2, 120)
                log.info("Local model %s ready in %.1f s", self.model, time.perf_counter() - t0)
            except Exception:
                pass
            finally:
                self.warming = False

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

MAX_CTX = 32768


class LocalAsClaude:
    """[cloud] local_only: the local model stands in for Claude everywhere (wrap-up, review,
    replies, definitions). Same complete() / available() as Claude, so nothing else changes."""

    is_local = True

    def __init__(self, local: LocalModel):
        self.local = local
        self.cfg = None

    def available(self) -> tuple[bool, str]:
        if not self.local or not self.local.model:
            return False, "Local only is on, but no local model is set ([suggestions] local_model)"
        if not self.local.usable:
            return False, f"The local model ({self.local.model}) isn't answering: is Ollama running?"
        return True, f"On {THIS_COMPUTER} ({self.local.model})"

    def complete(self, system: str, user: str, max_tokens: int = 2000, effort: str | None = None,
                 timeout: float | None = None, model: str | None = None) -> str:
        ok, why = self.available()
        if not ok:
            raise RuntimeError(why)
        need = (len(system) + len(user)) // 3 + min(max_tokens, 4000) + 256     # ~3 characters a token
        num_ctx = 0 if need <= 4096 else min(MAX_CTX, 1 << (need - 1).bit_length())
        text = self.local._chat(system, user, min(max_tokens, 4000), timeout or 240, num_ctx)
        if not text:
            raise RuntimeError("The local model returned no text")
        return text
