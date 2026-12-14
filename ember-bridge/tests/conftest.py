"""Shared pieces for the tests: a fake hub, a fake voice worker, a scripted brain, and a bridge
running on its own thread so a test can drive it like a screen would."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterator

import pytest

from ember_bridge.brain import BrainEvent
from ember_bridge.config import Config
from ember_bridge.log import EmberLogger
from ember_bridge.service import Bridge
from ember_bridge.turn import RecordingShelf
from fake_hub import FakeHub
from fake_voice import FakeVoice

#: One step of a scripted reply: an event, or a pause in seconds.
Step = BrainEvent | float


def text(words: str) -> BrainEvent:
    return BrainEvent("text", text=words)


BREAK = BrainEvent("break")
DONE = BrainEvent("done", ok=True)


def reply(*pieces: str) -> list[Step]:
    """A scripted reply written in the given pieces, as Claude would stream it."""
    return [*(text(piece) for piece in pieces), BREAK, DONE]


class FakeBrain:
    """Stands in for `Brain`: answers from a script and records what it was asked."""

    def __init__(self, script: Callable[[str], list[Step]] | None = None) -> None:
        self.script = script or (lambda words: reply("Four."))
        self.prepared: list[str] = []
        self.asked: list[tuple[str, str]] = []
        #: A copy of each turn as it was when Claude was asked.
        self.turns: list[dict[str, Any]] = []
        self.stopped: list[str] = []
        self.closed = False
        #: Set while a reply is being written.
        self.busy = threading.Event()
        #: The tool contexts handed in, by turn id.
        self.contexts: dict[str, Any] = {}

    def prepare(self, conversation_id: str) -> None:
        self.prepared.append(conversation_id)

    async def ask(self, turn: dict[str, Any], words: str, context: Any) -> AsyncIterator[BrainEvent]:
        self.asked.append((str(turn.get("conversation")), words))
        self.turns.append(dict(turn))
        self.contexts[str(turn["id"])] = context
        self.busy.set()
        try:
            for step in self.script(words):
                if isinstance(step, (int, float)):
                    await asyncio.sleep(step)
                else:
                    yield step
        finally:
            self.busy.clear()

    def stop(self, conversation_id: str) -> None:
        self.stopped.append(conversation_id)

    def sweep(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class FakeStt:
    """Stands in for the speech model: the "recording" is its own transcript, as UTF-8 bytes."""

    def __init__(self) -> None:
        self.heard: list[str] = []

    async def transcribe(self, data: bytes) -> str:
        words = data.decode("utf-8")
        self.heard.append(words)
        return words


class BridgeThread:
    """A bridge serving turns on a thread of its own, until the `with` block ends."""

    def __init__(self, config: Config, before: Callable[[Bridge], None] | None = None, log: EmberLogger | None = None, **parts: Any) -> None:
        self.config = config
        self.parts = parts
        self.log = log or EmberLogger("ember-test", "error")
        #: Called with the bridge before it starts serving (to change a setting for one test).
        self.before = before
        self.bridge: Bridge | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.error: BaseException | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._main, name="bridge", daemon=True)

    def _main(self) -> None:
        async def serve() -> None:
            self.loop = asyncio.get_running_loop()
            self.bridge = Bridge(self.config, self.log, poll_wait=1, **self.parts)
            if self.before is not None:
                self.before(self.bridge)
            self._ready.set()
            await self.bridge.run()

        try:
            asyncio.run(serve())
        except BaseException as exc:  # shown by the test that owns the thread
            self.error = exc
            self._ready.set()

    def __enter__(self) -> "BridgeThread":
        self._thread.start()
        assert self._ready.wait(10), "the bridge didn't start"
        deadline = time.monotonic() + 15
        while self.error is None and not (self.bridge and self.bridge.ready) and time.monotonic() < deadline:
            time.sleep(0.005)
        if self.error is not None:
            raise self.error
        assert self.bridge is not None and self.bridge.ready, "the bridge never began asking for turns"
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self.loop is not None and self.bridge is not None:
            self.loop.call_soon_threadsafe(self.bridge.stop)
        self._thread.join(15)
        assert not self._thread.is_alive(), "the bridge didn't stop"
        if self.error is not None:
            raise self.error


@pytest.fixture
def hub() -> Iterator[FakeHub]:
    fake = FakeHub().start()
    yield fake
    fake.stop()
    assert fake.violations == [], f"the bridge broke the contract: {fake.violations}"


@pytest.fixture
def voice() -> Iterator[FakeVoice]:
    fake = FakeVoice().start()
    yield fake
    fake.stop()


@pytest.fixture
def config(tmp_path: Path, hub: FakeHub, voice: FakeVoice, monkeypatch: pytest.MonkeyPatch) -> Config:
    """Settings that point at the fakes. Nothing here touches the real config, hub or voice worker."""
    token_file = tmp_path / "voice-worker.json"
    token_file.write_text(json.dumps({"token": voice.token}))
    monkeypatch.setenv("HEARTH_EMBER_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("HEARTH_EMBER_CONFIG", str(tmp_path / "config.json"))
    return Config(
        hub_url=hub.url,
        bridge_token=hub.token,
        voice="Narrator",
        voice_url=voice.url,
        voice_token_file=str(token_file),
        claude_command=str(tmp_path / "no-claude-here"),
        voices_dir=str(tmp_path / "voices"),
        speaker_model=str(tmp_path / "no-voice-model.onnx"),
    )


#: Every recording a test rig's bridge kept (`KeepingShelf`), by the id Hearth was given. Hearth
#: never sees a puck's audio, so this is how a test measures what was handed over.
KEPT: dict[str, bytes] = {}


class KeepingShelf(RecordingShelf):
    """The bridge's shelf, also noting every recording in KEPT (ids are random, so never reused)."""

    def put(self, recording: bytes, now: float | None = None) -> str:
        key = super().put(recording, now)
        KEPT[key] = recording
        return key


def kept_recording(body: dict[str, Any]) -> bytes:
    """The recording behind a relayed turn the fake hub made (its `recording_id`)."""
    assert "audio_b64" not in body or body["audio_b64"] is None, "a puck's audio reached Hearth"
    return KEPT[body["recording_id"]]
