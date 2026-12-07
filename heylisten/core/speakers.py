"""Who is speaking: voice embeddings, per-session clustering, and a saved
voice book so named people are recognized in later meetings.

Embeddings come from a small ONNX speaker model (WeSpeaker ResNet34) run on
the CPU through sherpa-onnx. Voiceprints are stored only on this machine.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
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
RESORT_MIN_S = 2.0       # lines this long are reliable enough to sort voices by
RESORT_EVERY = 4         # re-sort a channel's voices after this many new reliable lines
RESORT_WINDOW = 150      # ...looking at this many recent reliable lines
SPLIT_FLOOR = 0.25       # how clearly a group must hold two voices before it is split
SAME_VOICE = 0.92        # two groups whose average voices are this alike are one person
MIN_VOICE_LINES = 3      # a new voice from re-sorting needs this many reliable lines


def _agglomerate(E: np.ndarray) -> list[np.ndarray]:
    """Average-linkage clustering on cosine similarity: the labels after each merge."""
    n = len(E)
    S = (E @ E.T).astype(np.float64)
    np.fill_diagonal(S, -9)
    size = np.ones(n)
    alive = np.ones(n, bool)
    lab = np.arange(n)
    out = []
    while alive.sum() > 1:
        M = np.where(alive[:, None] & alive[None], S, -9)
        i, j = np.unravel_index(int(np.argmax(M)), M.shape)
        S[i] = S[:, i] = (size[i] * S[i] + size[j] * S[j]) / (size[i] + size[j])
        S[i, i] = -9
        size[i] += size[j]
        alive[j] = False
        lab[lab == j] = i
        out.append(lab.copy())
    return out


def _silhouette(D: np.ndarray, lab: np.ndarray) -> float:
    ks = np.unique(lab)
    if len(ks) < 2:
        return -1.0
    total = 0.0
    for i in range(len(lab)):
        own = lab == lab[i]
        if own.sum() < 2:
            continue
        a = D[i, own].sum() / (own.sum() - 1)
        b = min(D[i, lab == k].mean() for k in ks if k != lab[i])
        total += (b - a) / max(a, b, 1e-9)
    return total / len(lab)


def _best_split(E: np.ndarray, floor: float) -> np.ndarray | None:
    """The clearest way to cut this group into voices (labels), or None if it's one voice."""
    D = 1 - E @ E.T
    best, best_lab = floor, None
    for lab in _agglomerate(E):
        ks, sizes = np.unique(lab, return_counts=True)
        big = ks[sizes >= MIN_VOICE_LINES]
        if not 2 <= len(big) <= 8:
            continue
        lab = lab.copy()
        stray = ~np.isin(lab, big)          # a few odd lines: give them to the closest real group
        if stray.any():
            cents = np.stack([_unit(E[lab == k].sum(0)) for k in big])
            lab[stray] = big[np.argmax(E[stray] @ cents.T, axis=1)]
        sc = _silhouette(D, lab)
        if sc > best:
            best, best_lab = sc, lab
    return best_lab


def sort_voices(E: np.ndarray, floor: float = SPLIT_FLOOR, same: float = SAME_VOICE) -> list[np.ndarray]:
    """Group voiceprints (unit rows) by person: keep splitting while a group clearly holds two voices,
    then join groups that sound the same. Returns index arrays, one per person."""
    def split(idx: np.ndarray, depth: int) -> list[np.ndarray]:
        if len(idx) < 2 * MIN_VOICE_LINES or depth > 5:
            return [idx]
        lab = _best_split(E[idx], floor)
        if lab is None:
            return [idx]
        return [g for k in np.unique(lab) for g in split(idx[lab == k], depth + 1)]

    groups = split(np.arange(len(E)), 0)
    merged = True
    while merged and len(groups) > 1:
        merged = False
        cents = [_unit(E[g].sum(0)) for g in groups]
        best = max(((float(cents[i] @ cents[j]), i, j) for i in range(len(groups))
                    for j in range(i + 1, len(groups))), default=(0, 0, 0))
        if best[0] >= same:
            _, i, j = best
            groups[i] = np.concatenate([groups[i], groups[j]])
            del groups[j]
            merged = True
    return groups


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

    def pop_last(self, name: str, n: int) -> None:
        """Take back the last n voiceprints saved for name (they were someone else)."""
        embs = self.people.get(name)
        if not embs or n <= 0:
            return
        del embs[-n:]
        if not embs:
            del self.people[name]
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
    saved_as: str = ""               # name its voiceprints were saved under this meeting
    saved_n: int = 0                 # how many

    @property
    def centroid(self) -> np.ndarray:
        return _unit(self.sum)

    @property
    def label(self) -> str:
        return f"Speaker {self.id}"

    def update_event(self) -> SpeakerUpdate:
        return SpeakerUpdate(self.id, self.label, self.name, self.status, self.source)


