"""Sound to and from a Voice PE puck (docs/ember-satellite.md).

NEVER RUN ON A REAL PUCK. Everything here was written from the firmware's source and tested
against fakes. The numbers marked "tune on hardware" are first guesses.

Two jobs:

* Hearing. The puck sends its microphone as 16 kHz, 16-bit, mono PCM in pieces of at most
  32 ms, and keeps sending until the server says the person has stopped. Nothing on the puck
  decides that, so `Endpointer` does, from loudness (the same idea as the screens' recorder)
  and, when the bridge has one, a speech detector (`SileroSpeech`): music from another
  speaker in the room is loud too, and loudness alone took it for someone still talking.
  `pcm_to_wav` wraps what was heard for the speech model.
* Speaking. The puck has no way to take speech over its API connection: its media player
  fetches a URL. `AudioServer` is the small HTTP server it fetches from, and `AudioStream`
  is one reply, sent while it is still being synthesized. The stock firmware decodes FLAC
  (and MP3), so the reply is encoded as FLAC at 48 kHz mono, the format the puck's
  announcement pipeline declares. WAV is offered for firmware built with that decoder.

The puck gives up on a response whose audio stops arriving, so a stream that has nothing to
send while the puck would run dry is padded with silence until the next sentence is ready.
"""

from __future__ import annotations

import array
import asyncio
import io
import math
import secrets
import struct
import sys
import time
import wave
from collections import deque
from typing import Any, Callable, Protocol

from .log import EmberLogger
from .tts import AUDIO_RATE

#: The puck's microphone format (ESPHome's voice_assistant component fixes it).
MIC_RATE = 16_000
#: The loudness of the microphone is judged in pieces this long.
FRAME_MS = 20
FRAME_BYTES = MIC_RATE * 2 * FRAME_MS // 1000

# --- endpointing: tune on hardware ---
#: A frame is "loud" when its RMS is this many times the room's quiet level, and at least
#: `MIN_LOUD_RMS`. The XMOS chip's processed channel is quiet between words, so a simple
#: ratio is expected to do; it has not been tried on the real microphone.
LOUD_RATIO = 3.0
MIN_LOUD_RMS = 300.0
#: The quiet level never starts or drifts above this: a run that begins mid-word must not
#: take the word for the room.
MAX_QUIET_RMS = 400.0
#: This many loud frames in a row mean talking has started (60 ms).
START_FRAMES = 3
#: Talking has stopped after this long without a loud frame.
END_SILENCE_SECONDS = 0.7
#: A burst shorter than this (the tail of the wake sound, a clink) is not a command.
MIN_SPEECH_SECONDS = 0.2
#: With a speech detector, a frame counts as talking only when the detector's chance of speech
#: is at least this; once talking, at least `SPEECH_STAY`. Silero's own defaults (0.5 to start,
#: 0.15 below it to stop). Singing scores as speech, so a song's vocals still count: the wall
#: turning its music right down while Penelope listens is what deals with those.
SPEECH_START = 0.5
SPEECH_STAY = 0.35
#: How long to wait for a first word after the wake word, and after Ember asked something.
NO_SPEECH_SECONDS = 8.0
FOLLOW_UP_NO_SPEECH_SECONDS = 5.0
#: The longest command listened to (the speech model takes 30 seconds at most).
MAX_SPEECH_SECONDS = 30.0
#: Patient listening (a puck whose microphone the server hears, ember_bridge/ear.py). The
#: stock rule ends at 0.7 s of quiet whatever was being said, which cut people off in the
#: middle of "what's the weather in ... um ... Denver". A patient endpointer says "pause" at
#: each of these lengths of quiet instead, so the run can ask the end-of-turn model whether
#: the person has finished, and ends by itself only at `PATIENT_END_SILENCE_SECONDS`.
PAUSE_LOOK_SECONDS = (0.5, 1.0)
PATIENT_END_SILENCE_SECONDS = 1.6
#: Once someone is talking, sound much quieter than they are is the room (a TV, people in
#: the next room), not them: a frame counts only at this share of the talker's own level.
#: Without it a TV kept a run listening until the 30 second limit.
TALKER_SHARE = 0.25
#: How much talking sets the talker's level.
TALKER_FRAMES = 15

