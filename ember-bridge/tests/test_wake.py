"""The wake rule (docs/ember.md): only words that START with her name are for her."""

from __future__ import annotations

import pytest

from ember_bridge.wake import WAKE_MISHEARINGS, WAKE_WORD, after_name, match_wake, strip_wake, without_own_voice


def test_the_wake_word_is_one_constant() -> None:
    assert WAKE_WORD == "Penelope"
    assert set(WAKE_MISHEARINGS) >= {"penelopy", "pennelope", "panelope"}


@pytest.mark.parametrize(
    ("heard", "rest"),
    [
        ("Penelope, what's for dinner?", "what's for dinner?"),
        ("Hey Penelope, what's the capital of France?", "what's the capital of France?"),
        ("Hey, Penelope, what's the capital of France?", "what's the capital of France?"),
        ("penelope what time is it", "what time is it"),
        ("Penelope set a timer for 10 minutes.", "set a timer for 10 minutes."),
        ("PENELOPE! Turn on the lights.", "Turn on the lights."),
        ("  \"Penelope, add milk to the list.\"", 'add milk to the list."'),
        ("Penelope... are you there?", "are you there?"),
        ("Okay Penelope, stop.", "stop."),
        ("Hello Penelope. Good morning.", "Good morning."),
    ],
)
def test_addressed(heard: str, rest: str) -> None:
    found = match_wake(heard)
    assert found.addressed
    assert found.rest == rest


@pytest.mark.parametrize("wrong", list(WAKE_MISHEARINGS))
def test_every_listed_mishearing_is_accepted(wrong: str) -> None:
    for heard in (f"{wrong.capitalize()}, what's for dinner?", f"Hey {wrong}, what's for dinner?"):
        found = match_wake(heard)
        assert found.addressed, heard
        assert found.rest == "what's for dinner?"


@pytest.mark.parametrize(
    "heard",
    [
        # The name later in the sentence is not an address.
        "I think we should leave for the store around 3 before the traffic gets bad.",
        "Did you ask Penelope what's for dinner?",
        "So, Penelope, what's for dinner?",
        # Words that merely sound or begin alike.
        "Penelope's light is still on.",
        "Penny, come here please.",
        "Pen and paper are on the desk.",
        "Antelope live in herds.",
        "The envelope is on the counter.",
        # A greeting with no name after it.
        "Hey, what's for dinner?",
        "Okay, timer for ten minutes.",
        "",
        "   ",
    ],
)
def test_not_addressed(heard: str) -> None:
    found = match_wake(heard)
    assert not found.addressed
    assert found.rest == " ".join(heard.split())


def test_only_the_name_leaves_nothing() -> None:
    for heard in ("Penelope", "Hey Penelope.", "Penelope?", "hey, penelope!"):
        found = match_wake(heard)
        assert found.addressed and found.rest == ""


def test_mishearings_can_be_switched_off() -> None:
    # A turn the person started by hand: only the real name is taken off there.
    assert not match_wake("Pennelope is a funny spelling.", allow_mishearings=False).addressed
    assert match_wake("Penelope, Penny is coming over on Friday.", allow_mishearings=False).rest == "Penny is coming over on Friday."


def test_strip_wake_takes_only_the_real_name() -> None:
    assert strip_wake("Hey Penelope, what's for dinner?") == "what's for dinner?"
    assert strip_wake("Penny is coming over on Friday.") == "Penny is coming over on Friday."
    assert strip_wake("what   is two\nplus two") == "what is two plus two"


def test_after_name_takes_everything_up_to_a_name_near_the_start() -> None:
    # A recording the home server started on hearing the name (docs/ember-satellite.md).
    assert after_name("Penelope, what time is it?") == "what time is it?"
    assert after_name("Hey Penelopy what's the weather") == "what's the weather"
    assert after_name("dinner. Penelope, what time is it") == "what time is it"
    assert after_name("so then Penelope what time is it") == "what time is it"
    assert after_name("Penelope.") == ""


def test_after_name_takes_the_name_said_again_off_too() -> None:
    # Said twice by someone she didn't seem to hear the first time: still a plain command.
    assert after_name("Penelope. Penelope, pause") == "pause"
    assert after_name("Penelope, Penelope, turn it up.") == "turn it up."
    assert after_name("dinner. Penelope... Hey Penelope, what time is it") == "what time is it"
    assert after_name("Penelope, Penelope.") == "" and after_name("Penelope Penelope") == ""
    # Only when something sets the second one apart from what follows it.
    assert after_name("Penelope, Penelope Cruz was in which film") == "Penelope Cruz was in which film"
    assert after_name("Penelope, Penelope's sister is here") == "Penelope's sister is here"


def test_after_name_keeps_words_it_cannot_find_the_name_in() -> None:
    # Speech to text wrote the name some other way: the detector already decided it was said.
    assert after_name("Parnelope what time is it") == "Parnelope what time is it"
    # "Penelope's" is not her being called, and a name far into a long sentence is part of it.
    assert after_name("Penelope's sister is here") == "Penelope's sister is here"
    late = "I told you to ask your sister about the big game later tonight Penelope okay"
    assert after_name(late) == late


def test_whether_the_name_is_in_a_recording_the_detector_started() -> None:
    from ember_bridge.wake import has_name

    assert has_name("Penelope, pause.") and has_name("dinner. Penelopy, turn the lights off") and has_name("hey penelope what time is it")
    # The detector heard the name; speech to text wrote something else, or only the song.
    assert not has_name("America, America. Stop.") and not has_name("now again pause") and not has_name("")
    assert not has_name("one two three four five six seven Penelope stop"), "too far in to be the name that started it"


@pytest.mark.parametrize(
    ("heard", "said", "left"),
    [
        # What the puck heard of the wall on 2026-12-25 and 2026-12-18.
        ("Spotify. What would you like to hear?", "I can't play a CD, but I can play music from Spotify. What would you like to hear?", ""),
        ("What kind of music should I play?", "Which song, artist, album, or kind of music should I play?", ""),
        ("I'm here. What do you need? I need Penelope.", "I\u2019m here. What do you need?", "I need Penelope."),
        ("Is it the TV or a light that's on? Play Friday.", "Sorry, I'm not sure what you mean. Is it the TV or a light that's on?", "Play Friday."),
        # People answering her, in some of her words.
        ("Press OK on TV.", "Do you want me to press OK on the TV, and what should I remove?", "Press OK on TV."),
        ("the living room lights", "Do you mean the kitchen or the living room lights?", "the living room lights"),
        ("Christmas music", "What kind of music should I play?", "Christmas music"),
        ("", "What kind of music should I play?", ""),
        ("Play some jazz", "", "Play some jazz"),
    ],
)
def test_the_end_of_her_own_answer_is_not_somebody_talking(heard: str, said: str, left: str) -> None:
    assert without_own_voice(heard, said) == left
