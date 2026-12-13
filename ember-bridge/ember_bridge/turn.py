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
from . import quick
from .tools import SILENT_MUSIC_TOOLS, ToolRegistry, TurnContext, thinking_label
from .tts import Speaker, VoiceClient
from .usage import UsageLog
from .voices import VoiceBook, VoiceError, VoiceMatch
from .prompt import is_pass, may_be_pass
from .wake import WAKE_WORD, after_name, has_name, match_wake, strip_wake

#: Said when someone says only Ember's name.
BARE_WAKE_REPLY = "Yes?"

#: Sentences fit to show and to say when a turn can't be finished.
SORRY_HEARING = "Sorry, I couldn't make that out. Try again."
SORRY_THINKING = "Sorry, I can't think right now. Try again in a minute."
SORRY_LOST = "Sorry, I lost my train of thought. Try that again."
SORRY_BROKEN = "Sorry, something went wrong on my side."
#: Said when words that were said to her (her name came first) made no sense to her.
_NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
SORRY_MISSED = "Sorry, I didn't catch that."
#: Said after a light or TV command done without asking Claude.
QUICK_DONE = "Okay."
#: A puck's recording that the home server started on hearing the name opens this long
#: before the name (`PREROLL_SECONDS` in satellite.py is 1.6 s, and the name is the last
#: second of it): the start is other sound, left out when working out whose voice it is.
NAMED_LEAD_SECONDS = 0.6
#: Music tools that make no sound of their own when they work.
_MUSIC_TOOLS = SILENT_MUSIC_TOOLS | {"list_speakers"}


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
    #: Ids of turns that ended in something done without a word (music started, paused,
    #: turned up): the puck that relayed one doesn't listen on, and the music isn't held down.
    acted: set[str] = field(default_factory=set)
    #: The record of real use (ember_bridge/usage.py). None: nothing is kept.
    usage: UsageLog | None = None


async def identify_speaker(
    parts: Parts, recording: bytes, log: EmberLogger, skip_seconds: float = 0.0, seen: dict[str, Any] | None = None
) -> VoiceMatch | None:
    """Who a recording sounds like, or None. Never raises: not knowing is always an answer.

    `skip_seconds` leaves the start of the recording out; `seen` is given every person's
    score, sure or not (for the record of use)."""
    if parts.voices is None or not recording:
        return None
    try:
        return await parts.voices.identify(recording, skip_seconds=skip_seconds, seen=seen)
    except Exception as exc:  # a fingerprint must never cost the person their answer
        log.warning("voices.identify_failed", why=type(exc).__name__)
        return None


def name_hint(household: Any) -> str:
    """What speech to text is told to expect: her name and the family's, so they are written right."""
    members = household.get("members") if isinstance(household, dict) else None
    names = [m["name"].strip() for m in members or [] if isinstance(m, dict) and isinstance(m.get("name"), str) and m["name"].strip()]
    return ", ".join([WAKE_WORD, *names[:8]]) + ("." if names else ",")


