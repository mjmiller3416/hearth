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

A puck with `"hearing": "server"` works the other way round (`StreamRun`, and
"Hearing on the server" in the docs): its microphone is sent all the time, the bridge
listens for the name itself (ember_bridge/ear.py) and begins the runs, and the firmware is
only told what its ring should show.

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

from . import quick
from .config import SatelliteConfig
from .ear import Ear, NameWatch, TurnJudge
from .hub import HubRefused, HubUnavailable
from .log import EmberLogger
from .prompt import is_pass, may_be_pass
from .satellite_audio import (
    MIC_RATE,
    FOLLOW_UP_NO_SPEECH_SECONDS,
    NO_SPEECH_SECONDS,
    PAUSE_LOOK_SECONDS,
    AudioServer,
    AudioStream,
    Endpointer,
    SpeechDetector,
    pcm_to_wav,
)
from .sentences import SentenceSplitter, asks_question, sounds_unfinished, speakable
from .service import Backoff
from .stt import SttError
from .tools import TurnContext
from .tts import Speaker
from .turn import SORRY_BROKEN, SORRY_HEARING, SORRY_THINKING, Parts, decide_speaker, faces_at_wall, identify_speaker
from .wake import after_name, has_name, strip_wake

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
#: Hearth unreachable (a deploy restarts it: a few seconds of 502s, then the wall's page
#: reconnects its relay stream): the wake and the handing over are tried again for this long
#: before the puck answers by itself. Before this a deploy sent the answer to the puck's own
#: speaker (2026-12-13, three deploys in an afternoon).
RELAY_HUB_RETRY_SECONDS = 15.0
RELAY_HUB_RETRY_EVERY = 1.0
#: One wait, in seconds, for the screen to finish saying a relayed answer (asked again until it has).
RELAY_PLAYED_WAIT_SECONDS = 60
#: The longest a run waits for the screen to finish saying a relayed answer. `MAX_RUN_SECONDS`
#: is for a run the bridge is still working on; once the question is on a screen, the hub says
#: when the answer has been said (or that the screen went away), and a long answer (a story)
#: takes longer than four minutes to say. This is only the backstop for a hub that never does.
RELAY_MAX_SECONDS = 900.0
#: Silence the puck plays at the end of a relayed answer that asked a question, so it
#: listens for the reply by itself (the firmware listens again only after playing something).
RELAY_CUE_SECONDS = 0.3

