"""A puck whose microphone the home server hears (`"hearing": "server"`), against the fake puck.

docs/ember-satellite.md, "Hearing on the server". The puck streams its microphone all the
time; the bridge listens for the name (a fake detector here: `fake_puck.FakeEar` takes a loud
high tone for it), begins the runs itself, and moves the ring with the firmware's
`ember_phase` action. Nothing that would close the puck's microphone may be sent while a
screen is answering.
"""

from __future__ import annotations

import asyncio
import base64
import io
import time
import wave
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, AsyncIterator

from ember_bridge.config import Config, SatelliteConfig
from ember_bridge.govee import GoveeClient
from ember_bridge.hub import HubClient
from ember_bridge.log import EmberLogger
from ember_bridge.satellite import (
    PHASE_IDLE,
    PHASE_LISTENING,
    PHASE_THINKING,
    PHASE_WAITING,
    Event,
    SatelliteManager,
    ServerHearing,
    StreamRun,
)
from ember_bridge.tools import ToolRegistry
from ember_bridge.tts import VoiceClient
from ember_bridge.turn import Parts
from conftest import FakeBrain, reply
from fake_hub import FakeHub
from fake_puck import FakeEar, FakeJudge, FakePuck, name, quiet, talking
from fake_voice import FakeVoice
from test_satellite import ScriptedStt, settled

#: Events that close a streaming puck's microphone: none may be sent while a screen answers.
MIC_CLOSERS = {"STT_VAD_END", "STT_END", "RUN_END", "ERROR", "TTS_END", "INTENT_PROGRESS"}
#: Someone says a sentence and stops.
A_QUESTION = talking(1.2) + quiet(1.2)


def streaming(config: Config, speak_on: str = "wall", wake_word: str = "", **changes: Any) -> Config:
    """The test settings plus one puck the server hears."""
    puck = SatelliteConfig(name="living", host="192.0.2.10", room="living room", speak_on=speak_on, hearing="server", wake_word=wake_word)
    return replace(config, satellites=(puck,), satellite_audio_port=0, satellite_audio_format="wav", **changes)


@asynccontextmanager
async def serving(config: Config, puck: FakePuck, brain: Any, stt: Any, judge: Any = None, ear: Any = "fake") -> AsyncIterator[SimpleNamespace]:
    """The pucks' side of the bridge with a fake detector, running, the puck streaming."""
    log = EmberLogger("ember-test", "error")
    hub = HubClient(config.hub_url, config.bridge_token, log)
    voice = VoiceClient(config.voice_url, config.voice_token_file, config.voice, log)
    govee = GoveeClient("", log)
    registry = ToolRegistry(hub, govee, log)
    await registry.refresh()
    parts = Parts(config, hub, stt, brain, voice, registry, log, None)
    hearing = ServerHearing(FakeEar() if ear == "fake" else ear, judge)
    manager = SatelliteManager(parts, link_factory=puck.link, hearing=hearing)
    task = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(puck.connected.wait(), 5)
        satellite = manager.satellites[0]
        if satellite.settings.hearing == "server" and hearing.ear is not None and "ember_listen" in puck.action_names:
            await puck.wait_called("ember_listen")
            await until(lambda: satellite.streaming or puck.mic_open)
        yield SimpleNamespace(manager=manager, satellite=satellite, parts=parts, hearing=hearing)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await voice.aclose()
        await govee.aclose()
        await hub.aclose()


async def until(condition: Any, timeout: float = 5.0, what: str = "it never happened") -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, what
        await asyncio.sleep(0.01)


async def say_the_name(puck: FakePuck, satellite: Any, before: bytes = b"") -> StreamRun:
    """A quiet room, then the name: returns the run the bridge began on hearing it."""
    was = satellite.current
    await puck.say(quiet(2.5) + before + name() + quiet(0.3), pace=0.002)
    await until(lambda: isinstance(satellite.current, StreamRun) and satellite.current is not was, what="the name was never heard")
    return satellite.current


def seconds_of(body: dict[str, Any]) -> float:
    with wave.open(io.BytesIO(base64.b64decode(body["audio_b64"])), "rb") as heard:
        assert heard.getframerate() == 16000
        return heard.getnframes() / 16000


# ---------------------------------------------------------------------------- the name, heard here