def same_person(a: str, b: str) -> bool:
    """A spelling fix (Jamie -> Jaymi, Jon -> John Smith) rather than a different person."""
    import difflib

    fa, fb = a.split()[0].lower(), b.split()[0].lower()
    return fa == fb or difflib.SequenceMatcher(None, fa, fb).ratio() >= 0.6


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
        self.lines: dict[int, tuple[np.ndarray, str, int]] = {}   # caption id -> (voiceprint, channel, speaker)
        self.secs: dict[int, float] = {}         # caption id -> seconds of audio
        self.pinned: set[int] = set()            # lines you moved yourself: re-sorting leaves them alone
        self.moves: list[tuple[int, int]] = []   # (caption id, new speaker) waiting to be shown
        self._new_reliable: dict[str, int] = {}
        self._resorted: set[str] = set()         # channels whose voices have been re-sorted at least once
        self._resorting: set[str] = set()
        self.background = False                  # the engine re-sorts in the background (captions never wait)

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

    def identify(self, audio: np.ndarray, commit: bool, source: str = "", line_id: int | None = None) -> int | None:
        sid = self._identify(audio, commit, source, line_id)
        return sid

    def _identify(self, audio: np.ndarray, commit: bool, source: str, line_id: int | None) -> int | None:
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
            sid = self._match(emb, commit, source, secs, need, len(audio))
            if commit and line_id is not None and sid is not None:
                self.lines[line_id] = (emb, source, sid)     # so a line can be moved to someone else later
                self.secs[line_id] = secs
                if secs >= RESORT_MIN_S:
                    n = self._new_reliable[source] = self._new_reliable.get(source, 0) + 1
                    if n >= RESORT_EVERY and source not in self._resorting:
                        self._new_reliable[source] = 0
                        self._resorting.add(source)
                        if self.background:
                            threading.Thread(target=self._resort_bg, args=(source,), name="voices-resort",
                                             daemon=True).start()
                        else:
                            self._resort_bg(source)
                            sid = self.lines[line_id][2]
            return sid

    def _resort_bg(self, channel: str) -> None:
        try:
            self.resort(channel)
        except Exception:
            log.exception("Re-sorting voices failed")
        finally:
            self._resorting.discard(channel)

    def take_moves(self) -> list[tuple[int, int]]:
        """Lines whose speaker changed since last asked (re-sorting): the engine relabels them."""
        with self._lock:
            out, self.moves = self.moves, []
            return out

    def resort(self, channel: str) -> int:
        """Look at all of this channel's recent lines together and sort them by voice again.

        Deciding line by line, one voice can slowly swallow everyone on a call (compressed call
        audio makes people sound alike). Grouping all lines at once separates them much better.
        Names stay with the group holding most of that person's lines; lines you moved stay put.
        Returns how many lines moved."""
        with self._lock:
            ids = [lid for lid, (_, c, _) in self.lines.items()
                   if c == channel and self.secs.get(lid, 0) >= RESORT_MIN_S][-RESORT_WINDOW:]
            if len(ids) < 2 * MIN_VOICE_LINES:
                return 0
            E = np.stack([self.lines[l][0] for l in ids])
        found = sort_voices(E)          # the slow part, without holding up identify()
        with self._lock:
            groups = [[ids[i] for i in g if ids[i] in self.lines] for g in found]
            groups = [g for g in groups if g]
            # Which speaker each group is: the one that already has most of its lines (yours count most).
            first_line: dict[int, int] = {}          # each voice's earliest line: breaks ties, so ids stay put
            for l, (_, c, s) in self.lines.items():
                sp = self.root(s)
                if c == channel and sp is not None and sp.id not in first_line:
                    first_line[sp.id] = l
            pairs = []
            for gi, g in enumerate(groups):
                votes: dict[int, float] = {}
                for l in g:
                    sp = self.root(self.lines[l][2])
                    if sp is not None and sp.source != "mic-you":
                        votes[sp.id] = (votes.get(sp.id, 0) + (5 if l in self.pinned else 1)
                                        + (0.5 if first_line.get(sp.id) == l else 0))
                pairs += [(v, gi, sid) for sid, v in votes.items()]
            owner: dict[int, SessionSpeaker] = {}
            used: set[int] = set()
            for v, gi, sid in sorted(pairs, reverse=True):
                if gi not in owner and sid not in used:
                    owner[gi] = self.speakers[sid]
                    used.add(sid)
            for gi, g in enumerate(groups):
                if gi in owner:
                    continue
                if len(g) >= MIN_VOICE_LINES and sum(self.secs[l] for l in g) >= 8:
                    sp = SessionSpeaker(id=len(self.speakers) + 1, sum=np.sum([self.lines[l][0] for l in g], axis=0),
                                        count=min(len(g), MAX_CENTROID_COUNT), channel=channel)
                    self.speakers[sp.id] = sp
                    owner[gi] = sp
                    log.info("Re-sorting found a new voice on %s: %s (%d lines)", channel, sp.label, len(g))
                    if not self._check_voicebook(sp):
                        self.publish(sp.update_event())
            kept = [gi for gi in owner]
            if not kept:
                return 0
            cents = {gi: _unit(np.sum([self.lines[l][0] for l in groups[gi]], axis=0)) for gi in kept}
            target: dict[int, SessionSpeaker] = {}
            for gi, g in enumerate(groups):
                to = gi if gi in owner else max(kept, key=lambda k: float(cents[k] @ _unit(
                    np.sum([self.lines[l][0] for l in g], axis=0))))
                for l in g:
                    target[l] = owner[to]
            # Short lines in the same stretch go to the closest voice, if clearly closer.
            first = min(ids)
            for l, (e, c, s) in self.lines.items():
                if c == channel and l >= first and l not in target:
                    cur = self.root(s)
                    best = max(kept, key=lambda k: float(cents[k] @ e))
                    cur_sim = float(cur.centroid @ e) if cur is not None and cur.count else -1
                    if owner[best] is not cur and float(cents[best] @ e) > cur_sim + 0.03:
                        target[l] = owner[best]
            # Teach each voice its own lines only.
            for gi, sp in owner.items():
                embs = [self.lines[l][0] for l in groups[gi]]
                sp.sum, sp.count = np.sum(embs, axis=0), min(len(embs), MAX_CENTROID_COUNT)
            before = {l: self.root(self.lines[l][2]) for l in target}
            moved = 0
            for l, sp in target.items():
                e, c, s = self.lines[l]
                cur = self.root(s)
                if l in self.pinned or cur is sp:
                    continue
                if cur is not None and (cur.source == "you" and cur.status == "named" or
                                        cur.status == sp.status == "named" and cur.name != sp.name):
                    continue        # a named person's lines don't move to someone else with another name
                self.lines[l] = (e, c, sp.id)
                self.moves.append((l, sp.id))
                moved += 1
            # A voice left with no lines was the same person as the one that took them.
            winners = {sp.id for sp in owner.values()}
            losers = {sp.id for sp in before.values() if sp is not None and sp.id not in winners
                      and sp.source != "mic-you" and sp.merged_into is None}
            for old_id in sorted(losers):
                old = self.speakers[old_id]
                if old.merged_into is not None or any(self.root(s) is old for _, c, s in self.lines.values()
                                                      if c == channel):
                    continue
                took = Counter(target[l].id for l, b in before.items() if b is old)
                if took:
                    keep = self.speakers[took.most_common(1)[0][0]]
                    if old.source == "you" or (old.status == keep.status == "named" and old.name != keep.name):
                        continue
                    keep_sum, keep_count = keep.sum, keep.count
                    self.merge(old.id, keep.id, "re-sorted")
                    keep.sum, keep.count = keep_sum, keep_count     # keep the clean voice
            self._resorted.add(channel)
            if moved:
                log.info("Re-sorted %d %s lines into %d voices: %d lines moved", len(ids), channel, len(groups), moved)
            return moved

    def _match(self, emb, commit: bool, source: str, secs: float, need: float, n_samples: int) -> int | None:
        audio_len = n_samples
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
            if not commit or not new_ok or audio_len < self.cfg.min_new_speaker_s * SR:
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
        if sp.channel in self._resorted:
            need = SAME_VOICE      # re-sorting has told these voices apart: only merge clear twins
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
        # Call audio makes voices sound alike: a saved voice needs a clearer match there.
        need = max(self.cfg.known_threshold, self.threshold(sp.channel)) + (0.1 if sp.channel == "system" else 0)
        if name and sim >= need:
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
            if source == "you" and sp.status == "named" and sp.name and name and name != sp.name \
                    and self.cfg.remember_voices and sp.source != "mic-you":
                if same_person(sp.name, name):
                    self.voicebook.rename(sp.name, name)      # a spelling fix: Jamie -> Jaymi
                    sp.saved_as = name if sp.saved_as == sp.name else sp.saved_as
                elif sp.saved_as == sp.name and sp.saved_n:
                    # A different person: only take back what this meeting saved under the wrong name.
                    self.voicebook.pop_last(sp.name, sp.saved_n)
                    sp.saved_as, sp.saved_n = "", 0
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
                self._save_voice(sp, name)
            self._announce(sp)

    def _save_voice(self, sp: SessionSpeaker, name: str) -> None:
        self.voicebook.add(name, sp.centroid)
        if sp.saved_as == name:
            sp.saved_n += 1
        else:
            sp.saved_as, sp.saved_n = name, 1

    # ---- "this line is someone else" ----------------------------------------------------------
    def split_line(self, line_id: int, name: str) -> list[tuple[int, int]]:
        """You said one line is someone else (Nolan, not Mike). That line starts (or joins) Nolan's
        voice, and the other lines of the old voice are sorted between the two by which they sound
        closer to. Returns (line id, new speaker id) for every line that moved."""
        name = (name or "").strip()
        with self._lock:
            rec = self.lines.get(line_id)
            if rec is None or not name:
                return []
            emb, ch, sid = rec
            old = self.root(sid)
            if old is None:
                return []
            if old.name == name and old.status == "named":
                return []
            if old.status != "named" and not any(o.name == name and o.status == "named"
                                                 for o in self._candidates(ch)):
                # An unnamed voice (re-sorting already grouped it): it's all this person. Name it.
                self.pinned.add(line_id)
                self.set_name(old.id, name, "named", "you")
                return []
            target = next((o for o in self._candidates(ch) if o.name == name and o.status == "named"), None)
            if target is None:
                target = SessionSpeaker(id=len(self.speakers) + 1, sum=emb.copy(), channel=ch, name=name,
                                        status="named", source="you")
                self.speakers[target.id] = target
            members = [lid for lid, (_, c, s) in self.lines.items() if c == ch and self.root(s) is old]
            others = [lid for lid in members if lid != line_id]
            t_seed = [line_id] + [lid for lid, (_, c, s) in self.lines.items() if self.root(s) is target]
            to_t = set(t_seed)
            for _ in range(3):      # two-means, seeded with the line you picked
                ct = _unit(sum(self.lines[l][0] for l in to_t))
                keep = [l for l in others if l not in to_t] or [line_id]
                co = _unit(sum(self.lines[l][0] for l in keep)) if keep != [line_id] else old.centroid
                to_t = set(t_seed) | {l for l in others if float(self.lines[l][0] @ ct) > float(self.lines[l][0] @ co) + 0.02}
            moved = []
            self.pinned.add(line_id)
            for lid in to_t:
                e, c, s = self.lines[lid]
                if self.root(s) is not target:
                    self.lines[lid] = (e, c, target.id)
                    moved.append((lid, target.id))
                self.pinned.add(lid)
            rest = [self.lines[l][0] for l in members if l not in to_t]
            if rest:
                old.sum, old.count = np.sum(rest, axis=0), min(len(rest), MAX_CENTROID_COUNT)
            tm = [self.lines[l][0] for l in to_t]
            target.sum, target.count = np.sum(tm, axis=0), min(len(tm), MAX_CENTROID_COUNT)
            log.info("Line %s is %s: moved %d of %d lines from %s", line_id, name, len(moved), len(members), old.label)
            if self.cfg.remember_voices:
                self._save_voice(target, name)
            self._announce(target)
            return moved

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
                    self._save_voice(sp, sp.name)