def mark_done(ids: set[str], turn_id: str) -> None:
    """Remember a turn's id in one of the small sets a puck's run looks in."""
    if len(ids) > 50:
        ids.clear()
    ids.add(turn_id)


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
        #: What the record of real use is told about this turn, filled in as it goes.
        self.record: dict[str, Any] = {}
        self._recording: bytes | None = None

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
            self._keep_record()

    def _keep_record(self) -> None:
        """Write the turn into the record of real use (when one is kept; never a voice lesson)."""
        usage = self.parts.usage
        if usage is None or not usage.on or isinstance(self.turn.get("voice"), dict):
            return
        turn = self.turn
        speaker = turn.get("speaker") if isinstance(turn.get("speaker"), dict) else {}
        fields: dict[str, Any] = {
            "via": turn.get("device"),
            "input": turn.get("kind"),
            "heard_as": turn.get("heard") or ("wake" if turn.get("wake") else ""),
            "conversation": self.conversation,
            "speaker": speaker.get("key") or speaker.get("name"),
            "by_voice": speaker.get("by_voice") is True,
            **self.record,
            "tools": self.context.tools,
            "cancelled": self.sender.cancelled,
            "marks": {**self.marks, "total": round(time.monotonic() - self._started, 3)},
        }
        if "outcome" not in fields:
            fields["outcome"] = "stopped" if self.sender.cancelled else "failed"
        usage.record("turn", self.turn_id, fields, self._recording)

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
        record = self.record
        named = turn.get("heard") == "named"
        if audio_turn:
            try:
                recording = base64.b64decode(turn.get("audio_b64") or "", validate=False)
            except (binascii.Error, ValueError):
                recording = b""
            self._recording = recording or None
            # Who is talking, worked out while the words are (a fingerprint takes ~20 ms).
            voices_seen: dict[str, Any] = {}
            record["voices"] = voices_seen
            who = asyncio.create_task(
                identify_speaker(parts, recording, self.log, NAMED_LEAD_SECONDS if named else 0.0, voices_seen),
                name="ember-who",
            )
            if hasattr(parts.stt, "hint"):
                parts.stt.hint = name_hint(turn.get("household"))
                record["hint"] = parts.stt.hint
            try:
                transcript = await parts.stt.transcribe(recording) if recording else ""
            except SttError as exc:
                who.cancel()
                self.log.warning("stt.failed", why=str(exc))
                record["outcome"] = "not transcribed"
                emit({"type": "ignored"} if wake else {"type": "error", "message": SORRY_HEARING})
                return
            self._mark("transcript")
            record["transcript"] = transcript
        else:
            who = None
            transcript = str(turn.get("text") or "")

        #: True when the name detector started the recording but the transcript doesn't show
        #: the name: what comes first in it may be a misheard name or a line of a song.
        stray = False
        if wake:
            found = match_wake(transcript, allow_mishearings=True)
            if not found.addressed:
                if who is not None:
                    who.cancel()
                self.log.info("turn.ignored", chars=len(transcript))
                self.log.debug("turn.ignored_words", text=transcript)
                record["outcome"] = "ignored"
                emit({"type": "ignored"})
                return
            words = found.rest
        elif named:
            # A puck's question that the home server started on hearing her name: the name
            # is in the recording, and the detector has already decided it was said.
            words = after_name(transcript)
            stray = not has_name(transcript)
        else:
            words = strip_wake(transcript)
        if who is not None:
            self._name_speaker(await who)
        record["words"] = words
        self.log.info("turn.heard", chars=len(words))
        self.log.debug("turn.heard_words", text=words)
        # Words heard in the listening after an answer may not be for her (`prompt.turn_note`):
        # they are not shown, and the start of the reply is held back, until it is known not
        # to be the pass word. People talking to each other never appear on the wall.
        overheard = turn.get("heard") == "open" and bool(words)
        if stray and words:
            # Her name was detected but is not in the words: it may have been the TV. Claude
            # is told so, and may pass; nothing is shown or said unless she answers.
            overheard = True
            turn = {**turn, "heard": "unsure"}
            record["unsure"] = True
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
                record["outcome"] = "nothing said"
                emit({"type": "done", "spoken": False, "expects_reply": False})
                return
            # Just "Ember?": answer, and listen for what comes next.
            emit({"type": "say", "text": BARE_WAKE_REPLY})
            self._mark("first_text")
            self.speaker.say(BARE_WAKE_REPLY)
            spoken = await self.speaker.finish()
            record.update(outcome="answered", reply=BARE_WAKE_REPLY)
            emit({"type": "done", "spoken": spoken, "expects_reply": True})
            return

        # ---- done at once, without asking Claude (quick.py) ----
        command = quick.match_tail(words) if stray else quick.match(words)
        if command is not None and overheard and command.kind not in quick.DEVICE_KINDS:
            command = None  # "what time is it" between two people is theirs
        if command is not None:
            show_heard()
            if await self._do_quick(command):
                return

        # ---- the answer ----
        splitter = SentenceSplitter()
        reply: list[str] = []
        titles = parts.registry.titles()
        outcome_ok, outcome_error = False, "none"
        # The start of every reply is held back until it is known not to be the pass word:
        # after an evening of overheard chatter Claude answered PASS to words said to her by
        # name, and it was read out.
        held: list[str] | None = []
        #: Set once the turn has ended for the screen while Claude is still finishing (music
        #: that started needs no sentence about it): nothing more is shown or said.
        muted = False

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
                    if muted:
                        continue
                    if self._music_did_it():
                        # The music is the answer: the screen is told the turn is over now,
                        # so the music comes up at once, and Claude's sentence goes unsaid.
                        muted = True
                        self._end_quietly("did it")
                        continue
                    if held is not None:
                        held.append(text)
                        if may_be_pass("".join(held)):
                            continue
                        text, held = "".join(held), None
                        show_heard()
                    emit({"type": "say", "text": text})
                    speak(splitter.feed(text))
                elif event.kind == "break":
                    if held is not None or muted:
                        continue
                    speak(splitter.flush())
                    self._new_stretch = True
                elif event.kind == "tool":
                    if muted:
                        continue
                    show_heard()  # she is acting on it, so it was for her
                    emit({"type": "thinking", "label": thinking_label(event.tool, titles)})
                elif event.kind == "done":
                    outcome_ok, outcome_error = event.ok, event.error
        said = "".join(reply).strip()
        record["reply"] = said
        if muted:
            return
        if outcome_ok and self._music_did_it():
            self._end_quietly("did it")
            return
        if held is not None:
            if overheard and (is_pass(said) or not said or not outcome_ok):
                # Not for her (or nothing came of it, and nobody may be waiting): end without
                # a word, as if nothing had been said.
                self.log.info("turn.passed", chars=len(words), ok=outcome_ok)
                mark_done(parts.passed, self.turn_id)
                self.speaker.cancel()
                record["outcome"] = "passed"
                emit({"type": "done", "spoken": False, "expects_reply": False})
                return
            if is_pass(said):
                # Said to her by name, and she could make nothing of it: say so, never "pass".
                self.log.info("turn.missed", chars=len(words))
                said = SORRY_MISSED
                record.update(reply=said, missed=True)
            # A very short answer that only looked like the start of the pass word.
            show_heard()
            text = said if record.get("missed") else "".join(held)
            if text:
                emit({"type": "say", "text": text})
                speak(splitter.feed(text))
        speak(splitter.flush())
        self.log.debug("turn.reply_words", text=said)

        if not outcome_ok:
            self.log.warning("brain.failed", why=outcome_error, chars=len(said))
            self.speaker.cancel()
            record["outcome"] = "failed"
            emit({"type": "error", "message": SORRY_LOST if said else SORRY_THINKING})
            return
        if not said:
            self.speaker.cancel()
            record["outcome"] = "failed"
            emit({"type": "error", "message": SORRY_THINKING})
            return
        spoken = await self.speaker.finish()
        self.log.info("turn.reply", chars=len(said), spoken=spoken, refused_tools=len(self.context.refused))
        record["outcome"] = "answered"
        emit({"type": "done", "spoken": spoken, "expects_reply": asks_question(said)})

    # ------------------------------------------------------------------ without a word

    def _music_did_it(self) -> bool:
        """True when all this turn did was start, stop or change the music, and it worked.

        Then nothing is said: "Now playing Wonderwall by Oasis" over the first bars of
        Wonderwall, with the music held down while she says it, is what Mitchell asked to be
        rid of (2026-12-13). Anything else in the turn (a tool that failed, a question about
        what is playing, words said before the music tool) is answered aloud as usual.
        """
        calls = self.context.tools
        if not calls or not any(call["name"] in SILENT_MUSIC_TOOLS for call in calls):
            return False
        for call in calls:
            if not call["ok"] or call["name"] not in _MUSIC_TOOLS:
                return False
            if call["arguments"].get("queue") is True:
                return False  # added for later: nothing audible happens, so she says so
        return True

    def _end_quietly(self, outcome: str) -> None:
        """End the turn for the screen with nothing said, and tell a puck not to listen on."""
        assert self.speaker is not None
        self.speaker.cancel()
        mark_done(self.parts.acted, self.turn_id)
        self.record["outcome"] = outcome
        self.log.info("turn.quiet", outcome=outcome, tools=self.context.calls)
        self.sender.emit({"type": "done", "spoken": False, "expects_reply": False})

    async def _say_and_end(self, text: str) -> None:
        """Say one ready-made sentence and end the turn."""
        assert self.speaker is not None
        self.sender.emit({"type": "say", "text": text})
        self._mark("first_text")
        self.speaker.say(text)
        spoken = await self.speaker.finish()
        self.record.update(outcome="answered", reply=text)
        self.log.info("turn.reply", chars=len(text), spoken=spoken, refused_tools=0)
        self.sender.emit({"type": "done", "spoken": spoken, "expects_reply": False})

    async def _do_quick(self, command: quick.Quick) -> bool:
        """Do a command that needs no thinking. False: it didn't work out, and Claude should
        take the words after all (she can say what went wrong)."""
        registry, context = self.parts.registry, self.context
        self.record["quick"] = command.kind + (f":{command.action}" if command.action else "")
        self.log.info("turn.quick", kind=command.kind, action=command.action)
        if command.kind == "nothing":
            self._end_quietly("taken back")
            return True
        if command.kind == "time":
            await self._say_and_end(quick.say_time(quick.household_now(self.turn.get("household"))))
            return True
        if command.kind == "date":
            await self._say_and_end(quick.say_date(quick.household_now(self.turn.get("household"))))
            return True
        if command.kind == "voice":
            chosen = self.parts.voice.step(1 if command.action == "next" else -1) if hasattr(self.parts.voice, "step") else None
            if chosen is None:
                return False  # one voice only: Claude says so
            name, place, total = chosen
            self.record["voice"] = name
            await self._say_and_end(f"This is voice {_NUMBER_WORDS.get(place, place)} of {_NUMBER_WORDS.get(total, total)}. Say change your voice to hear the next one.")
            return True
        if command.kind in ("lights", "tv"):
            if command.kind == "tv":
                if command.action == "power":
                    result = await registry.run(context, "tv_power", {"on": command.on})
                elif command.action == "app":
                    result = await registry.run(context, "tv_open_app", {"app": command.target})
                else:
                    # One press of the volume is hard to hear; three is a step.
                    times = 3 if command.action.startswith("volume_") else 1
                    result = await registry.run(context, "tv_button", {"button": command.action, "times": times})
            else:
                result = await registry.run(context, "lights_power", {"lights": list(command.lights), "on": command.on})
            if result.is_error:
                return False  # Claude takes the words and says what went wrong
            await self._say_and_end(QUICK_DONE)
            return True
        arguments: dict[str, Any] = {"action": command.action}
        if command.kind == "volume" and command.action == "set":
            arguments = {"action": "volume", "volume": command.value}
        result = await registry.run(context, "control_music", arguments)
        if result.is_error and not (command.kind == "music" and command.action == "pause"):
            # "Pause" with nothing playing is most often "stop talking": that needs no answer.
            return False
        self._end_quietly("did it")
        return True