def test_the_server_hears_the_name_and_the_wall_answers(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("The puck should not answer this."))
    stt = ScriptedStt("nothing")

    async def scenario() -> Any:
        async with serving(streaming(config, wake_word="penelope", follow_up_seconds=0.0), puck, brain, stt) as rig:
            assert rig.satellite.stream_mode and puck.active_wake_words == (), "the puck's own wake word is off"
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            assert puck.mic_open, "the puck is still streaming"
            return run

    run = asyncio.run(scenario())
    assert run.cause == "name" and run.outcome == "answered on screen"
    # The ring: waiting for the command, hearing it, thinking until the wall is done, idle.
    assert puck.phases() == [PHASE_WAITING, PHASE_LISTENING, PHASE_THINKING, PHASE_IDLE]
    assert puck.called("ember_chime") == 1
    # Nothing that closes the microphone went to the puck.
    assert not MIC_CLOSERS & set(puck.names())
    assert hub.relay_events == [("wall", "wake")]
    ((turn_id, query),) = hub.relayed
    assert query["device"] == "wall" and query["heard"] == "named"
    # The recording opens before the name was heard, so the name is in it for speech to text.
    assert 2.8 <= seconds_of(hub.turns[turn_id].body) <= 5.0
    assert stt.heard == [] and brain.asked == [] and puck.fetches == []


