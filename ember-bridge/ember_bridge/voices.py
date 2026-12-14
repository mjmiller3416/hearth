"""Who is speaking: each person's voice, learned once and kept on the home server only.

A person teaches Penelope their voice from Settings on a screen: they read a dozen short
sentences, then say her name about twenty times. Each recording reaches the bridge as a turn
with a `voice` field (docs/ember.md). Sentences become a voice fingerprint (a speaker
embedding, WeSpeaker ResNet34 run by sherpa-onnx on the CPU, about 20 ms each); the name clips
are only kept, as real-voice material for the puck's wake word model
(wake-word/README.md). Every spoken turn is then compared with the fingerprints, and a clear
match says who is talking, so a kid is answered as a kid without anyone touching the screen.

It is attribution, like the screen's "who's looking", never authentication: a voice can be
imitated or recorded. Nothing here goes to Hearth except who is set up and how many clips
each has (`summary()`); the recordings and fingerprints stay in `voices_dir`.

Layout of `voices_dir`:
    book.json                 {"version": 1, "model": ..., "members": {key: {...}}}
    <key>/sentence-<n>.wav    the sentences as recorded (16 kHz mono), kept so a better
    <key>/wake-<n>.wav        model can be enrolled again later without asking anyone
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import wave
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .log import EmberLogger

#: A person counts as set up once this many sentences have been learned.
READY_SENTENCES = 6
#: Caps, so a stuck screen can't fill the disk. Past these the oldest clip makes room.
MAX_SENTENCES = 30
MAX_WAKE_CLIPS = 60
#: A sentence shorter than this (seconds of audio) is refused: too little to learn from.
MIN_SENTENCE_SECONDS = 1.0
#: A name clip shorter than this is refused as an empty recording.
MIN_WAKE_SECONDS = 0.3
#: A turn shorter than this isn't compared at all: a fingerprint from less is a guess.
MIN_IDENTIFY_SECONDS = 0.6
#: Quieter than this (RMS, full scale 1.0) is no speech at all.
MIN_LOUDNESS = 0.003
#: The fingerprint model's rate. Screens record at it already.
RATE = 16_000

#: The fingerprint model: WeSpeaker ResNet34 (VoxCeleb, Apache-2.0) as published by sherpa-onnx.
#: `python -m ember_bridge voice-model` fetches it and refuses any other bytes.
MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
    "wespeaker_en_voxceleb_resnet34_LM.onnx"
)
MODEL_SHA256 = "ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b"

PURPOSES = ("sentence", "wake", "forget")
_KEY = re.compile(r"^[a-z0-9_-]{1,40}$")


class VoiceError(Exception):
    """A sample or a request the voice book can't take. The message is fit to show and say."""


