"""Hearing on the home server: the name, and when someone has finished talking.

docs/ember-satellite.md, "Hearing on the server". A puck's own wake word model runs on a
microcontroller. It is small, and measured on the family's real "Penelope" recordings
(2026-12-12) it heard 98 % of them in a quiet room, about two thirds with household noise or
music at an ordinary level, and one in five with other people talking. That is the "works
when the room is quiet" the family lived with.

A puck set to `"hearing": "server"` sends its microphone all the time instead, and the name
is listened for here, by something a microcontroller could not run:

* `NameEar` is the detector. Whisper's encoder (base.en, the same family as the speech to
  text model, on the CPU) turns the last two seconds of sound into features, and a small
  network trained for this one word (22,000 synthetic "Penelope"s and near-miss words in
  simulated rooms under noise, music and other voices, plus the family's own recordings)
  says whether the name is in them. About 10 ms of CPU per look.
* `NameWatch` is one puck's stream: it keeps the last few seconds of sound, looks four times
  a second while there is anything to hear, and calls back when the name is there. Only the
  microphone channel with noise suppression decides (`Ear.both_channels`): in the first two
  days of real use a third of the false wakes scored as her name on the raw channel alone,
  and every real one on the processed channel.
* `TurnJudge` says whether a person who has gone quiet has finished or is only pausing
  (pipecat's smart-turn model), so the listening can wait through "um ..." and end quickly
  after a whole question.

Nothing here keeps or sends sound: a few seconds live in memory and are overwritten.
Everything is loaded lazily and optional. A bridge without the model files serves the puck
the old way (its own wake word).
"""

from __future__ import annotations

import asyncio
import glob
import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Protocol

from .log import EmberLogger

#: The microphone's format (16 kHz, 16-bit, mono), as satellite_audio has it.
MIC_RATE = 16_000
BYTES_PER_SECOND = MIC_RATE * 2
#: How much sound one look takes in. The network was trained on exactly this much.
WINDOW_SECONDS = 2.0
WINDOW_SAMPLES = int(MIC_RATE * WINDOW_SECONDS)
WINDOW_BYTES = WINDOW_SAMPLES * 2
#: How often the stream is looked at while there is something to hear.
HOP_SECONDS = 0.25
HOP_BYTES = int(BYTES_PER_SECOND * HOP_SECONDS)
#: How much of the microphone is kept (the name, and the start of what follows it).
RING_SECONDS = 6.0
RING_BYTES = int(BYTES_PER_SECOND * RING_SECONDS)
#: A hop this quiet (RMS of 16-bit samples) is a silent room: nothing is looked for until
#: something louder comes, and for `GATE_HOLD_SECONDS` after it.
GATE_RMS = 40.0
GATE_HOLD_SECONDS = 1.5
#: After the name is heard, nothing is looked for this long (the same "Penelope" is in the
#: next few windows too).
REFRACTORY_SECONDS = 2.0
#: The score (a logit) at or above which the name was said, when the model file doesn't say.
DEFAULT_THRESHOLD = 3.0
#: Looks in a row that must agree, unless the model file or the settings say otherwise.
DEFAULT_LOOKS = 2
#: Two looks are "in a row" when the second started within this much of the first: the next
#: quarter second, or the one after when a look was dropped.
STREAK_GAP_BYTES = int(BYTES_PER_SECOND * HOP_SECONDS * 2.5)
#: Looks waiting their turn, at most, before the newest are dropped (two seconds of them).
#: The microphone doesn't always arrive evenly: the puck's Wi-Fi holds it back and then
#: hands over a second or more at once, and a busy moment on this machine does the same.
#: Until 2026-12-18 a look that came while the last was still running was skipped, so a
#: burst got ONE look where it needed four, and a name in it could not get the two looks
#: in a row it needs. From 2026-12-17 a third of an hour's looks were lost that way in a
#: room that was never quiet (`satellite.listening`), and Mitchell found her "not
#: triggering despite talking directly to it". A look takes about 12 ms, so a burst is
#: caught up within a tenth of a second.
MAX_QUEUED_LOOKS = 8
#: A wait between two pieces of the microphone this long is a stall: the puck sent nothing,
#: and what it heard meanwhile is lost (on 2026-12-18 one stall lasted 10 s, with its
#: sound never sent). Counted in `stats()`.
STALL_SECONDS = 1.0

