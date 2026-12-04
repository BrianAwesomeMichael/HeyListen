"""Load config.toml (and optional config.local.toml) into typed settings."""

from __future__ import annotations

import logging
import os
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class AudioConfig:
    sources: list[str] = field(default_factory=lambda: ["mic", "system"])
    mic_device: str = ""
    system_device: str = ""
    drop_echo: bool = True


@dataclass
class SttConfig:
    model: str = "large-v3-turbo"
    cpu_model: str = "small"
    device: str = "auto"
    compute_type: str = "auto"
    language: str = ""
    beam_size: int = 1


@dataclass
class SegmenterConfig:
    live_partials: bool = True
    split_sentences: bool = True
    partial_interval_s: float = 0.5
    end_silence_s: float = 0.6
    max_utterance_s: float = 15.0


@dataclass
class SpeakersConfig:
    enabled: bool = True
    auto_name: bool = True
    remember_voices: bool = True
    model: str = "wespeaker_en_voxceleb_resnet34_LM"
    match_threshold: float = 0.6
    known_threshold: float = 0.6
    min_new_speaker_s: float = 1.2


@dataclass
class NotesConfig:
    enabled: bool = True
    folder: str = ""        # empty = Dropbox\Meeting Notes (or Documents\Meeting Notes without Dropbox)
    title: str = ""         # empty = "Meeting HH-MM"


@dataclass
class TermsConfig:
    enabled: bool = True
    detect_rare_words: bool = True   # also flag uncommon words that are not in the glossary
    rare_zipf: float = 3.0           # word frequency (Zipf scale) below which a word counts as rare
    min_word_length: int = 5
    max_new_per_line: int = 3
    ollama_model: str = ""           # e.g. "qwen2.5:14b"; empty = do not use a local LLM
    ollama_url: str = "http://localhost:11434"
    web_lookup: bool = True          # Wikipedia as a last resort (sends only the word)


@dataclass
class CloudConfig:
    enabled: bool = True             # master switch for anything that leaves this PC
    model: str = "claude-opus-5-5"
    effort: str = "low"              # low keeps suggestions fast


@dataclass
class SuggestConfig:
    enabled: bool = True
    my_name: str = ""                # your name as people say it; your own voice is never "asked"
    auto: str = "addressed"          # addressed | any_question | off
    context_s: float = 60.0
    min_gap_s: float = 20.0          # at most one automatic suggestion per this many seconds


@dataclass
class UiConfig:
    always_on_top: bool = True
    width: int = 1180
    height: int = 640
    show_terms: bool = True


@dataclass
class CompanyConfig:
    name: str = "GoMeditech"
    domains: list[str] = field(default_factory=lambda: ["gomeditech.com"])   # "us": never a client


@dataclass
class ClientConfig:
    name: str = ""
    domains: list[str] = field(default_factory=list)
    folder: str = ""            # empty = the name


@dataclass
class CalendarConfig:
    ics_url: str = ""           # Google Calendar "Secret address in iCal format" (put it in config.local.toml)
    google_credentials: str = ""  # path to a Google OAuth client JSON (Desktop app), instead of ics_url
    calendar_id: str = "primary"
    remind_minutes: list[int] = field(default_factory=lambda: [10, 5, 1])
    poll_minutes: float = 5.0
    auto_listen: bool = False   # start listening by itself when a meeting starts
    lookahead_hours: float = 18.0


@dataclass
class KnowledgeConfig:
    enabled: bool = True
    folder_name: str = "_Reference"   # inside the notes folder (all clients) and each client's folder
    max_chars: int = 3000             # most reference text sent with one suggestion


@dataclass
class Config:
    data_dir: str = ""   # empty = the per-user app data folder (outside Dropbox/OneDrive)
    company: CompanyConfig = field(default_factory=CompanyConfig)
    clients: list[ClientConfig] = field(default_factory=list)
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    knowledge: KnowledgeConfig = field(default_factory=KnowledgeConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    stt: SttConfig = field(default_factory=SttConfig)
    segmenter: SegmenterConfig = field(default_factory=SegmenterConfig)
    speakers: SpeakersConfig = field(default_factory=SpeakersConfig)
    notes: NotesConfig = field(default_factory=NotesConfig)
    terms: TermsConfig = field(default_factory=TermsConfig)
    cloud: CloudConfig = field(default_factory=CloudConfig)
    suggestions: SuggestConfig = field(default_factory=SuggestConfig)
    ui: UiConfig = field(default_factory=UiConfig)

    @property
    def notes_path(self) -> Path:
        """Root notes folder; each client gets a subfolder. Default: Dropbox if installed."""
        if self.notes.folder:
            return Path(os.path.expandvars(os.path.expanduser(self.notes.folder)))
        return (dropbox_folder() or documents_folder()) / "Meeting Notes"

    @property
    def data_path(self) -> Path:
        """Where private local data lives: voiceprints, glossary state, models."""
        if self.data_dir:
            return Path(os.path.expandvars(os.path.expanduser(self.data_dir)))
        if sys.platform == "win32":
            return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "HeyListen"
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "HeyListen"
        return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "heylisten"


def dropbox_folder() -> Path | None:
    """The Dropbox folder, from Dropbox's own info.json (personal, else business)."""
    import json

    candidates = [Path(os.environ.get("LOCALAPPDATA", "")) / "Dropbox" / "info.json",
                  Path(os.environ.get("APPDATA", "")) / "Dropbox" / "info.json",
                  Path.home() / ".dropbox" / "info.json"]
    for info in candidates:
        try:
            data = json.loads(info.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for kind in ("personal", "business"):
            path = data.get(kind, {}).get("path")
            if path and Path(path).exists():
                return Path(path)
    return None


def documents_folder() -> Path:
    """The real Documents folder (it may be redirected, e.g. to OneDrive)."""
    if sys.platform == "win32":
        try:
            import ctypes
            import uuid

            guid = uuid.UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}")  # FOLDERID_Documents
            buf = ctypes.c_wchar_p()
            gbytes = (ctypes.c_byte * 16).from_buffer_copy(guid.bytes_le)
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(gbytes), 0, None, ctypes.byref(buf)) == 0:
                path = Path(buf.value)
                ctypes.windll.ole32.CoTaskMemFree(buf)
                return path
        except Exception:
            pass
    return Path.home() / "Documents"


def _apply(section_obj: object, values: dict, section: str) -> None:
    known = {f.name for f in fields(section_obj)}
    for key, value in values.items():
        if key in known:
            setattr(section_obj, key, value)
        else:
            log.warning("Unknown setting [%s] %s ignored", section, key)


def load_config(path: Path | None = None) -> Config:
    """Read config.toml, then config.local.toml next to it if present."""
    cfg = Config()
    path = path or PROJECT_ROOT / "config.toml"
    for p in (path, path.with_name("config.local.toml")):
        if not p.exists():
            continue
        with p.open("rb") as fh:
            data = tomllib.load(fh)
        for section, values in data.items():
            if section == "data_dir":
                cfg.data_dir = values
                continue
            if section == "clients":   # [[clients]] tables
                cfg.clients = [ClientConfig(**{k: v for k, v in c.items() if k in ("name", "domains", "folder")})
                               for c in values if c.get("name")]
                continue
            target = getattr(cfg, section, None)
            if target is None or not isinstance(values, dict):
                log.warning("Unknown config section [%s] ignored", section)
                continue
            _apply(target, values, section)
    return cfg
