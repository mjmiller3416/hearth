"""Commands done at once, without asking Claude (ember_bridge/quick.py)."""

from __future__ import annotations

from datetime import datetime

import pytest

from ember_bridge import quick
from ember_bridge.quick import Quick


@pytest.mark.parametrize(
    "words, wanted",
    [
        ("Pause.", Quick("music", "pause")),
        ("Stop", Quick("music", "pause")),
        ("please pause the music", Quick("music", "pause")),
        ("Resume the music.", Quick("music", "resume")),
        ("play", Quick("music", "resume")),
        ("Next song", Quick("music", "next")),
        ("skip this one please", Quick("music", "next")),
        ("go back", Quick("music", "previous")),
        ("Turn it up.", Quick("volume", "louder")),
        ("Hey, can you turn it down please?", Quick("volume", "quieter")),
        ("too loud", Quick("volume", "quieter")),
        ("Volume five", Quick("volume", "set", value=50)),
        ("set the volume to 40 percent", Quick("volume", "set", value=40)),
        ("turn it up to seven", Quick("volume", "set", value=70)),
        # A number said as a percentage is that percentage, never ten times it.
        ("set the volume to 10 percent", Quick("volume", "set", value=10)),
        ("Set the volume to 10%.", Quick("volume", "set", value=10)),
        ("volume 5%", Quick("volume", "set", value=5)),
        ("set it to 8 percent", Quick("volume", "set", value=8)),
        ("volume ten", Quick("volume", "set", value=100)),
        ("What time is it?", Quick("time")),
        ("what's the time", Quick("time")),
        ("What day is it?", Quick("date")),
        ("never mind", Quick("nothing")),
        ("no thanks", Quick("nothing")),
        ("No, thank you.", Quick("nothing")),
        ("Turn the living room light off.", Quick("lights", lights=("living room light",), on=False)),
        ("turn off the kitchen lights", Quick("lights", lights=("kitchen lights",), on=False)),
        ("kitchen lights on", Quick("lights", lights=("kitchen lights",), on=True)),
        ("Turn on the Christmas lights.", Quick("lights", lights=("christmas lights",), on=True)),
        ("turn the christmas tree off", Quick("lights", lights=("christmas tree",), on=False)),
        ("turn off all the lights", Quick("lights", lights=("all",), on=False)),
        ("set the living room light to 10% brightness.", Quick("lights", "brightness", value=10, lights=("living room light",))),
        ("Dim the kitchen lights to twenty percent", Quick("lights", "brightness", value=20, lights=("kitchen lights",))),
        ("set the living room light brightness to 40", Quick("lights", "brightness", value=40, lights=("living room light",))),
        ("turn all the lights down to 30 percent please", Quick("lights", "brightness", value=30, lights=("all",))),
        ("turn the living room light to warm.", Quick("lights", "shade", target="warm", lights=("living room light",))),
        ("make the kitchen lights warm white", Quick("lights", "shade", target="warm white", lights=("kitchen lights",))),
        ("Turn the kitchen lights blue", Quick("lights", "shade", target="blue", lights=("kitchen lights",))),
        ("What's playing right now?", Quick("playing")),
        ("what song is this", Quick("playing")),
        ("Who sings this song?", Quick("playing")),
        ("Turn on the TV.", Quick("tv", "power", on=True)),
        ("turn the tv off please", Quick("tv", "power", on=False)),
        ("Switch off the T.V.", Quick("tv", "power", on=False)),
        ("tv on", Quick("tv", "power", on=True)),
        ("turn on the living room TV", Quick("tv", "power", on=True)),
        ("can you turn the television off", Quick("tv", "power", on=False)),
        ("Pause the TV.", Quick("tv", "pause")),
        ("pause the movie", Quick("tv", "pause")),
        ("resume the show", Quick("tv", "play")),
        ("Play the CD.", Quick("tv", "play")),
        ("turn up the TV", Quick("tv", "volume_up")),
        ("turn the TV volume down", Quick("tv", "volume_down")),
        ("mute the tv", Quick("tv", "mute")),
        ("Switch the TV to Xbox.", Quick("tv", "input", target="xbox")),
        ("switch to the xbox", Quick("tv", "input", target="xbox")),
        ("change the input to HDMI 2", Quick("tv", "input", target="hdmi 2")),
        ("Change the TV input to HDMI two.", Quick("tv", "input", target="hdmi two")),
        ("change the TV's input to HDMI-3", Quick("tv", "input", target="hdmi 3")),
        ("put the tv on hdmi 1", Quick("tv", "input", target="hdmi 1")),
        ("Open Netflix.", Quick("tv", "app", target="netflix")),
        ("put on Disney Plus please", Quick("tv", "app", target="disney plus")),
        ("put YouTube on the TV", Quick("tv", "app", target="youtube")),
        ("open Prime Video on the TV", Quick("tv", "app", target="prime video")),
        ("Set the living room light to work mode.", Quick("lights", "mode", target="work", lights=("living room light",))),
        ("put the kitchen lights into relax mode please", Quick("lights", "mode", target="relax", lights=("kitchen lights",))),
        ("turn the master bedroom light to bed time", Quick("lights", "mode", target="bedtime", lights=("master bedroom light",))),
        ("put all the lights in work mode", Quick("lights", "mode", target="work", lights=("all",))),
        ("Change your voice.", Quick("voice", "next")),
        ("can you try a different voice please", Quick("voice", "next")),
        ("I don't like that voice", Quick("voice", "next")),
        ("go back to the last voice", Quick("voice", "previous")),
    ],
)
def test_a_plain_command_is_known(words: str, wanted: Quick) -> None:
    assert quick.match(words) == wanted


