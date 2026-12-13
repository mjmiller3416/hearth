"""A stand-in for a Voice PE puck and for the ESPHome connection to it, for tests.

It plays both sides of the wire the bridge sees:

* the connection (`ember_bridge.satellite.Link`): connect, device info, subscribe, events in;
* the device: what a person does at it (`wake`, `say`, `press_stop`), and the two things the
  firmware does by itself that the bridge depends on. It fetches the reply's address when it
  is told to start streaming (INTENT_PROGRESS with `tts_start_streaming`, or TTS_END when
  that never came), and it starts a follow-up run when the reply was a question.

The behavior copied here was read from ESPHome's `voice_assistant.cpp`; it has never been
compared with a real puck.
"""

from __future__ import annotations

import asyncio
import math
import struct
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from ember_bridge.config import SatelliteConfig
from ember_bridge.satellite import Event, LinkError, PuckInfo, WakeWords

#: The microphone's format, and the size of the pieces the firmware sends (32 ms).
MIC_RATE = 16_000
MIC_CHUNK_BYTES = 1024


def talking(seconds: float, level: int = 9000) -> bytes:
    """Microphone audio of someone talking: a loud tone."""
    count = int(MIC_RATE * seconds)
    return b"".join(struct.pack("<h", int(level * math.sin(2 * math.pi * 220 * i / MIC_RATE))) for i in range(count))


#: How loud the stand-in for the name is: louder than `talking`, which is how `FakeEar` knows it.
NAME_LEVEL = 15000


def name(seconds: float = 0.7) -> bytes:
    """Microphone audio of someone saying the name, as `FakeEar` hears it: a louder, higher tone."""
    count = int(MIC_RATE * seconds)
    return b"".join(struct.pack("<h", int(NAME_LEVEL * math.sin(2 * math.pi * 440 * i / MIC_RATE))) for i in range(count))


