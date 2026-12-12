"""Voice PE pucks: Ember on a Home Assistant Voice Preview Edition, without Home Assistant.

NEVER RUN ON A REAL PUCK. This was written from the firmware's and the client library's
source (docs/ember-satellite.md has the links) and is tested against a fake puck only.

The puck runs ESPHome. Its firmware hears the wake word itself, then asks whoever is
connected to its native API (TCP 6053) to be its voice assistant: it streams the microphone
over that connection and waits to be told what is happening. Home Assistant normally plays
that part. Here the bridge does:

    puck: "start"  (wake word, the button, or a follow-up)
    bridge: RUN_START {url}, STT_START              ring: waiting for the command
    puck: microphone audio, 16 kHz, until told to stop
    bridge: STT_VAD_START                           ring: listening
    bridge: STT_VAD_END                             ring: thinking; the puck stops its microphone
    bridge: STT_END {text}, INTENT_START
    bridge: INTENT_PROGRESS {tts_start_streaming}   ring: replying; the puck fetches the url
    bridge: (the rest of the reply goes into that same fetch as it is synthesized)
    bridge: INTENT_END {conversation_id, continue_conversation}
    bridge: TTS_START {text}, TTS_END {url}, RUN_END
    puck: plays to the end, then listens again by itself when continue_conversation was 1

The pieces that hear, think and speak are the bridge's own (`Hearing`, `Brain`, `Speaker`),
exactly as a turn from the hub uses them. What differs is where the words come from and
where the speech goes: nothing here touches the hub's turn API, and a puck turn has no hub
turn id (its tool calls carry `turn_id: null`).

One connection per puck, kept for ever: when a puck is off or unreachable the bridge tries
again, 2 seconds doubling to 60, and everything else carries on.

`aioesphomeapi` is imported only when a puck is configured (`EsphomeLink`), so a bridge
without pucks never needs it.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import secrets
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable, Protocol

from .config import SatelliteConfig
from .hub import HubRefused, HubUnavailable
from .log import EmberLogger
from .satellite_audio import (
    FOLLOW_UP_NO_SPEECH_SECONDS,
    NO_SPEECH_SECONDS,
    AudioServer,
    AudioStream,
    Endpointer,
    SpeechDetector,
    pcm_to_wav,
)
from .sentences import SentenceSplitter, asks_question, speakable
from .service import Backoff
from .stt import SttError
from .tools import TurnContext
from .tts import Speaker
from .turn import SORRY_BROKEN, SORRY_HEARING, SORRY_THINKING, Parts, identify_speaker, speaker_from_voice
from .wake import strip_wake

#: Waits between tries while a puck can't be reached.
RECONNECT_FIRST_SECONDS = 2.0
RECONNECT_LAST_SECONDS = 60.0
#: The longest a connection attempt, and the first question after it, may take.
CONNECT_TIMEOUT_SECONDS = 15.0
#: While someone teaches Penelope their voice (Settings), the pucks stop listening for her
#: name this long after each recording reaches the bridge: the training has people say
#: "Penelope" over and over, and every one woke the puck and the wall (2026-12-11).
TEACHING_HUSH_SECONDS = 90.0
INFO_TIMEOUT_SECONDS = 10.0
#: A microphone that sends nothing for this long has stopped (the puck is gone or stuck).
AUDIO_GAP_SECONDS = 3.0
#: The longest one run may take from wake word to the last event.
MAX_RUN_SECONDS = 240.0
#: How long the puck has to start fetching a finished reply before the log says it can't.
FETCH_GRACE_SECONDS = 5.0
#: How long past a reply's own length its address is kept alive.
LINGER_EXTRA_SECONDS = 20.0
#: The most text put in one event (the firmware only shows it to its own automations).
MAX_EVENT_TEXT = 500
#: How long a run waits for the hub's word on the household before answering without it.
HOUSEHOLD_WAIT_SECONDS = 2.0
#: How long a run waits for the hub to say whether a screen speaks for the puck.
RELAY_WAKE_WAIT_SECONDS = 3.0
#: One wait, in seconds, for the screen to finish saying a relayed answer (asked again until it has).
RELAY_PLAYED_WAIT_SECONDS = 60
#: Silence the puck plays at the end of a relayed answer that asked a question, so it
#: listens for the reply by itself (the firmware listens again only after playing something).
RELAY_CUE_SECONDS = 0.3

#: Tasks started and not awaited (asyncio keeps only a weak reference to a running task).
_BACKGROUND: set[asyncio.Task[Any]] = set()


def keep_running(work: Awaitable[Any]) -> None:
    """Start `work` on its own and hold on to it until it ends."""
    task = asyncio.ensure_future(work)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


#: The feature bit a device sets when it has a voice assistant at all.
FEATURE_VOICE_ASSISTANT = 1


class Event(IntEnum):
    """The voice assistant events a server sends a puck, by ESPHome's own numbers (api.proto)."""

    ERROR = 0
    RUN_START = 1
    RUN_END = 2
    STT_START = 3
    STT_END = 4
    INTENT_START = 5
    INTENT_END = 6
    TTS_START = 7
    TTS_END = 8
    STT_VAD_START = 11
    STT_VAD_END = 12
    INTENT_PROGRESS = 100


class LinkError(Exception):
    """A puck couldn't be connected to. `reason` is one short word for the log.

    `unreachable` (off, wrong address, no route), `bad_key` (the encryption key isn't the
    puck's), `needs_key` (the puck has a key and none is configured), `no_encryption` (the
    puck answered without encryption to a connection made with a key), `no_library`
    (aioesphomeapi isn't installed), `failed` (anything else).
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class PuckInfo:
    """What a puck says about itself when asked."""

    name: str = ""
    friendly_name: str = ""
    esphome_version: str = ""
    #: The firmware project and its version ("home-assistant-voice-pe", "26.9.0").
    project: str = ""
    firmware: str = ""
    #: ESPHome's voice assistant feature bits (1 = it has one at all).
    voice_flags: int = 0
    #: True when the firmware was built with API encryption.
    encryption: bool = False


@dataclass(frozen=True)
class WakeWords:
    """The wake words built into a puck's firmware, and the ones it is listening for."""

    #: id -> the phrase ("hey_jarvis" -> "Hey Jarvis").
    available: dict[str, str] = field(default_factory=dict)
    active: tuple[str, ...] = ()


