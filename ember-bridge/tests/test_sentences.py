"""Cutting a streamed reply into pieces to speak."""

from __future__ import annotations

import pytest

from ember_bridge.sentences import MAX_PIECE_CHARS, SentenceSplitter, asks_question, speakable


def pieces_of(*chunks: str) -> list[str]:
    splitter = SentenceSplitter()
    out: list[str] = []
    for chunk in chunks:
        out += splitter.feed(chunk)
    return out + splitter.flush()


def test_a_sentence_is_ready_before_the_rest_is_written() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("The capital of France ") == []
    assert splitter.feed("is Paris. It sits on") == ["The capital of France is Paris. "]
    assert splitter.feed(" the Seine.") == []
    assert splitter.flush() == ["It sits on the Seine."]


def test_nothing_is_lost_or_repeated() -> None:
    reply = "Sure! Dinner is tacos tonight. Do you want me to add salsa to the list? It's 5 p.m. now, so there is time."
    for size in (1, 3, 7, 50, 500):
        chunks = [reply[i : i + size] for i in range(0, len(reply), size)]
        assert "".join(pieces_of(*chunks)) == reply


def test_a_very_short_sentence_waits_for_the_next() -> None:
    assert pieces_of("Sure! The capital of France is Paris. Anything else?") == [
        "Sure! The capital of France is Paris. ",
        "Anything else?",
    ]


def test_a_short_reply_still_comes_out_at_the_end() -> None:
    assert pieces_of("Four.") == ["Four."]
    assert pieces_of("Yes", "?") == ["Yes?"]


@pytest.mark.parametrize(
    "reply",
    [
        "Dr. Patel can see you at 3.5 hours past noon on Tuesday.",
        "The game starts at 5 p.m. on Saturday at the field.",
        "It was written by J. K. Rowling in the nineties.",
        "Bring snacks, e.g. fruit or crackers, for the whole team.",
    ],
)
def test_abbreviations_and_decimals_do_not_end_a_sentence(reply: str) -> None:
    assert pieces_of(reply + " Next one here.") == [reply + " ", "Next one here."]


def test_a_decimal_split_across_chunks_is_not_cut() -> None:
    assert pieces_of("It weighs about 3.", "5 pounds in total. Anything else you need?") == [
        "It weighs about 3.5 pounds in total. ",
        "Anything else you need?",
    ]


def test_question_and_exclamation_marks_end_sentences() -> None:
    assert pieces_of("What a great idea that is! Should I add it to the calendar? I can do that now.") == [
        "What a great idea that is! ",
        "Should I add it to the calendar? ",
        "I can do that now.",
    ]


def test_lines_are_separate_pieces() -> None:
    assert pieces_of("First feed the dog today\nThen clean your whole room\n") == [
        "First feed the dog today\n",
        "Then clean your whole room\n",
    ]


def test_a_long_run_is_cut_at_a_comma() -> None:
    reply = "Tonight there is " + ", ".join(f"thing number {n}" for n in range(1, 40)) + " and that is all"
    out = pieces_of(reply)
    assert len(out) > 1
    assert all(len(piece) <= MAX_PIECE_CHARS for piece in out)
    assert all(piece.endswith(", ") for piece in out[:-1])
    assert "".join(out) == reply


def test_speakable_removes_marks_links_and_emoji() -> None:
    assert speakable("**Tacos** tonight! 🌮") == "Tacos tonight!"
    assert speakable("- milk\n- eggs") == "milk eggs"
    assert speakable("* Feed the dog") == "Feed the dog"
    assert speakable("See [the menu](https://example.com/menu?x=1) for more.") == "See the menu for more."
    assert speakable("It is at https://www.example.com/a/b today.") == "It is at example.com today."
    assert speakable("`code` and # heading") == "code and heading"
    assert speakable(" *** ") == ""
    assert speakable("🎉") == ""


def test_a_number_that_opens_a_reply_is_said() -> None:
    # It was dropped as a list's mark until 2026-12-13: "When did we land on the moon?" was
    # answered "Neil Armstrong walked on the moon that July."
    assert speakable("1969. Neil Armstrong walked on the moon that July.") == "1969. Neil Armstrong walked on the moon that July."
    assert speakable("42. Six times seven is forty-two.") == "42. Six times seven is forty-two."
    assert pieces_of("1969. Neil Armstrong walked on the moon that July. It was a Sunday.") == [
        "1969. Neil Armstrong walked on the moon that July. ",
        "It was a Sunday.",
    ]
    # A numbered list keeps its numbers, which is how a person reads one out; "1)" is said as "1.".
    assert speakable("1. Feed the dog\n2. Clean your room") == "1. Feed the dog 2. Clean your room"
    assert speakable("1) Feed the dog\n2) Clean your room") == "1. Feed the dog 2. Clean your room"


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("Which day should I put it on?", True),
        ("Sure. For how many minutes?", True),
        ('Did you mean "soccer practice"?', True),
        ("Which one? ", True),
        ("Do you want salsa? 🙂", True),
        ("Is that right?**", True),
        ("The capital of France is Paris.", False),
        ("You asked what's for dinner? It's tacos.", False),
        ("", False),
    ],
)
def test_asks_question(reply: str, expected: bool) -> None:
    assert asks_question(reply) is expected