class FakeEar:
    """Stands in for the name detector (ember_bridge.ear.NameEar): the name is "there" when the
    last second of a window holds something as loud as `name()` and it has ended (the real
    detector wants the whole word)."""

    #: One look is enough for the stand-in (tests of the "in a row" rule set it higher).
    agree = 1

    def __init__(self, threshold: float = 2.0) -> None:
        from concurrent.futures import ThreadPoolExecutor

        self.threshold = threshold
        self.ready = True
        self.looks = 0
        self._pool = ThreadPoolExecutor(max_workers=1)

    def _score(self, windows: list[bytes]) -> list[float]:
        self.looks += 1
        scores = []
        for pcm in windows:
            tail = pcm[-MIC_RATE * 2 :]
            levels = [abs(sample) for (sample,) in struct.iter_unpack("<h", tail[: len(tail) // 2 * 2])]
            said = max(levels, default=0) >= NAME_LEVEL * 0.8
            ended = max(levels[-MIC_RATE // 20 :], default=0) < NAME_LEVEL * 0.8
            scores.append(9.0 if said and ended else -9.0)
        return scores

    def submit(self, windows: list[bytes]) -> Any:
        return self._pool.submit(self._score, windows)


class FakeJudge:
    """Stands in for the end-of-turn model: answers from a list (the last answer repeats)."""

    def __init__(self, *chances: float) -> None:
        self.ready = True
        self.chances = list(chances) or [1.0]
        #: How long each recording it was asked about was, in seconds.
        self.asked: list[float] = []

    async def finished(self, pcm: bytes) -> float | None:
        self.asked.append(len(pcm) / (MIC_RATE * 2))
        return self.chances.pop(0) if len(self.chances) > 1 else self.chances[0]


def quiet(seconds: float, level: int = 20) -> bytes:
    """Microphone audio of a quiet room: a faint hum."""
    count = int(MIC_RATE * seconds)
    return b"".join(struct.pack("<h", int(level * math.sin(2 * math.pi * 60 * i / MIC_RATE))) for i in range(count))


@dataclass
class Fetch:
    """One fetch of a reply's address, as the puck's media player would make it."""

    url: str
    status: int = 0
    content_type: str = ""
    #: The body with the HTTP chunking removed.
    body: bytearray = field(default_factory=bytearray)
    #: True when the server ended the body properly (the closing chunk arrived).
    complete: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


async def fetch(url: str, hang_up_after: int | None = None, into: Fetch | None = None) -> Fetch:
    """GET `url` and read its chunked body. `hang_up_after`: close the connection after that many bytes."""
    result = into or Fetch(url)
    parts = urlparse(url)
    try:
        reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
    except OSError:
        result.done.set()
        return result
    try:
        writer.write(f"GET {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\nUser-Agent: fake-puck\r\n\r\n".encode("ascii"))
        await writer.drain()
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        result.status = int(head.split(" ", 2)[1])
        chunked = False
        length = None
        for line in head.split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.lower() == "content-type":
                result.content_type = value.strip()
            elif name.lower() == "transfer-encoding":
                chunked = "chunked" in value.lower()
            elif name.lower() == "content-length":
                length = int(value.strip())
        if not chunked:
            result.body.extend(await (reader.readexactly(length) if length is not None else reader.read()))
            result.complete = True
            return result
        while True:
            line = await reader.readline()
            if not line:
                return result  # the line dropped before the closing chunk
            size = int(line.strip(), 16)
            if size == 0:
                result.complete = True
                return result
            result.body.extend(await reader.readexactly(size))
            await reader.readexactly(2)
            if hang_up_after is not None and len(result.body) >= hang_up_after:
                return result
    except (asyncio.IncompleteReadError, ConnectionError, ValueError):
        return result
    finally:
        writer.close()
        result.done.set()


class FakePuck:
    """One puck. Hand `puck.link` to the bridge as its connection factory."""

    def __init__(self, name: str = "home-assistant-voice-0a1b2c") -> None:
        self.info = PuckInfo(
            name=name, friendly_name="Home Assistant Voice", esphome_version="2026.9.0",
            project="home-assistant-voice-pe", firmware="26.9.0", voice_flags=1 | 4 | 8 | 16 | 32 | 64, encryption=True,
        )  # fmt: skip
        #: The wake words built into the firmware, and the one being listened for.
        self.wake_word_ids = {"okay_nabu": "Okay Nabu", "hey_jarvis": "Hey Jarvis", "hey_mycroft": "Hey Mycroft"}
        self.active_wake_words: tuple[str, ...] = ("okay_nabu",)
        #: Every `listen_for` the bridge sent (hushing for voice training).
        self.listen_calls: list[tuple[str, ...]] = []
        #: Raised by the next connects, one each (an offline puck).
        self.connect_failures: list[LinkError] = []
        #: Every event the bridge sent, in order.
        self.events: list[tuple[Event, dict[str, str] | None]] = []
        #: The settings each connection was made with.
        self.linked: list[SatelliteConfig] = []
        self.connects = 0
        self.disconnects = 0
        self.connected = asyncio.Event()
        #: Fetch the reply when told to, as the firmware does. False: the puck can't reach the address.
        self.fetches_replies = True
        #: Close the fetch after this many bytes (a stop on the device mid-reply).
        self.hang_up_after: int | None = None
        #: Start a follow-up run by itself when the reply asked for one.
        self.follows_up = True
        self.fetches: list[Fetch] = []
        self._handlers: dict[str, Callable[..., Awaitable[Any]]] = {}
        self._on_lost: Callable[[bool], Awaitable[None]] | None = None
        self._news = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()
        # What the firmware remembers of a run.
        self._url = ""
        self._streaming = False
        self._conversation = ""
        self._continue = False
        # The firmware in ember-bridge/firmware: its actions, and what they did.
        #: The actions this puck's firmware has (the stock firmware: none).
        self.action_names: set[str] = {"ember_listen", "ember_hush", "ember_phase", "ember_chime"}
        #: Every action the bridge ran, in order: (name, values).
        self.calls: list[tuple[str, dict[str, int]]] = []
        #: True while the microphone is being sent (the firmware's voice assistant is running).
        self.mic_open = False
        #: True while a reply is playing (the voice assistant is busy: `ember_listen` does nothing).
        self.playing = False
        #: The puck's own volume number (what its dial turns), and every value the bridge set it to.
        self.volume = 1.0
        self.volume_sets: list[float] = []
        self._on_volume: Callable[[float], None] | None = None

    # ------------------------------------------------------------------ the connection

    def link(self, settings: SatelliteConfig) -> "FakePuck":
        """The connection factory the bridge is given."""
        self.linked.append(settings)
        return self

    async def connect(self, on_lost: Callable[[bool], Awaitable[None]]) -> None:
        self.connects += 1
        if self.connect_failures:
            raise self.connect_failures.pop(0)
        self._on_lost = on_lost

    async def device_info(self) -> PuckInfo:
        return self.info

    def subscribe(self, **handlers: Callable[..., Awaitable[Any]]) -> Callable[[], None]:
        self._handlers = handlers
        self.connected.set()

        def unsubscribe() -> None:
            self._handlers = {}

        return unsubscribe

    async def wake_words(self, choose: str = "") -> WakeWords:
        if not self._handlers:  # the firmware answers only its voice assistant
            return WakeWords()
        if choose in self.wake_word_ids:
            self.active_wake_words = (choose,)
        return WakeWords(dict(self.wake_word_ids), self.active_wake_words)

    async def listen_for(self, ids: tuple[str, ...]) -> None:
        self.listen_calls.append(tuple(ids))
        self.active_wake_words = tuple(ids)

    def send_event(self, event: Event, data: dict[str, str] | None = None) -> None:
        if not self.connected.is_set():
            raise ConnectionError("not connected")
        self.events.append((event, dict(data) if data is not None else None))
        self._news.set()
        self._firmware(event, data or {})

    async def actions(self) -> frozenset[str]:
        return frozenset(self.action_names)

    async def call(self, action: str, **values: int) -> None:
        if action not in self.action_names:
            raise LinkError("failed", f"no action {action}")
        self.calls.append((action, dict(values)))
        self._news.set()
        if action == "ember_listen":
            # voice_assistant.start, unless it is running already.
            if not self.mic_open and not self.playing and self._handlers:
                self.mic_open = True
                self._spawn(self._handlers["on_start"]("", 0, None, None))
        elif action == "ember_hush" and self.mic_open:
            self.mic_open = False
            self._spawn(self._handlers["on_stop"](True))

    async def watch_volume(self, on_volume: Callable[[float], None]) -> bool:
        self._on_volume = on_volume
        on_volume(self.volume)  # the firmware reports every state once at the start
        return True

    async def set_volume(self, level: float) -> None:
        self.volume = round(level, 2)
        self.volume_sets.append(self.volume)
        self._news.set()
        if self._on_volume is not None:
            self._on_volume(self.volume)

    def turn_dial(self, clicks: int) -> None:
        """Turn the dial: each click is 0.05 of the puck's own volume, as in the firmware."""
        for _ in range(abs(clicks)):
            self.volume = round(max(0.0, min(1.0, self.volume + (0.05 if clicks > 0 else -0.05))), 2)
            if self._on_volume is not None:
                self._on_volume(self.volume)

    async def disconnect(self) -> None:
        self.disconnects += 1
        self.connected.clear()

    # ------------------------------------------------------------------ the firmware's own doing

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _firmware(self, event: Event, data: dict[str, str]) -> None:
        """What the real firmware does with an event, as far as the bridge depends on it."""
        if event in (Event.STT_VAD_END, Event.RUN_END, Event.ERROR) and self.mic_open:
            # These close the microphone; the firmware says so with an empty last piece of audio.
            self.mic_open = False
            if event == Event.STT_VAD_END and self._handlers:
                self._spawn(self._handlers["on_stop"](False))
        if event == Event.RUN_START:
            self._url = data.get("url", "")
            self._streaming = False
        elif event == Event.INTENT_PROGRESS and data.get("tts_start_streaming") == "1" and self._url:
            self._streaming = True
            self._play(self._url)
        elif event == Event.INTENT_END:
            self._conversation = data.get("conversation_id", "")
            self._continue = data.get("continue_conversation") == "1"
        elif event == Event.TTS_END and not self._streaming and data.get("url"):
            self._play(data["url"])

    def _play(self, url: str) -> None:
        if not self.fetches_replies:
            return
        result = Fetch(url)
        self.fetches.append(result)
        self._spawn(self._played(result))

    async def _played(self, result: Fetch) -> None:
        self.playing = True
        try:
            await fetch(result.url, self.hang_up_after, into=result)
        finally:
            self.playing = False
        self._news.set()
        if result.complete:
            finished = self._handlers.get("on_announce_finished")
            if finished is not None:
                await finished(None)
            if self._continue and self.follows_up and self._handlers:
                self._continue = False
                await self.wake(conversation_id=self._conversation, phrase=None)

    # ------------------------------------------------------------------ what a person does

    async def wake(self, conversation_id: str = "", phrase: str | None = "okay nabu") -> int | None:
        """The wake word (or the button, or a follow-up): the puck asks for a run."""
        self.mic_open = True
        return await self._handlers["on_start"](conversation_id, 0, None, phrase)

    async def say(self, pcm: bytes, pace: float | None = None) -> None:
        """Send microphone audio, in the firmware's 32 ms pieces, in order.

        `pace`: seconds to wait after each piece, for tests where what the bridge works out
        on another thread (the name detector) must keep up with the sound. A real puck sends
        a piece every 32 ms; 0 only lets the event loop turn between pieces.
        """
        on_audio = self._handlers["on_audio"]
        for start in range(0, len(pcm), MIC_CHUNK_BYTES):
            await on_audio(pcm[start : start + MIC_CHUNK_BYTES], None)
            if pace is not None:
                await asyncio.sleep(pace)
        await asyncio.sleep(0)

    async def press_stop(self) -> None:
        """The center button, a wake word or "stop" while a run is going (or, on a puck that
        streams its microphone all the time, while nothing is)."""
        self.mic_open = False
        await self._handlers["on_stop"](True)

    async def lose_connection(self) -> None:
        """Wi-Fi drops, or the puck restarts."""
        self.connected.clear()
        if self._on_lost is not None:
            await self._on_lost(False)

    # ------------------------------------------------------------------ for the tests

    def phases(self) -> list[int]:
        """The ring phases the bridge asked for (`ember_phase`), in order."""
        return [values["phase"] for action, values in self.calls if action == "ember_phase"]

    def called(self, action: str) -> int:
        """How many times the bridge ran one action."""
        return sum(1 for name, _values in self.calls if name == action)

    async def wait_called(self, action: str, count: int = 1, timeout: float = 5.0) -> None:
        """Wait until the bridge has run one action `count` times."""

        async def arrived() -> None:
            while self.called(action) < count:
                self._news.clear()
                await self._news.wait()

        try:
            await asyncio.wait_for(arrived(), timeout)
        except asyncio.TimeoutError:
            raise AssertionError(f"{action} wasn't run {count} times within {timeout} s; calls so far: {self.calls}") from None

    async def wait_phase(self, phase: int, count: int = 1, timeout: float = 5.0) -> None:
        """Wait until the ring has been set to `phase` `count` times."""

        async def arrived() -> None:
            while self.phases().count(phase) < count:
                self._news.clear()
                await self._news.wait()

        try:
            await asyncio.wait_for(arrived(), timeout)
        except asyncio.TimeoutError:
            raise AssertionError(f"the ring never showed phase {phase} (x{count}) within {timeout} s; phases so far: {self.phases()}") from None

    def names(self) -> list[str]:
        """The events so far, by name."""
        return [event.name for event, _data in self.events]

    def data(self, wanted: Event, nth: int = 0) -> dict[str, str] | None:
        """The data of the nth event of one kind."""
        return [data for event, data in self.events if event == wanted][nth]

    async def wait_for(self, wanted: Event, count: int = 1, timeout: float = 5.0) -> None:
        """Wait until `count` events of one kind have arrived."""

        async def arrived() -> None:
            while sum(1 for event, _data in self.events if event == wanted) < count:
                self._news.clear()
                await self._news.wait()

        try:
            await asyncio.wait_for(arrived(), timeout)
        except asyncio.TimeoutError:
            raise AssertionError(f"no {wanted.name} (x{count}) within {timeout} s; events so far: {self.names()}") from None

    async def wait_fetched(self, count: int = 1, timeout: float = 5.0) -> Fetch:
        """Wait until the nth reply has been fetched to its end (or the line dropped)."""

        async def arrived() -> None:
            while len(self.fetches) < count:
                self._news.clear()
                await self._news.wait()
            await self.fetches[count - 1].done.wait()

        try:
            await asyncio.wait_for(arrived(), timeout)
        except asyncio.TimeoutError:
            raise AssertionError(f"reply {count} wasn't fetched within {timeout} s; events so far: {self.names()}") from None
        return self.fetches[count - 1]