#: Called when a puck asks to start: (conversation id, flags, audio settings, wake word phrase)
#: -> 0 for "send the microphone over this connection", None for "can't".
StartHandler = Callable[[str, int, Any, "str | None"], Awaitable["int | None"]]


class Link(Protocol):
    """A connection to one puck, as the rest of this module uses it. Tests hand in a fake."""

    async def connect(self, on_lost: Callable[[bool], Awaitable[None]]) -> None:
        """Connect, or raise LinkError. `on_lost` is called once the connection ends."""
        ...

    async def device_info(self) -> PuckInfo: ...

    def subscribe(
        self,
        *,
        on_start: StartHandler,
        on_stop: Callable[[bool], Awaitable[None]],
        on_audio: Callable[..., Awaitable[None]],
        on_announce_finished: Callable[[Any], Awaitable[None]],
    ) -> Callable[[], None]:
        """Become the puck's voice assistant. Returns the call that undoes it."""
        ...

    def send_event(self, event: Event, data: dict[str, str] | None = None) -> None: ...

    async def wake_words(self, choose: str = "") -> WakeWords:
        """What the puck can listen for and what it does. `choose` (an id) is made the one
        it listens for first, when the puck has it. Only answered after `subscribe`: the
        firmware tells nobody but its voice assistant."""
        ...

    async def listen_for(self, ids: tuple[str, ...]) -> None:
        """Make these the wake words the puck listens for; none switches them all off. The
        firmware keeps the choice across restarts (`wake_words` sets it back at connect)."""
        ...

    async def disconnect(self) -> None: ...


class EsphomeLink:
    """The real connection: aioesphomeapi's client, imported here and nowhere else.

    `noise_psk` overrides the configured key: adoption connects with the all-zeros key, or
    with "" for no encryption at all. None means the configured key.
    """

    def __init__(self, settings: SatelliteConfig, noise_psk: str | None = None) -> None:
        try:
            import aioesphomeapi
        except ImportError as exc:
            raise LinkError("no_library", "aioesphomeapi isn't installed; see requirements.txt") from exc
        self._api = aioesphomeapi
        self._client = aioesphomeapi.APIClient(
            settings.host,
            settings.port,
            None,
            client_info="ember-bridge",
            noise_psk=(settings.encryption_key if noise_psk is None else noise_psk) or None,
        )

    def _error(self, exc: BaseException) -> LinkError:
        """The library's error as one of ours."""
        core = self._api.core
        if isinstance(exc, core.RequiresEncryptionAPIError):
            return LinkError("needs_key", "the puck has an encryption key and none is configured")
        if isinstance(exc, core.InvalidEncryptionKeyAPIError):
            return LinkError("bad_key", "the configured encryption key isn't the puck's")
        if isinstance(exc, core.EncryptionPlaintextAPIError):
            return LinkError("no_encryption", "the puck answered without encryption")
        if isinstance(exc, (core.APIConnectionError, OSError, asyncio.TimeoutError)):
            return LinkError("unreachable", type(exc).__name__)
        return LinkError("failed", type(exc).__name__)

    async def connect(self, on_lost: Callable[[bool], Awaitable[None]]) -> None:
        try:
            await self._client.connect(on_stop=on_lost, login=True, log_errors=False)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc

    async def device_info(self) -> PuckInfo:
        try:
            info = await self._client.device_info()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc
        return PuckInfo(
            name=str(getattr(info, "name", "")),
            friendly_name=str(getattr(info, "friendly_name", "")),
            esphome_version=str(getattr(info, "esphome_version", "")),
            project=str(getattr(info, "project_name", "")),
            firmware=str(getattr(info, "project_version", "")),
            voice_flags=int(getattr(info, "voice_assistant_feature_flags", 0) or 0),
            encryption=bool(getattr(info, "api_encryption_supported", False)),
        )

    def subscribe(
        self,
        *,
        on_start: StartHandler,
        on_stop: Callable[[bool], Awaitable[None]],
        on_audio: Callable[..., Awaitable[None]],
        on_announce_finished: Callable[[Any], Awaitable[None]],
    ) -> Callable[[], None]:
        # Passing an audio handler is what asks for the microphone over this connection
        # rather than over UDP.
        return self._client.subscribe_voice_assistant(
            handle_start=on_start,
            handle_stop=on_stop,
            handle_audio=on_audio,
            handle_announcement_finished=on_announce_finished,
        )

    def send_event(self, event: Event, data: dict[str, str] | None = None) -> None:
        self._client.send_voice_assistant_event(self._api.VoiceAssistantEventType(int(event)), data)

    async def wake_words(self, choose: str = "") -> WakeWords:
        try:
            answer = await self._client.get_voice_assistant_configuration(timeout=INFO_TIMEOUT_SECONDS)
            available = {word.id: word.wake_word for word in answer.available_wake_words}
            active = tuple(answer.active_wake_words)
            if choose and choose in available and active != (choose,):
                # The firmware keeps one active at a time, and remembers it across restarts.
                await self._client.set_voice_assistant_configuration([choose])
                active = (choose,)
            return WakeWords(available, active)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc

    async def listen_for(self, ids: tuple[str, ...]) -> None:
        try:
            await self._client.set_voice_assistant_configuration(list(ids))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc

    async def set_key(self, key_b64: str) -> bool:
        """Give the puck its encryption key (base64 of 32 bytes). True when it kept it."""
        try:
            return bool(await self._client.noise_encryption_set_key(key_b64.encode("ascii")))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc

    async def disconnect(self) -> None:
        try:
            await self._client.disconnect(force=True)
        except Exception:  # already gone
            pass