def test_what_is_said_after_an_answer_needs_no_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> tuple[Any, Any]:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            first = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            # The wall says the answer; the puck then listens again by itself.
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            await puck.say(quiet(0.5) + A_QUESTION)
            await until(lambda: len(hub.relayed) == 2, what="the second question never reached the wall")
            # ... and again after that answer; this time nobody says anything.
            await puck.wait_phase(PHASE_WAITING, count=3)
            await puck.say(quiet(4.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return first, second

    first, second = asyncio.run(scenario())
    assert (first.cause, second.cause) == ("name", "follow-up") and second.follow_up
    (first_turn, first_query), (second_turn, second_query) = hub.relayed
    conversation = hub.turns[first_turn].body["conversation"]
    assert first_query["heard"] == "named"
    # The second was said without the name, to nobody's question: it may not be for her.
    assert second_query["heard"] == "open" and second_query["conversation"] == conversation
    assert hub.turns[second_turn].body["conversation"] == conversation
    assert hub.relay_events == [("wall", "wake"), ("wall", "wake"), ("wall", "wake"), ("wall", "idle")]
    assert puck.phases()[-1] == PHASE_IDLE and not MIC_CLOSERS & set(puck.names())
    assert puck.called("ember_chime") == 1, "only the name gets the sound"


def test_the_answer_to_her_question_is_not_marked_as_overheard(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = {"expects_reply": True}

    async def scenario() -> Any:
        # follow_up_seconds 0: she listens again only because she asked something.
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            hub.relay_auto = {"expects_reply": False}
            await puck.say(quiet(0.5) + A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return second

    second = asyncio.run(scenario())
    assert second.asked and second.heard == ""
    assert "heard" not in hub.relayed[1][1]
    assert hub.relayed[1][1]["conversation"] == hub.turns[hub.relayed[0][0]].body["conversation"]


def test_with_follow_up_off_an_answer_that_asks_nothing_ends_the_listening(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            await asyncio.sleep(0.8)
            return run, rig.satellite.current

    run, current = asyncio.run(scenario())
    assert run.outcome == "answered on screen" and current is None
    assert puck.phases().count(PHASE_WAITING) == 1


def test_the_name_alone_then_nothing_goes_back_to_idle(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(quiet(8.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            assert puck.mic_open, "the puck is still streaming"
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "nothing said"
    assert puck.phases() == [PHASE_WAITING, PHASE_IDLE] and hub.relayed == []
    assert hub.relay_events == [("wall", "wake"), ("wall", "idle")]
    assert not MIC_CLOSERS & set(puck.names())


# ---------------------------------------------------------------------------- waiting through a pause


def test_a_pause_is_waited_through_when_the_sentence_is_not_finished(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    # "What's the weather in ..." (not finished), "... Denver" (finished).
    judge = FakeJudge(0.1, 0.1, 0.9)

    async def scenario() -> None:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), judge=judge) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(talking(1.0) + quiet(1.2) + talking(1.0) + quiet(1.2), pace=0)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)

    asyncio.run(scenario())
    ((turn_id, _query),) = hub.relayed
    # Both halves are in one recording: the stock 0.7 s rule would have sent the first alone.
    assert seconds_of(hub.turns[turn_id].body) >= 1.6 + 1.0 + 1.2 + 1.0
    assert len(judge.asked) == 3, "asked at 0.5 s and 1.0 s of the first pause, and at 0.5 s of the second"


def test_a_finished_sentence_ends_after_half_a_second_of_quiet(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    judge = FakeJudge(0.95)

    async def scenario() -> None:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), judge=judge) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(talking(1.2) + quiet(0.6), pace=0)
            await puck.wait_phase(PHASE_THINKING)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert len(hub.relayed) == 1 and len(judge.asked) == 1


def test_without_the_end_of_turn_model_a_second_of_quiet_ends_it(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> None:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            # 0.8 s of quiet in the middle no longer ends it (the stock rule is 0.7 s).
            await puck.say(talking(1.0) + quiet(0.8) + talking(1.0) + quiet(1.2))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)

    asyncio.run(scenario())
    ((turn_id, _query),) = hub.relayed
    assert seconds_of(hub.turns[turn_id].body) >= 1.6 + 1.0 + 0.8 + 1.0


# ---------------------------------------------------------------------------- the button, and interrupting


def test_the_button_while_idle_listens_without_the_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await puck.say(quiet(1.0))
            # On a puck that streams all the time the button's press arrives as "stop".
            await puck.press_stop()
            await puck.wait_called("ember_listen", count=2, timeout=6)
            await until(lambda: isinstance(rig.satellite.current, StreamRun), what="the button didn't start a run")
            run = rig.satellite.current
            await puck.say(quiet(0.3) + A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.cause == "button" and run.outcome == "answered on screen"
    ((_turn_id, query),) = hub.relayed
    assert "heard" not in query
    assert puck.called("ember_chime") == 0


def test_the_button_stops_her_and_the_wall(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = None  # the wall is still talking

    async def scenario() -> Any:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await until(lambda: bool(hub.relayed), what="the question never reached the wall")
            await puck.press_stop()
            await until(lambda: bool(hub.relay_stops), what="the wall was never told to stop")
            await settled(rig.satellite)
            # The stream is asked for again, and nothing is begun: the press was a stop.
            await puck.wait_called("ember_listen", count=2, timeout=6)
            await asyncio.sleep(0.3)
            return run, rig.satellite.current

    run, current = asyncio.run(scenario())
    assert run.outcome == "stopped" and current is None
    assert hub.relay_stops == [hub.relayed[0][0]]
    assert puck.phases()[-1] == PHASE_IDLE


def test_saying_the_name_while_she_talks_interrupts_her(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = None  # the wall is still talking

    async def scenario() -> tuple[Any, Any]:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            first = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await until(lambda: bool(hub.relayed), what="the question never reached the wall")
            second = await say_the_name(puck, rig.satellite)
            await until(lambda: bool(hub.relay_stops), what="the wall was never told to stop")
            hub.relay_auto = {"expects_reply": False}
            await puck.say(A_QUESTION)
            await until(lambda: len(hub.relayed) == 2, what="the second question never reached the wall")
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return first, second

    first, second = asyncio.run(scenario())
    assert first.outcome == "stopped" and second.outcome == "answered on screen"
    assert hub.relay_stops == [hub.relayed[0][0]]


def test_the_name_said_twice_is_one_run(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> tuple[Any, Any, int]:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            first = await say_the_name(puck, rig.satellite)
            # "Penelope ... Penelope, what time is it": the second is part of what is said.
            await puck.say(quiet(2.2) + name() + talking(1.0) + quiet(1.2), pace=0.003)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return first, rig.satellite.current, rig.satellite.runs

    first, current, runs = asyncio.run(scenario())
    assert first.outcome == "answered on screen" and current is None and runs == 1
    assert len(hub.relayed) == 1


# ---------------------------------------------------------------------------- no screen: the puck says it


def test_without_a_screen_the_puck_says_the_answer_then_streams_again(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 0
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    stt = ScriptedStt("Penelope, what time is it")

    async def scenario() -> Any:
        async with serving(streaming(config), puck, brain, stt) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)
            # The firmware's own run closed the microphone: it is asked for again.
            await puck.wait_called("ember_listen", count=2, timeout=8)
            await until(lambda: puck.mic_open, what="the stream never came back")
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered"
    # The firmware's own run, from the moment no screen took the question.
    assert puck.names() == [
        "RUN_START", "STT_VAD_END", "STT_END", "INTENT_START", "INTENT_PROGRESS", "INTENT_END", "TTS_START", "TTS_END", "RUN_END",
    ]  # fmt: skip
    # The name is in the recording and taken off the words.
    assert [words for _conversation, words in brain.asked] == ["what time is it"]
    assert hub.relay_events == [("wall", "wake")] and hub.relayed == []


def test_a_tv_that_never_stops_is_not_a_follow_up(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # Sound that just goes on (as loud as the person was), far past any follow-up.
            await puck.say(quiet(0.3) + talking(10.0))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            assert puck.mic_open
            return second

    second = asyncio.run(scenario())
    assert second.cause == "follow-up" and second.outcome == "nothing said"
    assert 7.5 <= second.endpointer.seconds <= 8.5, "given up on after eight seconds"
    # Only the named question reached the wall: the run-on was never transcribed or sent.
    assert len(hub.relayed) == 1
    assert hub.relay_events == [("wall", "wake"), ("wall", "wake"), ("wall", "idle")]


def test_sound_much_quieter_than_the_person_is_not_a_follow_up(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=3.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # A TV across the room, a sixth as loud as the person who asked.
            await puck.say(talking(4.0, level=1500))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return second

    second = asyncio.run(scenario())
    assert second.cause == "follow-up" and second.outcome == "nothing said"
    assert second.endpointer.seconds <= 3.5 and len(hub.relayed) == 1


def test_she_stops_listening_after_words_that_were_not_for_her(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # The bridge's turn loop will pass on whatever the wall is handed next.
            hub.on_relayed = rig.parts.passed.add
            await puck.say(quiet(0.5) + A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return second, rig.parts.passed

    second, passed = asyncio.run(scenario())
    assert second.outcome == "not for her" and passed == set()
    assert puck.phases().count(PHASE_WAITING) == 2, "no third listening"


def test_only_so_many_follow_ups_without_the_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> list[str]:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            outcomes = []
            for count in (2, 3):
                await puck.wait_phase(PHASE_WAITING, count=count)
                run = rig.satellite.current
                await puck.say(quiet(0.5) + A_QUESTION)
                await until(lambda: len(hub.relayed) == count, what="the follow-up never reached the wall")
                await until(lambda: bool(run.outcome), what="the follow-up never ended")
                outcomes.append(run.outcome)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return outcomes

    outcomes = asyncio.run(scenario())
    # Two follow-ups without the name are listened for; after the second she waits for her name.
    assert outcomes == ["answered on screen, listening", "answered on screen"]
    assert puck.phases().count(PHASE_WAITING) == 3


def test_overheard_words_get_no_answer_from_the_puck_either(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("PASS"))
    stt = ScriptedStt("did you finish your homework")

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, brain, stt) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # The wall has gone (closed, asleep) by the time people talk among themselves.
            hub.relay_screens = 0
            await puck.say(quiet(0.5) + A_QUESTION)
            await puck.wait_for(Event.ERROR)
            await settled(rig.satellite)
            return second

    second = asyncio.run(scenario())
    assert second.cause == "follow-up" and second.outcome == "passed"
    assert [words for _conversation, words in brain.asked] == ["did you finish your homework"]
    # Nothing was made to be played, and the puck was told the quiet way.
    assert puck.fetches == [] and "TTS_END" not in puck.names()
    assert puck.data(Event.ERROR)["code"] == "stt-no-text-recognized"


# ---------------------------------------------------------------------------- when it can't, and housekeeping


def test_stock_firmware_is_served_the_stock_way(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"
    puck.action_names = set()  # the stock firmware has no ember_* actions
    hub.relay_screens = 1

    async def scenario() -> bool:
        async with serving(streaming(config, wake_word="penelope"), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            assert not rig.satellite.stream_mode
            await puck.wake()
            await puck.say(quiet(0.3) + A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)
            return rig.satellite.stream_mode

    assert asyncio.run(scenario()) is False
    assert puck.active_wake_words == ("penelope",) and puck.calls == []
    assert puck.names() == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "INTENT_END", "RUN_END"]
    assert "heard" not in hub.relayed[0][1]


def test_without_the_detector_the_puck_keeps_its_own_wake_word(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"

    async def scenario() -> bool:
        async with serving(streaming(config, wake_word="penelope"), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), ear=None) as rig:
            return rig.satellite.stream_mode

    assert asyncio.run(scenario()) is False
    assert puck.active_wake_words == ("penelope",) and puck.calls == []


def test_voice_training_hush_ignores_the_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> tuple[Any, int]:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            rig.manager.hush(30)
            await puck.say(quiet(2.5) + name() + quiet(0.5))
            await until(lambda: rig.hearing.ear.looks >= 1, what="the detector never looked")
            await asyncio.sleep(0.3)
            # The puck's wake word list was touched once (switched off at connect), not by the hush.
            assert puck.listen_calls == [()]
            return rig.satellite.current, rig.satellite.runs

    current, runs = asyncio.run(scenario())
    assert current is None and runs == 0 and hub.relay_events == []


def test_stopping_the_bridge_gives_the_puck_its_wake_word_back(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"

    async def scenario() -> None:
        async with serving(streaming(config, wake_word="penelope"), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()):
            assert puck.active_wake_words == ()

    asyncio.run(scenario())
    assert puck.active_wake_words == ("penelope",) and puck.called("ember_hush") == 1


def test_a_stream_that_stops_is_asked_for_again(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()

    async def scenario() -> None:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await puck.say(quiet(0.5))
            puck.mic_open = False  # the firmware restarted its voice assistant, say
            await puck.wait_called("ember_listen", count=2, timeout=8)
            await until(lambda: puck.mic_open, what="the stream never came back")
            assert rig.satellite.current is None

    asyncio.run(scenario())
