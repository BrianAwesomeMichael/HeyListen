"""Who is speaking: voice embeddings, per-session clustering, and a saved
voice book so named people are recognized in later meetings.

Embeddings come from a small ONNX speaker model (WeSpeaker ResNet34) run on
the CPU through sherpa-onnx. Voiceprints are stored only on this machine.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from ..config import SpeakersConfig
from .events import SpeakerUpdate

log = logging.getLogger(__name__)

SR = 16_000
MODEL_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/{name}.onnx"
MIN_MATCH_S = 0.8        # shorter audio is not identified at all
MAX_CENTROID_COUNT = 40  # keeps the session voice adapting slowly
MAX_SAVED_PER_PERSON = 20
# A voiceprint from 1-2 s of speech is noisy: on a two-person call it made nine
# "people" out of one. Only longer lines may start a new voice; a short line that
# matches nobody well goes to the closest voice if it is roughly similar.
NEW_VOICE_S = 2.5
NEW_VOICE_MARGIN = 0.05  # a new voice also needs to be clearly below the threshold
LOOSE_MATCH = 0.2        # short lines: accept the closest voice down to threshold - this
MERGE_MARGIN = 0.10      # two voices this far above the threshold are one person: merge them


def _unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


class Embedder:
    def __init__(self, model_name: str, models_dir: Path):
        import sherpa_onnx

        path = models_dir / f"{model_name}.onnx"
        if not path.exists():
            models_dir.mkdir(parents=True, exist_ok=True)
            url = MODEL_URL.format(name=model_name)
            log.info("Downloading speaker model %s", url)
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(path)
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=2, provider="cpu")
        self._ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        self._lock = threading.Lock()

    def embed(self, audio: np.ndarray) -> np.ndarray:
        with self._lock:
            s = self._ex.create_stream()
            s.accept_waveform(SR, audio)
            s.input_finished()
            return _unit(np.asarray(self._ex.compute(s), dtype=np.float32))


class VoiceBook:
    """Named voiceprints saved between meetings (voices.json)."""

    def __init__(self, path: Path):
        self.path = path
        self.people: dict[str, list[np.ndarray]] = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            for name, person in data.get("people", {}).items():
                self.people[name] = [np.asarray(e, np.float32) for e in person.get("embeddings", [])]

    def names(self) -> list[str]:
        return sorted(self.people)

    def match(self, emb: np.ndarray) -> tuple[str | None, float]:
        best, best_sim = None, -1.0
        for name, embs in self.people.items():
            if embs:
                sim = float(_unit(np.mean(embs, axis=0)) @ emb)
                if sim > best_sim:
                    best, best_sim = name, sim
        return best, best_sim

    def add(self, name: str, emb: np.ndarray) -> None:
        embs = self.people.setdefault(name, [])
        embs.append(_unit(emb))
        del embs[:-MAX_SAVED_PER_PERSON]
        self.save()

    def rename(self, old: str, new: str) -> None:
        """Fix a name's spelling ("Jamie" -> "Jaymi"), keeping its voiceprints."""
        if old in self.people and old != new:
            self.people.setdefault(new, []).extend(self.people.pop(old))
            del self.people[new][:-MAX_SAVED_PER_PERSON]
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"people": {n: {"embeddings": [[round(float(x), 5) for x in e] for e in embs],
                                "updated": time.strftime("%Y-%m-%d")}
                           for n, embs in self.people.items()}}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(self.path)


@dataclass
class SessionSpeaker:
    id: int
    sum: np.ndarray        # sum of unit embeddings
    count: int = 1
    name: str | None = None
    status: str = "unknown"   # unknown | tentative | named
    source: str = ""          # voice | intro | answered | you | mic-you
    voice_checks: int = 0
    channel: str = ""         # audio source this voice was heard on: mic | system
    merged_into: int | None = None   # turned out to be the same person as this speaker

    @property
    def centroid(self) -> np.ndarray:
        return _unit(self.sum)

    @property
    def label(self) -> str:
        return f"Speaker {self.id}"

    def update_event(self) -> SpeakerUpdate:
        return SpeakerUpdate(self.id, self.label, self.name, self.status, self.source)