# --- hearing on the server (a puck with `"hearing": "server"`) ---
#: The ring phases of the stock firmware (its voice_assist_*_phase_id values), as the
#: firmware's `ember_phase` action takes them.
PHASE_IDLE = 1
PHASE_WAITING = 2
PHASE_LISTENING = 3
PHASE_THINKING = 4
PHASE_ERROR = 11
#: The firmware actions server hearing needs (ember-bridge/firmware/penelope-voice.yaml).
STREAM_ACTIONS = frozenset({"ember_listen", "ember_phase"})
#: A microphone silent this long has stopped streaming; it is asked for again this often.
STREAM_GAP_SECONDS = 1.5
STREAM_RETRY_SECONDS = 2.0
#: A wait for the microphone this long is logged (`satellite.mic_stalled`).
MIC_STALL_LOG_SECONDS = 1.0
#: How often a streaming puck's listening is summed up in the log.
STREAM_REPORT_SECONDS = 600.0
#: How much of the microphone from before the name was heard goes into the recording: the
#: name itself (so speech to text hears a whole sentence) and no more than a word before it.
PREROLL_SECONDS = 1.6
#: How long after the screen finished an answer the puck starts listening again. The wall's
#: speaker is Bluetooth: its last word reaches the room a moment after the screen says so.
SETTLE_SECONDS = 0.6
#: A new question joins the last conversation for this long after it (the stock firmware
#: hands the conversation id back for five minutes; here the bridge remembers it).
CONVERSATION_SECONDS = 300.0
#: How sure the end-of-turn model must be that the person has finished, at the first look
#: (half a second of quiet) and at the second (a second of quiet).
FINISHED_CHANCES = (0.6, 0.4)
#: Without the end-of-turn model a server-heard run ends at this much quiet (the stock 0.7 s
#: cut people off).
PLAIN_END_SILENCE_SECONDS = 1.0
#: The longest a streaming puck records one command. (A TV as loud as the person never pauses.)
STREAM_MAX_SECONDS = 15.0
#: The longest it records an answer to something she asked ("What's broken? Tell me what
#: happened."): describing a problem takes longer than a command, and two such answers were
#: cut off at 15 s on 2026-12-13. 30 s from 2026-12-14 to 12-18, when Mitchell found it too
#: long: a false wake she answered with a question ("Is it the TV or a light?") then kept the
#: microphone open on the room for 25 s. A real answer still ends at its pause, well before.
ANSWER_MAX_SECONDS = 20.0
#: When the end-of-turn model calls a pause the end but the words so far plainly stop
#: mid-sentence ("On the settings page, when you swipe left or right,"), the run waits for
#: this much quiet instead of ending (Mitchell, 2026-12-14: "you just instantly cut me off").
UNFINISHED_END_SILENCE_SECONDS = 2.5
#: A short command said in one breath with the name ("Penelope, pause") is over before the
#: name has even been judged heard, so the listening that starts then hears nothing and gave
#: up after 8 seconds (most "nothing said" of the first evening with music on). When nobody
#: is talking this long into a name's run, and again a little later (a clipped last word),
#: what has been recorded so far is transcribed: words after the name are the command.
EARLY_LOOK_SECONDS = (0.7, 2.0)
#: Music or a TV at least this share as loud as the name, just before the name, means the
#: name's level says nothing about the voice (it was mostly the music). The talker's level
#: is then learned once the wall has turned its music down, this long into the run.
ROOM_LOUD_SHARE = 0.4
DUCK_SETTLE_SECONDS = 0.8
#: How long before the name the room's own level is measured.
ROOM_LOOK_SECONDS = 1.5
#: A name the detector scored at least this high is taken at its word. Under it, the last
#: `NAME_CHECK_SECONDS` are transcribed first and the run begins only if her name is in the
#: words. A TV set the detector off five times in 25 minutes on 2026-12-13, three of them at
#: 3.5 or under; of 44 real wakes that evening 3 were under 3.5 and 19 under 4. The check
#: must stay narrow: the family's own "Penelope" is written as her name 66 times in 68 in a
#: quiet room, but only about half the time with music or talk 5 to 10 dB under the voice,
#: so at 4.0 it would have refused about one real wake in five whenever the TV is on.
#: Only when speech to text is on the graphics card (a tenth of a second); on the CPU the
#: check would take longer than the name.
SURE_NAME_SCORE = 3.6
NAME_CHECK_SECONDS = 2.0
#: A name the detector was sure of begins the run at once, and its words are checked
#: alongside: the wall's "heard you" sound waits this long for the answer and is left out
#: when her name is not in them. A TV scored 4.23 with "What else? She loves you": the ring
#: lights for that, but the room's speaker stays quiet.
NAME_SOUND_WAIT_SECONDS = 0.5
#: After the dial stops turning, the puck's own volume number is set to the wall's.
DIAL_SETTLE_SECONDS = 1.5
#: How long the puck has to report a volume the bridge set (`_sync_volume`) for that report
#: to count as the echo of it, and not as a turn of the dial.
DIAL_ECHO_SECONDS = 3.0
#: The wall's volume is read again this often, so the puck's dial starts from where it is.
VOLUME_SYNC_SECONDS = 300.0
#: The longest the listening after an answer records. Sound that is still going then was not
#: a follow-up (a TV, people talking to each other): it is dropped, unanswered.
OPEN_MAX_SECONDS = 8.0
#: How many times in a row she listens on after an answer without having heard her name.
MAX_OPEN_CHAIN = 2
#: How long the level of the last person who said the name is remembered, for telling them
#: from the room in the listening that follows.
TALKER_MEMORY_SECONDS = 90.0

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

    async def actions(self) -> frozenset[str]:
        """The names of the actions the puck's firmware offers. The firmware in
        ember-bridge/firmware adds `ember_listen`, `ember_hush`, `ember_phase`, `ember_chime`."""
        ...

    async def call(self, action: str, **values: int) -> None:
        """Run one of the firmware's actions (after `actions`)."""
        ...

    async def watch_volume(self, on_volume: Callable[[float], None]) -> bool:
        """Call `on_volume` (0 to 1) whenever the puck's own volume changes: its dial was
        turned, or `set_volume` was called. False: this puck has no volume to watch."""
        ...

    async def set_volume(self, level: float) -> None:
        """Set the puck's own volume number (0 to 1): what its ring shows when the dial is touched."""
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
        #: The firmware's actions by name (`actions`).
        self._services: dict[str, Any] = {}
        #: The key of the puck's media player (its volume), once found.
        self._player: int | None = None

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

    async def actions(self) -> frozenset[str]:
        try:
            _entities, services = await self._client.list_entities_services()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc
        self._services = {str(service.name): service for service in services}
        players = [entity for entity in _entities if type(entity).__name__ == "MediaPlayerInfo"]
        self._player = int(players[0].key) if players else None
        return frozenset(self._services)

    async def watch_volume(self, on_volume: Callable[[float], None]) -> bool:
        if self._player is None:
            await self.actions()
        key = self._player
        if key is None:
            return False

        def on_state(state: Any) -> None:
            volume = getattr(state, "volume", None)
            if getattr(state, "key", None) == key and isinstance(volume, (int, float)):
                on_volume(float(volume))

        try:
            self._client.subscribe_states(on_state)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc
        return True

    async def set_volume(self, level: float) -> None:
        if self._player is None:
            return
        try:
            self._client.media_player_command(self._player, volume=max(0.0, min(1.0, float(level))))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._error(exc) from exc

    async def call(self, action: str, **values: int) -> None:
        service = self._services.get(action)
        if service is None:
            raise LinkError("failed", f"the puck's firmware has no action called {action}")
        try:
            await self._client.execute_service(service, values)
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
        self.context.turn = self.turn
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
        #: The wake found Hearth unreachable and is trying again (a deploy).
        self._hub_restarting = False
        #: The hub turn a screen is saying (relayed runs only).
        self.relay_id: str | None = None
        #: The run's time limit (`_main`), moved out once a screen has the question (`_relay`).
        self._limit: asyncio.Timeout | None = None
        #: How the recording came about, for the hub's turn ("named", "open" or ""): only a
        #: run the bridge began itself says (`StreamRun`).
        self.heard = ""
        #: The puck answers this one itself and her name, though detected, is not in its words.
        self.unsure = False
        #: The name detector's score, for a run it started (the record of use).
        self.name_score = 0.0
        #: The words check of the name that began this run, still being made or done:
        #: (her name is in the words, or None when the check couldn't be made; the words).
        self.name_said: asyncio.Task[tuple[bool | None, str]] | None = None
        #: What that check found, once the wall was woken (None: not known).
        self.name_confirmed: bool | None = None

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
        elif change == "pause":
            self._paused()
        elif change in ("end", "empty"):
            self._settle(self._verdict_for(change))

    def _verdict_for(self, change: str) -> str:
        """The endpointer's verdict as this kind of run takes it."""
        return change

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
        self._no_follow_up()
        self.log.info("satellite.run_stopped", why=why)
        if self.relay_id is not None:
            # The screen is saying the answer: it stops too.
            keep_running(self._stop_screen(self.relay_id))
        elif self._screen_wake is not None:
            # The screen was only showing that the puck is listening: it stops showing it.
            keep_running(self._screen_idle())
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

    def _no_follow_up(self) -> None:
        """This run's reply was stopped: its question is not one to listen for the answer to.

        `expecting_reply` was only ever cleared by the puck's next "start", and the firmware
        hands the last conversation id back with every start for five minutes: a stopped
        reply that had asked something made the next start (on a puck the server hears, the
        microphone coming back two seconds later) a follow-up that listened (2026-12-13).

        Only for a stop the bridge can see: the puck closing the fetch while the reply is
        still being sent. A short reply has all been sent before it has played, and a stop
        of that one still goes unseen.
        """
        if self.satellite.expecting_reply == self.conversation:
            self.satellite.expecting_reply = None

    # ------------------------------------------------------------------ what a StreamRun does differently

    def _paused(self) -> None:
        """The person went quiet mid-run (a patient endpointer only)."""

    def _heard_all(self) -> None:
        """The talking is over: the ring goes to "thinking" and the puck closes its microphone."""
        self._send(Event.STT_VAD_END)

    def _answer_here(self) -> None:
        """No screen took the question: the puck says the answer itself."""

    def _after_screen(self, conversation: str, played: bool, asks: bool) -> str:
        """The screen has finished with a relayed question. Returns how the run went."""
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
                async with asyncio.timeout(MAX_RUN_SECONDS) as self._limit:
                    self.outcome = await self._serve()
            except asyncio.CancelledError:
                self.outcome = "stopped" if self._stopped else "dropped"
            except TimeoutError:
                self.outcome = "timeout"
                self.log.warning("satellite.run_timeout", seconds=round(time.monotonic() - self._began))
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
                if self.stream.hung_up:
                    # Stopped on the puck while the reply played. After RUN_END the firmware
                    # tells nobody about a stop: it only closes the fetch (`_watch` is for
                    # a run that is still open).
                    self._no_follow_up()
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
            satellite.after_run(self)
            self.log.info(
                "satellite.run_end", outcome=self.outcome, tools=self.context.calls,
                **{f"t_{name}": seconds for name, seconds in self.marks.items()},
                t_total=round(time.monotonic() - self._began, 3),
            )  # fmt: skip
            self._keep_record()

    def _keep_record(self) -> None:
        """Write the run into the record of real use. A run that became a turn on the hub
        leaves its recording to that turn's line; one that didn't (nothing said, a run-on,
        a false wake) keeps its own, which is the only way to tell those apart afterwards."""
        usage = self.parts.usage
        if usage is None or not usage.on:
            return
        fields: dict[str, Any] = {
            "satellite": self.satellite.settings.name,
            "cause": self.wake_word or "",
            "heard_as": self.heard,
            "outcome": self.outcome,
            "turn": self.relay_id,
            "conversation": self.conversation,
            "seconds": round(len(self._pcm) / (MIC_RATE * 2), 2),
            "talker": round(self.endpointer.talker, 1),
            "marks": {**self.marks, "total": round(time.monotonic() - self._began, 3)},
        }
        if self.name_score:
            fields["name_score"] = round(self.name_score, 2)
        if self.name_confirmed is not None:
            fields["name_in_words"] = self.name_confirmed
        if self.unsure:
            fields["unsure"] = True
        audio = pcm_to_wav(bytes(self._pcm)) if self.relay_id is None and self._pcm else None
        # On a thread of its own, and not waited for: the write (a WAV, now and then the old
        # days' deletion) held up the microphone, which arrives on this loop every 32 ms.
        keep_running(asyncio.to_thread(usage.record, "run", self.id, fields, audio))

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
        if parts.glance is not None:
            parts.glance()  # who is at the wall, looked at while they talk (faces.py)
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
        self._heard_all()
        recording = pcm_to_wav(bytes(self._pcm))
        relayed = await self._relay(recording)
        if relayed is not None:
            return relayed
        self._answer_here()
        # Who is talking, worked out while the words are (ember_bridge/voices.py).
        voices_seen: dict[str, Any] = {}
        who = asyncio.create_task(identify_speaker(parts, recording, self.log, seen=voices_seen), name="ember-satellite-who")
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
        words = after_name(transcript) if self.heard == "named" else strip_wake(transcript)
        # The home server's detector started this recording on hearing her name, but the name
        # is not in the words: a TV or people talking may have set it off (`turn.py` does the
        # same for a question a screen answers).
        self.unsure = self.heard == "named" and bool(words) and not has_name(transcript)
        self.log.info("satellite.heard", chars=len(words), seconds=round(self.endpointer.seconds, 1), unsure=self.unsure)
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
        heard_as = decide_speaker(self.turn.get("household"), match, voices_seen, faces_at_wall(parts))
        if heard_as is not None:
            # A clear voice match (or the voice and the wall's camera agreeing) outranks the
            # puck's configured owner.
            self.turn["speaker"] = heard_as
            self.log.info(
                "satellite.speaker", member=heard_as["key"], by_face=heard_as.get("by_face") is True,
                score=match.score if match else None, margin=match.margin if match else None,
            )  # fmt: skip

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

        # Words heard in the listening after an answer may not be for her, and neither may
        # words after a name that speech to text did not write: Claude is told so
        # (`prompt.turn_note`), and the start of the reply is held back until it is known not
        # to be the pass word. Until 2026-12-15 only the first was done here, so with no screen
        # open every false wake was answered aloud from the puck (15 times on the 14th, while
        # deploys had the wall away), and so was whatever the room said next.
        held: list[str] | None = None
        if self.heard == "open":
            self.turn["heard"] = "open"
            held = []
        elif self.unsure:
            self.turn["heard"] = "unsure"
            held = []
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
                        if held is not None:
                            held.append(text)
                            if may_be_pass("".join(held)):
                                continue
                            text, held = "".join(held), None
                        speak(splitter.feed(text))
                    elif event.kind == "break":
                        if held is not None:
                            continue
                        speak(splitter.flush())
                        new_stretch = True
                    elif event.kind == "done":
                        ok, error = event.ok, event.error
        finally:
            self._answering = False
        said = "".join(reply).strip()
        if held is not None:
            if is_pass(said) or not said or not ok:
                # Not for her (or nothing came of it): the run ends without a sound. The code
                # is the one the ring does not flash red for.
                self.log.info("satellite.passed", chars=len(words), ok=ok)
                self.speaker.cancel()
                self._fail("stt-no-text-recognized", "Not meant for her.")
                return "passed"
            speak(splitter.feed("".join(held)))  # a short answer that only began like the pass word
        speak(splitter.flush())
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
            # A run begun by her name gets the "heard you" sound from the screen's speaker
            # (Mitchell, 2026-12-13: every sound from the WONDERBOOM, the puck's own never).
            # With the wall's volume as the room's one knob, the wall is told so: its music
            # player then keeps to its usual level (it was left at 20 of 100 by an evening
            # of "turn it down" that, until then, had turned the music's own volume).
            registry = getattr(self.parts, "registry", None)
            one_volume = bool(registry is not None and registry.wall.configured)
            sound = self.wake_word == "name"
            if sound and self.name_said is not None:
                # The sound only for a name that is in the words (see NAME_SOUND_WAIT_SECONDS).
                try:
                    self.name_confirmed, _ = await asyncio.wait_for(asyncio.shield(self.name_said), NAME_SOUND_WAIT_SECONDS)
                except asyncio.TimeoutError:
                    pass  # the check is slow: no sound (below)
            checked = self.name_said is not None or self.name_confirmed is not None
            if sound and checked and self.name_confirmed is not True:
                # Her name isn't in the words, or they couldn't be made out in time: the ring
                # lights but the room hears nothing until she answers (Mitchell, 2026-12-18:
                # the sound "is a bit distracting when we're not actually trying to talk to
                # it"). Until then a slow check let the sound through.
                sound = False
                self.log.info(
                    "satellite.name_not_in_words", run=self.id, score=round(self.name_score, 2),
                    checked=self.name_confirmed is not None,
                )  # fmt: skip
            screens = await self._wake_through_restart(device, sound, one_volume)
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("satellite.relay_unavailable", device=device, why=str(exc)[:120])
            return 0
        if not screens:
            self.log.info("satellite.no_screen", device=device, hint="the puck answers by itself")
        return screens

    async def _wake_through_restart(self, device: str, sound: bool, one_volume: bool) -> int:
        """The wake, tried again while Hearth is restarting. Once it has been unreachable, "no
        screen" is tried again too: the wall's page takes a moment to reconnect after a deploy."""
        loop = asyncio.get_running_loop()
        until = loop.time() + RELAY_HUB_RETRY_SECONDS
        was_down = False
        while True:
            try:
                screens = await self.parts.hub.relay_event(device, "wake", sound=sound, one_volume=one_volume)
            except HubUnavailable as exc:
                if loop.time() + RELAY_HUB_RETRY_EVERY > until:
                    raise
                if not was_down:
                    self.log.info("satellite.relay_waiting", device=device, why=str(exc)[:120])
                was_down = self._hub_restarting = True
                await asyncio.sleep(RELAY_HUB_RETRY_EVERY)
                continue
            if screens or not was_down or loop.time() + RELAY_HUB_RETRY_EVERY > until:
                return screens
            await asyncio.sleep(RELAY_HUB_RETRY_EVERY)

    async def _screens_awake(self) -> int:
        """How many screens heard the wake (0 when none, when it failed, or when it is slow)."""
        if self._screen_wake is None:
            return 0
        # While Hearth is restarting the wake is being tried again: it is given that long.
        wait = RELAY_HUB_RETRY_SECONDS + 1.0 if self._hub_restarting else RELAY_WAKE_WAIT_SECONDS
        try:
            return await asyncio.wait_for(asyncio.shield(self._screen_wake), wait)
        except asyncio.TimeoutError:
            return 0
        except asyncio.CancelledError:
            # Two things arrive here as a cancel. The wake itself was cancelled (the run is
            # over, and `stop` is asking on its behalf): no screens. Or the one waiting is
            # being cancelled: the run was stopped or dropped while the wake was still on its
            # way, and that must reach the run. Swallowed (until 2026-12-13), a run stopped
            # at the button during a deploy's slow wake carried on, took "no screens" for its
            # answer, closed the puck's microphone and asked Claude all the same.
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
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

    async def _hand_through_restart(self, recording: bytes, known: str | None) -> dict[str, Any] | None:
        """Hand the recording over, tried again while Hearth is restarting.

        Once Hearth has been unreachable (here, or at this run's wake), "no screen" is tried
        again too, as the wake does: back from a deploy, Hearth answers a moment before the
        wall's page has reconnected, and in that moment the answer went to the puck's own
        speaker after all.

        Only a try that certainly never reached Hearth is made again (`HubUnavailable.reached`).
        One that may have got through made a turn there, which the bridge's own loop answers:
        handed over a second time, the question would be answered, and its tools run, twice.
        """
        settings = self.satellite.settings
        loop = asyncio.get_running_loop()
        until = loop.time() + RELAY_HUB_RETRY_SECONDS
        was_down = self._hub_restarting
        told = False
        # The recording stays here; Hearth gets only its id (`turn.RecordingShelf`).
        kept = self.parts.recordings.put(recording)
        while True:
            try:
                made = await self.parts.hub.relay_turn(settings.speak_on, kept, known, settings.speaker.casefold() or None, self.heard)
            except HubUnavailable as exc:
                if exc.reached or loop.time() + RELAY_HUB_RETRY_EVERY > until:
                    raise
                if not told:
                    self.log.info("satellite.relay_waiting", device=settings.speak_on, why=str(exc)[:120])
                was_down = told = True
                await asyncio.sleep(RELAY_HUB_RETRY_EVERY)
                continue
            if made is not None or not was_down or loop.time() + RELAY_HUB_RETRY_EVERY > until:
                if made is None:
                    # No turn was made: the puck answers by itself, from the recording it has.
                    # (After a failure that may have reached Hearth the copy stays: a turn
                    # there would come back for it.)
                    self.parts.recordings.take(kept)
                return made
            await asyncio.sleep(RELAY_HUB_RETRY_EVERY)

    async def _relay(self, recording: bytes) -> str | None:
        """Hand the question to the screen and wait until it has said the answer.

        Returns how the run went, or None when no screen took it (the puck answers itself).
        """
        if not await self._screens_awake():
            return None
        # The words are worked out while the recording travels to the hub and back as a turn:
        # the turn finds them ready (`Transcriber` remembers its last recordings).
        keep_running(self._words_ahead(recording))
        settings = self.satellite.settings
        hub = self.parts.hub
        # The hub keeps a conversation only under its own ids; the puck hands back the last one it was given.
        known = self.conversation if self.conversation.startswith("c_") else None
        handing = asyncio.create_task(
            self._hand_through_restart(recording, known), name="ember-satellite-relay-turn",
        )  # fmt: skip
        try:
            made = await asyncio.shield(handing)
        except asyncio.CancelledError:
            # Stopped while the question was on its way: once the hub has it, stop it there too.
            handing.add_done_callback(self._stop_late)
            raise
        except (HubUnavailable, HubRefused) as exc:
            # The puck answers by itself, as it always has when the hand-over fails. After a
            # failure that may have reached Hearth (`reached`: a slow or lost answer, a 500)
            # the screen may be answering as well; only Hearth could tell (it would have to
            # know a second hand-over of the same question from a new one).
            self.log.warning("satellite.relay_failed", why=str(exc)[:120])
            made = None
        if made is None:
            await self._screen_idle()
            return None
        self.relay_id = str(made["id"])
        conversation = str(made.get("conversation") or self.conversation)
        self.log.info("satellite.relayed", device=settings.speak_on, turn=self.relay_id, conversation=conversation)
        # The bridge's turn loop answers it now; the puck waits, thinking, until the screen is done.
        # How long that takes is the answer's length, not this run's doing: a story ran past
        # `MAX_RUN_SECONDS`, and the run ended as a timeout with the wall still talking (no
        # listening after it, and the button began a new run instead of stopping her). The
        # hub says when the screen has finished or gone away; the limit is only its backstop.
        loop = asyncio.get_running_loop()
        if self._limit is not None and not self._limit.expired():
            self._limit.reschedule(loop.time() + RELAY_MAX_SECONDS)
        down_since: float | None = None
        while True:
            try:
                answer = await hub.relay_played(self.relay_id, RELAY_PLAYED_WAIT_SECONDS)
            except HubUnavailable:
                # Hearth gone for as long as a whole run may take: give up as before.
                down_since = loop.time() if down_since is None else down_since
                if loop.time() - down_since >= MAX_RUN_SECONDS:
                    raise TimeoutError from None
                await asyncio.sleep(2.0)
                continue
            except HubRefused:
                answer = {"played": False, "ended": True}
            down_since = None
            if answer.get("played") is True or answer.get("ended") is True:
                break
        self._mark("played_on_screen")
        played = answer.get("played") is True
        asks = played and answer.get("expects_reply") is True
        return self._after_screen(conversation, played, asks)

    async def _words_ahead(self, recording: bytes) -> None:
        try:
            await self.parts.stt.transcribe(recording)
        except SttError:
            pass  # the turn will say so itself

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
        # A puck the server hears is not handed the conversation back by its firmware: the
        # bridge remembers it, after an answer the puck said itself as after one a screen said.
        self.satellite.remember(self.conversation)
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


