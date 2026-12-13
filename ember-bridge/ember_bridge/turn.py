"""One turn, start to finish: hear, think, speak, and report each piece to the hub.

The order of events for a turn (docs/ember.md): `heard` once the words are known (or
`ignored` and nothing else), then `thinking`, `say` and `audio` as they come, then exactly
one of `done` or `error`. When the hub says the person stopped it, everything stops at once
and nothing more is sent.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .brain import Brain
from .config import Config
from .events import EventSender
from .hub import HubClient
from .log import EmberLogger
from .sentences import SentenceSplitter, asks_question, speakable
from .stt import SttError
from .tools import ToolRegistry, TurnContext, thinking_label
from .tts import Speaker, VoiceClient
from .voices import VoiceBook, VoiceError, VoiceMatch
from .prompt import is_pass, may_be_pass
from .wake import after_name, match_wake, strip_wake

#: Said when someone says only Ember's name.
BARE_WAKE_REPLY = "Yes?"

#: Sentences fit to show and to say when a turn can't be finished.
SORRY_HEARING = "Sorry, I couldn't make that out. Try again."
SORRY_THINKING = "Sorry, I can't think right now. Try again in a minute."
SORRY_LOST = "Sorry, I lost my train of thought. Try that again."
SORRY_BROKEN = "Sorry, something went wrong on my side."


class Hearing(Protocol):
    """Speech to text, as a turn uses it."""

    async def transcribe(self, data: bytes) -> str: ...


@dataclass
class Parts:
    """The bridge's long-lived pieces, shared by every turn."""

    config: Config
    hub: HubClient
    stt: Hearing
    brain: Brain
    voice: VoiceClient
    registry: ToolRegistry
    log: EmberLogger
    #: Who is speaking (ember_bridge/voices.py). None: voices aren't part of this bridge (tests).
    voices: VoiceBook | None = None
    #: Stops the pucks listening for their wake word for a while (voice training); None: no pucks.
    hush_pucks: Callable[[], None] | None = None
    #: Ids of turns that ended in a pass (overheard words that were not for her), so the puck
    #: that relayed one doesn't go on listening to the same chatter. A handful at most.
    passed: set[str] = field(default_factory=set)


async def identify_speaker(parts: Parts, recording: bytes, log: EmberLogger) -> VoiceMatch | None:
    """Who a recording sounds like, or None. Never raises: not knowing is always an answer."""
    if parts.voices is None or not recording:
        return None
    try:
        return await parts.voices.identify(recording)
    except Exception as exc:  # a fingerprint must never cost the person their answer
        log.warning("voices.identify_failed", why=type(exc).__name__)
        return None


def speaker_from_voice(household: Any, match: VoiceMatch) -> dict[str, Any] | None:
    """The turn's `speaker` for a voice match: the household member with that key, marked as heard."""
    members = household.get("members") if isinstance(household, dict) else None
    for member in members or []:
        if isinstance(member, dict) and member.get("key") == match.key and isinstance(member.get("name"), str):
            return {"key": match.key, "name": member["name"], "role": member.get("role"), "by_voice": True}
    return None