# --- serving speech ---
#: The rate the stock firmware's announcement pipeline declares (its resampler takes others).
PUCK_RATE = 48_000
#: The path a puck fetches a reply from: `/ember/<token>.<extension>`.
STREAM_PATH = "/ember/"
#: When the puck has less than this much unplayed audio and none is ready, silence is added.
LOW_WATER_SECONDS = 0.3
#: But only once the voice has sent nothing for this long. Speech arrives in pieces, and a
#: piece that is a few milliseconds behind the last is not a pause: without this wait a
#: reply's first word could get a blip of silence in the middle of it.
STALL_SECONDS = 0.12
#: Silence is added in pieces this long.
PAD_SECONDS = 0.1
#: The most silence one reply is padded with (a tool call can take a while; past this the
#: reply is cut short rather than holding the puck's speaker for ever).
MAX_PAD_SECONDS = 120.0
#: How often a waiting response looks for new audio.
POLL_SECONDS = 0.04
#: The longest wait for a request's headers, and for the puck to take a written piece.
REQUEST_TIMEOUT_SECONDS = 5.0
WRITE_TIMEOUT_SECONDS = 20.0
#: A reply nobody fetched is forgotten after this long.
UNFETCHED_SECONDS = 60.0


# ---------------------------------------------------------------------------- hearing