class SpeakerTracker:
    def __init__(self, cfg: SpeakersConfig, embedder: Embedder, voicebook: VoiceBook,
                 publish: Callable[[SpeakerUpdate], None]):
        self.cfg = cfg
        self.embedder = embedder
        self.voicebook = voicebook
        self.publish = publish
        self.speakers: dict[int, SessionSpeaker] = {}
        self._lock = threading.RLock()
        self.resolve: Callable[[str], str] = lambda name: name   # engine: heard/saved name -> attendee full name

    # ---- identification ---------------------------------------------------
    def threshold(self, source: str) -> float:
        return self.cfg.call_match_threshold if source == "system" else self.cfg.match_threshold

    def root(self, sid: int | None) -> SessionSpeaker | None:
        """The speaker a (possibly merged) id now belongs to."""
        sp = self.speakers.get(sid) if sid is not None else None
        while sp is not None and sp.merged_into is not None:
            sp = self.speakers.get(sp.merged_into)
        return sp

    def _event(self, sp: SessionSpeaker, as_id: int | None = None) -> SpeakerUpdate:
        ev = sp.update_event()
        return ev if as_id is None else SpeakerUpdate(as_id, ev.label, ev.name, ev.status, ev.source)

    def _announce(self, sp: SessionSpeaker) -> None:
        """Publish a speaker's name, and the same for every voice merged into it (so
        their earlier lines are relabelled too)."""
        self.publish(self._event(sp))
        for o in self.speakers.values():
            if o is not sp and self.root(o.id) is sp:
                self.publish(self._event(sp, o.id))

    def me_speaker(self, name: str) -> int:
        """The fixed speaker for your own mic on a call (no voice matching needed)."""
        with self._lock:
            for sp in self.speakers.values():
                if sp.source == "mic-you":
                    if sp.name != name:
                        sp.name = name
                        self.publish(sp.update_event())
                    return sp.id
            sp = SessionSpeaker(id=len(self.speakers) + 1, sum=np.zeros(1, np.float32), name=name,
                                status="named", source="mic-you", channel="mic")
            self.speakers[sp.id] = sp
            self.publish(sp.update_event())
            return sp.id

    def _candidates(self, source: str) -> list[SessionSpeaker]:
        return [sp for sp in self.speakers.values()
                if sp.source != "mic-you" and sp.merged_into is None
                and not (source and sp.channel and sp.channel != source)]

    def identify(self, audio: np.ndarray, commit: bool, source: str = "") -> int | None:
        """Speaker id for this audio. commit=True (finished lines) may create a
        new speaker and teaches the session voice; partial lines only peek.

        Voices are only compared within one source: the same person sounds very
        different through the call (compressed) than through the room mic, and
        that difference used to outweigh the difference between people."""
        if len(audio) < MIN_MATCH_S * SR:
            return None
        emb = self.embedder.embed(audio if commit else audio[-4 * SR:])
        need = self.threshold(source)
        secs = len(audio) / SR
        with self._lock:
            best, best_sim = None, -1.0
            for sp in self._candidates(source):
                sim = float(sp.centroid @ emb)
                if sim > best_sim:
                    best, best_sim = sp, sim
            if commit:
                log.info("Voice [%s] %.1fs: best %s sim %.2f (need %.2f)", source or "?", secs,
                         best.label if best else "-", best_sim, need)

            if best is not None and best_sim >= need:
                # Only clear matches teach the voice, so one voice cannot slowly
                # turn into an average of everyone and then match them all.
                if commit and best_sim >= min(need + 0.08, 0.85):
                    if best.count < MAX_CENTROID_COUNT:
                        best.sum += emb
                        best.count += 1
                    else:
                        best.sum = best.sum * (1 - 1 / best.count) + emb
                    self._merge_similar(best)
                    best = self.root(best.id)
                if commit:
                    self._check_voicebook(best)
                return best.id
            new_ok = best is None or (secs >= max(NEW_VOICE_S, self.cfg.min_new_speaker_s)
                                      and best_sim < need - NEW_VOICE_MARGIN)
            if best is not None and not new_ok and best_sim >= need - LOOSE_MATCH:
                return best.id          # short or borderline: probably the closest voice; don't learn from it
            if not commit or not new_ok or secs < self.cfg.min_new_speaker_s:
                return None
            sp = SessionSpeaker(id=len(self.speakers) + 1, sum=emb.copy(), channel=source)
            self.speakers[sp.id] = sp
            if not self._check_voicebook(sp):
                self.publish(sp.update_event())
            return sp.id

    # ---- merging ------------------------------------------------------------------
    def _merge_similar(self, sp: SessionSpeaker) -> None:
        """A voice that has settled may turn out to be someone we already have."""
        if sp.count < 2:
            return
        need = min(self.threshold(sp.channel) + MERGE_MARGIN, 0.9)
        for o in self._candidates(sp.channel):
            if o is sp or o.count < 2:
                continue
            if sp.name and o.name and sp.status == o.status == "named" and sp.name != o.name:
                continue        # two people the user (or an intro) named differently
            sim = float(o.centroid @ sp.centroid)
            if sim >= need:
                keep, drop = (o, sp) if o.id < sp.id else (sp, o)
                self.merge(drop.id, keep.id, f"sim {sim:.2f}")
                return

    def merge(self, drop_id: int, keep_id: int, why: str = "") -> None:
        with self._lock:
            drop, keep = self.root(drop_id), self.root(keep_id)
            if drop is None or keep is None or drop is keep:
                return
            log.info("Merged %s into %s (%s)", drop.label, keep.label, why)
            keep.sum = keep.sum + drop.sum
            keep.count = min(keep.count + drop.count, MAX_CENTROID_COUNT)
            if keep.status != "named" and drop.status in ("named", "tentative"):
                keep.name, keep.status, keep.source = drop.name, drop.status, drop.source
            drop.merged_into = keep.id
            self._announce(keep)

    # ---- voice book -----------------------------------------------------------------
    def _check_voicebook(self, sp: SessionSpeaker) -> bool:
        """Recognize a saved voice. Checked for the first few lines of a speaker,
        while the session voice is still settling."""
        if sp.status == "named" or sp.voice_checks >= 5 or not self.voicebook.people:
            return False
        sp.voice_checks += 1
        name, sim = self.voicebook.match(sp.centroid)
        taken = next((o for o in self.speakers.values() if o.name == name and o.status == "named"
                      and o.merged_into is None and o is not sp), None)
        if name and sim >= max(self.cfg.known_threshold, self.threshold(sp.channel)):
            if taken is not None and taken.channel == sp.channel and taken.source != "mic-you":
                self.merge(sp.id, taken.id, f"both sound like saved voice {name}")
                return True
            if taken is not None:
                return False
            full = self.resolve(name)
            if full != name and self.cfg.remember_voices:
                # Saved as "Jamie", and today's invite has "Jaymi Lopez": same person, better name.
                log.info("Saved voice %r is attendee %r; renaming it", name, full)
                self.voicebook.rename(name, full)
                name = full
            log.info("%s recognized as %s (sim %.2f)", sp.label, name, sim)
            sp.name, sp.status, sp.source = name, "named", "voice"
            self._announce(sp)
            return True
        return False

    # ---- naming -------------------------------------------------------------
    def name_of(self, sid: int | None) -> str | None:
        sp = self.root(sid)
        return sp.name if sp and sp.status == "named" else None

    def set_name(self, sid: int, name: str | None, status: str = "named", source: str = "you") -> None:
        with self._lock:
            sp = self.root(sid)
            if sp is None:
                return
            name = (name or "").strip() or None
            if source == "you" and sp.status == "named" and sp.name and name and self.cfg.remember_voices \
                    and sp.source != "mic-you":
                # The user corrected a confirmed name: it is a spelling fix, not a new person.
                self.voicebook.rename(sp.name, name)
            if sp.source == "mic-you":     # your own mic: just a label, no voiceprint to save
                sp.name = name or "Me"
                self.publish(sp.update_event())
                return
            if name and status == "named":
                # Two voices given the same name in this meeting are one person.
                same = next((o for o in self._candidates(sp.channel)
                             if o is not sp and o.name == name and o.status == "named"), None)
                if same is not None:
                    keep, drop = (same, sp) if same.id < sp.id else (sp, same)
                    keep.name, keep.status, keep.source = name, "named", source
                    self.merge(drop.id, keep.id, f"both named {name}")
                    if self.cfg.remember_voices:
                        self.voicebook.add(name, keep.centroid)
                    return
            sp.name = name
            sp.status = status if name else "unknown"
            sp.source = source if name else ""
            if name and status == "named" and self.cfg.remember_voices:
                self.voicebook.add(name, sp.centroid)
            self._announce(sp)

    def apply_guess(self, sid: int, name: str, confirmed: bool) -> None:
        with self._lock:
            sp = self.root(sid)
            if sp is None or sp.status == "named":
                return  # a confirmed name (yours, an intro, or a known voice) always wins
            sid = sp.id
            if confirmed:
                self.set_name(sid, name, "named", "intro")
            elif any(o.name == name and o.status == "named" for o in self.speakers.values()):
                return  # that person is already someone else in this meeting
            elif sp.status == "tentative" and sp.name == name:
                self.set_name(sid, name, "named", "answered")  # second time: confirmed
            else:
                self.set_name(sid, name, "tentative", "answered")

    def known_names(self) -> list[str]:
        with self._lock:
            names = set(self.voicebook.names())
            names.update(sp.name for sp in self.speakers.values() if sp.name)
        return sorted(names)

    def finish_session(self) -> None:
        """Save the best voiceprint of everyone named in this meeting."""
        if not self.cfg.remember_voices:
            return
        with self._lock:
            for sp in self.speakers.values():
                if sp.status == "named" and sp.name and sp.count >= 3 and sp.merged_into is None \
                        and sp.source != "mic-you":
                    self.voicebook.add(sp.name, sp.centroid)
