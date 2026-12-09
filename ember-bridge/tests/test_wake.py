"""The wake rule (docs/ember.md): only words that START with Ember's name are for Ember."""

from __future__ import annotations

import pytest

from ember_bridge.wake import WAKE_MISHEARINGS, WAKE_WORD, match_wake, strip_wake


def test_the_wake_word_is_one_constant() -> None:
    assert WAKE_WORD == "Ember"
    assert set(WAKE_MISHEARINGS) >= {"amber", "member", "timber", "umber"}


@pytest.mark.parametrize(
    ("heard", "rest"),
    [
        ("Ember, what's for dinner?", "what's for dinner?"),
        ("Hey Ember, what's the capital of France?", "what's the capital of France?"),
        ("Hey, Ember, what's the capital of France?", "what's the capital of France?"),
        ("hey ember what time is it", "what time is it"),
        ("Ember set a timer for 10 minutes.", "set a timer for 10 minutes."),
        ("EMBER! Turn on the lights.", "Turn on the lights."),
        ("  \"Ember, add milk to the list.\"", 'add milk to the list."'),
        ("Ember... are you there?", "are you there?"),
        ("Okay Ember, stop.", "stop."),
        ("Hi Ember. Good morning.", "Good morning."),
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
        "The fire burned down to a single glowing ember by morning.",
        "I think we should leave for the store around 3 before the traffic gets bad.",
        "Did you ask Ember what's for dinner?",
        "So, Ember, what's for dinner?",
        # Longer words that merely begin like the name.
        "Embers were still glowing in the fireplace.",
        "Membership is twelve dollars a month.",
        "Timberland boots are on sale.",
        "Ember's light is still on.",
        "Remember to take the bins out.",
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
    for heard in ("Ember", "Hey Ember.", "Ember?", "hey, ember!"):
        found = match_wake(heard)
        assert found.addressed and found.rest == ""


def test_mishearings_can_be_switched_off() -> None:
    # A turn the person started by hand: "Amber" is a real name there, not a mishearing.
    assert not match_wake("Amber is coming over on Friday.", allow_mishearings=False).addressed
    assert match_wake("Ember, Amber is coming over on Friday.", allow_mishearings=False).rest == "Amber is coming over on Friday."


def test_strip_wake_takes_only_the_real_name() -> None:
    assert strip_wake("Hey Ember, what's for dinner?") == "what's for dinner?"
    assert strip_wake("Amber is coming over on Friday.") == "Amber is coming over on Friday."
    assert strip_wake("what   is two\nplus two") == "what is two plus two"