@pytest.mark.parametrize(
    "words",
    [
        "play some Oasis",  # which song, album or artist is a judgement
        "pause the dishwasher timer",
        "what time is the game",
        "turn off the lights",  # which lights is a judgement
        "lights off",
        "turn on the tree",
        "turn it off",  # the music, or the lamp she just turned on?
        "turn on the tv and the lights",
        "play white christmas on netflix",  # which title is Claude's to find
        "open the garage",
        "put the tv on channel four",
        "turn on the xbox",  # the console itself
        "change the input",  # to which?
        "switch the tv to playstation",
        "turn the lights to red",
        "set the lights to 50 percent",  # which lights
        "set the kitchen lights to 0 percent",  # off?
        "set the kitchen lights to 300",
        "set the kitchen lights to 50 percent and warm",
        "turn the living room light to relax 30%",
        "set the kitchen light timer to 20",
        "put the lights in work mode",
        "set the kitchen lights to party mode",
        "set the living room light to work mode at 50 percent",
        "make the red light blue",
        "what's playing on netflix",
        "what's playing at the movies",
        "play this song",
        "turn on the kitchen light and set a timer",
        "set a timer for ten minutes",
        "this one",
        "don't stop",
        "volume two hundred",
        "change the voice on the tv",
        "whose voice is that",
        "no",  # an answer to something she asked: Claude's
        "thanks",
        "",
    ],
)
def test_anything_more_is_left_to_claude(words: str) -> None:
    assert quick.match(words) is None


def test_a_command_behind_a_few_stray_words_is_found_only_when_it_is_silent() -> None:
    # What speech to text wrote for "Penelope, stop" and "Penelope, next song" over a song.
    assert quick.match_tail("America, America. Stop.") == Quick("music", "pause")
    assert quick.match_tail("Melody's next song") == Quick("music", "next")
    assert quick.match_tail("now again pause") == Quick("music", "pause")
    assert quick.match_tail("the volume down") == Quick("volume", "quieter")
    # Nothing is SAID on the strength of a guess, and four stray words are too many.
    assert quick.match_tail("Parnelope what time is it") is None
    assert quick.match_tail("one two three four stop") is None
    assert quick.match_tail("what time is it") == Quick("time")
    # A light or a TV command is answered "Okay, done.", so it is not taken behind stray words
    # either (a line of a show: "...pause the movie", "...turn off the TV").
    assert quick.match_tail("Melody turn off the kitchen lights") is None
    assert quick.match_tail("America pause the movie") is None
    assert quick.match_tail("you should turn the tv off") is None
    assert quick.SILENT_KINDS == {"music", "volume"}


