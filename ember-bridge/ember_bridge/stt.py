"""Speech to text with faster-whisper: a large model on the graphics card, a small one on the CPU.

The CPU (int8) was the only way until 2026-12-13, on purpose: the GPU's memory is shared with
the voice worker and other jobs. Measured then (2 to 4 second clips, 8 threads): `small.en`
0.55 to 0.7 s alone, 1.1 s and more beside the name detector, and it wrote nonsense for
commands said over music ("what time is it" came back as other words, and Penelope answered
those). `stt_device: "cuda"` runs `stt_gpu_model` (large-v3-turbo, about 1.6 GB of GPU memory)
instead: 0.12 s a clip, and better over music. The small CPU model stays loaded behind it and
takes over whenever the GPU can't be had (another job filled it, no driver), so a full
graphics card costs speed and never the answer.

`hint` is given to the model as the start of the text, which is how it knows to write
"Penelope" and not "Melody" (measured on commands over music as loud as the voice: 15 of 24
right without it, 21 with it). Keep the hint to names: a hint holding a whole command
("turn off the lights") pulled other commands toward it.

Two things tried and left out on the CPU model: the `hotwords` option (asking for "Ember"
made `base.en` drop the word from the start of a sentence), and more than 8 threads (slower
on this machine).
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import io
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from .log import EmberLogger

#: The rate Whisper works at; the hub sends recordings at this rate already.
SAMPLE_RATE = 16_000


class SttError(Exception):
    """The recording couldn't be read or transcribed."""


