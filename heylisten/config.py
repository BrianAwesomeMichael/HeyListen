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
    mic_device: str = ""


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
class UiConfig:
    always_on_top: bool = True
    width: int = 760
    height: int = 460


@dataclass
class Config:
    data_dir: str = ""   # empty = the per-user app data folder (outside Dropbox/OneDrive)
    audio: AudioConfig = field(default_factory=AudioConfig)
    stt: SttConfig = field(default_factory=SttConfig)
    segmenter: SegmenterConfig = field(default_factory=SegmenterConfig)
    speakers: SpeakersConfig = field(default_factory=SpeakersConfig)
    ui: UiConfig = field(default_factory=UiConfig)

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
            target = getattr(cfg, section, None)
            if target is None or not isinstance(values, dict):
                log.warning("Unknown config section [%s] ignored", section)
                continue
            _apply(target, values, section)
    return cfg