#: Makes the connection for one puck.
LinkFactory = Callable[[SatelliteConfig], Link]


class PuckRun:
    """One run on one puck: from "start" to the last event, then until the reply is fetched."""

    def __init__(self, satellite: "Satellite", conversation_id: str, follow_up: bool, wake_word: str | None) -> None:
        self.satellite = satellite
        self.parts = satellite.parts
        settings = satellite.settings
        #: The bridge's own id for the run. The hub never sees it.
        self.id = "s_" + secrets.token_hex(8)
        #: The puck hands back the id it was given for five minutes, so a second question
        #: soon after the first lands in the same conversation.
        self.conversation = conversation_id or f"sat_{settings.name}_{secrets.token_hex(6)}"
        self.follow_up = follow_up
        self.wake_word = wake_word
        self.log = satellite.log.child(run=self.id)
        #: What Claude and the tools are told about the turn. No hub turn id: the hub never saw it.
        self.context = TurnContext(turn_id=None, device=settings.label())
        self.turn: dict[str, Any] = {
            "id": self.id,
            "conversation": self.conversation,
            "kind": "satellite",
            "device": settings.label(),
            "speaker": {"name": settings.speaker} if settings.speaker else None,
            "household": None,
        }
        self.endpointer = Endpointer(
            no_speech_seconds=FOLLOW_UP_NO_SPEECH_SECONDS if follow_up else NO_SPEECH_SECONDS,
            speech=satellite.speech() if satellite.speech else None,
        )
        self.stream: AudioStream | None = None
        self.speaker: Speaker | None = None
        self.task: asyncio.Task[None] | None = None
        #: How the run ended, for the log and the tests.
        self.outcome = ""
        #: Seconds from the start to each milestone.
        self.marks: dict[str, float] = {}
        self._began = time.monotonic()
        self._pcm = bytearray()
        self._listening = True
        self._verdict: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._last_audio = time.monotonic()
        self._vad_started = False
        #: The puck has been told to fetch the reply.
        self._announced = False
        #: A reply was made and handed over: its address stays alive until the puck has it all.
        self._reply_made = False
        #: Claude is being asked right now (stopping then must kill its process).
        self._answering = False
        #: The person stopped the run on the puck.
        self._stopped = False
        #: RUN_END went out (or the run was dropped): nothing more is sent.
        self._closed = False
        #: A newer run took over, or the connection is gone: send nothing at all.
        self._silent = False
        self._watcher: asyncio.Task[None] | None = None
        #: The read of the household block, started while the person is still talking.
        self._household: asyncio.Task[dict[str, Any] | None] | None = None
        #: The hub told the screen that speaks for this puck that it heard the name: how many
        #: screens heard it (0: none open, so the puck answers by itself).
        self._screen_wake: asyncio.Task[int] | None = None
        #: The hub turn a screen is saying (relayed runs only).
        self.relay_id: str | None = None

    # ------------------------------------------------------------------ from the puck

    def start(self) -> None:
        """Begin (called from the puck's "start", before it is answered).

        RUN_START and STT_START go out here, ahead of anything the microphone can cause.
        They reach the puck before the answer to its "start" does; the firmware only stores
        the address and moves the ring for these two, whatever state it is in.
        """
        self.stream = self.satellite.audio.open()
        # The address goes out now, so the puck can start fetching the moment it is told to.
        self._send(Event.RUN_START, {"url": self.stream.url})
        self._send(Event.STT_START)
        self.task = asyncio.create_task(self._main(), name=f"ember-satellite-run-{self.satellite.settings.name}")

    def hear(self, pcm: bytes) -> None:
        """More of the microphone. Called in order, so nothing here may wait."""
        if not self._listening:
            return
        self._last_audio = time.monotonic()
        self._pcm.extend(pcm)
        change = self.endpointer.feed(pcm)
        if change == "speech" and not self._vad_started:
            self._vad_started = True
            self._mark("speech_start")
            self._send(Event.STT_VAD_START)
        elif change in ("end", "empty"):
            self._settle(change)

    def device_stopped(self, abort: bool) -> None:
        """The puck stopped: `abort` for the button, a wake word or "stop"; otherwise its microphone closed."""
        if self._closed:
            return  # the echo of our own ERROR or RUN_END
        if abort:
            self.stop("stopped on the puck")
        elif self._listening:
            self._settle("end" if self.endpointer.talking else "empty")

    def played(self) -> None:
        """The puck says it finished playing the reply."""
        self._mark("played")

    def stop(self, why: str) -> None:
        """The person stopped it: end all work now. The puck is still told the run is over."""
        if self._closed or self._stopped:
            return
        self._stopped = True
        self.log.info("satellite.run_stopped", why=why)
        if self.relay_id is not None:
            # The screen is saying the answer: it stops too.
            keep_running(self._stop_screen(self.relay_id))
        self._halt()

    def drop(self) -> None:
        """A newer run took over, or the connection is gone: end all work and send nothing."""
        self._silent = True
        self._closed = True
        self._halt()

    def _halt(self) -> None:
        """Stop hearing, thinking and speaking."""
        self.context.cancelled = True
        if self._answering:
            self.parts.brain.stop(self.conversation)
        if self.speaker is not None:
            self.speaker.cancel()
        if self.stream is not None and not self.stream.ended:
            self.stream.abort()
        self._listening = False
        if self.task is not None and not self.task.done():
            self.task.cancel()

    # ------------------------------------------------------------------ small pieces

    def _mark(self, name: str) -> None:
        self.marks.setdefault(name, round(time.monotonic() - self._began, 3))

    def _settle(self, verdict: str) -> None:
        """The listening is over, one way or another."""
        self._listening = False
        if not self._verdict.done():
            self._verdict.set_result(verdict)

    def _send(self, event: Event, data: dict[str, str] | None = None) -> bool:
        """Send one event, unless the run is over."""
        if self._closed or self._silent:
            return False
        return self.satellite.send(event, data)

    def _fail(self, code: str, message: str) -> None:
        """Tell the puck the run failed (its ring pulses red, except for "nothing was said")."""
        self._send(Event.ERROR, {"code": code, "message": message})

    def _end(self) -> None:
        """RUN_END, once, and only while this is still the puck's current run."""
        if self._closed:
            return
        self._closed = True
        if not self._silent and self.satellite.current is self:
            self.satellite.send(Event.RUN_END, None)

    def _speech(self, event: dict[str, Any]) -> bool:
        """The speaker's events: audio goes into the reply the puck fetches. False = stop."""
        stream = self.stream
        if self._closed or stream is None or stream.aborted:
            return False
        if event.get("type") != "audio":
            return True
        try:
            pcm = base64.b64decode(event.get("b64") or "")
        except (binascii.Error, ValueError):
            return True
        stream.feed(pcm)
        if not self._announced and stream.speech_bytes:
            # The first audio exists: the puck starts fetching now, while the rest is made.
            # (The firmware gives a reply 2 seconds to start playing, so not earlier.)
            self._announced = True
            self._mark("first_audio")
            self._send(Event.INTENT_PROGRESS, {"tts_start_streaming": "1"})
        return True

    async def _watch(self, stream: AudioStream) -> None:
        """A puck that stops fetching mid-reply was stopped by hand: stop the work too."""
        await stream.done.wait()
        if stream.hung_up and not self._closed:
            self.stop("the puck stopped playing")

    # ------------------------------------------------------------------ the run

    async def _main(self) -> None:
        satellite = self.satellite
        self.log.info("satellite.run_start", conversation=self.conversation, follow_up=self.follow_up, wake_word=self.wake_word)
        try:
            try:
                async with asyncio.timeout(MAX_RUN_SECONDS):
                    self.outcome = await self._serve()
            except asyncio.CancelledError:
                self.outcome = "stopped" if self._stopped else "dropped"
            except TimeoutError:
                self.outcome = "timeout"
                self.log.warning("satellite.run_timeout", seconds=MAX_RUN_SECONDS)
                self._fail("timeout", SORRY_BROKEN)
            except Exception as exc:  # a bug must not leave the ring spinning
                self.outcome = "crashed"
                self.log.error("satellite.run_crashed", why=type(exc).__name__, detail=str(exc)[:200])
                self._fail("internal-error", SORRY_BROKEN)
            finally:
                if not self._reply_made:
                    if self.speaker is not None:
                        self.speaker.cancel()
                    if self.stream is not None:
                        self.stream.abort()
                self._end()
            if self._reply_made and self.stream is not None:
                await self._linger(self.stream)
        except asyncio.CancelledError:
            pass  # dropped while the reply was still being fetched
        finally:
            if self._watcher is not None:
                self._watcher.cancel()
            if self._household is not None:
                self._household.cancel()
            if self._screen_wake is not None:
                self._screen_wake.cancel()
            if self.stream is not None:
                satellite.audio.close(self.stream)
            if satellite.current is self:
                satellite.current = None
            self.log.info(
                "satellite.run_end", outcome=self.outcome, tools=self.context.calls,
                **{f"t_{name}": seconds for name, seconds in self.marks.items()},
                t_total=round(time.monotonic() - self._began, 3),
            )  # fmt: skip

    async def _listen(self) -> str:
        """Wait until the person has stopped talking: "end", or "empty" when nothing was said."""
        while True:
            try:
                return await asyncio.wait_for(asyncio.shield(self._verdict), AUDIO_GAP_SECONDS)
            except asyncio.TimeoutError:
                quiet_for = time.monotonic() - self._last_audio
                if quiet_for >= AUDIO_GAP_SECONDS:
                    self.log.warning("satellite.no_microphone", seconds=round(quiet_for, 1))
                    self._settle("end" if self.endpointer.talking else "empty")

    async def _serve(self) -> str:
        """Everything up to the last event. Returns how it went."""
        parts = self.parts
        assert self.stream is not None
        self._watcher = asyncio.create_task(self._watch(self.stream), name="ember-satellite-watch")
        # The voice loads (if it had unloaded) and a Claude process starts while the person talks.
        warm = asyncio.create_task(parts.voice.warm(), name="ember-warm")
        parts.brain.prepare(self.conversation)
        # A screen's turn arrives with the household in it. A puck's doesn't, so it is read
        # from the hub now, in the time the person takes to say what they want.
        self._household = asyncio.create_task(self._read_household(), name="ember-satellite-household")
        if self.satellite.settings.speak_on:
            # A screen speaks for this puck: it shows the listening and turns its music down now.
            self._screen_wake = asyncio.create_task(self._wake_screen(), name="ember-satellite-relay-wake")

        # ---- the words ----
        verdict = await self._listen()
        self._mark("speech_end")
        if verdict == "empty":
            # The microphone is still streaming, and RUN_END alone stops it and returns the
            # ring to idle. (STT_VAD_END first would strand the puck: the firmware ignores a
            # RUN_END that lands while it is still closing the microphone.)
            self.log.info("satellite.nothing_said", seconds=round(self.endpointer.seconds, 1))
            await self._screen_idle()
            return "nothing said"
        self._send(Event.STT_VAD_END)
        recording = pcm_to_wav(bytes(self._pcm))
        relayed = await self._relay(recording)
        if relayed is not None:
            return relayed
        # Who is talking, worked out while the words are (ember_bridge/voices.py).
        who = asyncio.create_task(identify_speaker(parts, recording, self.log), name="ember-satellite-who")
        try:
            transcript = await parts.stt.transcribe(recording)
        except SttError as exc:
            who.cancel()
            self.log.warning("stt.failed", why=str(exc))
            self.speaker = self._new_speaker(warm)
            self.speaker.say(SORRY_HEARING)
            return await self._finish_reply(SORRY_HEARING, False, "stt-failed", "apologized")
        self._mark("transcript")
        # The wake word was heard by the puck and is not in the recording, but a person who
        # says the name again ("Okay Nabu ... Ember, what's for dinner") shouldn't confuse Claude.
        words = strip_wake(transcript)
        self.log.info("satellite.heard", chars=len(words), seconds=round(self.endpointer.seconds, 1))
        self.log.debug("satellite.heard_words", text=words)
        if not words:
            who.cancel()
            # Past STT_VAD_END the firmware is waiting for an answer, and only ERROR is
            # honored in every state. This code is the one the stock ring does not flash red for.
            self._fail("stt-no-text-recognized", "No words were heard.")
            return "no words"
        self._send(Event.STT_END, {"text": words[:MAX_EVENT_TEXT]})
        self._send(Event.INTENT_START)
        self._know_household(await self._household)
        match = await who
        heard_as = speaker_from_voice(self.turn.get("household"), match) if match else None
        if heard_as is not None:
            # A clear voice match outranks the puck's configured owner.
            self.turn["speaker"] = heard_as
            self.log.info("satellite.speaker", member=match.key, score=match.score, margin=match.margin)

        # ---- the answer ----
        self.speaker = self._new_speaker(warm)
        splitter = SentenceSplitter()
        reply: list[str] = []
        new_stretch = True
        ok, error = False, "none"

        def speak(pieces: list[str]) -> None:
            for piece in pieces:
                text = speakable(piece)
                if text:
                    assert self.speaker is not None
                    self.speaker.say(text)

        self._answering = True
        try:
            async with aclosing(parts.brain.ask(self.turn, words, self.context)) as events:
                async for event in events:
                    if event.kind == "text":
                        text = event.text
                        if reply and not reply[-1].endswith((" ", "\n")) and new_stretch and not text.startswith((" ", "\n")):
                            text = " " + text  # words after a tool call don't run into the words before it
                        new_stretch = False
                        self._mark("first_text")
                        reply.append(text)
                        speak(splitter.feed(text))
                    elif event.kind == "break":
                        speak(splitter.flush())
                        new_stretch = True
                    elif event.kind == "done":
                        ok, error = event.ok, event.error
        finally:
            self._answering = False
        speak(splitter.flush())
        said = "".join(reply).strip()
        self.log.debug("satellite.reply_words", text=said)

        if not ok or not said:
            self.log.warning("brain.failed", why=error if not ok else "empty", chars=len(said))
            if not said:
                # Nothing was said at all: say why, in the same voice.
                self.speaker.say(SORRY_THINKING)
                return await self._finish_reply(SORRY_THINKING, False, "intent-failed", "apologized")
            # Some of the answer was spoken before it failed: that much stands.
            return await self._finish_reply(said, False, "intent-failed", "answered in part")
        self.log.info("satellite.reply", chars=len(said), refused_tools=len(self.context.refused))
        return await self._finish_reply(said, asks_question(said), "tts-failed", "answered")

    # ------------------------------------------------------------------ speaking on a screen
    # docs/ember-satellite.md, "Speaking on a screen". With `speak_on` set, the puck only
    # hears: the recording becomes a turn on the hub for that kind of screen, the bridge's own
    # turn loop answers it like any screen's turn, and the screen shows it and says the answer
    # through its own speaker. The puck's ring stays on "thinking" until the screen has
    # finished; when the answer asked a question the puck then listens for the reply.

    async def _wake_screen(self) -> int:
        """Tell the screen the puck heard the name. How many screens heard it (0 on any failure)."""
        device = self.satellite.settings.speak_on
        try:
            screens = await self.parts.hub.relay_event(device, "wake")
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("satellite.relay_unavailable", device=device, why=str(exc)[:120])
            return 0
        if not screens:
            self.log.info("satellite.no_screen", device=device, hint="the puck answers by itself")
        return screens

    async def _screens_awake(self) -> int:
        """How many screens heard the wake (0 when none, when it failed, or when it is slow)."""
        if self._screen_wake is None:
            return 0
        try:
            return await asyncio.wait_for(asyncio.shield(self._screen_wake), RELAY_WAKE_WAIT_SECONDS)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return 0

    async def _screen_idle(self) -> None:
        """Nothing is coming after all: the screen stops showing the listening."""
        if not await self._screens_awake():
            return
        try:
            await self.parts.hub.relay_event(self.satellite.settings.speak_on, "idle")
        except (HubUnavailable, HubRefused):
            pass  # the screen gives up on its own after 20 seconds

    def _stop_late(self, handing: "asyncio.Task[dict[str, Any] | None]") -> None:
        """The run was stopped while its question was being handed to the screen."""
        if handing.cancelled() or handing.exception() is not None:
            return
        made = handing.result()
        if made is not None and self._stopped:
            keep_running(self._stop_screen(str(made["id"])))

    async def _stop_screen(self, turn_id: str) -> None:
        try:
            await self.parts.hub.relay_stop(turn_id)
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("satellite.relay_stop_failed", why=str(exc)[:120])

    async def _relay(self, recording: bytes) -> str | None:
        """Hand the question to the screen and wait until it has said the answer.

        Returns how the run went, or None when no screen took it (the puck answers itself).
        """
        if not await self._screens_awake():
            return None
        settings = self.satellite.settings
        hub = self.parts.hub
        # The hub keeps a conversation only under its own ids; the puck hands back the last one it was given.
        known = self.conversation if self.conversation.startswith("c_") else None
        handing = asyncio.create_task(
            hub.relay_turn(settings.speak_on, recording, known, settings.speaker.casefold() or None),
            name="ember-satellite-relay-turn",
        )  # fmt: skip
        try:
            made = await asyncio.shield(handing)
        except asyncio.CancelledError:
            # Stopped while the question was on its way: once the hub has it, stop it there too.
            handing.add_done_callback(self._stop_late)
            raise
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("satellite.relay_failed", why=str(exc)[:120])
            made = None
        if made is None:
            await self._screen_idle()
            return None
        self.relay_id = str(made["id"])
        conversation = str(made.get("conversation") or self.conversation)
        self.log.info("satellite.relayed", device=settings.speak_on, turn=self.relay_id, conversation=conversation)
        # The bridge's turn loop answers it now; the puck waits, thinking, until the screen is done.
        while True:
            try:
                answer = await hub.relay_played(self.relay_id, RELAY_PLAYED_WAIT_SECONDS)
            except HubUnavailable:
                await asyncio.sleep(2.0)
                continue
            except HubRefused:
                answer = {"played": False, "ended": True}
            if answer.get("played") is True or answer.get("ended") is True:
                break
        self._mark("played_on_screen")
        played = answer.get("played") is True
        asks = played and answer.get("expects_reply") is True
        assert self.stream is not None
        if asks and self.satellite.current is self:
            # The firmware listens again only after playing a reply: a moment of silence is it.
            self.satellite.expecting_reply = conversation
            self._send(Event.INTENT_END, {"conversation_id": conversation, "continue_conversation": "1"})
            self.stream.pad(RELAY_CUE_SECONDS)
            self.stream.finish()
            self._reply_made = True
            self._send(Event.TTS_END, {"url": self.stream.url})
            return "answered on screen, listening"
        self._send(Event.INTENT_END, {"conversation_id": conversation, "continue_conversation": "0"})
        return "answered on screen" if played else "ended on screen"

    async def _read_household(self) -> dict[str, Any] | None:
        """The family's clock and members from the hub, or None when it can't be had in time.

        Without it the run still answers: Claude gets the home server's own clock and no
        names (`prompt.turn_note`).
        """
        try:
            return await asyncio.wait_for(self.parts.hub.household(), HOUSEHOLD_WAIT_SECONDS)
        except (HubUnavailable, HubRefused, asyncio.TimeoutError) as exc:
            self.log.warning("satellite.no_household", why=type(exc).__name__)
            return None

    def _know_household(self, household: dict[str, Any] | None) -> None:
        """Put the household in the turn, and turn a puck's owner into the member they are.

        A puck configured with `speaker` (one person's puck) then tells Claude that person's
        role too, so a kid's puck is answered as a kid is.
        """
        self.turn["household"] = household
        owner = self.satellite.settings.speaker.casefold()
        if not household or not owner:
            return
        for member in household.get("members") or []:
            if isinstance(member, dict) and owner in (str(member.get("name", "")).casefold(), str(member.get("key", "")).casefold()):
                self.turn["speaker"] = member
                return

    def _new_speaker(self, warm: "asyncio.Future[dict[str, Any] | None]") -> Speaker:
        """The speaker for this run's reply, already started."""
        speaker = Speaker(self.parts.voice, self._speech, self.log, ready=warm)
        speaker.start()
        return speaker

    async def _finish_reply(self, said: str, expects_reply: bool, code: str, outcome: str) -> str:
        """The reply's words are complete: tell the puck, and end the audio once it is all made.

        `code` is the error the puck is sent if no audio could be made at all; `outcome` is
        what the run is called in the log when it could.
        """
        assert self.speaker is not None and self.stream is not None
        # Every sentence has been handed to the voice: wait until the last of the audio is in
        # the reply. The puck has been fetching and playing since the first of it arrived.
        spoken = await self.speaker.finish()
        if not spoken:
            # The voice is down. A puck has no screen to fall back on: the ring pulses red.
            self.log.warning("satellite.no_voice")
            self._fail(code, "Ember's voice isn't working.")
            return "no voice"
        if expects_reply:
            self.satellite.expecting_reply = self.conversation
        # Sent while the reply is still open: the puck reads continue_conversation when
        # playback stops, and playback can't stop before `finish()` below ends the audio.
        self._send(
            Event.INTENT_END,
            {"conversation_id": self.conversation, "continue_conversation": "1" if expects_reply else "0"},
        )
        self._send(Event.TTS_START, {"text": said[:MAX_EVENT_TEXT]})
        self._send(Event.TTS_END, {"url": self.stream.url})
        self.stream.finish()
        self._reply_made = True
        self._mark("reply_made")
        return outcome

    async def _linger(self, stream: AudioStream) -> None:
        """Keep the reply's address alive until the puck has taken it all."""
        try:
            await asyncio.wait_for(stream.fetched.wait(), FETCH_GRACE_SECONDS)
        except asyncio.TimeoutError:
            self.log.error(
                "satellite.audio_not_fetched", url=self.satellite.audio.public_url,
                hint="the puck can't reach satellite_audio_url: check the Windows port forward and firewall rule",
            )  # fmt: skip
            return
        try:
            await asyncio.wait_for(stream.done.wait(), stream.seconds + LINGER_EXTRA_SECONDS)
        except asyncio.TimeoutError:
            self.log.warning("satellite.audio_slow", seconds=round(stream.seconds, 1))
        self._mark("reply_fetched")


