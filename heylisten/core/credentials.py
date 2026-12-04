"""The Claude API key (and the ClickUp token), kept in the system's password store (Windows Credential
Manager, macOS Keychain) instead of a settings file that Dropbox would sync."""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

SERVICE = "HeyListen"
ACCOUNT = "anthropic_api_key"
KEYS_URL = "https://platform.claude.com/settings/keys"


def _keyring():
    try:
        import keyring
        return keyring
    except ImportError:
        return None


CLICKUP = "clickup_token"
CLICKUP_TOKEN_URL = "https://app.clickup.com/settings/apps"


def get_secret(account: str) -> str:
    kr = _keyring()
    if kr is None:
        return ""
    try:
        return kr.get_password(SERVICE, account) or ""
    except Exception as exc:
        log.warning("Could not read the saved %s: %s", account, exc)
        return ""


def set_secret(account: str, value: str) -> bool:
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.set_password(SERVICE, account, value)
        return True
    except Exception as exc:
        log.warning("Could not save the %s: %s", account, exc)
        return False


def delete_secret(account: str) -> None:
    kr = _keyring()
    if kr is not None:
        try:
            kr.delete_password(SERVICE, account)
        except Exception:
            pass


def get_key() -> str:
    kr = _keyring()
    if kr is None:
        return ""
    try:
        return kr.get_password(SERVICE, ACCOUNT) or ""
    except Exception as exc:
        log.warning("Could not read the saved Claude key: %s", exc)
        return ""


def set_key(key: str) -> bool:
    """Save the key and use it now. False if there is no password store."""
    kr = _keyring()
    os.environ["ANTHROPIC_API_KEY"] = key
    if kr is None:
        return False
    try:
        kr.set_password(SERVICE, ACCOUNT, key)
        return True
    except Exception as exc:
        log.warning("Could not save the Claude key: %s", exc)
        return False


def delete_key() -> None:
    saved = get_key()
    if saved and os.environ.get("ANTHROPIC_API_KEY") == saved:
        os.environ.pop("ANTHROPIC_API_KEY", None)
    kr = _keyring()
    if kr is not None:
        try:
            kr.delete_password(SERVICE, ACCOUNT)
        except Exception:
            pass


def load_into_env() -> None:
    """At startup: make the saved key visible to the Anthropic SDK."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        key = get_key()
        if key:
            os.environ["ANTHROPIC_API_KEY"] = key


def mask(key: str) -> str:
    return f"{key[:10]}…{key[-4:]}" if len(key) > 16 else "…"


def check_key(key: str) -> tuple[bool, str]:
    """Ask the API whether the key works (listing models is free)."""
    try:
        import anthropic
    except ImportError:
        return False, "The anthropic package is not installed."
    try:
        client = anthropic.Anthropic(api_key=key, timeout=15.0, max_retries=0)
        next(iter(client.models.list(limit=1)), None)
        return True, "Connected to Claude."
    except anthropic.AuthenticationError:
        return False, "Claude didn't accept that key. Copy it again (it starts with sk-ant-)."
    except anthropic.PermissionDeniedError:
        return False, "That key works but isn't allowed to use the API. Check the key's workspace in the Console."
    except anthropic.APIConnectionError:
        return False, "Couldn't reach Claude. Check your internet connection."
    except Exception as exc:
        from .errors import report
        return False, report(log, exc, context="Claude key check")