class TurnRunner:
    """Runs one turn from the hub."""

    def __init__(self, parts: Parts, turn: dict[str, Any]) -> None:
        self.parts = parts
        self.turn = turn
        self.turn_id = str(turn["id"])
        self.conversation = str(turn.get("conversation") or self.turn_id)
        self.log = parts.log.child(turn=self.turn_id)
        self.context = TurnContext(turn_id=self.turn_id, turn=turn)
        self.sender = EventSender(parts.hub, self.turn_id, self.log, on_cancel=self._stop)
        self.speaker: Speaker | None = None
        self._task: asyncio.Task[None] | None = None
        self._started = time.monotonic()
        #: Seconds from the turn's arrival to each milestone (for the log and the timing test).
        self.marks: dict[str, float] = {}
        #: True when the next text starts a new stretch (the first, or the first after a tool call).
        self._new_stretch = True

    def _mark(self, name: str) -> None:
        self.marks.setdefault(name, round(time.monotonic() - self._started, 3))

    def _stop(self) -> None:
        """The person stopped the turn (or the hub is gone): end all work now."""
        self.context.cancelled = True
        self.parts.brain.stop(self.conversation)
        if self.speaker is not None:
            self.speaker.cancel()
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def run(self) -> None:
        """Run the turn. Never raises for an ordinary failure: the hub is told instead."""
        self._task = asyncio.current_task()
        turn = self.turn
        self.log.info(
            "turn.start", kind=turn.get("kind"), wake=bool(turn.get("wake")), device=turn.get("device"),
            conversation=self.conversation,
        )  # fmt: skip
        self.sender.start()
        try:
            await self._run()
        except asyncio.CancelledError:
            if not self.sender.stopped:
                # The bridge itself is stopping: tell the screen rather than leave it waiting.
                self.sender.emit({"type": "error", "message": SORRY_LOST})
        except Exception as exc:  # a bug must not leave the screen hanging for 90 seconds
            self.log.error("turn.crashed", why=type(exc).__name__, detail=str(exc)[:200])
            self.sender.emit({"type": "error", "message": SORRY_BROKEN})
        finally:
            if self.speaker is not None:
                self.speaker.cancel()
            try:
                await asyncio.shield(self.sender.close())
            except asyncio.CancelledError:
                pass
            self.log.info(
                "turn.end", cancelled=self.sender.cancelled, undelivered=self.sender.failed, events=self.sender.sent,
                tools=self.context.calls, **{f"t_{name}": seconds for name, seconds in self.marks.items()},
                t_total=round(time.monotonic() - self._started, 3),
            )  # fmt: skip

    async def _learn_voice(self, job: dict[str, Any]) -> None:
        """A voice sample from Settings (docs/ember.md, "voice"): learn it or forget a person. No Claude."""
        emit = self.sender.emit
        book = self.parts.voices
        member, purpose = str(job.get("member") or ""), str(job.get("purpose") or "")
        if purpose in ("sentence", "wake") and self.parts.hush_pucks is not None:
            # The training goes on to "Penelope" many times over; the pucks must not answer.
            self.parts.hush_pucks()
        try:
            if book is None:
                raise VoiceError("Voice recognition isn't set up on the home server.")
            if purpose == "forget":
                await book.forget(member)
            else:
                try:
                    recording = base64.b64decode(self.turn.get("audio_b64") or "", validate=False)
                except (binascii.Error, ValueError):
                    recording = b""
                await book.add(member, purpose, recording)
        except VoiceError as exc:
            emit({"type": "error", "message": str(exc)})
            return
        # Settings reads who is set up from the hub: tell it before the screen asks.
        await self.parts.hub.post_voices(book.summary())
        emit({"type": "done", "spoken": False, "expects_reply": False})

    def _name_speaker(self, match: VoiceMatch | None) -> None:
        """A clear voice match decides who is speaking, over the screen's "who's looking"."""
        if match is None:
            return
        speaker = speaker_from_voice(self.turn.get("household"), match)
        if speaker is None:
            return
        self.turn["speaker"] = speaker
        self.log.info("turn.speaker", member=match.key, score=match.score, margin=match.margin)
        self.sender.emit({"type": "speaker", "key": speaker["key"], "name": speaker["name"]})

    async def _run(self) -> None:
        parts, turn = self.parts, self.turn
        emit = self.sender.emit
        wake = turn.get("wake") is True
        audio_turn = turn.get("kind") == "audio"
        if isinstance(turn.get("voice"), dict):
            await self._learn_voice(turn["voice"])
            return

        # The voice loads (if it had unloaded) and a Claude process starts while the words are
        # still being worked out.
        warm: asyncio.Task[dict[str, Any] | None] | None = None
        if not (audio_turn and wake) or parts.config.warm_on_wake:
            warm = asyncio.create_task(parts.voice.warm(), name="ember-warm")
        parts.brain.prepare(self.conversation)

        # ---- the words ----
        if audio_turn:
            try:
                recording = base64.b64decode(turn.get("audio_b64") or "", validate=False)
            except (binascii.Error, ValueError):
                recording = b""
            # Who is talking, worked out while the words are (a fingerprint takes ~20 ms).
            who = asyncio.create_task(identify_speaker(parts, recording, self.log), name="ember-who")
            try:
                transcript = await parts.stt.transcribe(recording) if recording else ""
            except SttError as exc:
                who.cancel()
                self.log.warning("stt.failed", why=str(exc))
                emit({"type": "ignored"} if wake else {"type": "error", "message": SORRY_HEARING})
                return
            self._mark("transcript")
        else:
            who = None
            transcript = str(turn.get("text") or "")

        if wake:
            found = match_wake(transcript, allow_mishearings=True)
            if not found.addressed:
                if who is not None:
                    who.cancel()
                self.log.info("turn.ignored", chars=len(transcript))
                self.log.debug("turn.ignored_words", text=transcript)
                emit({"type": "ignored"})
                return
            words = found.rest
        elif turn.get("heard") == "named":
            # A puck's question that the home server started on hearing her name: the name
            # is in the recording, and the detector has already decided it was said.
            words = after_name(transcript)
        else:
            words = strip_wake(transcript)
        if who is not None:
            self._name_speaker(await who)
        self.log.info("turn.heard", chars=len(words))
        self.log.debug("turn.heard_words", text=words)
        # Words heard in the listening after an answer may not be for her (`prompt.turn_note`):
        # they are not shown, and the start of the reply is held back, until it is known not
        # to be the pass word. People talking to each other never appear on the wall.
        overheard = turn.get("heard") == "open" and bool(words)
        shown = not overheard

        def show_heard() -> None:
            nonlocal shown
            if not shown:
                shown = True
                emit({"type": "heard", "text": words})

        if shown:
            emit({"type": "heard", "text": words})
        self._mark("heard")
        if warm is None:
            warm = asyncio.create_task(parts.voice.warm(), name="ember-warm")

        self.speaker = Speaker(parts.voice, emit, self.log, ready=warm, on_first_audio=lambda: self._mark("first_audio"))
        self.speaker.start()

        if not words:
            if not wake:
                # A tap, or a follow-up window, with nothing said: end quietly.
                emit({"type": "done", "spoken": False, "expects_reply": False})
                return
            # Just "Ember?": answer, and listen for what comes next.
            emit({"type": "say", "text": BARE_WAKE_REPLY})
            self._mark("first_text")
            self.speaker.say(BARE_WAKE_REPLY)
            spoken = await self.speaker.finish()
            emit({"type": "done", "spoken": spoken, "expects_reply": True})
            return

        # ---- the answer ----
        splitter = SentenceSplitter()
        reply: list[str] = []
        titles = parts.registry.titles()
        outcome_ok, outcome_error = False, "none"
        held: list[str] | None = [] if overheard else None

        def speak(pieces: list[str]) -> None:
            for piece in pieces:
                text = speakable(piece)
                if text:
                    assert self.speaker is not None
                    self.speaker.say(text)

        async with aclosing(parts.brain.ask(turn, words, self.context)) as events:
            async for event in events:
                if event.kind == "text":
                    text = event.text
                    if reply and not reply[-1].endswith((" ", "\n")) and self._new_stretch and not text.startswith((" ", "\n")):
                        text = " " + text  # words after a tool call don't run into the words before it
                    self._new_stretch = False
                    self._mark("first_text")
                    reply.append(text)
                    if held is not None:
                        held.append(text)
                        if may_be_pass("".join(held)):
                            continue
                        text, held = "".join(held), None
                        show_heard()
                    emit({"type": "say", "text": text})
                    speak(splitter.feed(text))
                elif event.kind == "break":
                    if held is not None:
                        continue
                    speak(splitter.flush())
                    self._new_stretch = True
                elif event.kind == "tool":
                    show_heard()  # she is acting on it, so it was for her
                    emit({"type": "thinking", "label": thinking_label(event.tool, titles)})
                elif event.kind == "done":
                    outcome_ok, outcome_error = event.ok, event.error
        said = "".join(reply).strip()
        if held is not None:
            if is_pass(said) or not said or not outcome_ok:
                # Not for her (or nothing came of it, and nobody may be waiting): end without
                # a word, as if nothing had been said.
                self.log.info("turn.passed", chars=len(words), ok=outcome_ok)
                if len(parts.passed) > 50:
                    parts.passed.clear()
                parts.passed.add(self.turn_id)
                self.speaker.cancel()
                emit({"type": "done", "spoken": False, "expects_reply": False})
                return
            # A very short answer that only looked like the start of the pass word.
            show_heard()
            text = "".join(held)
            emit({"type": "say", "text": text})
            speak(splitter.feed(text))
        speak(splitter.flush())
        self.log.debug("turn.reply_words", text=said)

        if not outcome_ok:
            self.log.warning("brain.failed", why=outcome_error, chars=len(said))
            self.speaker.cancel()
            emit({"type": "error", "message": SORRY_LOST if said else SORRY_THINKING})
            return
        if not said:
            self.speaker.cancel()
            emit({"type": "error", "message": SORRY_THINKING})
            return
        spoken = await self.speaker.finish()
        self.log.info("turn.reply", chars=len(said), spoken=spoken, refused_tools=len(self.context.refused))
        emit({"type": "done", "spoken": spoken, "expects_reply": asks_question(said)})
