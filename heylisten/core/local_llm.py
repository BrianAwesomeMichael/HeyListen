"""Optional local model (Ollama) that decides, on this PC, whether an unclear line
is asking you something ("what do you think?" with no name in it). Nothing leaves
this PC. Off unless [suggestions] local_model is set; must answer within ~1.5 s."""

from __future__ import annotations

import json
import logging
import urllib.request

log = logging.getLogger(__name__)

PROMPT = """You watch a live work meeting transcript. The user is "Me"{name}.
Is the LAST line asking Me (not someone else, not everyone in general) to answer or do something?
Answer only YES or NO.

{lines}"""


class LocalJudge:
    def __init__(self, model: str, url: str, my_name: str = "", timeout: float = 1.5):
        self.model, self.url, self.my_name, self.timeout = model, url.rstrip("/"), my_name, timeout
        self.failed = False

    def is_for_me(self, lines: list[tuple[str, str]]) -> bool:
        if self.failed or not lines:
            return False
        text = "\n".join(f"{who}: {t}" for who, t in lines)
        prompt = PROMPT.format(name=f" ({self.my_name})" if self.my_name else "", lines=text)
        body = json.dumps({"model": self.model, "prompt": prompt, "stream": False,
                           "options": {"temperature": 0, "num_predict": 3}}).encode()
        req = urllib.request.Request(self.url + "/api/generate", body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                answer = json.loads(r.read()).get("response", "")
        except Exception as exc:
            log.info("Local model not answering (%s); skipping it for this meeting", exc)
            self.failed = True
            return False
        return answer.strip().upper().startswith("Y")
