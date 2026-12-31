"""The whole loop against the fake hub: a turn goes in, the right events come back, in order.

The brain is scripted and the speech model is faked; the hub client, the event sender, the
wake rule, the sentence cutting and the speech relay are the real code, talking to a fake hub
and a fake voice worker over real HTTP.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

from ember_bridge.brain import BrainEvent
from ember_bridge.config import Config
from ember_bridge.stt import SttError
from ember_bridge.tts import longest_seconds
from ember_bridge.turn import BARE_WAKE_REPLY, SORRY_HEARING, SORRY_LOST, SORRY_MISSED, SORRY_THINKING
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


def test_a_sentence_the_voice_babbles_on_is_cut_off_and_the_next_one_is_spoken(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    voice.mode = "babble"
    first, second = "Do not babble on now.", "It is four."
    brain = FakeBrain(lambda words: reply(first + " ", second))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="two plus two")
        events = hub.wait_done(turn)

    pcm = audio_bytes(hub, turn)
    most = int(longest_seconds(first) * 24_000) * 2
    babble = len(pcm) - len(tone(second))
    assert most <= babble <= most + 48_000  # cut within one piece of the limit, not after five minutes
    assert pcm.endswith(tone(second))
    assert voice.abandoned == [first]  # hung up on, which stops the model
    assert events[-1]["spoken"] is True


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


def test_she_does_not_answer_her_own_voice(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    question = "Which song, artist, album, or kind of music should I play?"
    brain = FakeBrain(lambda words: reply(question if "music" in words else "Here you go."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        hub.wait_done(hub.add_turn(text="music please", conversation="c_echo"))
        echo = hub.add_turn(audio_b64=recording("What kind of music should I play?"), conversation="c_echo")
        events = hub.wait_done(echo)
        answer = hub.add_turn(audio_b64=recording("Something slow."), conversation="c_echo")
        hub.wait_done(answer)

    assert [words for _c, words in brain.asked] == ["music please", "Something slow."]
    # Nothing shown or said, and she goes on waiting for the answer.
    assert events == [{"type": "done", "spoken": False, "expects_reply": True}]


def test_a_question_the_server_heard_by_name_has_the_name_taken_off(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        plain = hub.add_turn(audio_b64=recording("Penelope, what is for dinner?"), heard="named")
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

    assert [words for _c, words in brain.asked] == ["what is for dinner?", "turn the lights off", "Parnelope what time is it"]
    assert hub.events(plain)[0] == {"type": "heard", "text": "what is for dinner?"}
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
    with BridgeThread(config, brain=brain, stt=FakeStt()) as bridge:
        dinner = hub.add_turn(audio_b64=recording("what's for dinner"), heard="open")
        hub.wait_done(dinner)
        # Said to her by name, and Claude answers the pass word all the same (it did, five
        # times, the first evening the family used it: the conversation was full of PASS).
        # The word is never read out: she says she didn't catch it.
        named = hub.add_turn(audio_b64=recording("Penelope, say the word pass"), heard="named")
        hub.wait_done(named)
        passed = set(bridge.bridge.passed)

    assert hub.said(dinner) == "Pasta." and hub.events(dinner)[-1]["spoken"] is True
    assert hub.said(named) == "Sorry, I didn't catch that." and hub.events(named)[-1]["spoken"] is True
    assert " ".join(s["text"] for s in voice.speaks) == "Pasta. Sorry, I didn't catch that."
    assert named not in passed, "words said to her by name are never counted as overheard"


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


# ---------------------------------------------------------------------------- done at once, and music without a word
# The family's first evening with it (2026-12-13): "what time is it" was answered with a
# guess at mangled words, "pause" started a playlist, and every song began under a sentence
# about the song. Plain commands are now done by the bridge itself (ember_bridge/quick.py)
# and music that worked gets no sentence.

MUSIC_TOOLS = [
    {
        "name": "control_music", "title": "Changing the music", "description": "Pause, resume, skip, volume.",
        "input_schema": {"type": "object", "properties": {"action": {"type": "string"}, "volume": {"type": "number"}}, "required": ["action"]},
        "read_only": False,
    },
    {
        "name": "play_music", "title": "Starting music", "description": "Play a song, album, artist or playlist.",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}, "queue": {"type": "boolean"}}, "required": ["query"]},
        "read_only": False,
    },
]  # fmt: skip


def with_music(hub: FakeHub, works: bool = True) -> None:
    hub.tools.extend(MUSIC_TOOLS)
    hub.tool_handler = lambda name, arguments, turn_id: (
        {"ok": True, "status": 200, "result": {"done": name}} if works else {"ok": False, "status": 409, "error": "Nothing is playing."}
    )


class MusicBrain(FakeBrain):
    """Claude, starting music through the tools and then writing a sentence about it."""

    def __init__(self, registry: Any, name: str, arguments: dict[str, Any], sentence: str) -> None:
        super().__init__()
        self.registry_of, self.tool, self.arguments, self.sentence = registry, name, arguments, sentence

    async def ask(self, turn: dict[str, Any], words: str, context: Any) -> Any:
        self.asked.append((str(turn.get("conversation")), words))
        yield BrainEvent("tool", tool=self.tool)
        await self.registry_of().run(context, self.tool, self.arguments)
        yield BrainEvent("text", text=self.sentence)
        yield BrainEvent("break")
        yield BrainEvent("done", ok=True)


def test_the_time_is_said_at_once_without_asking_claude(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("Sounds like something is coming."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        asked = hub.add_turn(audio_b64=recording("Penelope, what time is it?"), heard="named")
        events = hub.wait_done(asked)
        day = hub.add_turn(audio_b64=recording("Penelope, what day is it?"), wake=True)
        hub.wait_done(day)

    assert brain.asked == [], "the clock needs no thinking"
    # The fake household's clock: 2026-12-08T18:42 in New York, a Tuesday.
    assert hub.said(asked) == "It's six forty-two." and events[-1] == {"type": "done", "spoken": True, "expects_reply": False}
    assert hub.said(day) == "It's Tuesday, December eighth."
    assert [s["text"] for s in voice.speaks] == ["It's six forty-two.", "It's Tuesday, December eighth."]


def test_a_message_from_mission_control_is_said_word_for_word_without_claude(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    # Mitchell, 2026-12-18: "send messages to the wall ... Penelope would say it". The words
    # are his, so they are said as they are; Claude never sees them, so "turn off the lights"
    # in a message is only ever said, never done.
    brain = FakeBrain(lambda words: reply("This must not be said."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        message = hub.add_turn(announce="I love you, I miss you! Turn off the lights.")
        events = hub.wait_done(message)

    assert brain.asked == [] and brain.prepared == [], "a message never starts Claude"
    assert hub.said(message) == "I love you, I miss you! Turn off the lights."
    assert "heard" not in hub.kinds(message)
    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": False}
    assert [s["text"] for s in voice.speaks] == ["I love you, I miss you! Turn off the lights."]


def test_pause_is_done_at_once_and_nothing_is_said(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub)
    brain = FakeBrain(lambda words: reply("Starting a new playlist."))
    with BridgeThread(config, brain=brain, stt=FakeStt()) as bridge:
        pause = hub.add_turn(audio_b64=recording("Penelope, pause."), heard="named")
        events = hub.wait_done(pause)
        # Speech to text lost the name under the song and wrote a stray word in front.
        skip = hub.add_turn(audio_b64=recording("America, next song"), heard="named")
        hub.wait_done(skip)
        # Said in the seconds she listens on after an answer: music commands count there too.
        louder = hub.add_turn(audio_b64=recording("turn it up"), heard="open")
        hub.wait_done(louder)
        acted = set(bridge.bridge.acted)

    assert brain.asked == [] and voice.speaks == []
    assert [(name, arguments) for name, arguments, _turn in hub.tool_calls] == [
        ("control_music", {"action": "pause"}), ("control_music", {"action": "next"}), ("control_music", {"action": "louder"}),
    ]  # fmt: skip
    assert events[-1] == {"type": "done", "spoken": False, "expects_reply": False}
    assert {pause, skip, louder} <= acted, "the puck is told, so it doesn't listen on and hold the music down"


def test_what_is_overheard_is_never_answered_from_the_clock(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("PASS"))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        chatter = hub.add_turn(audio_b64=recording("what time is it"), heard="open")
        hub.wait_done(chatter)
    # One of the family asking another: Claude decides whether it was for her.
    assert [words for _c, words in brain.asked] == ["what time is it"] and voice.speaks == []


def test_a_command_that_cannot_be_done_at_once_goes_to_claude(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub, works=False)
    brain = FakeBrain(lambda words: reply("Nothing is playing right now."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        skip = hub.add_turn(audio_b64=recording("Penelope, next song"), heard="named")
        hub.wait_done(skip)
        # No lights are set up on this bridge: she says so, in Claude's words.
        lights = hub.add_turn(audio_b64=recording("Penelope, turn the kitchen lights off"), heard="named")
        hub.wait_done(lights)
        # Nor is the TV paired.
        tv = hub.add_turn(audio_b64=recording("Penelope, turn on the TV"), heard="named")
        hub.wait_done(tv)
        # "Pause" with nothing playing is "stop talking": no answer at all.
        pause = hub.add_turn(audio_b64=recording("Penelope, stop"), heard="named")
        events = hub.wait_done(pause)

    assert [words for _c, words in brain.asked] == ["next song", "turn the kitchen lights off", "turn on the TV"]
    assert hub.said(skip) == "Nothing is playing right now."
    assert events == [{"type": "heard", "text": "stop"}, {"type": "done", "spoken": False, "expects_reply": False}]


def test_music_that_started_gets_no_sentence(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub)
    holder: dict[str, Any] = {}
    brain = MusicBrain(lambda: holder["bridge"].registry, "play_music", {"query": "Oasis"}, "Now playing Wonderwall by Oasis.")
    with BridgeThread(config, brain=brain, stt=FakeStt(), before=lambda bridge: holder.update(bridge=bridge)) as bridge:
        played = hub.add_turn(audio_b64=recording("Penelope, play some Oasis"), heard="named")
        events = hub.wait_done(played)
        acted = set(bridge.bridge.acted)

    assert [words for _c, words in brain.asked] == ["play some Oasis"]
    assert voice.speaks == [] and hub.said(played) == "", "the song is the answer"
    assert events[-1] == {"type": "done", "spoken": False, "expects_reply": False} and played in acted


def test_music_added_for_later_or_refused_is_still_said(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub)
    holder: dict[str, Any] = {}
    brain = MusicBrain(lambda: holder["bridge"].registry, "play_music", {"query": "Oasis", "queue": True}, "Added to the queue.")
    with BridgeThread(config, brain=brain, stt=FakeStt(), before=lambda bridge: holder.update(bridge=bridge)) as bridge:
        queued = hub.add_turn(audio_b64=recording("Penelope, add some Oasis to the queue"), heard="named")
        hub.wait_done(queued)
        hub.tool_handler = lambda name, arguments, turn_id: {"ok": False, "status": 409, "error": "Spotify isn't connected."}
        brain.arguments, brain.sentence = {"query": "Oasis"}, "Spotify isn't connected right now."
        refused = hub.add_turn(audio_b64=recording("Penelope, play some Oasis"), heard="named")
        hub.wait_done(refused)
        acted = set(bridge.bridge.acted)

    assert hub.said(queued) == "Added to the queue." and hub.said(refused) == "Spotify isn't connected right now."
    assert [s["text"] for s in voice.speaks] == ["Added to the queue.", "Spotify isn't connected right now."]
    assert acted == set()


def test_every_turn_is_kept_in_the_record_of_use(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    with_music(hub)
    folder = tmp_path / "usage"
    brain = FakeBrain(lambda words: reply("Pasta tonight."))
    with BridgeThread(replace(config, usage_dir=str(folder), usage_days=30), brain=brain, stt=FakeStt()):
        dinner = hub.add_turn(audio_b64=recording("Penelope, what's for dinner?"), heard="named")
        hub.wait_done(dinner)
        pause = hub.add_turn(audio_b64=recording("Penelope, pause"), heard="named")
        hub.wait_done(pause)
        typed = hub.add_turn(text="add milk to the list")
        hub.wait_done(typed)

    (day,) = list(folder.iterdir())
    lines = [json.loads(line) for line in (day / "log.jsonl").read_text().splitlines()]
    assert [line["kind"] for line in lines] == ["turn", "turn", "turn"]
    first, second, third = lines
    assert first["id"] == dinner and first["heard_as"] == "named" and first["transcript"] == "Penelope, what's for dinner?"
    assert first["words"] == "what's for dinner?" and first["reply"] == "Pasta tonight." and "transcript" in first["marks"]
    assert (day / first["audio"]).read_bytes() == b"Penelope, what's for dinner?", "the recording itself, to try better hearing on later"
    assert second["quick"] == "music:pause" and second["tools"] == [{"name": "control_music", "ok": True, "arguments": {"action": "pause"}}]
    assert third["input"] == "text" and third["words"] == "add milk to the list" and "audio" not in third


def test_the_voice_is_changed_by_asking_and_the_choice_is_kept(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("HEARTH_EMBER_STATE", str(tmp_path / "state"))
    voice.voices = [*voice.voices, "Nora", "Penelope", "PenelopeStory", "PenelopeCalm"]
    brain = FakeBrain(lambda words: reply("I only have the one voice."))
    offered = replace(config, voice="Nora", voice_choices="Penelope, PenelopeStory, PenelopeCalm")
    with BridgeThread(offered, brain=brain, stt=FakeStt()):
        first = hub.add_turn(audio_b64=recording("Penelope, change your voice."), heard="named")
        hub.wait_done(first)
        second = hub.add_turn(audio_b64=recording("Penelope, try a different voice"), heard="named")
        hub.wait_done(second)
        back = hub.add_turn(audio_b64=recording("Penelope, go back to the last voice"), heard="named")
        hub.wait_done(back)
        # Two people talking about a voice in her hearing change nothing.
        chatter = hub.add_turn(audio_b64=recording("change your voice"), heard="open")
        hub.wait_done(chatter)

    # Nora isn't one of the ones on offer: the first ask starts at the top of the list.
    assert hub.said(first) == "This is voice one of three. Say change your voice to hear the next one."
    assert hub.said(second).startswith("This is voice two of three.") and hub.said(back).startswith("This is voice one of three.")
    named = [s["voice"] for s in voice.speaks if s["text"].startswith("This is voice")]
    assert named == ["Penelope", "PenelopeStory", "Penelope"], "each is said in the voice it names"
    assert [words for _c, words in brain.asked] == ["change your voice"]
    assert (tmp_path / "state" / "voice").read_text().strip() == "Penelope"

    # The choice outlives a restart; with nothing on offer the request is Claude's to answer.
    with BridgeThread(offered, brain=FakeBrain(lambda words: reply("Hello.")), stt=FakeStt()) as again:
        assert again.bridge.voice.voice == "Penelope"
    with BridgeThread(replace(config, voice="Nora"), brain=brain, stt=FakeStt()) as plain:
        only = hub.add_turn(audio_b64=recording("Penelope, change your voice"), heard="named")
        hub.wait_done(only)
        assert plain.bridge.voice.voice == "Nora"
    assert hub.said(only) == "I only have the one voice."


def test_a_name_heard_where_none_was_said_is_claudes_to_judge(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """The detector started the recording but her name isn't in the words (a TV does that):
    Claude is told so and may pass, and then nothing is shown, said or listened on for."""
    brain = FakeBrain(lambda words: reply("PASS") if "right back" in words else reply("Rome."))
    with BridgeThread(config, brain=brain, stt=FakeStt()) as bridge:
        tv = hub.add_turn(audio_b64=recording("we'll be right back after these messages"), heard="named")
        events = hub.wait_done(tv)
        asked = hub.add_turn(audio_b64=recording("Melody, what's the capital of Italy"), heard="named")
        hub.wait_done(asked)
        passed = set(bridge.bridge.passed)

    assert events == [{"type": "done", "spoken": False, "expects_reply": False}] and tv in passed
    assert [turn["heard"] for turn in brain.turns] == ["unsure", "unsure"], "Claude is told the name wasn't in the words"
    assert hub.events(asked)[0] == {"type": "heard", "text": "Melody, what's the capital of Italy"}
    assert hub.said(asked) == "Rome." and [s["text"] for s in voice.speaks] == ["Rome."]


def test_the_note_for_a_name_that_is_not_in_the_words() -> None:
    from ember_bridge.prompt import turn_note

    unsure = turn_note({"heard": "unsure", "device": "wall"})
    assert "thought it heard your name" in unsure and "PASS" in unsure and "Never answer PASS" not in unsure
    assert "marshmallows on the shopping list" in unsure, "a clipped request is still one (2026-12-17)"
    assert "Never answer PASS here" in turn_note({"heard": "named", "device": "wall"})
    assert "Never answer PASS here" in turn_note({"device": "wall"})


# ---------------------------------------------------------------------------- what a read-through found (2026-12-13)

TIMER_TOOLS = [
    {"name": "list_timers", "title": "List timers", "description": "What is running or ringing.", "input_schema": {"type": "object", "properties": {}}, "read_only": True},
    {"name": "cancel_timer", "title": "Cancel a timer", "description": "Cancel a timer, or quiet one that is ringing.", "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}}, "read_only": False},
]  # fmt: skip


def with_timers(hub: FakeHub, timers: list[tuple[str, int]], cancel_works: bool = True) -> None:
    """Hearth's timers, as its own tools answer: `(id, seconds until it ends)`, negative for
    one that ended that long ago. One that ended under three minutes ago is ringing."""
    hub.tools.extend(TIMER_TOOLS)
    others = hub.tool_handler
    now = datetime(2026, 12, 13, 22, 0, 0, tzinfo=timezone.utc)

    def stamp(at: datetime) -> str:
        return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")  # as JavaScript writes it

    def handler(name: str, arguments: dict[str, Any], turn_id: str | None) -> dict[str, Any]:
        if name == "list_timers":
            listed = [{"id": ident, "label": "", "endsAt": stamp(now + timedelta(seconds=ends)), "seconds": 600, "kind": "timer"} for ident, ends in timers]
            return {"ok": True, "status": 200, "result": {"timers": listed, "now": stamp(now)}}
        if name == "cancel_timer":
            if cancel_works:
                return {"ok": True, "status": 200, "result": {"cancelled": {"id": arguments.get("id")}}}
            return {"ok": False, "status": 404, "error": "That timer isn't running any more."}
        return others(name, arguments, turn_id)

    hub.tool_handler = handler


def calls(hub: FakeHub) -> list[tuple[str, dict[str, Any]]]:
    return [(name, arguments) for name, arguments, _turn in hub.tool_calls]


def test_stop_quiets_the_timer_that_is_ringing_and_leaves_the_music(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub)
    # One rang 20 seconds ago, one has five minutes to go, one rang out long ago and is only listed.
    with_timers(hub, [("tm_ringing", -20), ("tm_pasta", 300), ("tm_over", -400)])
    brain = FakeBrain(lambda words: reply("Okay."))
    with BridgeThread(config, brain=brain, stt=FakeStt()) as bridge:
        stop = hub.add_turn(audio_b64=recording("Penelope, stop!"), heard="named")
        events = hub.wait_done(stop)
        never = hub.add_turn(audio_b64=recording("Penelope, never mind."), heard="named")
        hub.wait_done(never)
        # Said in the listening after an answer, without her name: still about the ringing.
        quiet = hub.add_turn(audio_b64=recording("be quiet"), heard="open")
        hub.wait_done(quiet)
        # The music named: the music's, timer or no timer.
        music = hub.add_turn(audio_b64=recording("Penelope, stop the music"), heard="named")
        hub.wait_done(music)
        acted = set(bridge.bridge.acted)

    assert brain.asked == [] and voice.speaks == []
    quieted = [("list_timers", {}), ("cancel_timer", {"id": "tm_ringing"})]
    assert calls(hub) == [*quieted, *quieted, *quieted, ("control_music", {"action": "pause"})], "never the one still running"
    assert events[-1] == {"type": "done", "spoken": False, "expects_reply": False}
    assert {stop, never, quiet, music} <= acted


def test_stop_with_no_timer_ringing_is_still_the_musics(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub)
    with_timers(hub, [("tm_pasta", 300), ("tm_over", -400)])
    brain = FakeBrain(lambda words: reply("Okay."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        stop = hub.add_turn(audio_b64=recording("Penelope, stop"), heard="named")
        hub.wait_done(stop)
        never = hub.add_turn(audio_b64=recording("Penelope, never mind"), heard="named")
        hub.wait_done(never)

    assert brain.asked == [] and voice.speaks == []
    assert calls(hub) == [("list_timers", {}), ("control_music", {"action": "pause"}), ("list_timers", {})], "a running timer is never cancelled"


def test_a_ringing_timer_that_will_not_stop_is_claudes_to_explain(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub)
    with_timers(hub, [("tm_ringing", -5)], cancel_works=False)
    brain = FakeBrain(lambda words: reply("I couldn't stop the timer."))
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        stop = hub.add_turn(audio_b64=recording("Penelope, stop"), heard="named")
        hub.wait_done(stop)

    assert [words for _c, words in brain.asked] == ["stop"] and hub.said(stop) == "I couldn't stop the timer."
    assert ("control_music", {"action": "pause"}) not in calls(hub), "the music is not paused in its place"


class StubTv:
    """A paired TV that takes every button."""

    def __init__(self) -> None:
        self.pressed: list[str] = []

    async def press(self, button: Any, times: Any = 1) -> dict[str, Any]:
        self.pressed.append(str(button))
        return {"pressed": button}

    async def set_power(self, on: bool) -> dict[str, Any]:
        self.pressed.append("power")
        return {"on": on}


class StubLights:
    """Lights that switch, all but the ones named in `broken`."""

    configured = True

    def __init__(self) -> None:
        self.broken: list[str] = []
        self.asked: list[tuple[list[str], bool]] = []

    async def set_power(self, wanted: Any, on: bool) -> dict[str, Any]:
        self.asked.append((list(wanted), on))
        return {"changed": ["Kitchen 1"], "failed": [{"name": name, "why": "It didn't answer."} for name in self.broken]}

    async def set_brightness(self, wanted: Any, percent: Any) -> dict[str, Any]:
        self.asked.append((list(wanted), percent))
        return {"changed": ["Kitchen 1"], "failed": [], "without": ["Christmas Lights"]}

    async def set_mode(self, wanted: Any, mode: Any, percent: Any = None, setup: Any = None) -> dict[str, Any]:
        self.asked.append((list(wanted), mode))
        return {"changed": ["Kitchen 1"], "failed": [], "without": ["Christmas Lights"]}

    async def set_color(self, wanted: Any, color: Any = None, rgb: Any = None) -> dict[str, Any]:
        self.asked.append((list(wanted), color))
        return {"changed": ["Kitchen 1"], "failed": []}

    async def set_temperature(self, wanted: Any, kelvin: Any = None, preset: Any = None) -> dict[str, Any]:
        self.asked.append((list(wanted), preset))
        return {"changed": ["Kitchen 1"], "failed": []}

    async def lights(self, refresh: bool = False) -> list[Any]:
        return []

    async def aclose(self) -> None:
        pass


def test_a_brightness_a_color_and_a_mode_are_done_without_claude(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    lights, brain = StubLights(), FakeBrain(lambda words: reply("Hm."))
    with BridgeThread(config, brain=brain, stt=FakeStt(), govee=lights):
        for words in ("set the kitchen lights to 20 percent", "turn the kitchen lights to warm", "turn the kitchen lights blue", "set the kitchen lights to work mode"):
            turn = hub.add_turn(audio_b64=recording(f"Penelope, {words}"), heard="named")
            hub.wait_done(turn)
            assert hub.said(turn) == "Okay, done."
    assert lights.asked == [(["kitchen lights"], 20), (["kitchen lights"], "warm"), (["kitchen lights"], "blue"), (["kitchen lights"], "work")]
    assert brain.asked == []


def test_a_shows_line_overheard_never_presses_the_tvs_buttons(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    tv, lights = StubTv(), StubLights()
    brain = FakeBrain(lambda words: reply("PASS"))
    with BridgeThread(config, brain=brain, stt=FakeStt(), govee=lights, before=lambda bridge: setattr(bridge.registry, "tv", tv)):
        # In the listening after an answer, from the TV itself.
        line = hub.add_turn(audio_b64=recording("pause the movie"), heard="open")
        hub.wait_done(line)
        off = hub.add_turn(audio_b64=recording("turn off the TV"), heard="open")
        hub.wait_done(off)
        # The detector heard her name where the words don't show it, and a command follows
        # some stray words: only music and volume are taken on such a guess.
        guess = hub.add_turn(audio_b64=recording("America, pause the movie"), heard="named")
        hub.wait_done(guess)
        lamp = hub.add_turn(audio_b64=recording("Melody, turn off the kitchen lights"), heard="named")
        hub.wait_done(lamp)
        never = hub.add_turn(audio_b64=recording("no, don't stop"), heard="named")
        events = hub.wait_done(never)

    assert tv.pressed == [] and lights.asked == [] and voice.speaks == [], "nothing pressed, switched or said"
    assert hub.tool_calls == [], "and the music was not paused by \"don't stop\""
    assert [words for _c, words in brain.asked] == [
        "pause the movie", "turn off the TV", "America, pause the movie", "Melody, turn off the kitchen lights", "no, don't stop",
    ]  # fmt: skip
    assert events == [{"type": "done", "spoken": False, "expects_reply": False}]


def test_lights_that_only_partly_switched_are_not_answered_okay(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    lights = StubLights()
    brain = FakeBrain(lambda words: reply("The second kitchen light didn't answer."))
    with BridgeThread(config, brain=brain, stt=FakeStt(), govee=lights):
        fine = hub.add_turn(audio_b64=recording("Penelope, turn the kitchen lights off"), heard="named")
        hub.wait_done(fine)
        lights.broken = ["Kitchen 2"]
        partly = hub.add_turn(audio_b64=recording("Penelope, turn the kitchen lights on"), heard="named")
        hub.wait_done(partly)

    assert hub.said(fine) == "Okay, done." and hub.said(partly) == "The second kitchen light didn't answer."
    assert [words for _c, words in brain.asked] == ["turn the kitchen lights on"], "Claude names the ones that failed"
    assert lights.asked == [(["kitchen lights"], False), (["kitchen lights"], True)]


def test_a_pass_with_a_reason_after_it_is_still_a_pass(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    def script(words: str) -> list[Any]:
        if "homework" in words:
            return reply("PASS", " (that sounded", " like the TV)")
        if "dishes" in words:
            return reply("**PA", "SS**. Not for me.")
        if "mumble" in words:
            return reply("PASS - I couldn't tell what that was.")
        return reply("Pass", " the salt", " is what I heard.")

    with BridgeThread(config, brain=FakeBrain(script), stt=FakeStt()) as bridge:
        chatter = hub.add_turn(audio_b64=recording("did you finish your homework"), heard="open")
        first = hub.wait_done(chatter)
        more = hub.add_turn(audio_b64=recording("whose turn is it to do the dishes"), heard="open")
        second = hub.wait_done(more)
        # Said to her by name: the word and its reason are never read out; she says she missed it.
        named = hub.add_turn(audio_b64=recording("Penelope, mumble mumble"), heard="named")
        hub.wait_done(named)
        # A real sentence that only begins with the word is hers to say.
        salt = hub.add_turn(audio_b64=recording("Penelope, what did you just hear"), heard="named")
        hub.wait_done(salt)
        passed = set(bridge.bridge.passed)

    quiet = [{"type": "done", "spoken": False, "expects_reply": False}]
    assert first == quiet and second == quiet and {chatter, more} <= passed
    assert hub.said(named) == SORRY_MISSED and named not in passed
    assert hub.said(salt) == "Pass the salt is what I heard."
    assert [s["text"] for s in voice.speaks] == [SORRY_MISSED, "Pass the salt is what I heard."]


class SpeaksFirstBrain(MusicBrain):
    """Claude, saying a word before it starts the music, and a sentence after."""

    async def ask(self, turn: dict[str, Any], words: str, context: Any) -> Any:
        self.asked.append((str(turn.get("conversation")), words))
        yield BrainEvent("text", text="Sure thing, one moment.")
        yield BrainEvent("break")
        yield BrainEvent("tool", tool=self.tool)
        await self.registry_of().run(context, self.tool, self.arguments)
        yield BrainEvent("text", text=self.sentence)
        yield BrainEvent("break")
        yield BrainEvent("done", ok=True)


def test_music_started_after_she_has_begun_to_speak_ends_the_ordinary_way(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with_music(hub)
    holder: dict[str, Any] = {}
    brain = SpeaksFirstBrain(lambda: holder["bridge"].registry, "play_music", {"query": "Oasis"}, "Here is Oasis.")
    with BridgeThread(config, brain=brain, stt=FakeStt(), before=lambda bridge: holder.update(bridge=bridge)) as bridge:
        played = hub.add_turn(audio_b64=recording("Penelope, play some Oasis"), heard="named")
        events = hub.wait_done(played)
        acted = set(bridge.bridge.acted)

    # What was on its way to the screen is finished, not cut off and then called "nothing said".
    assert hub.said(played) == "Sure thing, one moment. Here is Oasis."
    assert [s["text"] for s in voice.speaks] == ["Sure thing, one moment.", "Here is Oasis."]
    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": False} and played not in acted


def test_a_recording_that_was_not_for_her_is_not_kept(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    folder = tmp_path / "usage"
    with BridgeThread(replace(config, usage_dir=str(folder), usage_days=30), brain=FakeBrain(), stt=FakeStt()):
        chatter = hub.add_turn(audio_b64=recording("I think we should leave around three."), wake=True)
        assert hub.wait_done(chatter) == [{"type": "ignored"}]
        asked = hub.add_turn(audio_b64=recording("Penelope, what is two plus two?"), wake=True)
        hub.wait_done(asked)

    (day,) = list(folder.iterdir())
    ignored, answered = (json.loads(line) for line in (day / "log.jsonl").read_text().splitlines())
    # A screen listening for her name sent it and it was other people's talk: that it happened
    # is kept, the sound and the words are not.
    assert ignored["id"] == chatter and ignored["outcome"] == "ignored"
    assert "audio" not in ignored and "transcript" not in ignored and "leave around three" not in json.dumps(ignored)
    assert answered["outcome"] == "answered" and (day / answered["audio"]).read_bytes() == b"Penelope, what is two plus two?"
    assert [path.name for path in day.iterdir() if path.suffix == ".wav"] == [answered["audio"]]


class DeafStt:
    """A speech model that can make nothing of any recording."""

    async def transcribe(self, data: bytes) -> str:
        raise SttError("RuntimeError")


def test_a_turn_that_came_to_nothing_or_failed_tells_the_puck_not_to_listen_on(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """A puck that relayed a turn listens on after it unless the turn is in `acted` or
    `passed`. After a false wake with no words in it that held the music down for six more
    seconds, and after an error it recorded the wall saying sorry."""
    failing = FakeBrain(lambda words: [BrainEvent("done", ok=False, error="rate_limit")] if "broken" in words else reply("Four."))
    with BridgeThread(config, brain=failing, stt=FakeStt()) as bridge:
        nothing = hub.add_turn(audio_b64=recording("Penelope."), heard="named")
        nothing_events = hub.wait_done(nothing)
        failed = hub.add_turn(audio_b64=recording("Penelope, something broken"), heard="named")
        failed_events = hub.wait_done(failed)
        answered = hub.add_turn(audio_b64=recording("Penelope, what is two plus two"), heard="named")
        hub.wait_done(answered)
        acted = set(bridge.bridge.acted)
    with BridgeThread(config, brain=FakeBrain(), stt=DeafStt()) as bridge:
        unheard = hub.add_turn(audio_b64=recording("static"), heard="named")
        unheard_events = hub.wait_done(unheard)
        acted |= set(bridge.bridge.acted)

    # What the screen is told is as before; only the puck's listening changes.
    assert nothing_events == [{"type": "done", "spoken": False, "expects_reply": False}]
    assert failed_events[-1] == {"type": "error", "message": SORRY_THINKING}
    assert unheard_events == [{"type": "error", "message": SORRY_HEARING}]
    assert {nothing, failed, unheard} <= acted and answered not in acted, "an answer is still listened on after"