@dataclass(frozen=True)
class VoiceMatch:
    """Who a recording sounds like, and how sure."""

    key: str
    #: Cosine similarity with that person's fingerprint (1.0 = identical).
    score: float
    #: How far ahead of the next person it is.
    margin: float


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_wav(data: bytes) -> "Any":
    """16-bit mono PCM WAV at 16 kHz → float32 samples in [-1, 1]. Raises VoiceError."""
    import numpy as np

    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
                raise VoiceError("Send the recording as 16-bit mono WAV.")
            if wav.getframerate() != RATE:
                raise VoiceError("Send the recording at 16 kHz.")
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError) as exc:
        raise VoiceError("That recording couldn't be read.") from exc
    return np.frombuffer(frames[: len(frames) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


def speech_seconds(samples: "Any") -> float:
    """Seconds of the recording louder than the room's quiet: a rough measure of speech."""
    import numpy as np

    frame = RATE // 50  # 20 ms
    usable = samples[: samples.size // frame * frame].reshape(-1, frame) if samples.size >= frame else samples.reshape(1, -1)
    if usable.size == 0:
        return 0.0
    loud = np.sqrt(np.mean(usable**2, axis=1))
    floor = max(float(np.percentile(loud, 10)) * 3.0, MIN_LOUDNESS)
    return float(np.count_nonzero(loud > floor)) * frame / RATE


class SherpaFingerprints:
    """The speaker embedding model, loaded once. `embed` is CPU work: call it off the event loop."""

    def __init__(self, model: Path, threads: int = 2) -> None:
        import sherpa_onnx  # an optional dependency: VoiceBook reports it missing instead of failing

        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=threads)
        if not config.validate():
            raise VoiceError(f"The voice model at {model} isn't usable.")
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)

    def embed(self, samples: "Any") -> "Any":
        """A unit-length fingerprint for `samples` (float32, 16 kHz)."""
        import numpy as np

        stream = self._extractor.create_stream()
        stream.accept_waveform(RATE, samples)
        stream.input_finished()
        vector = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        return vector / norm if norm > 0 else vector


def _usable(entry: dict[str, Any]) -> bool:
    """True when a person read from book.json has the shape the rest of this file relies on:
    fingerprints that are lists of numbers, all of one length, and counts that are numbers."""

    def number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    vectors = entry.get("embeddings") or []
    if not isinstance(vectors, list) or not all(isinstance(v, list) and v and all(number(x) for x in v) for v in vectors):
        return False
    if len({len(v) for v in vectors}) > 1:
        return False
    return all(number(entry.get(name) or 0) for name in ("wake", "next"))


class VoiceBook:
    """Everyone's voice fingerprint, their kept clips, and matching a recording against them."""

    def __init__(
        self,
        folder: Path,
        model: Path,
        log: EmberLogger,
        *,
        threshold: float = 0.50,
        margin: float = 0.15,
        fingerprints: Callable[[], Any] | None = None,
    ) -> None:
        self.folder = Path(folder).expanduser()
        self.model = Path(model).expanduser()
        self.log = log
        #: The least similarity that names a person. 0.55 until 2026-12-14: Ollie's "who am I?"
        #: scored 0.549 with a 0.17 lead, and the family's turns between 0.50 and 0.55 with a
        #: lead over 0.15 were all said by the person named. Short or unsure turns can still be
        #: named with the camera's help (turn.decide_speaker).
        self.threshold = threshold
        #: How far the best match must be ahead of the next person's.
        self.margin = margin
        #: Makes the model (tests hand in a fake). None: sherpa-onnx with `model`.
        self._make = fingerprints or (lambda: SherpaFingerprints(self.model))
        self._default_model = fingerprints is None
        self._model: Any = None
        #: Why the book can't be used, or "" when it can.
        self.unavailable = ""
        self._lock = asyncio.Lock()
        self._members: dict[str, dict[str, Any]] = {}
        #: Each person's fingerprint (the mean of their sentences'), recomputed on change.
        self._centroids: dict[str, Any] = {}
        self._load()

    # ------------------------------------------------------------------ set-up

    def _load(self) -> None:
        """Read book.json and the model. A missing model leaves the book unavailable, not broken."""
        if self._default_model and not self.model.is_file():
            self.unavailable = f"no voice model at {self.model}"
        else:
            try:
                self._model = self._make()
            except ImportError:
                self.unavailable = "sherpa-onnx is not installed"
            except Exception as exc:  # a broken model file must not stop the bridge
                self.unavailable = f"the voice model didn't load ({type(exc).__name__})"
        path = self.folder / "book.json"
        if path.is_file():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                self.log.warning("voices.book_unreadable", why=type(exc).__name__)
                saved = None
            members = saved.get("members") if isinstance(saved, dict) else None
            if saved is not None and not isinstance(members, dict):
                # JSON, but not a book: `.items()` on a list here stopped the bridge at start
                # (2026-12-13).
                self.log.warning("voices.book_unreadable", why="wrong shape")
            for key, entry in (members if isinstance(members, dict) else {}).items():
                if not _KEY.match(key) or not isinstance(entry, dict):
                    continue
                if not _usable(entry):
                    # So did one person's fingerprints of unequal lengths, in `_recompute`.
                    # That person is left out; everyone else is still known.
                    self.log.warning("voices.member_unreadable", member=key)
                    continue
                self._members[key] = entry
        self._recompute()
        if self.unavailable:
            self.log.warning("voices.off", why=self.unavailable)
        else:
            self.log.info("voices.loaded", people=len(self._centroids))

    def _recompute(self) -> None:
        import numpy as np

        self._centroids = {}
        for key, entry in self._members.items():
            vectors = [np.asarray(v, dtype=np.float32) for v in entry.get("embeddings") or []]
            if len(vectors) >= READY_SENTENCES:
                mean = np.mean(vectors, axis=0)
                norm = float(np.linalg.norm(mean))
                if norm > 0:
                    self._centroids[key] = mean / norm

    def _save(self) -> None:
        """Write book.json atomically, readable by this user only."""
        self.folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        path = self.folder / "book.json"
        temp = path.with_suffix(".tmp")
        body = {"version": 1, "model": self.model.name, "members": self._members}
        temp.write_text(json.dumps(body), encoding="utf-8")
        os.chmod(temp, 0o600)
        temp.replace(path)

    # ------------------------------------------------------------------ what turns call

    @property
    def available(self) -> bool:
        return not self.unavailable

    def summary(self) -> dict[str, Any]:
        """What Hearth may know: who is set up and how many clips each has. No audio, no fingerprints."""
        return {
            "available": self.available,
            "ready_at": READY_SENTENCES,
            "members": {
                key: {
                    "sentences": len(entry.get("embeddings") or []),
                    "wake": int(entry.get("wake") or 0),
                    "ready": key in self._centroids,
                    "updated": entry.get("updated"),
                }
                for key, entry in sorted(self._members.items())
            },
        }

    async def add(self, key: str, purpose: str, data: bytes) -> dict[str, Any]:
        """Learn one sample: a sentence (fingerprint) or a name clip (kept). Returns the person's summary."""
        import numpy as np

        if not _KEY.match(key or ""):
            raise VoiceError("I don't know who that is.")
        if purpose not in ("sentence", "wake"):
            raise VoiceError("That isn't something I can learn.")
        if not self.available:
            raise VoiceError("Voice recognition isn't set up on the home server.")
        samples = read_wav(data)
        heard = speech_seconds(samples)
        if purpose == "sentence" and heard < MIN_SENTENCE_SECONDS:
            raise VoiceError("I didn't catch that. Read it again, a little louder.")
        if purpose == "wake" and heard < MIN_WAKE_SECONDS:
            raise VoiceError("I didn't hear my name. Say it again.")
        vector = await asyncio.to_thread(self._model.embed, samples) if purpose == "sentence" else None

        async with self._lock:
            entry = self._members.setdefault(key, {"embeddings": [], "wake": 0, "next": 0})
            folder = self.folder / key
            folder.mkdir(parents=True, exist_ok=True)
            os.chmod(self.folder, 0o700)
            number = int(entry.get("next") or 0)
            entry["next"] = number + 1
            clip = folder / f"{purpose}-{number:04d}.wav"
            clip.write_bytes(data)
            os.chmod(clip, 0o600)
            if vector is not None:
                vectors = list(entry.get("embeddings") or [])
                vectors.append([round(float(x), 6) for x in np.asarray(vector)])
                entry["embeddings"] = vectors[-MAX_SENTENCES:]
                self._prune(folder, "sentence", MAX_SENTENCES)
            else:
                entry["wake"] = min(int(entry.get("wake") or 0) + 1, MAX_WAKE_CLIPS)
                self._prune(folder, "wake", MAX_WAKE_CLIPS)
            entry["updated"] = _now()
            self._recompute()
            self._save()
        self.log.info("voices.learned", member=key, purpose=purpose, seconds=round(heard, 1))
        return self.summary()["members"][key]

    @staticmethod
    def _prune(folder: Path, purpose: str, keep: int) -> None:
        """Remove the oldest clips of one kind beyond `keep`."""
        clips = sorted(folder.glob(f"{purpose}-*.wav"))
        for old in clips[: max(0, len(clips) - keep)]:
            old.unlink(missing_ok=True)

    async def forget(self, key: str) -> None:
        """Delete everything kept for one person: fingerprint and every recording."""
        if not _KEY.match(key or ""):
            raise VoiceError("I don't know who that is.")
        async with self._lock:
            self._members.pop(key, None)
            shutil.rmtree(self.folder / key, ignore_errors=True)
            self._recompute()
            if self.folder.is_dir():
                self._save()
        self.log.info("voices.forgot", member=key)

    async def identify(self, data: bytes, skip_seconds: float = 0.0, seen: dict[str, Any] | None = None) -> VoiceMatch | None:
        """Who `data` (a WAV) sounds like, or None when nobody is a clear match.

        `skip_seconds` leaves the start out (a puck's recording opens before the name, on
        whatever the room was doing: with another person's talking in front, the quietest
        voice in the family was named 4 times in 10 instead of 10). `seen`, when given, is
        filled with every person's score, sure or not.
        """
        if not self.available or not self._centroids:
            return None
        try:
            samples = read_wav(data)
        except VoiceError:
            return None
        skip = int(max(0.0, skip_seconds) * RATE)
        if skip and samples.size - skip >= RATE:
            samples = samples[skip:]
        if speech_seconds(samples) < MIN_IDENTIFY_SECONDS:
            return None
        vector = await asyncio.to_thread(self._model.embed, samples)
        scores = sorted(((float(vector @ c), key) for key, c in self._centroids.items()), reverse=True)
        if seen is not None:
            seen.update({key: round(score, 3) for score, key in scores})
        best, key = scores[0]
        runner_up = scores[1][0] if len(scores) > 1 else 0.0
        found = VoiceMatch(key=key, score=round(best, 3), margin=round(best - runner_up, 3))
        if best < self.threshold or found.margin < self.margin:
            self.log.info("voices.unsure", best=found.score, margin=found.margin)
            return None
        return found


def install_model(target: Path, log: EmberLogger) -> bool:
    """Download the fingerprint model to `target`, keeping it only if its SHA-256 is MODEL_SHA256.

    Written to a temporary file first and renamed into place, so a broken download never
    leaves a half model where the bridge looks. Returns True when the model is in place.
    """
    import hashlib

    import httpx

    target = Path(target).expanduser()
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == MODEL_SHA256:
        log.info("voices.model_present", path=str(target))
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    try:
        with httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=60.0) as res:
            res.raise_for_status()
            with partial.open("wb") as out:
                for chunk in res.iter_bytes():
                    digest.update(chunk)
                    out.write(chunk)
    except (httpx.HTTPError, OSError) as exc:
        partial.unlink(missing_ok=True)
        log.error("voices.model_download_failed", detail=type(exc).__name__)
        return False
    if digest.hexdigest() != MODEL_SHA256:
        partial.unlink(missing_ok=True)
        log.error("voices.model_mismatch", detail="the download's SHA-256 is not the expected one; nothing kept")
        return False
    os.replace(partial, target)
    log.info("voices.model_installed", path=str(target))
    return True