class Satellite:
    """One puck: the connection, kept for ever, and the run it is serving."""

    def __init__(
        self,
        settings: SatelliteConfig,
        parts: Parts,
        audio: AudioServer,
        link_factory: LinkFactory,
        log: EmberLogger,
        speech: Callable[[], SpeechDetector] | None = None,
    ) -> None:
        self.settings = settings
        self.parts = parts
        self.audio = audio
        #: Makes each run's speech detector (see `Endpointer`); None: loudness alone.
        self.speech = speech
        self.log = log.child(satellite=settings.name)
        self._link_factory = link_factory
        self.link: Link | None = None
        self.info: PuckInfo | None = None
        #: The wake words the puck last reported (None until it has).
        self.wake_words: WakeWords | None = None
        self.connected = False
        #: The run being served, until its reply has been fetched.
        self.current: PuckRun | None = None
        #: The conversation Ember just asked a question in: the puck's next start is the answer.
        self.expecting_reply: str | None = None
        #: Counters, for the log and the tests.
        self.connects = 0
        self.runs = 0
        self.backoff = Backoff(RECONNECT_FIRST_SECONDS, RECONNECT_LAST_SECONDS)
        #: Until when (monotonic) the puck must not listen for its wake word (`hush`).
        self.hushed_until = 0.0
        #: The wake words it was listening for when it was hushed; None while it isn't.
        self._hushed_from: tuple[str, ...] | None = None
        self._hush_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ hushing

    @property
    def hushed(self) -> bool:
        return time.monotonic() < self.hushed_until

    def hush(self, seconds: float) -> None:
        """Stop listening for the wake word for `seconds` from now (longer if already hushed),
        then listen again. The button still works meanwhile."""
        self.hushed_until = max(self.hushed_until, time.monotonic() + seconds)
        if self._hush_task is None or self._hush_task.done():
            self._hush_task = asyncio.create_task(self._hold_hush(), name=f"ember-satellite-hush-{self.settings.name}")

    async def _hold_hush(self) -> None:
        """Switch the wake word off, wait out the hush, switch it back on."""
        try:
            await self._mute()
            while (left := self.hushed_until - time.monotonic()) > 0:
                await asyncio.sleep(left)
        finally:
            await asyncio.shield(self._unmute())

    async def _mute(self) -> None:
        link = self.link
        if link is None or not self.connected or self._hushed_from is not None:
            return  # not connected: `_session` mutes it when it connects, if still hushed
        before = self.wake_words.active if self.wake_words else ()
        try:
            await asyncio.wait_for(link.listen_for(()), INFO_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.warning("satellite.hush_failed", why=type(exc).__name__)
            return
        self._hushed_from = before
        self.log.info("satellite.hushed", reason="voice training", seconds=round(self.hushed_until - time.monotonic()))

    async def _unmute(self) -> None:
        before, self._hushed_from = self._hushed_from, None
        link = self.link
        if before is None or link is None or not self.connected:
            return  # a reconnect sets the wake word again anyway (`_wake_words`)
        wanted = (self.settings.wake_word,) if self.settings.wake_word else before
        try:
            await asyncio.wait_for(link.listen_for(wanted), INFO_TIMEOUT_SECONDS)
            self.log.info("satellite.listening_again", listening_for=", ".join(wanted) or "nothing")
        except Exception as exc:  # the next connect sets it again
            self.log.warning("satellite.unhush_failed", why=type(exc).__name__)

    def send(self, event: Event, data: dict[str, str] | None = None) -> bool:
        """Send one event to the puck. False when it couldn't be sent."""
        link = self.link
        if link is None:
            return False
        try:
            link.send_event(event, data)
            return True
        except Exception as exc:  # the connection dropped under us; the loop will notice
            self.log.warning("satellite.send_failed", event=event.name, why=type(exc).__name__)
            return False

    # ------------------------------------------------------------------ the connection

    async def run(self) -> None:
        """Stay connected until cancelled. Never raises for a puck that is off or unreachable."""
        problem: str | None = None
        while True:
            was = await self._session()
            if was != problem:
                self.log.warning("satellite.offline", why=was, host=self.settings.host, port=self.settings.port)
                problem = was
            wait = self.backoff.next()
            self.log.debug("satellite.retry", seconds=round(wait, 1))
            await asyncio.sleep(wait)
            if self.connects and was == "connection lost":
                problem = None  # the next failure is news again

    async def _session(self) -> str:
        """Connect and serve until the connection ends. Returns why it ended, in a few words."""
        lost = asyncio.Event()
        link: Link | None = None
        unsubscribe: Callable[[], None] | None = None

        async def on_lost(_expected: bool) -> None:
            lost.set()

        try:
            link = self._link_factory(self.settings)
            await asyncio.wait_for(link.connect(on_lost), CONNECT_TIMEOUT_SECONDS)
            info = await asyncio.wait_for(link.device_info(), INFO_TIMEOUT_SECONDS)
            unsubscribe = link.subscribe(
                on_start=self._on_start,
                on_stop=self._on_stop,
                on_audio=self._on_audio,
                on_announce_finished=self._on_announce_finished,
            )
            self.link, self.info, self.connected = link, info, True
            self.connects += 1
            self.backoff.reset()
            self.log.info(
                "satellite.connected", device=info.name, firmware=info.firmware, esphome=info.esphome_version,
                encrypted=bool(self.settings.encryption_key),
            )  # fmt: skip
            if not info.voice_flags & FEATURE_VOICE_ASSISTANT:
                self.log.error("satellite.no_voice_assistant", hint="this device's firmware has no voice assistant")
            if not self.settings.encryption_key:
                self.log.warning("satellite.unencrypted", hint="run `python -m ember_bridge adopt " + self.settings.name + "`")
            await self._wake_words(link)
            if self.hushed:
                self._hushed_from = None
                await self._mute()
            await lost.wait()
            return "connection lost"
        except LinkError as exc:
            return exc.reason
        except asyncio.TimeoutError:
            return "timeout"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the library changed under us, or a bug: keep trying, slowly
            self.log.error("satellite.session_crashed", why=type(exc).__name__, detail=str(exc)[:200])
            return "crashed"
        finally:
            if self._hushed_from is not None and link is not None and not lost.is_set():
                # The bridge is stopping mid-hush: don't leave the puck deaf until it's back.
                wanted = (self.settings.wake_word,) if self.settings.wake_word else self._hushed_from
                self._hushed_from = None
                try:
                    await asyncio.wait_for(link.listen_for(wanted), 3.0)
                except (Exception, asyncio.CancelledError):
                    pass
            self.connected = False
            self.link = None
            run = self.current
            if run is not None:
                run.drop()
            if unsubscribe is not None:
                try:
                    unsubscribe()
                except Exception:
                    pass
            if link is not None:
                try:
                    await asyncio.wait_for(link.disconnect(), 3.0)
                except (Exception, asyncio.CancelledError):
                    pass

    # ------------------------------------------------------------------ the puck's calls

    async def _wake_words(self, link: Link) -> None:
        """Log what the puck listens for, and make it the configured wake word when one is set.

        Never ends the session: a puck that can't say is still served.
        """
        wanted = self.settings.wake_word
        try:
            words = await asyncio.wait_for(link.wake_words(wanted), INFO_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.warning("satellite.wake_words_unknown", why=type(exc).__name__)
            return
        self.wake_words = words
        self.log.info("satellite.wake_words", listening_for=", ".join(words.active) or "nothing", built_in=", ".join(sorted(words.available)) or "none")
        if wanted and wanted not in words.available:
            self.log.error(
                "satellite.wake_word_missing", wanted=wanted,
                hint="this id isn't built into the puck's firmware; use one of `built_in`, or flash firmware that has it",
            )  # fmt: skip

    async def _on_start(self, conversation_id: str, flags: int, audio_settings: Any, wake_word_phrase: str | None) -> int | None:
        """The puck wants a run: the wake word, its button, or the follow-up it was asked for."""
        previous = self.current
        if previous is not None:
            previous.drop()
        # The puck restarts with the id it was given. (Keyed on the id, not the flags: some
        # firmware sets the wake word flag on that restart too.)
        follow_up = bool(conversation_id) and conversation_id == self.expecting_reply
        self.expecting_reply = None
        run = PuckRun(self, conversation_id or "", follow_up, wake_word_phrase)
        self.current = run
        self.runs += 1
        try:
            run.start()
        except Exception as exc:  # no reply could be set up: tell the puck it can't be served
            self.current = None
            self.log.error("satellite.run_refused", why=type(exc).__name__, detail=str(exc)[:200])
            return None
        return 0  # 0 = send the microphone over this connection (no UDP)

    async def _on_audio(self, data: bytes, data2: bytes | None = None) -> None:
        """A piece of the microphone (the second channel, less processed, is not used)."""
        run = self.current
        if run is not None:
            run.hear(data)

    async def _on_stop(self, abort: bool) -> None:
        run = self.current
        if run is not None:
            run.device_stopped(abort)

    async def _on_announce_finished(self, _finished: Any) -> None:
        """The puck finished playing (it goes idle, or starts the follow-up, by itself)."""
        run = self.current
        if run is not None:
            run.played()


class SatelliteManager:
    """Every configured puck, and the server they fetch speech from.

    Started by the bridge only when `satellites` is not empty. `run()` never raises for
    anything a puck or the network does.
    """

    def __init__(
        self,
        parts: Parts,
        link_factory: LinkFactory | None = None,
        audio: AudioServer | None = None,
        speech: Callable[[], SpeechDetector] | None = None,
    ) -> None:
        """`speech` makes each run's speech detector (`speech_detectors`); None hears by loudness alone."""
        config = parts.config
        self.parts = parts
        self.log = parts.log
        self.audio = audio or AudioServer(
            config.satellite_audio_bind,
            config.satellite_audio_port,
            config.satellite_audio_url,
            config.satellite_audio_format,
            parts.log,
        )
        factory: LinkFactory = link_factory or EsphomeLink
        self.satellites = [Satellite(settings, parts, self.audio, factory, parts.log, speech) for settings in config.satellites]
        self.log.info("satellites.hearing", end_of_speech="loudness and voice" if speech else "loudness")

    def hush(self, seconds: float = TEACHING_HUSH_SECONDS) -> None:
        """Every puck stops listening for its wake word for a while (someone is teaching
        Penelope their voice, saying her name over and over)."""
        for satellite in self.satellites:
            satellite.hush(seconds)

    def find(self, name: str) -> Satellite | None:
        """The puck with this name."""
        for satellite in self.satellites:
            if satellite.settings.name.casefold() == name.casefold():
                return satellite
        return None

    async def run(self) -> None:
        """Serve every puck until cancelled."""
        tasks: list[asyncio.Task[None]] = []
        try:
            await self._start_audio()
            tasks = [
                asyncio.create_task(self._keep(satellite), name=f"ember-satellite-{satellite.settings.name}")
                for satellite in self.satellites
            ]
            self.log.info("satellites.start", count=len(tasks))
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # nothing here may take the bridge down
            self.log.error("satellites.crashed", why=type(exc).__name__, detail=str(exc)[:200])
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.audio.stop()

    async def _start_audio(self) -> None:
        """Open the speech server, trying again while its port is taken."""
        backoff = Backoff(RECONNECT_FIRST_SECONDS, RECONNECT_LAST_SECONDS)
        while True:
            try:
                await self.audio.start()
                return
            except OSError as exc:
                self.log.error("satellite.audio_server_failed", port=self.audio.port, why=type(exc).__name__, detail=str(exc)[:120])
                await asyncio.sleep(backoff.next())

    async def _keep(self, satellite: Satellite) -> None:
        """One puck's loop, started again if it ever falls over."""
        while True:
            try:
                await satellite.run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                satellite.log.error("satellite.crashed", why=type(exc).__name__, detail=str(exc)[:200])
                await asyncio.sleep(RECONNECT_LAST_SECONDS)
