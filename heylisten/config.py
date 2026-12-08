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
    record: bool = False      # keep each meeting's audio (for testing only); the window can turn it on per meeting


@dataclass
class SttConfig:
    model: str = "large-v3-turbo"
    cpu_model: str = "small"
    device: str = "auto"              # auto | cuda | cpu | mlx (Apple Silicon GPU)
    # Apple Silicon with mlx-whisper: finished lines with mlx_model, the words shown while someone is still
    # talking with the much faster mlx_live_model (empty = mlx_model for both). For the most accurate
    # lines (rare terms, accents) at about twice the delay: mlx-community/whisper-large-v3-turbo-q4.
    mlx_model: str = "mlx-community/whisper-small.en-mlx-q4"
    mlx_live_model: str = "mlx-community/whisper-base.en-mlx"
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
    call_match_threshold: float = 0.7   # call audio (compressed, one channel) makes voices sound more alike
    known_threshold: float = 0.6
    min_new_speaker_s: float = 1.2
    mic_is_me: str = "never"           # never: tell mic voices apart (conference room) | auto: on a call the mic is you | always


@dataclass
class NotesConfig:
    enabled: bool = True
    folder: str = ""        # empty = Dropbox\Meeting Notes (or Documents\Meeting Notes without Dropbox)
    title: str = ""         # empty = "Meeting HH-MM"
    import_screenshots: bool = True   # copy screenshots / screen recordings taken during the meeting into its notes
    screenshot_folders: list[str] = field(default_factory=list)   # more folders to look in (default: the system's own)


@dataclass
class TermsConfig:
    enabled: bool = True
    detect_rare_words: bool = True   # also flag uncommon words that are not in the glossary
    rare_zipf: float = 3.0           # word frequency (Zipf scale) below which a word counts as rare
    min_word_length: int = 5
    max_new_per_line: int = 3
    ollama_model: str = ""           # e.g. "qwen2.5:14b"; empty = do not use a local LLM
    ollama_url: str = "http://127.0.0.1:11434"
    web_lookup: bool = True          # Wikipedia as a last resort (sends only the word)


@dataclass
class CloudConfig:
    enabled: bool = True             # master switch for anything that leaves this PC
    model: str = "claude-opus-5-5"
    effort: str = "low"              # low keeps suggestions fast
    fast_model: str = ""             # model for the "you were asked" card; empty = the main model (Opus answered faster than Haiku in tests)
    local_only: bool = False         # use only the local model ([suggestions] local_model) for everything: no Claude, no cost
    api_key: str = ""                # optional; put it in config.local.toml only (Settings does this)


@dataclass
class CoachConfig:
    after_meeting: str = "auto"      # auto: review me when the meeting window closes | ask | off
    min_my_words: int = 40           # do not review a meeting where you barely spoke
    effort: str = "medium"           # the review is worth more thought than a live suggestion
    history: int = 3                 # how many past reviews' goals to hold you to


@dataclass
class SuggestConfig:
    enabled: bool = True
    my_name: str = ""                # your name as people say it; your own voice is never "asked"
    auto: str = "addressed"          # addressed | any_question | off
    context_s: float = 60.0
    min_gap_s: float = 20.0          # at most one automatic suggestion per this many seconds
    early: bool = True               # pop up as soon as your name is heard, before they finish talking
    local_model: str = ""            # optional Ollama model (e.g. "qwen3.5:9b") on this PC: quick first answer
    local_first: bool = True         # with a local model: show its quick answer first, then Claude's replaces it
    ideas: bool = True               # "You could say": questions, points and small talk while others talk
    ideas_cloud: bool = False        # without a local model, use Claude for ideas (redacted); off = local only
    quiet_s: float = 90.0            # you've been quiet this long: suggest a way in
    ideas_every_s: float = 120.0     # at most one automatic idea this often
    small_talk_minutes: float = 5.0  # small talk ideas in the first minutes of a meeting
    local_url: str = "http://127.0.0.1:11434"


@dataclass
class UiConfig:
    always_on_top: bool = True
    width: int = 1180
    height: int = 640
    show_terms: bool = True
    hide_setup: bool = False          # home window: the "Get set up" list was closed
    sidebar: bool = True              # home window: the to-dos / how you're doing side panel is open


