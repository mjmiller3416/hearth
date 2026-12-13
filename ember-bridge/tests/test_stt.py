"""Speech to text's bookkeeping (ember_bridge/stt.py): the models themselves are not loaded here."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from ember_bridge.log import EmberLogger
from ember_bridge.stt import SttError, Transcriber


class Counting(Transcriber):
    """A transcriber whose model is a counter."""

    def __init__(self, **settings: Any) -> None:
        super().__init__("small.en", EmberLogger("ember-test", "error"), **settings)
        self.calls: list[bytes] = []
        self.release = threading.Event()
        self.release.set()
        self.fail = False

    def transcribe_wav(self, data: bytes) -> str:
        self.calls.append(data)
        self.release.wait(5)
        if self.fail:
            raise SttError("boom")
        return f"words {len(self.calls)}"


def test_the_same_recording_is_transcribed_once() -> None:
    stt = Counting()

    async def scenario() -> list[str]:
        # A puck's run works the words out ahead; the turn made from the recording asks again.
        first = await stt.transcribe(b"one")
        again = await stt.transcribe(b"one")
        other = await stt.transcribe(b"two")
        return [first, again, other]

    assert asyncio.run(scenario()) == ["words 1", "words 1", "words 2"] and stt.calls == [b"one", b"two"]


def test_two_askers_at_once_share_one_piece_of_work() -> None:
    stt = Counting()
    stt.release.clear()

    async def scenario() -> list[str]:
        both = [asyncio.create_task(stt.transcribe(b"one")) for _ in range(2)]
        await asyncio.sleep(0.05)
        stt.release.set()
        return list(await asyncio.gather(*both))

    assert asyncio.run(scenario()) == ["words 1", "words 1"] and stt.calls == [b"one"]


def test_a_failure_is_not_remembered() -> None:
    stt = Counting()

    async def scenario() -> str:
        stt.fail = True
        with pytest.raises(SttError):
            await stt.transcribe(b"one")
        stt.fail = False
        return await stt.transcribe(b"one")

    assert asyncio.run(scenario()) == "words 2"


def test_the_card_is_only_used_when_asked_for() -> None:
    plain = Counting()
    assert plain.device == "cpu" and plain.hint == ""
    card = Counting(device="cuda", gpu_model="large-v3-turbo", hint="Penelope,")
    assert (card.device, card.gpu_model, card.hint) == ("cuda", "large-v3-turbo", "Penelope,")
