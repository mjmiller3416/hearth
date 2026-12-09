"""Sending a turn's events to the hub: in order, batched, and watching for "stop".

One `EventSender` per turn. `emit()` never waits: it queues the event and one task posts the
queue. Whatever piled up while a post was on its way goes out together in the next one, so a
slow connection means bigger batches, not a backlog, and the order never changes.

The hub tells the bridge a turn was stopped only in its answer to a post. So while a turn has
nothing to send (Claude is thinking, a web search is running) the sender posts an empty list
every couple of seconds to ask.
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any, Callable

from .hub import HubClient, HubRefused, HubUnavailable
from .log import EmberLogger

#: Events that end a turn. Nothing is sent after one.
TERMINAL = frozenset({"done", "error", "ignored"})
#: The most events in one post (the hub reads the first 200).
MAX_BATCH_EVENTS = 100
#: The most base64 audio in one post, in characters (about 8 seconds of speech).
MAX_BATCH_AUDIO_CHARS = 520_000
#: Neighbouring `say` events are joined up to this many characters (the hub keeps 2000).
MAX_SAY_CHARS = 1500
#: With nothing to send, ask the hub this often whether the turn was stopped.
CANCEL_POLL_SECONDS = 2.0
#: Tries for one post before the turn is given up on.
POST_ATTEMPTS = 3


def next_batch(queue: deque[dict[str, Any]]) -> list[dict[str, Any]]:
    """Take the next post's worth of events off the front of `queue`, in order.

    Neighbouring `say` events become one. The batch stops at a terminal event, at
    MAX_BATCH_EVENTS, and before the audio in it would pass MAX_BATCH_AUDIO_CHARS (a single
    audio event always fits).
    """
    batch: list[dict[str, Any]] = []
    audio_chars = 0
    while queue and len(batch) < MAX_BATCH_EVENTS:
        event = queue[0]
        kind = event.get("type")
        if kind == "audio":
            size = len(event.get("b64", ""))
            if batch and audio_chars + size > MAX_BATCH_AUDIO_CHARS:
                break
            audio_chars += size
        queue.popleft()
        last = batch[-1] if batch else None
        if (
            kind == "say"
            and last is not None
            and last.get("type") == "say"
            and len(last["text"]) + len(event["text"]) <= MAX_SAY_CHARS
        ):
            batch[-1] = {"type": "say", "text": last["text"] + event["text"]}
        else:
            batch.append(event)
        if kind in TERMINAL:
            break
    return batch


class EventSender:
    """Posts one turn's events to the hub and notices when the person stops the turn."""

    def __init__(
        self,
        hub: HubClient,
        turn_id: str,
        log: EmberLogger,
        on_cancel: Callable[[], None] | None = None,
        poll_seconds: float = CANCEL_POLL_SECONDS,
    ) -> None:
        self.hub = hub
        self.turn_id = turn_id
        self.log = log
        self.on_cancel = on_cancel
        self.poll_seconds = poll_seconds
        #: The person stopped the turn (or the hub forgot it).
        self.cancelled = False
        #: The hub couldn't be reached: nothing more can be delivered.
        self.failed = False
        #: A terminal event has been queued: later events are dropped.
        self.ended = False
        #: Events delivered so far.
        self.sent = 0
        self._queue: deque[dict[str, Any]] = deque()
        self._wake = asyncio.Event()
        self._closing = False
        self._poll = poll_seconds > 0
        self._task: asyncio.Task[None] | None = None

    @property
    def stopped(self) -> bool:
        """True once nothing more will be delivered."""
        return self.cancelled or self.failed

    def start(self) -> None:
        """Begin posting (call once, from the event loop)."""
        self._task = asyncio.create_task(self._run(), name=f"ember-send-{self.turn_id}")

    def emit(self, event: dict[str, Any]) -> bool:
        """Queue an event. Returns False when it was dropped (stopped, or after the end)."""
        if self.stopped or self.ended or self._closing:
            return False
        self._queue.append(event)
        if event.get("type") in TERMINAL:
            self.ended = True
        self._wake.set()
        return True

    async def close(self) -> None:
        """Send what is queued, then stop. Safe to call more than once."""
        self._closing = True
        self._wake.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                if not self._task.cancelled():
                    raise

    def abort(self) -> None:
        """Stop now without sending what is queued (the bridge is shutting down)."""
        self._queue.clear()
        if self._task is not None:
            self._task.cancel()

    async def _run(self) -> None:
        """The posting loop: a batch at a time, in order, until the end or a stop."""
        while True:
            batch = next_batch(self._queue)
            if not batch:
                if self.ended or self._closing:
                    return
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), self.poll_seconds if self._poll else None)
                    continue
                except asyncio.TimeoutError:
                    pass  # nothing to say: post an empty list to ask about a stop
            outcome = await self._post(batch)
            if outcome == "cancelled":
                self.cancelled = True
                self._queue.clear()
                self.log.info("turn.cancelled", sent=self.sent)
                self._notify_cancel()
                return
            if outcome == "failed":
                self.failed = True
                self._queue.clear()
                self._notify_cancel()
                return
            self.sent += len(batch)
            if batch and batch[-1].get("type") in TERMINAL:
                return

    def _notify_cancel(self) -> None:
        """Tell the turn to stop its work (once)."""
        callback, self.on_cancel = self.on_cancel, None
        if callback is not None:
            callback()

    async def _post(self, batch: list[dict[str, Any]]) -> str:
        """Post one batch. Returns "ok", "cancelled" or "failed"."""
        for attempt in range(1, POST_ATTEMPTS + 1):
            try:
                cancelled = await self.hub.post_events(self.turn_id, batch)
                return "cancelled" if cancelled else "ok"
            except HubRefused as exc:
                if not batch:
                    # This hub won't take an empty list: stop asking, carry on with the turn.
                    self._poll = False
                    self.log.warning("events.poll_refused", status=exc.status)
                    return "ok"
                self.log.error("events.refused", status=exc.status, count=len(batch))
                return "failed"
            except HubUnavailable as exc:
                if not batch:
                    return "ok"  # a missed "are you stopped?" costs nothing: ask again next time
                self.log.warning("events.retry", attempt=attempt, why=str(exc), count=len(batch))
                if attempt < POST_ATTEMPTS:
                    await asyncio.sleep(0.3 * attempt)
        self.log.error("events.failed", count=len(batch))
        return "failed"