class StreamRun(PuckRun):
    """A run the bridge began itself, on a puck whose microphone it hears all the time.

    Begun by the name (`NameWatch` heard it), by the puck's button, or as the listening after
    an answer. The firmware is in one long run of its own, the stream, and must not be sent
    anything that closes its microphone (STT_VAD_END, RUN_END, ERROR): the ring is moved with
    the firmware's `ember_phase` action instead. Only when no screen takes the question does
    the run use the firmware's own run to say the answer from the puck (`_answer_here`); the
    stream is asked for again once that has played (`Satellite._keep_streaming`).
    """

    def __init__(
        self,
        satellite: "Satellite",
        conversation: str,
        cause: str,
        preroll: bytes = b"",
        asked: bool = False,
        talker: float = 0.0,
        talker_after: float = 0.0,
    ) -> None:
        """`cause`: "name", "button" or "follow-up". `preroll`: the microphone from just
        before the name was heard, the name included. `asked`: the answer this follows asked
        a question (a follow-up only). `talker`: how loud the name was said (RMS), or 0 with
        `talker_after`: the seconds into the run from which the talker's level is learned
        (music was playing: the name's level was the music's)."""
        super().__init__(satellite, conversation, cause == "follow-up", cause)
        self.cause = cause
        self.asked = asked
        if cause == "name":
            self.heard = "named"
        elif cause == "follow-up" and not asked:
            # Nobody was asked anything: what is heard now may not be meant for her.
            self.heard = "open"
        if cause != "follow-up":
            wait = NO_SPEECH_SECONDS
        else:
            wait = FOLLOW_UP_NO_SPEECH_SECONDS if asked else self.parts.config.follow_up_seconds
        judge = satellite.judge
        self._judge: TurnJudge | None = judge if judge is not None and judge.ready else None
        self.endpointer = Endpointer(
            no_speech_seconds=wait,
            end_silence_seconds=PLAIN_END_SILENCE_SECONDS,
            max_seconds=(
                OPEN_MAX_SECONDS
                if self.heard == "open"
                else ANSWER_MAX_SECONDS if cause == "follow-up" and asked else STREAM_MAX_SECONDS
            ),
            speech=satellite.speech() if satellite.speech else None,
            patient=self._judge is not None,
            talker_after_seconds=talker_after,
            # With or without the end-of-turn model: the fences on what counts as the talker
            # (docs/ember-satellite.md 9.2) are this kind of run's, not the model's.
            talker_floor=True,
        )
        self.endpointer.knows_talker(talker)
        #: The looks for a command said in one breath with the name (`EARLY_LOOK_SECONDS`).
        self._early_looks = list(EARLY_LOOK_SECONDS) if cause == "name" else []
        self._early: asyncio.Task[None] | None = None
        if preroll:
            self._pcm.extend(preroll)
            if self.endpointer.speech is not None:
                # The voice detector carries a memory: it should know the name was speech.
                self.endpointer.speech.feed(preroll)
        #: True once the firmware's own run is saying the answer (no screen took it).
        self._engaged = False
        self._judging: asyncio.Task[None] | None = None
        #: Set when the screen has said the answer and the puck should listen again:
        #: (the conversation, whether the answer asked a question).
        self.listen_next: tuple[str, bool] | None = None

    def start(self) -> None:
        self.stream = self.satellite.audio.open()
        self.satellite.ring(PHASE_WAITING)
        if self.cause == "name" and not self.satellite.settings.speak_on:
            # No screen speaks for this puck: its own "heard you" sound.
            self.satellite.chime()
        self.task = asyncio.create_task(self._main(), name=f"ember-satellite-run-{self.satellite.settings.name}")

    def _send(self, event: Event, data: dict[str, str] | None = None) -> bool:
        if self._engaged:
            return super()._send(event, data)
        if self._closed or self._silent:
            return False
        if event == Event.STT_VAD_START:
            self.satellite.ring(PHASE_LISTENING)
        # Nothing else may reach a puck that is streaming: most events close its microphone.
        return True

    def _paused(self) -> None:
        """Quiet for a moment: ask whether the person has finished or is only pausing."""
        if self._judge is None or (self._judging is not None and not self._judging.done()):
            return
        later = self.endpointer.quiet_seconds >= PAUSE_LOOK_SECONDS[-1] - 0.05
        self._judging = asyncio.create_task(self._ask(bytes(self._pcm), FINISHED_CHANCES[1 if later else 0]))

    async def _ask(self, pcm: bytes, bar: float) -> None:
        assert self._judge is not None
        heard_until = self.endpointer.heard_until
        chance = await self._judge.finished(pcm)
        if chance is None or not self._listening:
            return
        quiet = self.endpointer.quiet_seconds
        self.log.debug("satellite.pause", finished=round(chance, 2), needed=bar, quiet=round(quiet, 2))
        # Still quiet (they didn't start again while the model was asked) and it says done.
        if not (chance >= bar and self.endpointer.talking and quiet >= PAUSE_LOOK_SECONDS[0] - 0.1):
            return
        words = await self._words_so_far(pcm)
        if not self._listening or (words is not None and self.endpointer.heard_until != heard_until):
            return  # ended meanwhile, or they started talking again: the next pause is asked anew
        if words is not None and sounds_unfinished(words):
            self.log.info("satellite.unfinished", chars=len(words))
            self._mark("words_unfinished")
            self.endpointer.hold_end(UNFINISHED_END_SILENCE_SECONDS)
            return
        if words is not None:
            # The recording ends where it was transcribed, so the turn made from it finds the
            # words already worked out (only quiet is left off).
            self._pcm = bytearray(pcm)
        self._mark("judged_finished")
        self._settle("end")

    async def _words_so_far(self, pcm: bytes) -> str | None:
        """What has been said so far in this run, when speech to text is quick enough to ask
        before ending (the graphics card's model); None when it isn't, or it failed."""
        stt = self.parts.stt
        if not getattr(stt, "fast", False):
            return None
        try:
            transcript = await stt.transcribe(pcm_to_wav(pcm))
        except SttError:
            return None
        if self.cause == "name" and has_name(transcript):
            words = after_name(transcript)
            # Only her name so far ("Penelope..."): the command is still to come.
            return words if words.strip() else "..."
        return transcript

    def hear(self, pcm: bytes) -> None:
        super().hear(pcm)
        if not self._early_looks or not self._listening:
            return
        if self.endpointer.seconds < self._early_looks[0] or (self._early is not None and not self._early.done()):
            return
        self._early_looks.pop(0)
        if not self.endpointer.talking:
            last = not self._early_looks
            self._early = asyncio.create_task(self._look_early(bytes(self._pcm), last), name="ember-satellite-early")

    async def _look_early(self, pcm: bytes, last: bool) -> None:
        """Nobody is talking a moment into a name's run: was the command said with the name?

        `last`: the later look, two seconds of quiet in. The first one ends the run only on
        words that are plainly complete ("pause", "next song", "turn it up"), or that the
        end-of-turn model calls finished; "Penelope, play..." and a breath is left alone.
        """
        try:
            transcript = await self.parts.stt.transcribe(pcm_to_wav(pcm))
        except SttError:
            return
        named = has_name(transcript)
        words = after_name(transcript) if named else ""
        command = quick.match(words) if named else quick.match_tail(transcript)
        self.log.debug("satellite.early_look", chars=len(words), named=named, command=command is not None, last=last)
        if command is not None:
            # "Play" alone may be the start of "play some Oasis": only the later look takes it.
            done = last or (command.kind, command.action) != ("music", "resume")
        elif not words:
            return  # only the name so far, or a line of a song: the listening goes on
        elif last:
            done = True
        else:
            chance = await self._judge.finished(pcm) if self._judge is not None else None
            done = chance is not None and chance >= FINISHED_CHANCES[0]
        if not done or not self._listening or self.endpointer.talking:
            return  # not finished, or they have started talking since
        # The recording ends where it was transcribed, so the turn made from it finds the
        # words already worked out (`Transcriber` remembers its last recordings).
        self._pcm = bytearray(pcm)
        self._mark("early_words")
        self._settle("end")

    def _halt(self) -> None:
        if self._judging is not None:
            self._judging.cancel()
        if self._early is not None:
            self._early.cancel()
        super()._halt()

    def _verdict_for(self, change: str) -> str:
        if change == "end" and self.heard == "open" and self.endpointer.ran_out:
            # Still going when the listening after an answer ran out: a TV or people talking
            # to each other, not a follow-up. Nothing is transcribed or sent anywhere.
            self.log.info("satellite.run_on", seconds=round(self.endpointer.seconds, 1))
            return "empty"
        return change

    def _heard_all(self) -> None:
        self.satellite.ring(PHASE_THINKING)

    def _answer_here(self) -> None:
        assert self.stream is not None
        self.log.info("satellite.answering_here", why="no screen took the question")
        # From here it is the firmware's own run: the reply's address first, then the news
        # that the talking is over, which closes the microphone until the reply has played.
        self._engaged = True
        self._send(Event.RUN_START, {"url": self.stream.url})
        self._send(Event.STT_VAD_END)

    def _after_screen(self, conversation: str, played: bool, asks: bool) -> str:
        satellite = self.satellite
        satellite.remember(conversation)
        satellite.remember_talker(self.endpointer.talker)
        passed = self.relay_id in self.parts.passed
        self.parts.passed.discard(self.relay_id or "")
        acted = self.relay_id in self.parts.acted
        self.parts.acted.discard(self.relay_id or "")
        if acted:
            # Music started, stopped or changed, without a word: nothing to listen on for,
            # and listening would only hold the music down. A turn that came to nothing or
            # ended in an error is here as well (`turn.py` marks both since 2026-12-13): the
            # same rule, no listening after it, and the turn's own line says which it was.
            return "done on screen"
        if not played:
            return "ended on screen"
        if passed:
            # Overheard, and not for her: she said nothing, and does not go on listening to it.
            return "not for her"
        again = asks or (self.parts.config.follow_up_seconds > 0 and satellite.open_chain < MAX_OPEN_CHAIN)
        if satellite.current is self and not self._stopped and again:
            self.listen_next = (conversation, asks)
            return "answered on screen, listening"
        return "answered on screen"

    def _end(self) -> None:
        if self._engaged:
            super()._end()
            return
        if self._closed:
            return
        self._closed = True
        if not self._silent and self.satellite.current is self and self.listen_next is None:
            self.satellite.ring(PHASE_IDLE)