#: The detector's weights, trained on headless-server (ember-bridge/wake-word/README.md).
DEFAULT_EAR_MODEL = str(Path(__file__).resolve().parent.parent / "wake-word" / "penelope-ear.npz")
#: The end-of-turn model: pipecat-ai/smart-turn-v3 on Hugging Face (BSD 2-clause).
TURN_REPO = "pipecat-ai/smart-turn-v3"
TURN_FILE = "smart-turn-v3.2-cpu.onnx"
#: How much sound the end-of-turn model is shown (it was trained on up to 8 seconds).
TURN_SECONDS = 8


class EarError(Exception):
    """The detector can't be used (no model file, no library)."""


def _conv_same(np: Any, x: Any, w: Any, b: Any, dilation: int = 1) -> Any:
    """x [T, C_in], w [K, C_in, C_out] -> [T, C_out], zero padded (Keras Conv1D, padding "same")."""
    taps = w.shape[0]
    half = (taps - 1) // 2 * dilation
    pad = np.zeros((half, x.shape[1]), dtype=x.dtype)
    padded = np.concatenate([pad, x, pad])
    out = np.repeat(b[None, :], x.shape[0], axis=0)
    for i in range(taps):
        out = out + padded[i * dilation : i * dilation + x.shape[0]] @ w[i]
    return out


def name_logit(np: Any, w: dict[str, Any], features: Any) -> float:
    """The network: features [50, D] of one window -> how sure it is the name is there (a logit)."""
    x = (features.astype(np.float32) - w["mean"]) / w["std"]
    x = np.maximum(x @ w["proj_w"] + w["proj_b"], 0)
    x = np.maximum(_conv_same(np, x, w["c1_w"], w["c1_b"]), 0)
    x = np.maximum(_conv_same(np, x, w["c2_w"], w["c2_b"], 2), 0)
    x = np.maximum(_conv_same(np, x, w["c3_w"], w["c3_b"], 4), 0)
    x = x.max(axis=0)
    x = np.maximum(x @ w["d1_w"] + w["d1_b"], 0)
    return float((x @ w["d2_w"] + w["d2_b"])[0])


class Ear(Protocol):
    """What a `NameWatch` needs of a detector. Tests hand in a fake."""

    threshold: float
    #: How many looks in a row must be at or above the threshold before the name counts.
    agree: int
    #: True: the microphone's second channel (no noise suppression) is looked at as well and
    #: the better of the two scores counts. Optional on a stand-in; False when it is missing.
    both_channels: bool

    def submit(self, windows: list[bytes]) -> "Future[list[float]]":
        """Score windows of `WINDOW_BYTES` of PCM each, off the event loop."""
        ...


