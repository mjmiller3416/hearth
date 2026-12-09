"""Speech to text with faster-whisper, on the CPU.

The CPU (int8) on purpose: the GPU's memory is shared with the voice worker and other jobs,
and this must never compete for it. Measured on headless-server (2026-12-08, 2 to 4 second
clips, 8 threads): `small.en` 0.55 to 0.7 s, `base.en` 0.2 to 0.3 s. Whisper works on a fixed
30 second window, so the length of the clip barely matters. `small.en` is the default: it
hears a child across the room better, and Ember's name has to be caught reliably.

Two things tried and left out: the `hotwords` option (asking for "Ember" made `base.en` drop
the word from the start of a sentence), and more than 8 threads (slower on this machine).
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
import wave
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


class Transcriber:
    """One faster-whisper model, loaded once and kept (about 500 MB for `small.en`)."""

    def __init__(self, model_name: str, log: EmberLogger, threads: int = 8) -> None:
        self.model_name = model_name
        self.log = log
        self.threads = threads
        self._model: Any = None
        self._load_lock = threading.Lock()
        self._busy = threading.Lock()  # one transcription at a time: they would only share the cores

    def load(self) -> None:
        """Load the model (a no-op when loaded). Downloads it once if it isn't in the Hugging Face cache."""
        with self._load_lock:
            if self._model is not None:
                return
            from faster_whisper import WhisperModel

            started = time.monotonic()
            self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8", cpu_threads=self.threads)
            # One second of silence through it, so the first real clip doesn't pay for the warm-up.
            self._transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32))
            self.log.info("stt.loaded", model=self.model_name, seconds=round(time.monotonic() - started, 2))

    def _transcribe(self, samples: np.ndarray) -> str:
        segments, _info = self._model.transcribe(
            samples,
            language="en",
            beam_size=5,
            # Each clip stands alone, and silence or noise must come back as nothing rather
            # than as invented words.
            condition_on_previous_text=False,
            without_timestamps=True,
            vad_filter=True,
        )
        return " ".join(segment.text.strip() for segment in segments).strip()

    def transcribe_wav(self, data: bytes) -> str:
        """Transcribe one recording (blocking: call it through `transcribe`)."""
        samples = decode_wav(data)
        if samples.size < SAMPLE_RATE // 10:
            return ""
        self.load()
        with self._busy:
            try:
                return self._transcribe(samples)
            except Exception as exc:
                raise SttError(type(exc).__name__) from exc

    async def transcribe(self, data: bytes) -> str:
        """Transcribe one recording without blocking the event loop."""
        return await asyncio.to_thread(self.transcribe_wav, data)