def _rms(frame: bytes) -> float:
    """The loudness of one piece of 16-bit little-endian PCM."""
    samples = array.array("h")
    samples.frombytes(frame[: len(frame) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return 0.0
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


class SpeechDetector(Protocol):
    """Something that hears whether a stream of microphone audio is a voice."""

    def feed(self, pcm: bytes) -> float:
        """Take more 16 kHz 16-bit mono PCM; the chance (0 to 1) that the latest of it is speech."""
        ...


#: Silero's piece size at 16 kHz, and how much of the previous piece it is shown with each.
_SILERO_CHUNK = 512
_SILERO_CONTEXT = 64


class SileroSpeech:
    """Silero's voice detector (the copy faster-whisper ships), fed as the audio arrives.

    One per run: it carries the model's memory from one 32 ms piece to the next, which is what
    makes it tell a voice from music (measured on LibriSpeech and FMA clips, 2026-12-11: about
    75 % of speech pieces scored as speech, about 12 % of music pieces, most of those vocals).
    About a tenth of a millisecond of CPU per piece.
    """

    def __init__(self, session: Any) -> None:
        import numpy as np

        self._np = np
        self._session = session
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(_SILERO_CONTEXT, dtype=np.float32)
        self._pending = np.zeros(0, dtype=np.float32)
        self.chance = 0.0

    def feed(self, pcm: bytes) -> float:
        np = self._np
        samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        pending = np.concatenate([self._pending, samples])
        used = 0
        while len(pending) - used >= _SILERO_CHUNK:
            chunk = pending[used : used + _SILERO_CHUNK]
            used += _SILERO_CHUNK
            piece = np.concatenate([self._context, chunk])[None, :]
            out, self._h, self._c = self._session.run(None, {"input": piece, "h": self._h, "c": self._c})
            self._context = chunk[-_SILERO_CONTEXT:]
            self.chance = float(np.asarray(out).reshape(-1)[0])
        self._pending = pending[used:]
        return self.chance


def speech_detectors(log: EmberLogger) -> Callable[[], SpeechDetector] | None:
    """Makes a fresh `SileroSpeech` for each run, or None (loudness alone) when it can't be loaded."""
    try:
        from faster_whisper.vad import get_vad_model

        session = get_vad_model().session
    except Exception as exc:  # no faster-whisper, or its model file: hear by loudness alone
        log.warning("satellite.no_speech_detector", why=type(exc).__name__, detail=str(exc)[:200])
        return None
    return lambda: SileroSpeech(session)


class Endpointer:
    """Decides, from loudness (and a speech detector, when given one), when a person started
    and stopped talking.

    Feed it the microphone as it arrives. It answers with one word when something changes:

    * `"speech"`: talking has started (sent once per burst).
    * `"end"`: the person stopped: transcribe what was heard.
    * `"empty"`: nobody said anything in time: end the run quietly.

    Time is counted in audio received, not on the clock, so the same recording always ends at
    the same place.
    """

    def __init__(
        self,
        no_speech_seconds: float = NO_SPEECH_SECONDS,
        end_silence_seconds: float = END_SILENCE_SECONDS,
        max_seconds: float = MAX_SPEECH_SECONDS,
        min_speech_seconds: float = MIN_SPEECH_SECONDS,
        speech: SpeechDetector | None = None,
        patient: bool = False,
        min_loud_rms: float = MIN_LOUD_RMS,
        talker_after_seconds: float = 0.0,
        talker_floor: bool | None = None,
    ) -> None:
        self.no_speech_frames = int(no_speech_seconds * 1000 / FRAME_MS)
        #: Sound much quieter than the talker is the room (`TALKER_SHARE`). None: as `patient`,
        #: which is how it was asked for until 2026-12-13. That tied it to the end-of-turn
        #: model having loaded: without the model a puck the server hears lost the fence that
        #: keeps a TV out of the listening after an answer, and nothing said so.
        self.talker_floor = patient if talker_floor is None else talker_floor
        #: Talking before this much audio doesn't set the talker's level: music was playing
        #: when the run began, and the first moments are still the music at full volume.
        self.talker_after_frames = int(talker_after_seconds * 1000 / FRAME_MS)
        #: Patient: "pause" at each look, and the end only after the long quiet.
        self.patient = patient
        if patient:
            end_silence_seconds = max(end_silence_seconds, PATIENT_END_SILENCE_SECONDS)
        self.look_frames = tuple(int(seconds * 1000 / FRAME_MS) for seconds in PAUSE_LOOK_SECONDS) if patient else ()
        self.min_loud_rms = min_loud_rms
        #: The talker's own level (RMS), once they have said enough to know it; 0 until then.
        #: A run that heard the name first sets it from the name.
        self.talker = 0.0
        self._talker_frames = 0
        self.end_silence_frames = max(1, int(end_silence_seconds * 1000 / FRAME_MS))
        self.max_frames = int(max_seconds * 1000 / FRAME_MS)
        self.min_speech_frames = max(1, int(min_speech_seconds * 1000 / FRAME_MS))
        #: Hears whether the sound is a voice; None: loudness alone.
        self.speech = speech
        #: The room's quiet level (RMS), followed down at once and up slowly.
        self.quiet: float | None = None
        #: True between "speech" and the end of that burst.
        self.talking = False
        #: Set once a verdict ("end" or "empty") has been given: nothing more is judged.
        self.verdict: str | None = None
        #: True when the verdict came from the length limit, with the sound still going.
        self.ran_out = False
        self._carry = b""
        self._frames = 0
        self._loud_run = 0
        self._quiet_run = 0
        self._loud_frames = 0

    @property
    def seconds(self) -> float:
        """How much audio has been judged."""
        return self._frames * FRAME_MS / 1000

    def knows_talker(self, level: float) -> None:
        """The talker's level is already known (from their saying the name)."""
        if level > 0:
            self.talker = level
            self._talker_frames = TALKER_FRAMES

    def hold_end(self, seconds: float) -> None:
        """Wait at least this much quiet before ending, from now on in this run (the words
        so far plainly stop mid-sentence: `StreamRun._ask`)."""
        self.end_silence_frames = max(self.end_silence_frames, int(seconds * 1000 / FRAME_MS))

    @property
    def heard_until(self) -> int:
        """The frame the last sound counted as talking was in: it moves when they talk again."""
        return self._frames - self._quiet_run

    @property
    def quiet_seconds(self) -> float:
        """How long it has been quiet since the last of the talking."""
        return self._quiet_run * FRAME_MS / 1000

    def feed(self, pcm: bytes) -> str | None:
        """Judge more of the microphone. Returns "speech", "pause" (patient only), "end", "empty" or None."""
        if self.verdict is not None:
            return None
        data = self._carry + pcm
        usable = len(data) - len(data) % FRAME_BYTES
        self._carry = data[usable:]
        news: str | None = None
        for start in range(0, usable, FRAME_BYTES):
            change = self._frame(data[start : start + FRAME_BYTES])
            if change in ("end", "empty"):
                self.verdict = change
                self._carry = b""
                return change
            news = change or news
        return news

    def _frame(self, frame: bytes) -> str | None:
        """Judge one frame."""
        self._frames += 1
        level = _rms(frame)
        if self.quiet is None:
            self.quiet = min(level, MAX_QUIET_RMS)
        loud = level >= max(self.min_loud_rms, self.quiet * LOUD_RATIO, self.talker * TALKER_SHARE if self.talker_floor else 0.0)
        if self.speech is not None:
            # Fed every frame, loud or not, so its memory of the room stays whole.
            chance = self.speech.feed(frame)
            loud = loud and chance >= (SPEECH_STAY if self.talking else SPEECH_START)
        if not self.talking and not loud:
            # The room's own level: down at once, up slowly, never as high as a voice.
            self.quiet = level if level < self.quiet else min(MAX_QUIET_RMS, self.quiet + (level - self.quiet) * 0.05)
        change: str | None = None
        if loud:
            self._loud_run += 1
            self._quiet_run = 0
            if self.talking:
                self._loud_frames += 1
                if self._talker_frames < TALKER_FRAMES and self._frames >= self.talker_after_frames:
                    # The first third of a second of talking says how loud this person is.
                    self._talker_frames += 1
                    self.talker += (level - self.talker) / self._talker_frames
            elif self._loud_run >= START_FRAMES:
                self.talking = True
                self._loud_frames = self._loud_run
                change = "speech"
        else:
            self._loud_run = 0
            self._quiet_run += 1
            if self.talking and self._quiet_run >= self.end_silence_frames:
                if self._loud_frames >= self.min_speech_frames:
                    return "end"
                # A blip, not a command: keep waiting for one.
                self.talking = False
                self._loud_frames = 0
            elif self.talking and self._quiet_run in self.look_frames and self._loud_frames >= self.min_speech_frames:
                change = "pause"
        if self._frames >= self.max_frames:
            self.ran_out = self.talking
            return "end" if self.talking and self._loud_frames >= self.min_speech_frames else "empty"
        if not self.talking and self._frames >= self.no_speech_frames:
            return "empty"
        return change


def pcm_to_wav(pcm: bytes, rate: int = MIC_RATE) -> bytes:
    """Wrap 16-bit mono PCM as a WAV file (what the speech model is handed)."""
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm[: len(pcm) // 2 * 2])
    return out.getvalue()


# ---------------------------------------------------------------------------- encoding


class Encoder(Protocol):
    """Turns the voice worker's PCM (24 kHz, 16-bit, mono) into what the puck is served."""

    content_type: str
    extension: str

    def start(self) -> bytes:
        """The bytes that open the file (its header)."""
        ...

    def encode(self, pcm: bytes) -> bytes:
        """More audio in; whatever is ready to send out (possibly nothing yet)."""
        ...

    def finish(self) -> bytes:
        """No more audio: the bytes still held back."""
        ...


class WavEncoder:
    """A WAV file of unknown length: a header, then the PCM as it is.

    The length fields hold 0xFFFFFFFF, which the firmware's WAV decoder reads as "until the
    stream ends". The stock firmware is NOT built with that decoder (only FLAC and MP3), so
    this is for firmware rebuilt with `audio: codecs: wav:`.
    """

    content_type = "audio/wav"
    extension = "wav"

    def __init__(self, rate: int = AUDIO_RATE) -> None:
        self.rate = rate

    def start(self) -> bytes:
        unknown = 0xFFFFFFFF
        return (
            b"RIFF" + struct.pack("<I", unknown) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, self.rate, self.rate * 2, 2, 16)
            + b"data" + struct.pack("<I", unknown)
        )  # fmt: skip

    def encode(self, pcm: bytes) -> bytes:
        return pcm

    def finish(self) -> bytes:
        return b""


class _Sink:
    """Where PyAV writes the encoded file: a list of pieces, with no way to seek back."""

    def __init__(self) -> None:
        self.pieces: list[bytes] = []

    def write(self, data: Any) -> int:
        self.pieces.append(bytes(data))
        return len(data)

    def take(self) -> bytes:
        data = b"".join(self.pieces)
        self.pieces.clear()
        return data


class FlacEncoder:
    """FLAC through PyAV (ffmpeg's encoder, which is also what Home Assistant feeds a puck).

    The audio is resampled to 48 kHz first: the puck's announcement pipeline declares
    FLAC, mono, 48 kHz, and Home Assistant converts everything to exactly that. PyAV comes
    with faster-whisper, so nothing new is installed; it is imported here, on first use.
    """

    content_type = "audio/flac"
    extension = "flac"

    def __init__(self, rate: int = AUDIO_RATE, out_rate: int = PUCK_RATE) -> None:
        import av  # lazily: only a bridge with pucks pays for it

        self._av = av
        self.rate = rate
        self._sink = _Sink()
        # flush_packets: each frame leaves as it is made, instead of waiting in ffmpeg's buffer.
        self._container = av.open(self._sink, mode="w", format="flac", options={"flush_packets": "1"}, buffer_size=4096)
        self._stream = self._container.add_stream("flac", rate=out_rate)
        self._stream.layout = "mono"
        self._stream.format = "s16"
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=out_rate)
        self._closed = False

    def start(self) -> bytes:
        self._container.start_encoding()
        return self._sink.take()

    def _push(self, frame: Any) -> None:
        """One frame (or None, to drain) through the resampler, the encoder and the file."""
        for resampled in self._resampler.resample(frame):
            for packet in self._stream.encode(resampled):
                self._container.mux(packet)

    def encode(self, pcm: bytes) -> bytes:
        if self._closed or len(pcm) < 2:
            return b""
        frame = self._av.AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.planes[0].update(pcm[: len(pcm) // 2 * 2])
        frame.sample_rate = self.rate
        self._push(frame)
        return self._sink.take()

    def finish(self) -> bytes:
        if self._closed:
            return b""
        self._closed = True
        try:
            self._push(None)
            for packet in self._stream.encode(None):
                self._container.mux(packet)
            self._container.close()
        except Exception:  # an encoder that was never fed: there is nothing to finish
            pass
        return self._sink.take()


def make_encoder(audio_format: str, log: EmberLogger) -> Encoder:
    """The encoder for the configured format. FLAC falls back to WAV when PyAV is missing."""
    if audio_format == "wav":
        return WavEncoder()
    try:
        return FlacEncoder()
    except Exception as exc:  # no PyAV, or one too old for this
        log.error("satellite.flac_unavailable", why=type(exc).__name__, detail=str(exc)[:200], hint="serving WAV instead")
        return WavEncoder()


# ---------------------------------------------------------------------------- one reply


class AudioStream:
    """One reply on its way to a puck: PCM in as it is synthesized, an encoded file out.

    `feed`, `finish` and `abort` are called by the run that owns the reply; the server's
    response reads with `take`. Everything happens on the event loop.
    """

    def __init__(self, token: str, url: str, encoder: Encoder) -> None:
        self.token = token
        #: The address the puck is told to fetch.
        self.url = url
        self.encoder = encoder
        #: Seconds of audio handed to the encoder so far, the silence included.
        self.seconds = 0.0
        #: Seconds of that which were silence added to keep the puck fed.
        self.padded = 0.0
        #: PCM bytes of speech taken in.
        self.speech_bytes = 0
        #: No more audio will come.
        self.ended = False
        #: The reply was dropped: the response stops at once.
        self.aborted = False
        #: Set when a puck asks for the address.
        self.fetched = asyncio.Event()
        #: Set when the response is over, however it ended.
        self.done = asyncio.Event()
        #: The puck closed the connection before the end (a stop on the device, or a fault there).
        self.hung_up = False
        #: When the stream was made (a reply nobody fetches is forgotten).
        self.created = time.monotonic()
        #: When speech last arrived (silence is only added once the voice has gone quiet).
        self.fed_at = self.created
        self._out: deque[bytes] = deque()
        self._carry = b""
        self._push(encoder.start())

    def _push(self, data: bytes) -> None:
        if data:
            self._out.append(data)

    def feed(self, pcm: bytes) -> None:
        """More speech (24 kHz, 16-bit, mono). An odd byte is kept for the next piece."""
        if self.ended or not pcm:
            return
        data = self._carry + pcm
        usable = len(data) - len(data) % 2
        self._carry = data[usable:]
        if usable:
            self.fed_at = time.monotonic()
            self.speech_bytes += usable
            self.seconds += usable / (AUDIO_RATE * 2)
            self._push(self.encoder.encode(data[:usable]))

    def pad(self, seconds: float = PAD_SECONDS) -> None:
        """Add silence, so the puck's player has something to play while the next sentence is made."""
        if self.ended:
            return
        self.seconds += seconds
        self.padded += seconds
        self._push(self.encoder.encode(bytes(int(AUDIO_RATE * seconds) * 2)))

    def finish(self) -> None:
        """The reply is complete: what the encoder still holds goes out, then the response ends."""
        if not self.ended:
            self.ended = True
            self._push(self.encoder.finish())

    def abort(self) -> None:
        """Drop the reply (the person stopped it, or the run failed)."""
        if not self.ended:
            self.ended = True
            self.encoder.finish()
        self.aborted = True
        self._out.clear()
        if not self.fetched.is_set():
            self.done.set()  # nobody is reading: there is no response to wait for

    def take(self) -> bytes:
        """Everything ready to send."""
        data = b"".join(self._out)
        self._out.clear()
        return data


# ---------------------------------------------------------------------------- the server


class AudioServer:
    """The HTTP server a puck fetches speech from. Plain HTTP, one address per reply.

    Each reply gets a random address that works once and is forgotten when the reply ends.
    Nothing else is served except `/ping`, which answers `ember` so the port forward can be
    checked from Windows before a puck exists.
    """

    def __init__(self, bind: str, port: int, public_url: str, audio_format: str, log: EmberLogger) -> None:
        self.bind = bind
        self.port = port
        self.public_url = public_url.rstrip("/")
        self.audio_format = audio_format
        self.log = log
        self._server: asyncio.Server | None = None
        self._streams: dict[str, AudioStream] = {}
        self._responses: set[asyncio.Task[None]] = set()

    @property
    def running(self) -> bool:
        return self._server is not None

    async def start(self) -> None:
        """Begin listening. Raises OSError when the port is taken."""
        self._server = await asyncio.start_server(self._accept, self.bind, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        if not self.public_url:
            # Good enough for a test on this machine; a puck can't reach it.
            self.public_url = f"http://127.0.0.1:{self.port}"
            self.log.warning("satellite.no_audio_url", hint="set satellite_audio_url to the address a puck can reach")
        self.log.info("satellite.audio_server", bind=self.bind, port=self.port, url=self.public_url, format=self.audio_format)

    async def stop(self) -> None:
        """Stop listening and end every response."""
        for stream in list(self._streams.values()):
            stream.abort()
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2.0)
            except (asyncio.TimeoutError, OSError):
                pass
            self._server = None
        for task in list(self._responses):
            task.cancel()
        await asyncio.gather(*self._responses, return_exceptions=True)
        self._streams.clear()

    def open(self) -> AudioStream:
        """A new reply, with its own address."""
        self._forget_stale()
        encoder = make_encoder(self.audio_format, self.log)
        token = secrets.token_urlsafe(24)
        stream = AudioStream(token, f"{self.public_url}{STREAM_PATH}{token}.{encoder.extension}", encoder)
        self._streams[token] = stream
        return stream

    def close(self, stream: AudioStream) -> None:
        """Forget a reply (its address stops working)."""
        if not stream.ended:
            stream.abort()
        self._streams.pop(stream.token, None)

    def _forget_stale(self) -> None:
        """Drop replies that were never fetched and never closed (a run that died oddly)."""
        now = time.monotonic()
        for token, stream in list(self._streams.items()):
            if not stream.fetched.is_set() and now - stream.created > UNFETCHED_SECONDS:
                stream.abort()
                del self._streams[token]

    # ------------------------------------------------------------------ requests

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """One connection: one request, one response, then closed."""
        task = asyncio.current_task()
        if task is not None:
            self._responses.add(task)
        try:
            await self._respond(reader, writer)
        except (ConnectionError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        except asyncio.CancelledError:
            pass  # the server is stopping
        except Exception as exc:  # a bug here must not take the bridge down
            self.log.error("satellite.audio_response_crashed", why=type(exc).__name__, detail=str(exc)[:200])
        finally:
            if task is not None:
                self._responses.discard(task)
            writer.close()

    async def _respond(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), REQUEST_TIMEOUT_SECONDS)
        try:
            method, target, _version = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
        except ValueError:
            await self._plain(writer, 400, "Bad request")
            return
        path = target.split("?", 1)[0]
        if method not in ("GET", "HEAD"):
            await self._plain(writer, 405, "Method not allowed")
            return
        if path == "/ping":
            await self._plain(writer, 200, "ember", body=method == "GET")
            return
        stream = self._streams.get(path[len(STREAM_PATH) :].rsplit(".", 1)[0]) if path.startswith(STREAM_PATH) else None
        if stream is None or stream.aborted:
            await self._plain(writer, 404, "Not found")
            return
        headers = (
            "HTTP/1.1 200 OK\r\n"
            f"Content-Type: {stream.encoder.content_type}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n"
        )
        if method == "HEAD":
            writer.write((headers + "\r\n").encode("ascii"))
            await writer.drain()
            return
        if stream.fetched.is_set():
            await self._plain(writer, 409, "Already fetched")
            return
        stream.fetched.set()
        writer.write((headers + "Transfer-Encoding: chunked\r\n\r\n").encode("ascii"))
        try:
            await self._send(stream, reader, writer)
        finally:
            stream.done.set()

    async def _plain(self, writer: asyncio.StreamWriter, status: int, text: str, body: bool = True) -> None:
        """A short text answer."""
        data = (text + "\n").encode("utf-8")
        writer.write(
            f"HTTP/1.1 {status} {text}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {len(data)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode("ascii")
        )
        if body:
            writer.write(data)
        await writer.drain()

    async def _send(self, stream: AudioStream, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Send one reply as it is made, in HTTP chunks, never letting the puck run dry."""
        began: float | None = None
        try:
            while True:
                if stream.aborted:
                    return  # no closing chunk: the puck sees the line drop and stops
                data = stream.take()
                if data:
                    writer.write(b"%x\r\n%s\r\n" % (len(data), data))
                    await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT_SECONDS)
                    if began is None:
                        began = time.monotonic()
                    continue
                if stream.ended:
                    break
                if reader.at_eof() or writer.is_closing():
                    raise ConnectionResetError
                # Nothing ready. The puck plays in real time from the moment it got the first
                # piece: when it is about to run out and the voice has gone quiet (between
                # sentences, or while Claude uses a tool), give it silence.
                now = time.monotonic()
                if began is not None and stream.seconds - (now - began) < LOW_WATER_SECONDS and now - stream.fed_at >= STALL_SECONDS:
                    if stream.padded >= MAX_PAD_SECONDS:
                        self.log.warning("satellite.audio_starved", seconds=round(stream.seconds, 1))
                        stream.finish()
                        continue
                    stream.pad()
                    continue
                await asyncio.sleep(POLL_SECONDS)
            writer.write(b"0\r\n\r\n")
            await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT_SECONDS)
        except (ConnectionError, asyncio.TimeoutError):
            # The puck hung up (stopped on the device) or stopped reading.
            stream.hung_up = True
            if not stream.ended:
                stream.abort()