def decode_wav(data: bytes) -> np.ndarray:
    """A WAV file's samples as mono float32 at 16 kHz.

    The hub sends 16 kHz mono 16-bit, which is read directly. Anything else (another rate,
    stereo, another sample size) goes through PyAV, which faster-whisper already brings.
    """
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            plain = wav.getframerate() == SAMPLE_RATE and wav.getnchannels() == 1 and wav.getsampwidth() == 2
            if plain:
                frames = wav.readframes(wav.getnframes())
                return np.frombuffer(frames[: len(frames) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    except (wave.Error, EOFError):
        pass
    try:
        from faster_whisper.audio import decode_audio

        return decode_audio(io.BytesIO(data), sampling_rate=SAMPLE_RATE)
    except Exception as exc:
        raise SttError("the recording isn't audio this can read") from exc


#: After the GPU model failed, it is tried again this much later (another job may have left).
GPU_RETRY_SECONDS = 300.0
#: The same recording asked for twice within this long is transcribed once (a puck's run
#: starts on it while the question is still on its way to the hub and back).
REMEMBER_SECONDS = 60.0
REMEMBER_CLIPS = 8


def load_gpu_libraries() -> int:
    """Make NVIDIA's libraries from the venv's own pip packages findable. Returns how many loaded.

    CTranslate2 opens `libcublas.so.12` and `libcudnn*.so.9` by name, and the packages
    `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` put them where the loader doesn't look.
    Loading each by its full path first is enough: a later open by name finds it loaded.
    """
    loaded = 0
    for root in {Path(entry) / "nvidia" for entry in sys.path if entry}:
        if not root.is_dir():
            continue
        # cublas before cudnn (cudnn needs it); within a package, the plain names first.
        for package in ("cublas", "cuda_nvrtc", "cudnn"):
            for library in sorted((root / package / "lib").glob("*.so.*"), key=lambda path: (len(path.name), path.name)):
                try:
                    ctypes.CDLL(str(library), mode=ctypes.RTLD_GLOBAL)
                    loaded += 1
                except OSError:
                    pass
    return loaded


class Transcriber:
    """The speech models, loaded once and kept: the small one on the CPU (about 500 MB of
    memory) and, with `device` "cuda", the large one on the graphics card in front of it."""

    def __init__(
        self,
        model_name: str,
        log: EmberLogger,
        threads: int = 8,
        device: str = "cpu",
        gpu_model: str = "large-v3-turbo",
        hint: str = "",
    ) -> None:
        self.model_name = model_name
        self.log = log
        self.threads = threads
        self.device = device
        self.gpu_model = gpu_model
        #: Names the model should know how to write, given to it as the start of the text.
        self.hint = hint
        self._model: Any = None
        self._gpu: Any = None
        self._gpu_retry_at = 0.0
        self._load_lock = threading.Lock()
        self._busy = threading.Lock()  # one transcription at a time: they would only share the cores
        self._recent: dict[bytes, tuple[float, "asyncio.Future[str]"]] = {}

    @property
    def fast(self) -> bool:
        """True while the graphics card's model is answering: a clip takes about a tenth of a
        second, quick enough to check a detected name against its words before listening."""
        return self._gpu is not None

    def _load_gpu(self) -> None:
        """Load the GPU model, or note when to try again. Called under `_load_lock`."""
        if self.device != "cuda" or self._gpu is not None or time.monotonic() < self._gpu_retry_at:
            return
        from faster_whisper import WhisperModel

        started = time.monotonic()
        try:
            load_gpu_libraries()
            model = WhisperModel(self.gpu_model, device="cuda", compute_type="float16")
            self._run(model, np.zeros(SAMPLE_RATE, dtype=np.float32))
        except Exception as exc:  # no driver, no memory left on the card, no model
            self._gpu_retry_at = time.monotonic() + GPU_RETRY_SECONDS
            self.log.warning("stt.gpu_unavailable", why=type(exc).__name__, detail=str(exc)[:160], using=self.model_name)
            return
        self._gpu = model
        self.log.info("stt.loaded", model=self.gpu_model, device="cuda", seconds=round(time.monotonic() - started, 2))

    def load(self) -> None:
        """Load the models (a no-op when loaded). Downloads one once if it isn't in the Hugging Face cache."""
        with self._load_lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                started = time.monotonic()
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8", cpu_threads=self.threads)
                # One second of silence through it, so the first real clip doesn't pay for the warm-up.
                self._run(self._model, np.zeros(SAMPLE_RATE, dtype=np.float32))
                self.log.info("stt.loaded", model=self.model_name, device="cpu", seconds=round(time.monotonic() - started, 2))
            self._load_gpu()

    def _run(self, model: Any, samples: np.ndarray) -> str:
        segments, _info = model.transcribe(
            samples,
            language="en",
            beam_size=5,
            # Each clip stands alone, and silence or noise must come back as nothing rather
            # than as invented words.
            condition_on_previous_text=False,
            without_timestamps=True,
            vad_filter=True,
            initial_prompt=self.hint or None,
        )
        return " ".join(segment.text.strip() for segment in segments).strip()

    def _transcribe(self, samples: np.ndarray) -> str:
        gpu = self._gpu
        if gpu is not None:
            try:
                return self._run(gpu, samples)
            except Exception as exc:  # the card filled up under it: the CPU model answers this one
                self.log.warning("stt.gpu_failed", why=type(exc).__name__, detail=str(exc)[:160], using=self.model_name)
                self._gpu = None
                self._gpu_retry_at = time.monotonic() + GPU_RETRY_SECONDS
        return self._run(self._model, samples)

    def transcribe_wav(self, data: bytes) -> str:
        """Transcribe one recording (blocking: call it through `transcribe`)."""
        samples = decode_wav(data)
        if samples.size < SAMPLE_RATE // 10:
            return ""
        try:
            # Loading is inside the `try` too: a model that won't load (no file, no memory)
            # is a recording that couldn't be transcribed, not a crash of the turn, and
            # `transcribe` then forgets it like any other failure.
            self.load()
            with self._busy:
                return self._transcribe(samples)
        except Exception as exc:
            raise SttError(type(exc).__name__) from exc

    async def transcribe(self, data: bytes) -> str:
        """Transcribe one recording without blocking the event loop. The same recording asked
        for again within a minute (or while it is still being worked on) is done once."""
        now = time.monotonic()
        key = hashlib.sha1(data).digest()
        for old in [k for k, (at, _work) in self._recent.items() if now - at > REMEMBER_SECONDS]:
            del self._recent[old]
        known = self._recent.get(key)
        if known is None:
            work: asyncio.Future[str] = asyncio.ensure_future(asyncio.to_thread(self.transcribe_wav, data))
            while len(self._recent) >= REMEMBER_CLIPS:
                del self._recent[next(iter(self._recent))]
            self._recent[key] = (now, work)
        else:
            work = known[1]
        try:
            return await asyncio.shield(work)
        except SttError:
            self._recent.pop(key, None)  # a failure is not remembered
            raise
