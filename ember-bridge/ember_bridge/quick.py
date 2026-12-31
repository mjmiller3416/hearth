"""Commands that need no thinking: done at once, without asking Claude.

"Pause", "next song", "turn it up", "what time is it", "turn off the kitchen lights", "turn
the TV on". Asking
Claude for these cost two to four seconds and, when speech to text or the model slipped, did
something else ("pause" once started a new playlist). Here the words either match a pattern
exactly, and the one thing they mean is done, or they don't match and Claude gets them as
before. Nothing is guessed: a sentence with anything more in it ("pause the dishwasher
timer") matches nothing.

`match(words)` only reads the words. `turn.py` does what it says.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .govee import COLORS, TEMPERATURES

#: Words that change nothing about what is meant.
_FILLER = re.compile(
    r"^(?:(?:hey|ok|okay|um|uh|so|and|please|now|can you|could you|would you|will you|can we|could we|"
    r"i want you to|i need you to|go ahead and)\s+)+"
)
_TRAILER = re.compile(r"(?:\s+(?:please|now|for me|for us|right now|thanks|thank you))+$")

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
    "ninety": 90, "a hundred": 100, "one hundred": 100, "hundred": 100,
}  # fmt: skip
_NUMBER = r"(?P<n>\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"

_IT = r"(?:it|this|that|the music|the song|the sound|the volume|the speaker|music)"
#: The same, where "it" could as well be a light.
_THE_MUSIC = r"(?:the music|the song|the sound|music)"

_MUSIC: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "pause",
        re.compile(
            rf"(?:pause|stop|pause {_IT}|stop {_IT}|stop playing(?: music| {_IT})?|turn {_THE_MUSIC} off|turn off {_THE_MUSIC}|"
            r"shut (?:it|the music) off|music off|be quiet|quiet|silence|shush|hush|shut up|stop talking|"
            r"that'?s enough|enough)"
        ),
    ),
    (
        "resume",
        re.compile(
            rf"(?:resume|continue|unpause|play|keep (?:going|playing)|resume {_IT}|continue {_IT}|unpause {_IT}|"
            r"continue playing|play (?:it|the music|the song)(?: again)?|start (?:it|the music)(?: again| back up)?|"
            r"turn (?:the music|it) back on|music on)"
        ),
    ),
    (
        "next",
        re.compile(
            r"(?:next|skip|next (?:song|track|one)|skip (?:it|this|that|ahead|forward)|"
            r"skip (?:this |that |the )?(?:song|track|one)|(?:play|go to) (?:the )?next(?: song| track| one)?|"
            r"i don'?t like this(?: song| one)?)"
        ),
    ),
    (
        "previous",
        re.compile(
            r"(?:previous|go back|previous (?:song|track|one)|(?:play|go (?:back )?to) (?:the )?(?:previous|last)(?: song| track| one)?|"
            r"go back (?:a|one) (?:song|track)|last song)"
        ),
    ),
)

_LOUDER = re.compile(
    rf"(?:louder|volume up|turn {_IT} up|turn up {_IT}|turn up|raise {_IT}|increase {_IT}|"
    r"(?:a )?(?:little|bit|little bit) louder|make (?:it|that) louder|crank it(?: up)?|i can'?t hear (?:it|you|that))"
)
_QUIETER = re.compile(
    rf"(?:quieter|softer|volume down|turn {_IT} down|turn down {_IT}|turn down|lower {_IT}|decrease {_IT}|"
    r"(?:a )?(?:little|bit|little bit) (?:quieter|softer)|make (?:it|that) (?:quieter|softer)|"
    r"(?:it'?s|that'?s|you'?re) too loud|too loud)"
)
#: "Percent" after the number ("10 percent", "10%"): the number is then taken as said.
_PERCENT = r"(?P<pct> percent)?"
_VOLUME_SET = re.compile(
    rf"(?:(?:set|turn|put|make) )?(?:the )?volume(?: up| down)?(?: to| at)? {_NUMBER}{_PERCENT}|"
    + rf"(?:set|turn|put) {_IT}(?: up| down)? to {_NUMBER}{_PERCENT}".replace("(?P<n>", "(?P<m>").replace("(?P<pct>", "(?P<pct2>")
)

_TIME = re.compile(
    r"(?:what time is it(?: now| right now)?|what'?s the time|what is the time|what time it is|"
    r"(?:do you (?:know|have)|tell me) (?:the|what) time(?: is it| it is)?|current time)"
)
_DATE = re.compile(
    r"(?:what day is it(?: today)?|what day is today|what(?:'?s| is) (?:the|today'?s) date(?: today)?|"
    r"what(?:'?s| is) the day(?: today)?|what(?:'?s| is) today|what day of the week is it)"
)
#: Trying another of the voices on offer (`voice_choices` in the settings).
_VOICE_NEXT = re.compile(
    r"(?:(?:change|switch|swap) (?:your|the) voice(?: again)?|(?:try|use|pick|choose|do) (?:another|a different|a new|the next|a better) voice|"
    r"(?:next|another|a different|different|new) voice|i don'?t like (?:your|this|that) voice)"
)
_VOICE_BACK = re.compile(
    r"(?:go back to (?:your |the )?(?:old|last|previous|other) (?:voice|one)|(?:previous|last) voice|"
    r"(?:use|try) (?:your|the) (?:old|last|previous) voice(?: again)?|i liked (?:your|the) (?:old|last|previous|other) (?:voice|one)(?: better)?)"
)

_NOTHING = re.compile(r"(?:never ?mind|nevermind|cancel|forget it|nothing|no thanks|no thank you|not you)")

#: "Tree": the Christmas lights, as people call them.
_LIGHT = r"(?P<light>lights?|lamps?|tree)"
_ON_OFF = r"(?P<on>on|off)"
_LIGHTS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"(?:turn|switch|shut|put|cut) {_ON_OFF} (?P<all>all (?:of )?)?(?:the )?(?P<room>[a-z' ]+? )?{_LIGHT}"),
    re.compile(rf"(?:turn|switch|shut|put|cut) (?P<all>all (?:of )?)?(?:the )?(?P<room>[a-z' ]+? )?{_LIGHT} {_ON_OFF}"),
    re.compile(rf"(?P<all>all (?:of )?)?(?:the )?(?P<room>[a-z' ]+? )?{_LIGHT} {_ON_OFF}"),
)
#: Which lights, with the room or name always said: "the kitchen lights", "all the lights".
_WHICH = rf"(?P<all>all (?:of )?)?(?:the )?(?P<room>[a-z' ]+? )?{_LIGHT}"
#: "Set the living room light to 10% brightness", "dim the kitchen lights to twenty".
_LIGHTS_BRIGHTNESS = re.compile(
    rf"(?:set|turn|put|make|change|dim|brighten) {_WHICH}(?: brightness)?(?: up| down)?(?: to| at)? {_NUMBER}(?: percent)?(?: brightness| bright)?"
)
#: "Turn the living room light to warm", "make the kitchen lights blue".
_LIGHTS_SHADE = re.compile(
    rf"(?:set|turn|put|make|change) {_WHICH}(?: color)?(?: to| on)? "
    rf"(?P<shade>{'|'.join(sorted({*TEMPERATURES, *COLORS}, key=len, reverse=True))})"
)
#: "Set the living room light to work mode", "put the kitchen lights in relax mode": the wall's
#: own modes (`govee.MODES`).
_LIGHTS_MODE = re.compile(
    rf"(?:set|turn|put|make|change|switch) {_WHICH}(?: back)?(?: to| in| into| on)? (?:the |a )?"
    r"(?P<mode>work|relax|bed ?time)(?: mode)?"
)
#: "What's playing", "what song is this", "who sings this song".
_PLAYING = re.compile(
    r"(?:what(?:'?s| is) (?:playing|this song|this song called|the name of this song|the song|this music)(?: on spotify| at the moment)?|"
    r"what (?:song|music) is (?:this|that|it|playing|on)|what(?:'?s| is) (?:this |that |the )?song (?:playing|called)|"
    r"who (?:sings|is singing|plays) (?:this|that)(?: song)?|who(?:'?s| is) (?:this|that) song by)"
)
#: "Room" words that mean every light.
_EVERYWHERE = frozenset({"all", "all the", "every", "house", "whole house", "home", "everything"})
#: Words that can't be a room: the sentence was about something else.
_NOT_A_ROOM = re.compile(r"\b(?:and|then|but|to|at|in|when|if|timer|minutes?|hours?|percent|red|blue|green|color|bright|dim)\b")


#: The living room TV, as speech to text writes it ("TV", "T.V.", "the telly"; "play the TV"
#: came out as "play the CD" on 2026-12-25, and there is no CD player).
_TV = r"(?:the )?(?:living room )?(?:tv|t v|television|telly|cd)"
_TV_ON_OFF: tuple[re.Pattern[str], ...] = (
    re.compile(rf"(?:turn|switch|shut|put|power) {_ON_OFF} {_TV}"),
    re.compile(rf"(?:turn|switch|shut|put|power) {_TV} {_ON_OFF}"),
    re.compile(rf"{_TV} {_ON_OFF}"),
)
#: What is playing on it ("pause the movie"). The music's own words ("pause", "the song")
#: stay the music's.
_SHOW = rf"(?:{_TV}|(?:the )?(?:show|movie|episode|video|film|cartoon))"
_TV_BUTTONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pause", re.compile(rf"(?:pause|stop) {_SHOW}")),
    ("play", re.compile(rf"(?:resume|unpause|continue|play|start) {_SHOW}(?: again)?")),
    ("volume_up", re.compile(rf"turn {_TV}(?: volume)? up|turn up {_TV}(?: volume)?|{_TV} volume up|{_TV} louder|(?:raise|increase) {_TV} volume|make {_TV} louder")),
    ("volume_down", re.compile(rf"turn {_TV}(?: volume)? down|turn down {_TV}(?: volume)?|{_TV} volume down|{_TV} quieter|(?:lower|decrease) {_TV} volume|make {_TV} quieter")),
    ("mute", re.compile(rf"(?:un)?mute {_TV}|{_TV} (?:un)?mute")),
)
#: The TV's apps as people say them (their own names are in `tv.APPS`).
_TV_APP = (
    r"(?P<app>netflix|youtube|you tube|prime video|prime|amazon prime(?: video)?|amazon|disney plus|disney|"
    r"paramount plus|paramount|peacock|hbo max|max|hbo)"
)
_TV_OPEN = re.compile(
    rf"(?:open|launch|start|put on|go to|switch to|pull up|bring up|turn on)(?: up)? (?:the )?{_TV_APP}(?: app)?(?: on {_TV})?"
    rf"|put {_TV_APP.replace('(?P<app>', '(?P<app2>')} on(?: {_TV})?"
)

#: Its inputs ("switch the TV to Xbox", "change the input to HDMI 2"; "to" is how "two" is
#: often written). Any other name is Claude's. So is "turn on the Xbox": that asks for the
#: console itself, which the TV can't do.
_TV_OR_INPUT = rf"(?:{_TV}(?:'?s)?(?: input)?|(?:the )?input(?: (?:on|of) {_TV})?|it)"
_TV_INPUT = re.compile(
    rf"(?:(?:switch|change|set|put|turn|go)(?: {_TV_OR_INPUT})?(?: over)? to|(?:switch|set|put|turn) {_TV_OR_INPUT} on)"
    rf" (?:the )?(?P<input>xbox|hdmi ?(?:[1-4]|one|two|to|too|three|four))(?: input)?(?: on {_TV})?"
)


@dataclass(frozen=True)
class Quick:
    """One thing to do at once.

    `kind`: "music" (`action`: pause, resume, next, previous), "volume" (`action`: louder,
    quieter, set with `value` 0 to 100), "lights" (`on`, and `lights`: the words said for
    them, such as ("kitchen lights",), or ("all",); `action` "brightness" with `value` 1 to
    100, "shade" with `target`, a white or a color, or "mode" with `target`, one of
    `govee.MODES`, when it isn't on or off), "playing"
    (what song this is), "tv" (`action`: power with `on`; a
    button of `tv.BUTTONS`; app or input with `target`, its name as said), "time", "date", or
    "nothing" (the person took it back).
    """

    kind: str
    action: str = ""
    value: int | None = None
    lights: tuple[str, ...] = ()
    on: bool = False
    target: str = ""


def _plain(words: str) -> str:
    """Lower case, no punctuation. "%" becomes the word, so "10%" is not read as "volume ten"."""
    text = re.sub(r"[^a-z0-9' ]+", " ", (words or "").lower().replace("’", "'").replace("%", " percent "))
    return re.sub(r"\s+", " ", text).strip()


def tidy(words: str) -> str:
    """Lower case, no punctuation, no "please": the form the patterns are written for."""
    text = _plain(words)
    before = None
    while before != text:
        before = text
        text = _TRAILER.sub("", _FILLER.sub("", text)).strip()
    return text


def _number(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    return _NUMBER_WORDS.get(text)


def _which_lights(found: re.Match[str]) -> tuple[str, ...] | None:
    """The lights a sentence named, or None when which ones is a judgement (so Claude's)."""
    room = (found.group("room") or "").strip()
    if _NOT_A_ROOM.search(room):
        return None
    if found.group("all") or room in _EVERYWHERE:
        return ("all",)
    # The light word stays in: "living room light" is one light's exact name, "living
    # room lights" is every light in the room (`pick_lights` tells them apart).
    return (f"{room} {found.group('light')}",) if room else None


def match(words: str) -> Quick | None:
    """What `words` asks for, when it is one of the things done at once; None otherwise."""
    text = tidy(words)
    if not text or len(text) > 80:
        return None
    for action, pattern in _MUSIC:
        if pattern.fullmatch(text):
            return Quick("music", action)
    if _LOUDER.fullmatch(text):
        return Quick("volume", "louder")
    if _QUIETER.fullmatch(text):
        return Quick("volume", "quieter")
    found = _VOLUME_SET.fullmatch(text)
    if found:
        number = _number(found.group("n") or found.group("m"))
        if number is not None and 0 <= number <= 100:
            # "Volume five" is five out of ten, as on other speakers; past ten it is a percentage.
            # A number said as a percentage is that percentage: "set the volume to 10 percent"
            # set the room to full volume until 2026-12-13.
            percent = bool(found.group("pct") or found.group("pct2"))
            return Quick("volume", "set", value=number if percent or number > 10 else number * 10)
        return None
    if _TIME.fullmatch(text):
        return Quick("time")
    if _DATE.fullmatch(text):
        return Quick("date")
    # "No thanks" is looked for with its last word still on: `tidy` takes a closing "thanks" off.
    if _NOTHING.fullmatch(text) or _NOTHING.fullmatch(_FILLER.sub("", _plain(words))):
        return Quick("nothing")
    if _VOICE_NEXT.fullmatch(text):
        return Quick("voice", "next")
    if _VOICE_BACK.fullmatch(text):
        return Quick("voice", "previous")
    for pattern in _TV_ON_OFF:
        found = pattern.fullmatch(text)
        if found:
            return Quick("tv", "power", on=found.group("on") == "on")
    for button, pattern in _TV_BUTTONS:
        if pattern.fullmatch(text):
            return Quick("tv", button)
    found = _TV_OPEN.fullmatch(text)
    if found:
        return Quick("tv", "app", target=found.group("app") or found.group("app2"))
    found = _TV_INPUT.fullmatch(text)
    if found:
        return Quick("tv", "input", target=found.group("input"))
    for pattern in _LIGHTS:
        found = pattern.fullmatch(text)
        if not found:
            continue
        which = _which_lights(found)
        return Quick("lights", on=found.group("on") == "on", lights=which) if which else None
    found = _LIGHTS_BRIGHTNESS.fullmatch(text)
    if found:
        which, percent = _which_lights(found), _number(found.group("n"))
        # Nought is off, or a slip of the tongue: Claude's to say.
        return Quick("lights", "brightness", value=percent, lights=which) if which and percent and percent <= 100 else None
    found = _LIGHTS_SHADE.fullmatch(text)
    if found:
        which = _which_lights(found)
        return Quick("lights", "shade", target=found.group("shade"), lights=which) if which else None
    found = _LIGHTS_MODE.fullmatch(text)
    if found:
        which = _which_lights(found)
        return Quick("lights", "mode", target=found.group("mode").replace(" ", ""), lights=which) if which else None
    if _PLAYING.fullmatch(text):
        return Quick("playing")
    return None


#: Commands that only work the room's music and lights: taken from overheard words too
#: (`turn.py`). Not the TV: a line of a show ("pause the movie", "turn off the TV") heard in
#: the listening after an answer must not press the TV's own buttons. The TV was in this set
#: from the day its commands were added (2026-12-13) until later the same day.
DEVICE_KINDS = frozenset({"music", "volume", "lights"})
#: Commands done without a word: the only ones taken behind stray words (`match_tail`). A
#: light or TV command is answered "Okay, done.", so it is not one of them.
SILENT_KINDS = frozenset({"music", "volume"})

#: How many words may be dropped from the front in `match_tail`.
MAX_STRAY_WORDS = 3
#: A stray word that turns the command after it round ("don't stop", "never turn it up").
_NOT_WORDS = frozenset({"not", "never", "cannot", "dont", "cant", "wont"})


def _says_not(word: str) -> bool:
    return word in _NOT_WORDS or word.endswith("n't")


def match_tail(words: str) -> Quick | None:
    """Like `match`, for a recording the name detector started but whose transcript doesn't
    show the name: speech to text wrote the name some other way, or wrote down a line of the
    song that was playing before it ("america america stop", "melody's next song"). The
    command is then looked for after up to three stray words. Only things done silently are
    taken this way (music and volume): nothing is said on the strength of a guess. And when
    one of the words dropped says not to ("don't stop", "do not pause", "we will not turn it
    down"), nothing is taken at all: Claude gets the whole of it."""
    found = match(words)
    if found is not None:
        return found
    parts = tidy(words).split()
    for drop in range(1, min(MAX_STRAY_WORDS, len(parts) - 1) + 1):
        found = match(" ".join(parts[drop:]))
        if found is None:
            continue
        if any(_says_not(word) for word in parts[:drop]):
            return None
        if found.kind in SILENT_KINDS:
            return found
    return None


#: Words that say it is the music that should stop ("stop the music", "pause"). Without one
#: of them, "stop", "quiet" or "enough" said while a timer is ringing is about the ringing.
_MUSIC_SAID = re.compile(r"\b(?:pause|music|song|playing)\b")


def may_mean_ringing(command: Quick, words: str) -> bool:
    """True when `command`, said while a timer is ringing, is most likely about the ringing:
    "stop", "quiet", "that's enough", "cancel", "never mind". `turn.py` then quiets the timer
    and leaves the music alone. Until 2026-12-13 "Penelope, stop" paused the music (or did
    nothing) and the timer rang on for its three minutes."""
    if command.kind == "nothing":
        return True
    return command.kind == "music" and command.action == "pause" and not _MUSIC_SAID.search(tidy(words))


_HOURS = ("twelve", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven")
_ONES = ("", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
         "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")  # fmt: skip
_TENS = ("", "", "twenty", "thirty", "forty", "fifty")
_ORDINALS = (
    "", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh",
    "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth", "nineteenth",
    "twentieth", "twenty-first", "twenty-second", "twenty-third", "twenty-fourth", "twenty-fifth", "twenty-sixth",
    "twenty-seventh", "twenty-eighth", "twenty-ninth", "thirtieth", "thirty-first",
)  # fmt: skip


def _minutes(minute: int) -> str:
    if minute < 20:
        return _ONES[minute]
    tens, ones = divmod(minute, 10)
    return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")


def say_time(now: datetime) -> str:
    """The time as a person says it: "It's nine fifty-five." """
    hour = _HOURS[now.hour % 12]
    if now.minute == 0:
        return f"It's {hour} o'clock."
    if now.minute < 10:
        return f"It's {hour} oh {_ONES[now.minute]}."
    return f"It's {hour} {_minutes(now.minute)}."


def say_date(now: datetime) -> str:
    """The day as a person says it: "It's Sunday, December thirteenth." """
    return f"It's {now:%A}, {now:%B} {_ORDINALS[now.day]}."


#: What Spotify adds to a song's title that nobody says: "- Remastered 2011", "(feat. Rihanna)".
_TITLE_EXTRA = re.compile(
    r"\s*(?:[(\[](?:feat\.?|ft\.?|with|from) [^)\]]*[)\]]|[(\[][^)\]]*(?:remaster(?:ed)?|version|edit|mix)[)\]]|"
    r"-\s[^-]*\b(?:remaster(?:ed)?|version|edit|mix)\b.*$|-\sfrom\s.*$)",
    re.IGNORECASE,
)


def say_playing(now: dict[str, Any]) -> str | None:
    """What is playing, from Hearth's `get_now_playing` answer: "This is Yellow by Coldplay."
    None when the answer isn't in the shape expected (Claude's then)."""
    item = now.get("item")
    if item is None:
        return "Nothing's playing right now." if now.get("playing") is False else None
    if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
        return None
    name = _TITLE_EXTRA.sub("", item["name"]).strip() or item["name"].strip()
    by = item.get("by")
    title = f"{name} by {by.strip()}" if isinstance(by, str) and by.strip() else name
    return f"This is {title}." if now.get("playing") else f"{title} is paused."


def household_now(household: object) -> datetime:
    """The household's clock from a turn's household block; the home server's own when absent."""
    now_iso = household.get("now") if isinstance(household, dict) else None
    try:
        return datetime.fromisoformat(now_iso) if isinstance(now_iso, str) and now_iso else datetime.now().astimezone()
    except ValueError:
        return datetime.now().astimezone()