@pytest.mark.parametrize(
    "words",
    ["don't stop", "Do not pause.", "don't turn it up", "we will not turn it down", "never turn it up", "you can't stop", "Melody won't you stop"],
)
def test_a_stray_word_that_says_not_to_means_no_command_at_all(words: str) -> None:
    # "Don't stop" paused the music and "don't turn it up" turned it up until 2026-12-13.
    assert quick.match_tail(words) is None


def test_overheard_words_never_work_the_tv() -> None:
    # The set `turn.py` allows from words that may not have been for her: a show's own
    # lines ("pause the movie") are among what is overheard.
    assert quick.DEVICE_KINDS == {"music", "volume", "lights"}
    assert quick.match("pause the movie").kind not in quick.DEVICE_KINDS
    assert quick.match("turn off the tv").kind not in quick.DEVICE_KINDS


@pytest.mark.parametrize(
    "words, ringing",
    [
        ("Stop.", True),
        ("stop it", True),
        ("quiet", True),
        ("That's enough!", True),
        ("shut up", True),
        ("never mind", True),
        ("cancel", True),
        ("America America stop", True),
        # The music is named, or it is the music's own word: the music's, timer or no timer.
        ("pause", False),
        ("stop the music", False),
        ("turn the music off", False),
        ("stop playing", False),
        ("next song", False),
        ("turn it down", False),
    ],
)
def test_which_commands_are_about_a_ringing_timer(words: str, ringing: bool) -> None:
    command = quick.match_tail(words)
    assert command is not None and quick.may_mean_ringing(command, words) is ringing


def test_the_time_and_the_day_are_said_the_way_a_person_says_them() -> None:
    assert quick.say_time(datetime(2026, 12, 13, 21, 55)) == "It's nine fifty-five."
    assert quick.say_time(datetime(2026, 12, 13, 0, 5)) == "It's twelve oh five."
    assert quick.say_time(datetime(2026, 12, 13, 13, 0)) == "It's one o'clock."
    assert quick.say_time(datetime(2026, 12, 13, 7, 30)) == "It's seven thirty."
    assert quick.say_time(datetime(2026, 12, 13, 11, 17)) == "It's eleven seventeen."
    assert quick.say_date(datetime(2026, 12, 13)) == "It's Sunday, December thirteenth."
    assert quick.say_date(datetime(2027, 1, 22)) == "It's Friday, January twenty-second."


def test_what_is_playing_is_said_the_way_a_person_says_it() -> None:
    def song(name: str, by: str = "Coldplay", playing: bool = True) -> dict:
        return {"playing": playing, "item": {"kind": "track", "name": name, "by": by}}

    assert quick.say_playing(song("Yellow")) == "This is Yellow by Coldplay."
    assert quick.say_playing(song("Yellow - Remastered 2011")) == "This is Yellow by Coldplay."
    assert quick.say_playing(song("Princess of China (feat. Rihanna)")) == "This is Princess of China by Coldplay."
    assert quick.say_playing(song("Anti-Hero", "Taylor Swift")) == "This is Anti-Hero by Taylor Swift."
    assert quick.say_playing(song("Remix to Ignition")) == "This is Remix to Ignition by Coldplay."
    assert quick.say_playing(song("Yellow", playing=False)) == "Yellow by Coldplay is paused."
    assert quick.say_playing(song("Yellow", by="")) == "This is Yellow."
    assert quick.say_playing({"playing": False, "item": None}) == "Nothing's playing right now."
    assert quick.say_playing({}) is None and quick.say_playing({"playing": True, "item": {"name": ""}}) is None


def test_the_household_clock_is_used_when_the_turn_has_one() -> None:
    now = quick.household_now({"now": "2026-12-13T08:04:00-05:00", "timezone": "America/New_York"})
    assert (now.hour, now.minute) == (8, 4)
    assert quick.household_now(None).tzinfo is not None
    assert quick.household_now({"now": "nonsense"}).tzinfo is not None