@dataclass
class ServerHearing:
    """What the bridge hears with itself, shared by every puck set to `"hearing": "server"`
    (ember_bridge/ear.py). `ear` None: it couldn't be loaded, and such pucks are served
    the stock way."""

    ear: Ear | None = None
    judge: TurnJudge | None = None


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
        hearing: ServerHearing | None = None,
    ) -> None:
        self.settings = settings
        self.parts = parts
        self.audio = audio
        #: Makes each run's speech detector (see `Endpointer`); None: loudness alone.
        self.speech = speech
        #: The bridge's own hearing (`"hearing": "server"`); None: not set up.
        self.hearing = hearing
        #: True while this connection hears on the server: the puck streams its microphone
        #: and the bridge listens for the name.
        self.stream_mode = False
        #: The stream, watched for the name (stream mode only).
        self.watch: NameWatch | None = None
        #: True while the microphone is arriving.
        self.streaming = False
        self._last_audio = 0.0
        #: The button was pressed while nothing was going on: listen when the stream is back.
        self._button = False
        self._stream_keeper: asyncio.Task[None] | None = None
        #: The firmware has the "heard you" sound action.
        self._can_chime = False
        #: A weak detection of the name being checked against the words (`_check_name`).
        self._name_check: asyncio.Task[None] | None = None
        #: The last conversation and until when (monotonic) the next question joins it.
        self._conversation: tuple[str, float] | None = None
        #: How loud the last person to speak was (RMS) and until when (monotonic) that counts.
        self._talker: tuple[float, float] | None = None
        #: How many times in a row she has listened on after an answer without her name.
        self.open_chain = 0
        #: The puck's own volume number (0 to 1) as it last reported it; None until it has.
        self._puck_volume: float | None = None
        #: The numbers the bridge set it to and has yet to hear back: (the number, until when
        #: its report still counts, monotonic). The report that echoes one is not the dial.
        self._puck_expected: list[tuple[float, float]] = []
        #: Dial turns not yet passed on to the wall (in the puck's own 0 to 1).
        self._dial_pending = 0.0
        self._dial_task: asyncio.Task[None] | None = None
        #: True while a dial turn is being passed on (the wall's news of it is not written back).
        self._from_dial = False
        self._volume_keeper: asyncio.Task[None] | None = None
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

    def _own_wake_words(self, before: tuple[str, ...] = ()) -> tuple[str, ...]:
        """What the puck listens for when it listens by itself again (after a hush, or when
        the bridge stops hearing for it): the configured wake word if its firmware has it,
        else what it listened for `before`, else what it listened for when it connected, else
        the first word its firmware has. Empty only when none of that is known.

        Never a set that leaves the puck deaf. Until 2026-12-13 a hush put back exactly what
        it had found, or the configured id whether or not the firmware has it. That is no
        wake word at all for a puck whose words couldn't be read, for one that a bridge
        killed mid-hush had left with none, and for an id that isn't in the firmware.
        """
        words = self.wake_words
        wanted = self.settings.wake_word
        if wanted and (words is None or wanted in words.available):
            return (wanted,)
        if before:
            return before
        if words is None:
            return ()
        return words.active or tuple(list(words.available)[:1])

    async def _mute(self) -> None:
        link = self.link
        if self.stream_mode:
            return  # the bridge is the one listening for the name, and `_on_name` minds the hush
        if link is None or not self.connected or self._hushed_from is not None:
            return  # not connected: `_session` mutes it when it connects, if still hushed
        before = self.wake_words.active if self.wake_words else ()
        if not self._own_wake_words(before):
            # Nothing is known that could be switched back on afterwards: a puck that wakes
            # during the training is the lesser evil.
            self.log.warning("satellite.hush_skipped", why="its wake words aren't known")
            return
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
        if before is None or link is None or not self.connected or self.stream_mode:
            return  # a reconnect sets the wake word again anyway (`_wake_words`)
        wanted = self._own_wake_words(before)
        if not wanted:
            return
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
            # Not `event=`: that is the logger's own first argument, and the TypeError it raised
            # here turned every dropped connection into a crash of whatever was sending.
            self.log.warning("satellite.send_failed", sending=event.name, why=type(exc).__name__)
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
            self.stream_mode = await self._hear_here(link)
            await self._watch_dial(link)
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
            if self._stream_keeper is not None:
                self._stream_keeper.cancel()
                self._stream_keeper = None
            if self._volume_keeper is not None:
                self._volume_keeper.cancel()
                self._volume_keeper = None
            if self._name_check is not None:
                self._name_check.cancel()
                self._name_check = None
            wall = self.parts.registry.wall
            if self._wall_changed in wall.listeners:
                wall.listeners.remove(self._wall_changed)
            self._puck_volume = None
            self._puck_expected = []
            if self.stream_mode and link is not None and not lost.is_set():
                # The bridge is stopping: give the puck its own wake word back, so it isn't
                # left streaming to nobody with nothing listening.
                try:
                    await asyncio.wait_for(self._hear_there(link), 3.0)
                except (Exception, asyncio.CancelledError):
                    pass
            self.stream_mode = False
            self.streaming = False
            self.watch = None
            if self._hushed_from is not None and link is not None and not lost.is_set():
                # The bridge is stopping mid-hush: don't leave the puck deaf until it's back.
                wanted = self._own_wake_words(self._hushed_from)
                self._hushed_from = None
                try:
                    if wanted:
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
        if self.stream_mode:
            return self._stream_started(conversation_id)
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
        """A piece of the microphone. The second channel (no noise suppression: the one the
        puck's own wake word model hears) is used only to listen for the name, and only when
        `ear_both_channels` is on."""
        if self.stream_mode:
            now = time.monotonic()
            if self.streaming and self._last_audio and now - self._last_audio >= MIC_STALL_LOG_SECONDS:
                # The puck sent nothing for a while and what it heard then is lost: its Wi-Fi
                # (2026-12-18: 10 s at a time, with the name unheard). The stream itself never
                # stopped, so nothing else says so.
                self.log.info("satellite.mic_stalled", seconds=round(now - self._last_audio, 1))
            self._last_audio = now
            self.streaming = True
            if self.watch is not None:
                self.watch.feed(data, data2)
        run = self.current
        if run is not None:
            run.hear(data)

    async def _on_stop(self, abort: bool) -> None:
        run = self.current
        if self.stream_mode:
            # The stream ended: the button (`abort`), or the firmware's own run closing the
            # microphone to say an answer. `_keep_streaming` asks for it again.
            self.streaming = False
            self._last_audio = 0.0
            if abort and (run is None or run._closed):
                self._button = True  # pressed while idle: listen, as the stock button does
        if run is not None:
            run.device_stopped(abort)

    async def _on_announce_finished(self, _finished: Any) -> None:
        """The puck finished playing (it goes idle, or starts the follow-up, by itself)."""
        run = self.current
        if run is not None:
            run.played()


    # ------------------------------------------------------------------ hearing on the server
    # docs/ember-satellite.md, "Hearing on the server". The puck's microphone arrives all
    # the time; `NameWatch` listens for the name; the runs are begun here.

    @property
    def judge(self) -> TurnJudge | None:
        return self.hearing.judge if self.hearing is not None else None

    async def _hear_here(self, link: Link) -> bool:
        """Switch a `"hearing": "server"` puck over: its own wake word off, its microphone
        on. False (and the puck is served the stock way) when that can't be done."""
        if self.settings.hearing != "server":
            return False
        ear = self.hearing.ear if self.hearing is not None else None
        if ear is None:
            self.log.error("satellite.hearing_unavailable", why="the name detector isn't loaded", serving="the puck's own wake word")
            return False
        try:
            actions = await asyncio.wait_for(link.actions(), INFO_TIMEOUT_SECONDS)
            if not STREAM_ACTIONS <= actions:
                self.log.error(
                    "satellite.hearing_unavailable", why="the puck's firmware has no ember_listen action",
                    hint="flash ember-bridge/firmware (firmware/build.sh --upload <ip>)", serving="the puck's own wake word",
                )  # fmt: skip
                return False
            # The puck's own wake word off: it would stop the stream every time it fired.
            await asyncio.wait_for(link.listen_for(()), INFO_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.error("satellite.hearing_unavailable", why=type(exc).__name__, serving="the puck's own wake word")
            return False
        self._can_chime = "ember_chime" in actions
        self.watch = NameWatch(ear, self._on_name, self.log)
        self._last_audio = 0.0
        self._button = False
        self._stream_keeper = asyncio.create_task(self._keep_streaming(link), name=f"ember-satellite-stream-{self.settings.name}")
        self.log.info(
            "satellite.hearing", by="the home server", threshold=round(ear.threshold, 2),
            end_of_turn="model" if self.judge is not None and self.judge.ready else "quiet",
            follow_up_seconds=self.parts.config.follow_up_seconds,
        )  # fmt: skip
        return True

    async def _hear_there(self, link: Link) -> None:
        """Hand the listening back to the puck (the bridge is stopping)."""
        if "ember_hush" in await link.actions():
            await link.call("ember_hush")
        wanted = self._own_wake_words()
        if wanted:
            await link.listen_for(wanted)

    async def _keep_streaming(self, link: Link) -> None:
        """Ask the puck for its microphone whenever it isn't arriving.

        The stream stops when the button is pressed, when the puck says an answer itself, and
        when the firmware restarts. The firmware's `ember_listen` does nothing while its
        voice assistant is busy, so asking again while a reply plays is harmless.
        """
        asked = 0.0
        failed = False
        reported = time.monotonic()
        while True:
            now = time.monotonic()
            if now - reported >= STREAM_REPORT_SECONDS and self.watch is not None:
                # How the listening is going, in numbers (for tuning; no sound, no words).
                reported = now
                self.log.info("satellite.listening", streaming=self.streaming, names=self.watch.heard, **self.watch.stats())
            if now - self._last_audio > STREAM_GAP_SECONDS and now - asked >= STREAM_RETRY_SECONDS:
                if self.streaming:
                    self.streaming = False
                    self.log.debug("satellite.stream_quiet")
                asked = now
                try:
                    await asyncio.wait_for(link.call("ember_listen"), 5.0)
                    failed = False
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not failed:
                        self.log.warning("satellite.listen_failed", why=type(exc).__name__)
                    failed = True
            await asyncio.sleep(0.5)

    def _stream_started(self, conversation_id: str) -> int:
        """The puck began sending its microphone (it was asked to, or it is listening for
        the reply to a question it asked itself)."""
        self._last_audio = time.monotonic()
        if not self.streaming:
            self.streaming = True
            self.log.info("satellite.stream_start")
        follow_up = bool(conversation_id) and conversation_id == self.expecting_reply
        self.expecting_reply = None
        button, self._button = self._button, False
        if follow_up:
            self._begin("follow-up", conversation_id, asked=True)
        elif button:
            self._begin("button")
        return 0  # the microphone comes over this connection

    def _on_name(self, score: float) -> None:
        """`NameWatch` heard the name."""
        if self.hushed or not self.stream_mode:
            return
        run = self.current
        if run is not None and not run._closed and run._listening:
            return  # already listening: the name is part of what is being said
        if self.watch is None or not getattr(self.parts.stt, "fast", False):
            self._take_name(score)
            return
        recording = pcm_to_wav(self.watch.recent(NAME_CHECK_SECONDS))
        if score < SURE_NAME_SCORE:
            # Not sure enough to take the detector's word: the words decide.
            if self._name_check is None or self._name_check.done():
                self._name_check = asyncio.create_task(
                    self._check_name(score, recording, self.watch.seconds), name="ember-satellite-name-check"
                )
            return
        # Sure enough to listen at once; the words decide whether the room hears the sound.
        self._take_name(score, said=asyncio.create_task(self._name_in(recording), name="ember-satellite-name-words"))

    async def _name_in(self, recording: bytes) -> tuple[bool | None, str]:
        """Whether her name is in a recording's words (None: the check couldn't be made)."""
        try:
            words = await self.parts.stt.transcribe(recording)
        except SttError:
            return None, ""
        return has_name(words), words

    async def _check_name(self, score: float, recording: bytes, heard_at: float | None = None) -> None:
        """Begin a run for a weakly detected name only when her name is in what was said.

        `heard_at`: how much microphone had arrived when the name was heard (`NameWatch.seconds`).
        """
        said, words = await self._name_in(recording)
        if said is False and words.strip():
            self.log.info("satellite.name_unconfirmed", score=round(score, 2), chars=len(words))
            self.log.debug("satellite.name_unconfirmed_words", text=words)
            usage = self.parts.usage
            if usage is not None and usage.on:
                # On a thread: the microphone arrives on this loop (see `PuckRun._keep_record`).
                keep_running(asyncio.to_thread(
                    usage.record, "run", "s_" + secrets.token_hex(8),
                    {"satellite": self.settings.name, "cause": "name", "outcome": "not her name", "name_score": round(score, 2), "name_words": words},
                    recording,
                ))  # fmt: skip
            return
        # Her name in the words, or nothing could be made out (said False with no words: the
        # name over loud music, 2026-12-17 19:48, "add marshmallows to my shopping list" was
        # refused that way). The run begins; without her name in the words it begins quietly
        # (no sound), and Claude is told it may not have been for her.
        self._take_name(score, confirmed=said, heard_at=heard_at)

    def _take_name(
        self,
        score: float,
        confirmed: bool | None = None,
        said: asyncio.Task[tuple[bool | None, str]] | None = None,
        heard_at: float | None = None,
    ) -> None:
        """The name was said: begin listening (and interrupt her if she is talking)."""
        run = self.current
        if self.hushed or not self.stream_mode or (run is not None and not run._closed and run._listening):
            if said is not None:
                said.cancel()
            return
        if run is not None and not run._closed:
            # She is thinking or talking: the name interrupts her, as "Alexa" does Alexa.
            run.stop("the name was said")
        self.log.info("satellite.name_heard", score=round(score, 2), confirmed=bool(confirmed))
        self._begin("name", score=score, said=said, confirmed=confirmed, heard_at=heard_at)

    def _begin(
        self,
        cause: str,
        conversation: str = "",
        asked: bool = False,
        score: float = 0.0,
        said: asyncio.Task[tuple[bool | None, str]] | None = None,
        confirmed: bool | None = None,
        heard_at: float | None = None,
    ) -> None:
        """Begin a run of the bridge's own making.

        `heard_at`: for a name, how much microphone had arrived when it was heard, when the
        run begins later than that (its words were checked first); None: it was heard just now.
        """
        previous = self.current
        if previous is not None:
            previous.drop()
        preroll, talker, talker_after = b"", 0.0, 0.0
        if cause == "name" and self.watch is not None:
            # Everything is measured from the moment the name was heard, not from now. A weak
            # name's words are checked first: a tenth of a second on the graphics card, but
            # over a second when the card fails on that clip and the CPU answers, and by then
            # "the last 1.6 seconds" no longer holds the name. This way the recording still
            # opens before it, and the name's level and the room's are still theirs.
            late = max(0.0, self.watch.seconds - heard_at) if heard_at is not None else 0.0
            preroll = self.watch.recent(PREROLL_SECONDS + late)
            talker = self.watch.loudest(PREROLL_SECONDS, late)
            room = self.watch.before(PREROLL_SECONDS + late, ROOM_LOOK_SECONDS)
            if room >= talker * ROOM_LOUD_SHARE:
                # Music or a TV nearly as loud as the name: its level was not the voice's.
                # With it a command said after the wall turned its music down was "quieter
                # than the talker" and counted as the room: nothing said, eight seconds on.
                self.log.debug("satellite.loud_room", room=round(room, 1), name=round(talker, 1))
                talker, talker_after = 0.0, DUCK_SETTLE_SECONDS
        if cause == "follow-up":
            # Whoever answers is most likely the person who was just talking: sound much
            # quieter than they were is the room.
            known_talker = self._talker
            talker = known_talker[0] if known_talker is not None and time.monotonic() < known_talker[1] else 0.0
            self.open_chain = 0 if asked else self.open_chain + 1
        else:
            self.open_chain = 0
        if not conversation:
            known = self._conversation
            conversation = known[0] if known is not None and time.monotonic() < known[1] else ""
        run = StreamRun(self, conversation, cause, preroll, asked, talker, talker_after)
        run.name_score = score
        run.name_said, run.name_confirmed = said, confirmed
        self.current = run
        self.runs += 1
        try:
            run.start()
        except Exception as exc:
            self.current = None
            self.log.error("satellite.run_refused", why=type(exc).__name__, detail=str(exc)[:200])
            self.ring(PHASE_IDLE)

    def remember(self, conversation: str) -> None:
        """The next question within five minutes carries on this conversation."""
        self._conversation = (conversation, time.monotonic() + CONVERSATION_SECONDS)

    def remember_talker(self, level: float) -> None:
        """How loud the person who just spoke was (RMS), kept for the listening that follows."""
        if level > 0:
            self._talker = (level, time.monotonic() + TALKER_MEMORY_SECONDS)

    def after_run(self, run: PuckRun) -> None:
        """A run is over: listen again when the screen has just said an answer."""
        if not self.stream_mode or not isinstance(run, StreamRun) or run.listen_next is None:
            return
        keep_running(self._listen_again(*run.listen_next))

    async def _listen_again(self, conversation: str, asked: bool) -> None:
        if self.watch is not None:
            self.watch.rest(SETTLE_SECONDS)
        await asyncio.sleep(SETTLE_SECONDS)
        if self.current is None and self.connected and self.stream_mode and not self.hushed:
            self._begin("follow-up", conversation, asked=asked)
        elif self.current is None:
            self.ring(PHASE_IDLE)

    # ------------------------------------------------------------------ the dial
    # The dial on a stock puck turns its own little speaker up and down. In this house every
    # sound comes from the wall's Bluetooth speaker, so the dial turns THAT: the puck reports
    # each change of its own volume number, the difference is applied to the wall tablet's
    # volume (ember_bridge/wall.py), and once the dial is still the puck's number is set to
    # the wall's, so its ring shows the real level and the next turn starts from it.

    async def _watch_dial(self, link: Link) -> None:
        """Follow the puck's dial, when the wall's volume is set up and a screen speaks for it."""
        wall = self.parts.registry.wall
        watch = getattr(link, "watch_volume", None)
        if not wall.configured or not self.settings.speak_on or watch is None:
            return
        try:
            if not await asyncio.wait_for(watch(self._on_dial), INFO_TIMEOUT_SECONDS):
                return
        except (LinkError, asyncio.TimeoutError) as exc:
            self.log.warning("satellite.no_dial", why=type(exc).__name__)
            return
        wall.listeners.append(self._wall_changed)
        self._volume_keeper = asyncio.create_task(self._keep_volume(), name=f"ember-satellite-volume-{self.settings.name}")
        self.log.info("satellite.dial", controls="the wall's volume")

    async def _keep_volume(self) -> None:
        """Set the puck's number to the wall's level now, and again every few minutes (the
        level can be changed at the speaker's own buttons)."""
        while True:
            if self._dial_task is None or self._dial_task.done():
                await self._sync_volume()
            await asyncio.sleep(VOLUME_SYNC_SECONDS)

    async def _sync_volume(self, level: int | None = None) -> None:
        link = self.link
        if link is None or not self.connected:
            return
        if level is None:
            level = await self.parts.registry.wall.get(fresh=True)
        if level is None:
            return
        wanted = level / 100
        if self._puck_volume is not None and abs(self._puck_volume - wanted) < 0.011:
            return
        echo = (wanted, time.monotonic() + DIAL_ECHO_SECONDS)
        self._puck_expected.append(echo)
        try:
            await link.set_volume(wanted)
        except LinkError as exc:
            if echo in self._puck_expected:
                self._puck_expected.remove(echo)  # never sent: no report of it will come
            self.log.warning("satellite.volume_not_set", why=exc.reason)

    def _wall_changed(self, level: int) -> None:
        """The wall's volume was changed here (a voice command): the puck's number follows."""
        if not self._from_dial:
            keep_running(self._sync_volume(level))

    def _on_dial(self, volume: float) -> None:
        """The puck reported its volume number: the dial was turned, or it echoes `_sync_volume`."""
        previous, self._puck_volume = self._puck_volume, volume
        # Only the report that matches a number the bridge set takes that number off the
        # list. Until 2026-12-13 any report did: the player saying something else about
        # itself, or a real click, ahead of the echo, and the echo then counted as a turn of
        # the dial and moved the wall.
        now = time.monotonic()
        waiting = [echo for echo in self._puck_expected if echo[1] > now]
        for index, (number, _until) in enumerate(waiting):
            if abs(volume - number) < 0.011:
                # Reports come in order: whatever was set before this one has been heard.
                self._puck_expected = waiting[index + 1 :]
                return
        self._puck_expected = waiting
        if previous is None:
            return
        if abs(volume - previous) < 0.001:
            return  # the player reported something else about itself (playing, idle)
        self._dial_pending += volume - previous
        if self._dial_task is None or self._dial_task.done():
            self._dial_task = asyncio.create_task(self._turn_dial(), name=f"ember-satellite-dial-{self.settings.name}")

    async def _turn_dial(self) -> None:
        """Pass dial turns on to the wall until the dial has been still for a moment, then
        set the puck's own number to the level the wall ended on."""
        wall = self.parts.registry.wall
        while True:
            still = 0.0
            while still < DIAL_SETTLE_SECONDS:
                if abs(self._dial_pending) < 0.01:
                    await asyncio.sleep(0.05)
                    still += 0.05
                    continue
                still = 0.0
                turned, self._dial_pending = self._dial_pending, 0.0
                now = await wall.get(fresh=True)
                if now is None:
                    return
                self._from_dial = True
                try:
                    level = await wall.set(now + turned * 100)
                finally:
                    self._from_dial = False
                self.log.info("satellite.dial_turned", by=round(turned * 100), level=level)
            await self._sync_volume()
            if abs(self._dial_pending) < 0.01:
                return
            # Turned again while the puck's number was being set to the wall's: that turn is
            # passed on too. It used to stay behind with nothing left to carry it, and was
            # added to whatever the dial did next.

    def ring(self, phase: int) -> None:
        """Show a phase on the puck's ring (stream mode: the firmware isn't told by events)."""
        self._act("ember_phase", phase=phase)

    def chime(self) -> None:
        """The puck's own "heard you" sound, when its firmware and its switch allow."""
        if self._can_chime:
            self._act("ember_chime")

    def _act(self, action: str, **values: int) -> None:
        link = self.link
        if link is None or not self.connected:
            return
        keep_running(self._call(link, action, values))

    async def _call(self, link: Link, action: str, values: dict[str, int]) -> None:
        try:
            await asyncio.wait_for(link.call(action, **values), 5.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log.warning("satellite.action_failed", action=action, why=type(exc).__name__)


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
        hearing: ServerHearing | None = None,
    ) -> None:
        """`speech` makes each run's speech detector (`speech_detectors`); None hears by loudness
        alone. `hearing` is the bridge's own ear for pucks with `"hearing": "server"`; None
        builds the real one when a puck asks for it (tests hand in a fake)."""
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
        if hearing is None and any(settings.hearing == "server" for settings in config.satellites):
            from .ear import DEFAULT_EAR_MODEL, NameEar

            hearing = ServerHearing(
                NameEar(
                    config.ear_model or DEFAULT_EAR_MODEL, parts.log, threads=config.ear_threads, threshold=config.ear_threshold or None,
                    looks=config.ear_looks or None, both_channels=config.ear_both_channels,
                ),
                TurnJudge(parts.log),
            )  # fmt: skip
        self.hearing = hearing
        self.satellites = [Satellite(settings, parts, self.audio, factory, parts.log, speech, hearing) for settings in config.satellites]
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
            await self._load_hearing()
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

    async def _load_hearing(self) -> None:
        """Load the name detector and the end-of-turn model before any puck connects. One
        that can't be loaded is done without: the pucks fall back (`Satellite._hear_here`)."""
        hearing = self.hearing
        if hearing is None:
            return
        for name in ("ear", "judge"):
            thing = getattr(hearing, name)
            load = getattr(thing, "load", None)
            if thing is None or load is None:
                continue
            try:
                await asyncio.to_thread(load)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.error(f"{name}.unavailable", why=type(exc).__name__, detail=str(exc)[:200])
                setattr(hearing, name, None)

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
