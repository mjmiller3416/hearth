"""The whole loop against the fake hub: a turn goes in, the right events come back, in order.

The brain is scripted and the speech model is faked; the hub client, the event sender, the
wake rule, the sentence cutting and the speech relay are the real code, talking to a fake hub
and a fake voice worker over real HTTP.
"""

from __future__ import annotations

import base64
import time
from typing import Any

from ember_bridge.brain import BrainEvent
from ember_bridge.config import Config
from ember_bridge.turn import BARE_WAKE_REPLY, SORRY_LOST, SORRY_THINKING
from conftest import BREAK, DONE, BridgeThread, FakeBrain, FakeStt, reply, text
from fake_hub import FakeHub
from fake_voice import FakeVoice, tone


def recording(words: str) -> str:
    """A fake recording for FakeStt: the words themselves, base64."""
    return base64.b64encode(words.encode()).decode()


def audio_bytes(hub: FakeHub, turn_id: str) -> bytes:
    return b"".join(base64.b64decode(e["b64"]) for e in hub.events(turn_id) if e["type"] == "audio")


def test_a_text_turn_comes_back_heard_said_spoken_and_done(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("Two plus two ", "is four."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="what is two plus two", conversation="c_abc")
        events = hub.wait_done(turn)

    kinds = hub.kinds(turn)
    assert kinds[0] == "heard" and kinds[-1] == "done"
    assert events[0] == {"type": "heard", "text": "what is two plus two"}
    assert hub.said(turn) == "Two plus two is four."
    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": False}
    assert brain.asked == [("c_abc", "what is two plus two")]
    assert brain.prepared == ["c_abc"]
    # The speech: one sentence, the configured voice, raw PCM, relayed whole.
    assert voice.speaks == [{"text": "Two plus two is four.", "voice": "Narrator", "format": "pcm"}]
    assert audio_bytes(hub, turn) == tone("Two plus two is four.")
    assert all(e["rate"] == 24000 for e in events if e["type"] == "audio")
    assert voice.warms == 1


def test_speech_is_relayed_sentence_by_sentence_in_order(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    sentences = ["Dinner tonight is tacos. ", "Maryann is cooking them. ", "They will be ready at six."]
    voice.piece_delay = 0.01  # sentences overlap on the worker: the relay must still keep them apart
    brain = FakeBrain(lambda words: reply(*sentences))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="what's for dinner")
        hub.wait_done(turn)

    assert [s["text"] for s in voice.speaks] == [s.strip() for s in sentences]
    assert audio_bytes(hub, turn) == b"".join(tone(s.strip()) for s in sentences)
    # No audio event over one second, none odd-sized, and the contract's 64 KB is never neared.
    sizes = [len(base64.b64decode(e["b64"])) for e in hub.events(turn) if e["type"] == "audio"]
    assert max(sizes) <= 48_000 and all(size % 2 == 0 for size in sizes)
    # Text for a sentence is never behind its sound.
    kinds = hub.kinds(turn)
    assert kinds.index("say") < kinds.index("audio")


def test_the_first_sentence_is_spoken_while_the_rest_is_still_being_written(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: [text("Here is the first sentence. "), 0.6, text("And this one comes later."), BREAK, DONE])
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="tell me two things")
        hub.wait_done(turn)

    first_audio = hub.first_at(turn, "audio")
    done = hub.first_at(turn, "done")
    assert first_audio is not None and done is not None
    assert first_audio < 0.45, f"speech waited for the whole reply ({first_audio:.2f} s)"
    assert done > 0.6


