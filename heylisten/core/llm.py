"""Claude, for suggested replies and (optionally) definitions.

Only short redacted text is sent, and only when asked (hotkey, question to you,
or a word to define). Turn it all off with [cloud] enabled = false.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from ..config import CloudConfig

log = logging.getLogger(__name__)


def _has_credentials() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    # Profile from `ant auth login` (the SDK reads it automatically).
    dirs = [Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "anthropic"]
    if os.environ.get("APPDATA"):
        dirs.append(Path(os.environ["APPDATA"]) / "Anthropic")
    return any((d / "credentials").is_dir() and any((d / "credentials").iterdir()) for d in dirs)


class ClaudeError(RuntimeError):
    pass


class Claude:
    def __init__(self, cfg: CloudConfig):
        self.cfg = cfg
        self._client = None
        self._lock = threading.Lock()
        self._failed: str | None = None   # set after an auth failure so we stop trying

    def available(self) -> tuple[bool, str]:
        if not self.cfg.enabled:
            return False, "Cloud is off in config.toml"
        if self._failed:
            return False, self._failed
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return False, "The anthropic package is not installed"
        if not _has_credentials():
            return False, "Not signed in to Claude (Settings > Sign in to Claude)"
        return True, f"Claude ({self.cfg.model})"

    def _get(self):
        with self._lock:
            if self._client is None:
                import anthropic
                self._client = anthropic.Anthropic(timeout=30.0, max_retries=1)
            return self._client

    def complete(self, system: str, user: str, max_tokens: int = 2000, effort: str | None = None,
                 timeout: float | None = None, model: str | None = None) -> str:
        ok, why = self.available()
        if not ok:
            raise ClaudeError(why)
        import anthropic

        client = self._get()
        if timeout:
            client = client.with_options(timeout=timeout)
        model = model or self.cfg.model
        extra = {}
        if "haiku" not in model:
            # If a safety classifier declines, retry on a fallback model in the same call (not offered on Haiku).
            extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        try:
            response = client.beta.messages.create(
                model=model,
                max_tokens=max_tokens,   # includes thinking, which these models always do a little of
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": effort or self.cfg.effort},
                **extra,
            )
        except anthropic.AuthenticationError as exc:
            self._failed = "Claude didn't accept your sign-in. Sign in again in Settings."
            raise ClaudeError(self._failed) from exc
        except anthropic.PermissionDeniedError as exc:
            raise ClaudeError("This Claude account cannot use that model") from exc
        except anthropic.NotFoundError as exc:
            raise ClaudeError(f"Model {model} isn't available to this account") from exc
        except anthropic.RateLimitError as exc:
            raise ClaudeError("Claude is busy (rate limited); try again in a moment") from exc
        except anthropic.APIStatusError as exc:
            raise ClaudeError(f"Claude error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise ClaudeError("Could not reach Claude (network)") from exc

        if response.stop_reason == "refusal":
            raise ClaudeError("Claude declined this request")
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        if response.stop_reason == "max_tokens" and text:
            text += "\n\n_(cut off: reached the length limit)_"
        if not text:
            raise ClaudeError("Claude returned no text")
        return text