class NameEar:
    """The name detector: one per bridge, shared by every puck."""

    def __init__(
        self,
        weights: str | Path,
        log: EmberLogger,
        threads: int = 2,
        threshold: float | None = None,
        looks: int | None = None,
        both_channels: bool = False,
    ) -> None:
        self.weights = Path(weights).expanduser()
        self.log = log
        self.threads = threads
        #: Whether the channel without noise suppression may decide too (`ear_both_channels`).
        #: Off since 2026-12-15. Replayed on the processed channel alone, the detector of the
        #: day fired for all 63 real wakes in the record of 2026-12-13/14 and for 97 of the
        #: 191 false ones; 58 of those never reached the bar there in any look, so only the
        #: raw channel can have set them off (wake-word/README.md, "Retrained on the real room").
        self.both_channels = both_channels
        #: The score at or above which the name was said. None: what the model file says.
        self._threshold = threshold
        self.threshold = threshold if threshold is not None else DEFAULT_THRESHOLD
        #: How many looks in a row must agree (a look comes every quarter second, and a spoken
        #: name is in three or four of them; a clatter that sounds like it rarely is in two).
        #: None: what the model file says.
        self._looks = looks
        self.agree = looks if looks is not None else DEFAULT_LOOKS
        self.whisper = "base.en"
        self.ready = False
        self._np: Any = None
        self._w: dict[str, Any] = {}
        self._model: Any = None
        self._lock = threading.Lock()
        #: One look at a time: they would only share the cores, and order matters.
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ember-ear")

    def load(self) -> None:
        """Load the weights and Whisper's encoder (blocking; a no-op when loaded). Raises EarError."""
        with self._lock:
            if self.ready:
                return
            started = time.monotonic()
            try:
                import numpy as np
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise EarError(f"missing library: {exc.name}") from exc
            if not self.weights.is_file():
                raise EarError(f"no model file at {self.weights}")
            try:
                with np.load(self.weights) as stored:
                    w = {key: stored[key] for key in stored.files}
                meta = json.loads(str(w.pop("meta"))) if "meta" in w else {}
            except (OSError, ValueError) as exc:
                raise EarError(f"the model file can't be read: {type(exc).__name__}") from exc
            self.whisper = str(meta.get("whisper") or self.whisper)
            if self._threshold is None and isinstance(meta.get("threshold"), (int, float)):
                self.threshold = float(meta["threshold"])
            if self._looks is None and isinstance(meta.get("looks"), int) and 1 <= meta["looks"] <= 4:
                self.agree = meta["looks"]
            self._np = np
            self._w = {key: np.asarray(value, dtype=np.float32) for key, value in w.items()}
            try:
                self._model = WhisperModel(self.whisper, device="cpu", compute_type="int8", cpu_threads=self.threads)
            except Exception as exc:  # not in the Hugging Face cache and no network to fetch it
                raise EarError(f"Whisper {self.whisper} can't be loaded: {type(exc).__name__}") from exc
            self._score([bytes(WINDOW_BYTES)])  # the first look pays for the warm-up, not a person
            self.ready = True
            self.log.info(
                "ear.loaded", model=self.weights.name, whisper=self.whisper, threshold=round(self.threshold, 2), looks=self.agree,
                channels=2 if self.both_channels else 1, seconds=round(time.monotonic() - started, 2),
            )  # fmt: skip

    def _score(self, windows: list[bytes]) -> list[float]:
        np = self._np
        mels = []
        for pcm in windows:
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
            if samples.size < WINDOW_SAMPLES:  # a stream younger than a window: quiet comes first
                samples = np.concatenate([np.zeros(WINDOW_SAMPLES - samples.size, dtype=np.float32), samples])
            mels.append(self._model.feature_extractor(samples[-WINDOW_SAMPLES:])[:, :200])
        encoded = np.asarray(self._model.encode(np.stack(mels)))
        features = encoded.reshape(encoded.shape[0], 50, 2, encoded.shape[2]).mean(axis=2)
        return [name_logit(np, self._w, one) for one in features]

    def submit(self, windows: list[bytes]) -> "Future[list[float]]":
        return self._pool.submit(self._score, windows)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def _rms(np: Any, pcm: bytes | bytearray | memoryview) -> float:
    samples = np.frombuffer(pcm, dtype="<i2")
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))


