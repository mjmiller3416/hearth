"""The wake rule: was this said to the assistant, and what is left once her name is taken off.

docs/ember.md: a `wake: true` turn is for her only when the words START with her name
("Penelope", or "Hey Penelope"), allowing for how speech to text mishears it. The name later
in the sentence ("ask Penelope") does not count. She was called Ember until 2026-12-09; the
code still says ember.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: The name people say. Hearth has its own copy (`WAKE_WORD` in src/lib/ember/types.ts).
WAKE_WORD = "Penelope"

#: What speech to text writes when it mishears the name. Accepted only on a turn where the
#: screen was listening for its name (`wake: true`), and only at the very start.
WAKE_MISHEARINGS: tuple[str, ...] = (
    "penelopy",
    "penellope",
    "pennelope",
    "penolope",
    "penalope",
    "panelope",
    "pinelope",
    "penelop",
    "penelopie",
)

#: The word that may come before the name ("Hey Penelope"), with its own mishearings.
WAKE_GREETINGS: tuple[str, ...] = ("hey", "hay", "hi", "hello", "ok", "okay")


@dataclass(frozen=True)
class WakeMatch:
    """The outcome of looking for the name at the start of a transcript."""

    #: True when the words address her.
    addressed: bool
    #: The words with the name (and a "hey" before it) taken off. The whole transcript,
    #: tidied, when it isn't addressed.
    rest: str


def _pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    """Matches `[greeting] name` at the start of a transcript, with the punctuation around it."""
    greeting = "|".join(re.escape(g) for g in WAKE_GREETINGS)
    name = "|".join(re.escape(n) for n in names)
    return re.compile(
        # Leading quotes, dashes or dots a transcript sometimes opens with.
        r"^[\s\"'“”‘’.,…\-–—]*"
        # "Hey" and whatever follows it ("Hey, Penelope").
        rf"(?:(?:{greeting})\b[\s,.!…\-–—]*)?"
        # The name as a whole word, and not "Penelope's".
        rf"(?:{name})\b(?!['’]\w)"
        # The comma, stop or dash after it.
        r"[\s,.:;!?…\-–—]*",
        re.IGNORECASE,
    )


_EXACT = _pattern((WAKE_WORD.lower(),))
_LOOSE = _pattern((WAKE_WORD.lower(), *WAKE_MISHEARINGS))


def tidy(text: str) -> str:
    """A transcript on one line with single spaces."""
    return re.sub(r"\s+", " ", text or "").strip()


def match_wake(transcript: str, *, allow_mishearings: bool = True) -> WakeMatch:
    """Look for her name at the start of `transcript`.

    `allow_mishearings` is for `wake: true` turns. On a turn the person started themselves
    (a tap, a follow-up) pass False: only the real name is taken off.
    """
    text = tidy(transcript)
    found = (_LOOSE if allow_mishearings else _EXACT).match(text)
    if not found:
        return WakeMatch(False, text)
    return WakeMatch(True, text[found.end():].strip())


#: Her name (or a mishearing of it) anywhere, with the punctuation after it.
_ANYWHERE = re.compile(
    rf"\b(?:{'|'.join(re.escape(n) for n in (WAKE_WORD.lower(), *WAKE_MISHEARINGS))})\b(?!['’]\w)[\s,.:;!?…\-–—]*",
    re.IGNORECASE,
)
#: How many words may come before the name in a recording that was started by it.
WORDS_BEFORE_NAME = 6


def has_name(transcript: str) -> bool:
    """True when her name (or a known mishearing of it) is within the first few words."""
    text = tidy(transcript)
    if _LOOSE.match(text):
        return True
    hit = _ANYWHERE.search(text)
    return bool(hit and len(text[: hit.start()].split()) <= WORDS_BEFORE_NAME)


def after_name(transcript: str) -> str:
    """What was said after her name, in a recording the home server started because it heard
    the name (a puck with `"hearing": "server"`).

    The recording opens about a second and a half before the moment the name was heard, so
    the end of whatever came before it ("... dinner. Penelope, what time is it") can be in
    it: everything up to the name goes, when the name is within the first few words. A
    transcript without the name (speech to text wrote it some other way) is kept whole; the
    detector already decided it was said.

    The name said again straight after itself goes too ("Penelope. Penelope, pause", from
    someone she didn't seem to hear the first time): left in, the words were no longer a
    plain command and went to Claude. Only when a comma or a stop sets it apart from what
    follows: "Penelope, Penelope Cruz was in which film" keeps its second one.
    """
    text = tidy(transcript)
    found = _LOOSE.match(text)
    if found:
        return _without_repeats(text[found.end():].strip())
    hit = _ANYWHERE.search(text)
    if hit and len(text[: hit.start()].split()) <= WORDS_BEFORE_NAME:
        return _without_repeats(text[hit.end():].strip())
    return text


#: Words in a row, matching the end of what she just said, that make a recording her own voice.
#: People do repeat a few ("the living room lights"); on 2026-12-25 it was six and seven.
OWN_WORDS = 5


def without_own_voice(heard: str, said: str) -> str:
    """`heard` less the end of her own last reply (`said`) at its start.

    The wall's speaker plays a moment late, so the listening after an answer can catch the end
    of it. She then answered herself: asked "what kind of music should I play?" by the wall, she
    picked Christmas music (2026-12-25). The first word or two may have been misheard."""
    words = list(re.finditer(r"[a-z0-9']+", heard.lower().replace("\u2019", "'")))
    own = re.findall(r"[a-z0-9']+", said.lower().replace("\u2019", "'"))
    for start in range(min(3, len(words))):
        for count in range(min(len(own), len(words) - start), OWN_WORDS - 1, -1):
            if [w.group() for w in words[start : start + count]] == own[-count:]:
                return heard[words[start + count - 1].end():].lstrip(" .,!?;:-\"'")
    return heard


def _without_repeats(rest: str) -> str:
    """`rest` (what came after her name) without the name said again at its start."""
    while True:
        again = _LOOSE.match(rest)
        if not again:
            return rest
        after = rest[again.end():]
        if after and again.group(0).rstrip()[-1:].isalnum():
            return rest  # nothing sets it apart: it belongs to what is being said
        rest = after.strip()


def strip_wake(transcript: str) -> str:
    """A transcript with a leading "Penelope" / "Hey Penelope" removed (real name only)."""
    return match_wake(transcript, allow_mishearings=False).rest
