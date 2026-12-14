"""Cutting a reply into pieces to speak, as Claude writes it.

Speech starts on the first whole sentence while the rest is still being written, so the text
stream is cut at sentence ends. A piece is what one request to the voice worker says.
"""

from __future__ import annotations

import re

#: A piece shorter than this waits for the next sentence ("Sure!" alone sounds clipped).
MIN_PIECE_CHARS = 12
#: A run with no sentence end is cut at a comma or a space once it is this long.
MAX_PIECE_CHARS = 240

#: Words whose full stop doesn't end a sentence.
_ABBREVIATIONS = frozenset(
    "mr mrs ms dr st jr sr vs etc eg ie approx no mt ave blvd rd ft lb oz a.m p.m e.g i.e u.s".split()
)

#: Sentence end: . ! ? or an ellipsis, any closing quote or bracket, then white space.
_END = re.compile(r"([.!?…]+[\"'”’)\]]*)(\s+)")
#: A line break always ends a piece (a list said one line at a time).
_NEWLINE = re.compile(r"\s*\n\s*")
#: Where a too-long run may be cut.
_CLAUSE = re.compile(r"[,;:]\s+|\s[–—-]\s")


def _ends_with_abbreviation(text: str) -> bool:
    """True when `text` ends in an abbreviation or an initial rather than a sentence."""
    if not text.endswith("."):
        return False
    words = text[:-1].split()
    if not words:
        return False
    last = words[-1].lower().lstrip("\"'“‘(")
    if last in _ABBREVIATIONS:
        return True
    # A single capital letter: an initial ("J. K. Rowling").
    return len(last) == 1 and last.isalpha() and words[-1].isupper()


class SentenceSplitter:
    """Feed it text as it arrives; it hands back whole pieces, each ending in its white space.

    Joining every piece it returns (from `feed` and `flush`) gives back the text it was fed
    (bar white space at the very end), so nothing is lost or said twice.
    """

    def __init__(self, min_chars: int = MIN_PIECE_CHARS, max_chars: int = MAX_PIECE_CHARS) -> None:
        self.min_chars = min_chars
        self.max_chars = max_chars
        self._buffer = ""

    def feed(self, text: str) -> list[str]:
        """Add text; returns the pieces that are now complete (often none)."""
        self._buffer += text
        return self._take()

    def flush(self) -> list[str]:
        """The reply (or this stretch of it) is over: returns whatever is left."""
        pieces = self._take()
        if self._buffer.strip():
            pieces.append(self._buffer)
        elif self._buffer and pieces:
            pieces[-1] += self._buffer
        self._buffer = ""
        return pieces

    def _take(self) -> list[str]:
        """Cut every complete piece off the front of the buffer."""
        pieces: list[str] = []
        while True:
            cut = self._next_cut()
            if cut is None:
                break
            pieces.append(self._buffer[:cut])
            self._buffer = self._buffer[cut:]
        return pieces

    def _next_cut(self) -> int | None:
        """Where the first complete piece of the buffer ends, or None when there isn't one yet."""
        buffer = self._buffer
        start = 0
        while True:
            end = _END.search(buffer, start)
            newline = _NEWLINE.search(buffer, start)
            if newline and (not end or newline.start() < end.start()):
                cut = newline.end()
                if len(buffer[:cut].strip()) >= self.min_chars:
                    return cut
                start = cut
                continue
            if not end:
                break
            cut = end.end()
            sentence = buffer[: end.end(1)]
            if _ends_with_abbreviation(sentence) or len(sentence.strip()) < self.min_chars:
                start = cut
                continue
            return cut
        if len(buffer) > self.max_chars:
            clauses = [m.end() for m in _CLAUSE.finditer(buffer, self.min_chars, self.max_chars)]
            if clauses:
                return clauses[-1]
            space = buffer.rfind(" ", self.min_chars, self.max_chars)
            return space + 1 if space > 0 else self.max_chars
        return None


_URL = re.compile(r"https?://([^\s/)\]]+)[^\s)\]]*", re.IGNORECASE)
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_BULLET = re.compile(r"(?m)^\s*[-*•+]\s+")
#: A list's number written "1)": said as "1.", like a list written the other way.
_NUMBER_BRACKET = re.compile(r"(?m)^(\s*\d+)\)(?=\s)")
_MARKS = re.compile(r"[*_`#~|>]+")
#: Emoji and pictographs: a voice shouldn't try to read them.
_PICTURES = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF️‍]"
)


def speakable(text: str) -> str:
    """Text as it should be sent to the voice: no markdown marks, no raw links, no emoji.

    The system prompt asks Claude for plain spoken sentences; this is the safety net for when
    a mark slips through. Returns "" when nothing sayable is left.
    """
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub(lambda m: m.group(1).removeprefix("www."), text)
    text = _BULLET.sub("", text)
    # A number at the start of a line stays: it was dropped as a list's mark until 2026-12-13,
    # and "1969. Neil Armstrong walked on the moon that July." was said without its year.
    text = _NUMBER_BRACKET.sub(r"\1.", text)
    text = _MARKS.sub("", text)
    text = _PICTURES.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if re.search(r"\w", text) else ""


#: A last sentence that asks the person to talk, though it doesn't end in a question mark:
#: "What's broken? Tell me what happened." (2026-12-14: replies like that were taken as not
#: waiting for an answer, so the listening after them was the short, overheard kind, and
#: Mitchell's description of a problem ran past its 8 seconds and was thrown away, twice).
#: "Let me know if ..." is left out on purpose: it closes a reply, it doesn't wait for one.
_ASKS_TO_TALK = re.compile(r"\b(?:tell me|go ahead|just say|describe)\b|^(?:\w+, )?say\b", re.IGNORECASE)
#: Where one sentence ends and the next begins.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def asks_question(reply: str) -> bool:
    """True when the reply ends by asking the person something (the screen then listens again,
    and a puck listens for an answer rather than for chatter): it ends in a question mark, or
    its last sentence asks them to tell her something ("Tell me what happened.")."""
    text = _PICTURES.sub("", reply or "")
    text = _MARKS.sub("", text).rstrip(" \t\r\n\"'”’)]")
    if text.endswith("?"):
        return True
    last = _SENTENCE_END.split(text)[-1].strip()
    return bool(last) and _ASKS_TO_TALK.search(last) is not None


#: How words end when the person plainly has more to say: a comma, a dash or trailing dots
#: ("On the settings page, when you swipe left or right," and "I feel like..." both ended a
#: run on 2026-12-13, mid-sentence: the end-of-turn model hears the voice, not the words).
_TRAILING_OPEN = re.compile(r"(?:[,;:\-—–]|\.\.\.|…)$")
#: Last words that leave a sentence hanging ("turn on the", "it's my", "and").
_HANGING_WORDS = frozenset(
    "and but or because the a an my your our to of for with when if than um uh er".split()
)


def sounds_unfinished(words: str) -> bool:
    """True when what was said so far plainly stops in the middle of a sentence: a speech
    model's comma or trailing dots at the end, or a last word nothing ends on. Used to keep
    listening through a pause the end-of-turn model took for the end."""
    text = (words or "").strip().rstrip("\"'”’)]").strip()
    if not text or text.endswith(("?", "!")):
        return False
    if _TRAILING_OPEN.search(text):
        return True
    last = re.sub(r"[^\w']", "", text.split()[-1]).lower()
    return last in _HANGING_WORDS