def test_a_wake_turn_that_is_not_for_ember_is_ignored_and_nothing_else_happens(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain()
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(audio_b64=recording("I think we should leave around three."), wake=True)
        events = hub.wait_done(turn)
        mid = hub.add_turn(audio_b64=recording("The fire burned down to a glowing ember."), wake=True)
        assert hub.wait_done(mid) == [{"type": "ignored"}]

    assert events == [{"type": "ignored"}]
    assert brain.asked == [] and voice.speaks == []


def test_a_wake_turn_for_ember_has_her_name_taken_off(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("The capital of France is Paris."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(audio_b64=recording("Hey, Penelope, what's the capital of France?"), wake=True)
        events = hub.wait_done(turn)
        misheard = hub.add_turn(audio_b64=recording("Pennelope set a timer for ten minutes"), wake=True)
        hub.wait_done(misheard)

    assert events[0] == {"type": "heard", "text": "what's the capital of France?"}
    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": False}
    assert hub.events(misheard)[0] == {"type": "heard", "text": "set a timer for ten minutes"}
    assert [words for _c, words in brain.asked] == ["what's the capital of France?", "set a timer for ten minutes"]


def test_only_her_name_gets_a_yes_and_listens_again(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain()
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(audio_b64=recording("Hey Penelope."), wake=True)
        events = hub.wait_done(turn)

    assert hub.said(turn) == BARE_WAKE_REPLY
    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": True}
    assert brain.asked == []


def test_a_tapped_turn_with_nothing_said_ends_quietly(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain()
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(audio_b64=recording(""), wake=False)
        events = hub.wait_done(turn)

    assert events == [{"type": "done", "spoken": False, "expects_reply": False}]
    assert brain.asked == [] and voice.speaks == []


def test_a_reply_that_ends_in_a_question_expects_a_reply(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("Sure. ", "For how many minutes?"))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="set a timer")
        events = hub.wait_done(turn)

    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": True}


def test_a_tool_shows_as_thinking_and_text_after_it_does_not_run_into_text_before(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    script = [
        text("One moment."), BREAK,
        BrainEvent("tool", tool="mcp__ember__get_shopping_list"), 0.05,
        BrainEvent("tool", tool="WebSearch"), 0.05,
        text("The list has milk and eggs."), BREAK, DONE,
    ]  # fmt: skip
    with BridgeThread(config, brain=FakeBrain(lambda words: script), stt=FakeStt()):
        turn = hub.add_turn(text="what's on the list")
        events = hub.wait_done(turn)

    labels = [e["label"] for e in events if e["type"] == "thinking"]
    assert labels == ["Checking the shopping list", "Searching the web"]  # the hub's own title, then the web
    assert hub.said(turn) == "One moment. The list has milk and eggs."
    assert [s["text"] for s in voice.speaks] == ["One moment.", "The list has milk and eggs."]


def test_markdown_never_reaches_the_voice(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("**Tacos** tonight! 🌮 See https://www.example.com/menu for more."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="dinner?")
        hub.wait_done(turn)

    assert [s["text"] for s in voice.speaks] == ["Tacos tonight!", "See example.com for more."]


def test_when_the_voice_fails_the_text_still_arrives_and_done_says_not_spoken(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    voice.mode = "error"
    brain = FakeBrain(lambda words: reply("The capital of France is Paris. ", "It is a lovely city."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="capital of France")
        events = hub.wait_done(turn)

    assert hub.said(turn) == "The capital of France is Paris. It is a lovely city."
    assert "audio" not in hub.kinds(turn)
    assert events[-1] == {"type": "done", "spoken": False, "expects_reply": False}
    # The first sentence was tried twice. The second may already have been asked for (the
    # bridge sends one sentence ahead), but nothing is retried after speech is given up on.
    asked = [s["text"] for s in voice.speaks]
    assert asked.count("The capital of France is Paris.") == 2
    assert asked.count("It is a lovely city.") <= 1


def test_when_the_voice_worker_is_down_speech_is_skipped_at_once(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    voice.stop()  # nothing is listening at its address any more
    brain = FakeBrain(lambda words: reply("Four."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="two plus two")
        started = time.monotonic()
        events = hub.wait_done(turn)
        took = time.monotonic() - started

    assert events[-1] == {"type": "done", "spoken": False, "expects_reply": False}
    assert hub.said(turn) == "Four."
    assert took < 3.0, f"a dead voice worker held the turn for {took:.1f} s"


def test_a_voice_that_never_answers_is_given_up_on(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    import ember_bridge.turn as turn_module
    from ember_bridge.tts import Speaker

    class Impatient(Speaker):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **{**kwargs, "first_audio_timeout": 0.3})

    monkeypatch.setattr(turn_module, "Speaker", Impatient)
    voice.mode = "hang"
    with BridgeThread(config, brain=FakeBrain(lambda words: reply("The answer is four.")), stt=FakeStt()):
        turn = hub.add_turn(text="two plus two")
        events = hub.wait_done(turn)
        deadline = time.monotonic() + 3
        while not voice.abandoned and time.monotonic() < deadline:
            time.sleep(0.02)

    assert events[-1] == {"type": "done", "spoken": False, "expects_reply": False}
    assert hub.said(turn) == "The answer is four."
    assert voice.abandoned == ["The answer is four."]  # the bridge hung up on the worker


def test_a_brain_failure_ends_with_a_sentence_fit_to_say(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    nothing = FakeBrain(lambda words: [BrainEvent("done", ok=False, error="rate_limit")])
    with BridgeThread(config, brain=nothing, stt=FakeStt()):
        turn = hub.add_turn(text="hello")
        assert hub.wait_done(turn)[-1] == {"type": "error", "message": SORRY_THINKING}

    partway = FakeBrain(lambda words: [text("Well, the thing is "), BrainEvent("done", ok=False, error="timeout")])
    with BridgeThread(config, brain=partway, stt=FakeStt()):
        turn = hub.add_turn(text="hello")
        assert hub.wait_done(turn)[-1] == {"type": "error", "message": SORRY_LOST}


def test_a_crash_inside_a_turn_still_ends_it(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    def explode(words: str) -> list[Any]:
        raise RuntimeError("bug")

    with BridgeThread(config, brain=FakeBrain(explode), stt=FakeStt()):
        turn = hub.add_turn(text="hello")
        events = hub.wait_done(turn)
        again = hub.add_turn(text="hello again")  # and the bridge keeps serving
        hub.wait_done(again)

    assert events[-1]["type"] == "error"


def test_two_screens_at_once_do_not_mix(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: [0.1, *reply(f"You asked about {words}. ", f"That is all on {words}.")])
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        one = hub.add_turn(text="apples", conversation="c_wall", device="wall")
        two = hub.add_turn(text="pears", conversation="c_phone", device="phone")
        hub.wait_done(one)
        hub.wait_done(two)

    assert hub.said(one) == "You asked about apples. That is all on apples."
    assert hub.said(two) == "You asked about pears. That is all on pears."
    assert audio_bytes(hub, one) == tone("You asked about apples.") + tone("That is all on apples.")
    assert audio_bytes(hub, two) == tone("You asked about pears.") + tone("That is all on pears.")


def test_the_voice_is_not_warmed_for_a_wake_recording_when_that_is_switched_off(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    from dataclasses import replace

    quiet = replace(config, warm_on_wake=False)
    with BridgeThread(quiet, brain=FakeBrain(), stt=FakeStt()):
        ignored = hub.add_turn(audio_b64=recording("Pass the salt please."), wake=True)
        hub.wait_done(ignored)
        assert voice.warms == 0
        addressed = hub.add_turn(audio_b64=recording("Penelope, what is two plus two?"), wake=True)
        hub.wait_done(addressed)
        assert voice.warms == 1


# ---------------------------------------------------------------------------- a puck the home server hears
# docs/ember-satellite.md, "Hearing on the server": such a puck's question arrives as a turn
# with `heard`: "named" (the recording opens with her name) or "open" (said in the few
# seconds she keeps listening after an answer, so it may not be meant for her).


def test_a_question_the_server_heard_by_name_has_the_name_taken_off(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        plain = hub.add_turn(audio_b64=recording("Penelope, what time is it?"), heard="named")
        hub.wait_done(plain)
        # The recording opens a moment before the name: the end of what came before can be in it.
        tail = hub.add_turn(audio_b64=recording("dinner. Penelopy, turn the lights off"), heard="named")
        hub.wait_done(tail)
        # Speech to text wrote the name some other way: the words are kept whole and still answered.
        odd = hub.add_turn(audio_b64=recording("Parnelope what time is it"), heard="named")
        hub.wait_done(odd)
        # Only the name: nothing to answer, and no "Yes?" either (the puck is already listening).
        bare = hub.add_turn(audio_b64=recording("Penelope."), heard="named")
        events = hub.wait_done(bare)

    assert [words for _c, words in brain.asked] == ["what time is it?", "turn the lights off", "Parnelope what time is it"]
    assert hub.events(plain)[0] == {"type": "heard", "text": "what time is it?"}
    assert events == [{"type": "done", "spoken": False, "expects_reply": False}]


def test_words_overheard_after_an_answer_get_no_reply_when_she_passes(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("PA", "SS") if "homework" in words else reply("Sure. ", "It is sunny."))
    with BridgeThread(config, brain=brain, stt=FakeStt()) as bridge:
        chatter = hub.add_turn(audio_b64=recording("did you finish your homework"), heard="open")
        events = hub.wait_done(chatter)
        meant = hub.add_turn(audio_b64=recording("and what about tomorrow"), heard="open")
        hub.wait_done(meant)
        passed = set(bridge.bridge.passed)

    # Not for her: nothing is shown, said or spoken.
    assert events == [{"type": "done", "spoken": False, "expects_reply": False}]
    assert chatter in passed and meant not in passed, "the puck is told, so it stops listening to the chatter"
    assert hub.events(meant)[0] == {"type": "heard", "text": "and what about tomorrow"}
    assert hub.said(meant) == "Sure. It is sunny."
    assert hub.events(meant)[-1] == {"type": "done", "spoken": True, "expects_reply": False}
    assert " ".join(s["text"] for s in voice.speaks) == "Sure. It is sunny."


def test_a_short_answer_that_only_starts_like_the_pass_word_is_still_said(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("Pa", "ss") if "word" in words else reply("Pasta."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        dinner = hub.add_turn(audio_b64=recording("what's for dinner"), heard="open")
        hub.wait_done(dinner)
        # Without `heard: open` nothing is held back or swallowed, whatever the reply is.
        named = hub.add_turn(audio_b64=recording("Penelope, say the word pass"), heard="named")
        hub.wait_done(named)

    assert hub.said(dinner) == "Pasta." and hub.events(dinner)[-1]["spoken"] is True
    assert hub.said(named) == "Pass" and hub.events(named)[-1]["spoken"] is True


def test_overheard_words_that_come_to_nothing_end_quietly(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    def brain_script(words: str) -> list[Any]:
        if "broken" in words:
            return [BrainEvent("done", ok=False, error="boom")]
        return [BrainEvent("tool", tool="mcp__hearth__get_calendar"), text("You have swim at four."), DONE]

    brain = FakeBrain(brain_script)
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        failed = hub.add_turn(audio_b64=recording("something broken here"), heard="open")
        events = hub.wait_done(failed)
        acted = hub.add_turn(audio_b64=recording("what's on today"), heard="open")
        hub.wait_done(acted)

    # A failure on words nobody may have meant for her: no "sorry", nothing at all.
    assert events == [{"type": "done", "spoken": False, "expects_reply": False}]
    # A tool call means she took it as hers: the words show before the "thinking" line.
    assert hub.kinds(acted)[:2] == ["heard", "thinking"] and hub.said(acted) == "You have swim at four."