@dataclass
class TodosConfig:
    default_days: int = 1             # a to-do with no deadline is due this many working days after the meeting
    skip_weekends: bool = True


@dataclass
class ClickUpConfig:
    enabled: bool = True
    workspace_id: str = ""            # empty = your first workspace
    space: str = "PROJECTS"           # where the jobs are: client folders holding one list per job ("ACM101 - ...")
    sync_minutes: float = 60.0        # refresh the job list this often
    add_my_todos: bool = True         # after a meeting, add your to-dos to ClickUp (your personal list)
    my_list: str = ""                 # your personal list (id or link): your tasks go here under client ▸ job
    archive_closed: bool = True       # a job closed in ClickUp: move its notes to Meeting Notes/_Archive (never deleted)


@dataclass
class CompanyConfig:
    name: str = "GoMeditech"
    domains: list[str] = field(default_factory=lambda: ["gomeditech.com"])   # "us": never a client
    about: str = ""   # what the company does, so terms get the right meaning; empty = design/3D/video studio for medtech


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
    coach: CoachConfig = field(default_factory=CoachConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    todos: TodosConfig = field(default_factory=TodosConfig)
    clickup: ClickUpConfig = field(default_factory=ClickUpConfig)
    meeting_types: dict[str, list[str]] = field(default_factory=dict)   # empty = built-in (Discovery, Kickoff, ...)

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
    if sys.platform == "darwin":   # Dropbox for macOS on File Provider: ~/Library/CloudStorage/Dropbox
        cloud = Path.home() / "Library" / "CloudStorage"
        try:
            found = sorted(cloud.glob("Dropbox*"))
        except OSError:
            found = []
        if found:
            return found[0]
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
            if section == "meeting_types":   # name = ["title", "keywords"]
                cfg.meeting_types = {k: [str(w) for w in v] for k, v in values.items() if isinstance(v, list)}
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
    if not os.environ.get("ANTHROPIC_API_KEY"):
        from .core.credentials import load_into_env
        load_into_env()                       # key saved by Settings > Sign in to Claude
    if cfg.cloud.api_key and not os.environ.get("ANTHROPIC_API_KEY"):
        os.environ["ANTHROPIC_API_KEY"] = cfg.cloud.api_key   # older setups kept it in the file
    return cfg


def local_config_path(path: Path | None = None) -> Path:
    return (path or PROJECT_ROOT / "config.toml").with_name("config.local.toml")


def _toml_value(v) -> str:
    import json

    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)   # TOML basic strings use the same escapes
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError(f"Cannot write {type(v).__name__} to TOML")


def dump_toml(data: dict, header: str = "") -> str:
    """Enough TOML for our settings: top-level keys, [tables] and [[arrays of tables]]."""
    out = [header.rstrip(), ""] if header else []
    for k, v in data.items():
        if not isinstance(v, dict) and not (isinstance(v, list) and v and isinstance(v[0], dict)):
            out.append(f"{k} = {_toml_value(v)}")
    for k, v in data.items():
        if isinstance(v, dict):
            out += ["", f"[{k}]"] + [f"{kk} = {_toml_value(vv)}" for kk, vv in v.items()]
    for k, v in data.items():
        if isinstance(v, list) and v and isinstance(v[0], dict):
            for item in v:
                out += ["", f"[[{k}]]"] + [f"{kk} = {_toml_value(vv)}" for kk, vv in item.items()]
    return "\n".join(out).strip() + "\n"


LOCAL_HEADER = """# Your private HeyListen settings (HeyListen > Settings writes this file).
# Not committed to git. It holds your calendar address and maybe a Claude key: keep it private."""


def save_local_settings(updates: dict[str, dict], path: Path | None = None) -> Path:
    """Merge {section: {key: value}} into config.local.toml, keeping everything else in it."""
    local = local_config_path(path)
    data: dict = {}
    if local.exists():
        with local.open("rb") as fh:
            data = tomllib.load(fh)
    for section, values in updates.items():
        table = data.setdefault(section, {})
        for k, v in values.items():
            table[k] = v
    tmp = local.with_suffix(".toml.tmp")
    tmp.write_text(dump_toml(data, LOCAL_HEADER), encoding="utf-8")
    tmp.replace(local)
    return local