class NameWatch:
    """One puck's microphone, watched for the name.

    `feed` is called with every piece of the microphone, in order, on the event loop, and
    never waits: the looking happens on the detector's own thread, one look at a time and
    in order, with up to `MAX_QUEUED_LOOKS` waiting (each holds its own copy of its window,
    so a look that waits still sees the sound of its own moment). `on_name(score)` is
    called on the event loop.
    """

    def __init__(
        self,
        ear: Ear,
        on_name: Callable[[float], None],
        log: EmberLogger,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        import numpy as np

        self._np = np
        self.ear = ear
        self.on_name = on_name
        self.log = log
        self._loop = loop or asyncio.get_running_loop()
        #: The last seconds of each microphone channel: the processed one, and (when the
        #: firmware sends it) the one without noise suppression that the puck's own wake
        #: word model listens to. The second is kept either way and looked at only when the
        #: detector says so (`Ear.both_channels`).
        self._ring = bytearray()
        self._ring2 = bytearray()
        #: Bytes of the first channel received in all, and at the last look.
        self._received = 0
        self._looked_at = 0
        self._gate_until = 0
        self._deaf_until = 0
        #: Looks handed to the detector and not yet answered.
        self._pending = 0
        #: When `feed` was last called (time.monotonic), for the longest gap in the log.
        self._fed_at = 0.0
        #: Looks in a row at or above the threshold, and where in the stream the last of them was.
        self._streak = 0
        self._streak_at = 0
        #: False: nothing is looked for (voice training, or a run that listens anyway).
        self.enabled = True
        #: For the log and the tests.
        self.looks = 0
        self.heard = 0
        self.best = -99.0
        #: Since the last `stats()` (see there).
        self._since = self._fresh_stats()

    @staticmethod
    def _fresh_stats() -> dict[str, float]:
        return {
            "looks": 0, "best": -99.0, "quietest": float("inf"), "loudest": 0.0, "hops": 0, "dropped": 0, "gap": 0.0, "lag": 0.0,
            "stalls": 0, "stalled": 0.0,
        }  # fmt: skip

    @property
    def seconds(self) -> float:
        """How much microphone has arrived."""
        return self._received / BYTES_PER_SECOND

    def feed(self, pcm: bytes, pcm2: bytes | None = None) -> None:
        now = time.monotonic()
        if self._fed_at:
            gap = now - self._fed_at
            self._since["gap"] = max(self._since["gap"], gap)
            if gap >= STALL_SECONDS:
                self._since["stalls"] += 1
                self._since["stalled"] += gap
        self._fed_at = now
        self._ring.extend(pcm)
        if len(self._ring) > RING_BYTES * 2:
            del self._ring[: len(self._ring) - RING_BYTES]
        if pcm2:
            self._ring2.extend(pcm2)
            if len(self._ring2) > RING_BYTES * 2:
                del self._ring2[: len(self._ring2) - RING_BYTES]
        self._received += len(pcm)
        if self._received - self._looked_at >= HOP_BYTES:
            self._looked_at = self._received
            self._hop()

    def stats(self) -> dict[str, float]:
        """What the watcher saw since the last call, for the log: how many looks it took, the
        best score among them, and the room's quietest and loudest quarter second (RMS of
        16-bit samples); how many quarter seconds arrived (`hops`; looks fewer than hops in a
        room that is never quiet means looks were lost), how many looks were `dropped`
        because too many were waiting, the longest wait between two pieces of the microphone
        (`gap_ms`: the Wi-Fi holding sound back), how many waits were a second or more and
        how long they came to (`stalls`, `stalled_s`), and the longest a look waited to be
        answered (`lag_ms`). Numbers only: no sound and no words."""
        since = self._since
        self._since = self._fresh_stats()
        return {
            "looks": since["looks"],
            "best": round(since["best"], 2) if since["looks"] else 0.0,
            "quietest": round(since["quietest"], 1) if since["quietest"] != float("inf") else 0.0,
            "loudest": round(since["loudest"], 1),
            "hops": since["hops"],
            "dropped": since["dropped"],
            "gap_ms": round(since["gap"] * 1000),
            "lag_ms": round(since["lag"] * 1000),
            "stalls": since["stalls"],
            "stalled_s": round(since["stalled"], 1),
        }

    def _hop(self) -> None:
        level = _rms(self._np, memoryview(self._ring)[-HOP_BYTES:])
        self._since["hops"] += 1
        self._since["quietest"] = min(self._since["quietest"], level)
        self._since["loudest"] = max(self._since["loudest"], level)
        if level >= GATE_RMS:
            self._gate_until = self._received + int(GATE_HOLD_SECONDS * BYTES_PER_SECOND)
        if not self.enabled or self._received > self._gate_until or self._received < self._deaf_until:
            return
        if self._pending >= MAX_QUEUED_LOOKS:
            self._since["dropped"] += 1
            return
        windows = [bytes(self._ring[-WINDOW_BYTES:])]
        if getattr(self.ear, "both_channels", False) and len(self._ring2) >= WINDOW_BYTES // 2:
            windows.append(bytes(self._ring2[-WINDOW_BYTES:]))
        self.looks += 1
        self._since["looks"] += 1
        at = self._received
        asked = time.monotonic()
        try:
            future = self.ear.submit(windows)
        except RuntimeError:  # the detector was closed (the bridge is stopping)
            return
        self._pending += 1
        future.add_done_callback(lambda done: self._loop.call_soon_threadsafe(self._looked, done, at, asked))

    def _looked(self, done: "Future[list[float]]", at: int = 0, asked: float = 0.0) -> None:
        self._pending = max(0, self._pending - 1)
        if asked:
            self._since["lag"] = max(self._since["lag"], time.monotonic() - asked)
        if done.cancelled():
            return
        try:
            scores = done.result()
        except Exception as exc:  # one bad look must not end the listening
            self.log.warning("ear.look_failed", why=type(exc).__name__, detail=str(exc)[:120])
            return
        score = max(scores)
        self.best = max(self.best, score)
        self._since["best"] = max(self._since["best"], score)
        if score < self.ear.threshold or not self.enabled or self._received < self._deaf_until:
            self._streak = 0
            return
        # In a row: this look came straight after the last one that agreed (one dropped look
        # doesn't break it).
        self._streak = self._streak + 1 if 0 < at - self._streak_at <= STREAK_GAP_BYTES else 1
        self._streak_at = at
        if self._streak < max(1, getattr(self.ear, "agree", 1)):
            return
        self._streak = 0
        self._deaf_until = self._received + int(REFRACTORY_SECONDS * BYTES_PER_SECOND)
        self.heard += 1
        self.on_name(score)

    def rest(self, seconds: float = REFRACTORY_SECONDS) -> None:
        """Look for nothing for a while (Penelope's own voice has just stopped, say)."""
        self._deaf_until = max(self._deaf_until, self._received + int(seconds * BYTES_PER_SECOND))

    def recent(self, seconds: float) -> bytes:
        """The last `seconds` of the microphone (the processed channel)."""
        count = int(seconds * MIC_RATE) * 2
        return bytes(self._ring[-count:]) if count > 0 else b""

    def loudest(self, seconds: float = 1.0, skip_seconds: float = 0.0) -> float:
        """How loud the talking in the last `seconds` was: the level (RMS) of its louder half,
        in 20 ms pieces. A name's own level, when the name is what was just said.
        `skip_seconds`: the name was heard that long ago; what came since is left out."""
        np = self._np
        sound = self.recent(seconds + skip_seconds)
        skip = int(skip_seconds * MIC_RATE) * 2
        if skip > 0:
            sound = sound[: max(0, len(sound) - skip)]
        samples = np.frombuffer(sound, dtype="<i2").astype(np.float32)
        frames = samples[: samples.size // 320 * 320].reshape(-1, 320)
        if frames.shape[0] == 0:
            return 0.0
        levels = np.sqrt((frames**2).mean(axis=1))
        return float(np.sqrt((levels[levels >= np.median(levels)] ** 2).mean()))


    def before(self, skip_seconds: float, seconds: float) -> float:
        """How loud the room was before the last `skip_seconds`: the middle level (RMS, in
        20 ms pieces) of the `seconds` that came before them. Steady sound (music, a TV)
        shows here; talk with its gaps mostly doesn't. 0 when that far back isn't kept."""
        np = self._np
        skip, count = int(skip_seconds * MIC_RATE) * 2, int(seconds * MIC_RATE) * 2
        if count <= 0 or len(self._ring) < skip + count // 2:
            return 0.0
        end = len(self._ring) - skip
        samples = np.frombuffer(bytes(self._ring[max(0, end - count) : end]), dtype="<i2").astype(np.float32)
        frames = samples[: samples.size // 320 * 320].reshape(-1, 320)
        if frames.shape[0] == 0:
            return 0.0
        return float(np.median(np.sqrt((frames**2).mean(axis=1))))


class TurnJudge:
    """Has the person finished, or are they only pausing? (pipecat's smart-turn v3.)

    `finished(pcm)` answers with a chance from 0 to 1, in about 30 ms of CPU. The model takes
    the last 8 seconds of sound as Whisper's log-mel features.
    """

    def __init__(self, log: EmberLogger, path: str = "", threads: int = 2) -> None:
        self.log = log
        self.path = path
        self.threads = threads
        self.ready = False
        self._np: Any = None
        self._session: Any = None
        self._features: Any = None
        self._input = ""
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ember-turn-end")

    def _find(self) -> str:
        if self.path:
            return str(Path(self.path).expanduser())
        try:
            from huggingface_hub import hf_hub_download

            try:
                return hf_hub_download(TURN_REPO, TURN_FILE, local_files_only=True)
            except Exception:
                return hf_hub_download(TURN_REPO, TURN_FILE)
        except Exception as exc:
            found = glob.glob(str(Path("~/.cache/huggingface/hub").expanduser() / "models--pipecat-ai--smart-turn-v3" / "snapshots" / "*" / TURN_FILE))
            if found:
                return found[0]
            raise EarError(f"the end-of-turn model can't be found: {type(exc).__name__}") from exc

    def load(self) -> None:
        """Load the model (blocking; a no-op when loaded). Raises EarError."""
        with self._lock:
            if self.ready:
                return
            started = time.monotonic()
            try:
                import numpy as np
                import onnxruntime
                from faster_whisper.feature_extractor import FeatureExtractor
            except ImportError as exc:
                raise EarError(f"missing library: {exc.name}") from exc
            path = self._find()
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = self.threads
            options.inter_op_num_threads = 1
            try:
                self._session = onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
            except Exception as exc:
                raise EarError(f"the end-of-turn model can't be loaded: {type(exc).__name__}") from exc
            self._input = self._session.get_inputs()[0].name
            self._features = FeatureExtractor(feature_size=80, chunk_length=TURN_SECONDS)
            self._np = np
            self._finished(bytes(BYTES_PER_SECOND))
            self.ready = True
            self.log.info("turn_end.loaded", model=Path(path).name, seconds=round(time.monotonic() - started, 2))

    def _finished(self, pcm: bytes) -> float:
        np = self._np
        total = TURN_SECONDS * MIC_RATE
        samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32)[-total:]
        if samples.size:
            samples = (samples - samples.mean()) / (samples.std() + 1e-7)
        # The model was trained with the sound at the END of its 8 seconds, silence before it.
        padded = np.zeros(total, dtype=np.float32)
        if samples.size:
            padded[total - samples.size :] = samples
        mel = self._features(padded, padding=0)[:, : TURN_SECONDS * 100].astype(np.float32)
        out = self._session.run(None, {self._input: mel[None]})
        return float(np.asarray(out[0]).reshape(-1)[0])

    async def finished(self, pcm: bytes) -> float | None:
        """The chance (0 to 1) that the person in `pcm` has finished. None when it can't say."""
        if not self.ready:
            return None
        try:
            return await asyncio.wrap_future(self._pool.submit(self._finished, pcm))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.warning("turn_end.failed", why=type(exc).__name__)
            return None

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
