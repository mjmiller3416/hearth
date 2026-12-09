"""Sending events to the hub: batching, order, retries, and noticing a stop."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any

from ember_bridge.events import MAX_BATCH_AUDIO_CHARS, MAX_BATCH_EVENTS, MAX_SAY_CHARS, EventSender, next_batch
from ember_bridge.hub import HubRefused, HubUnavailable
from ember_bridge.log import EmberLogger

LOG = EmberLogger("ember-test", "error")


def say(text: str) -> dict[str, Any]:
    return {"type": "say", "text": text}


def audio(chars: int) -> dict[str, Any]:
    return {"type": "audio", "rate": 24000, "b64": "A" * chars}


DONE = {"type": "done", "spoken": True, "expects_reply": False}


# ---------------------------------------------------------------- next_batch


def test_batch_keeps_order_and_joins_neighbouring_say() -> None:
    queue = deque([{"type": "heard", "text": "hi"}, say("Tacos"), say(" tonight. "), audio(8), say("Enjoy."), DONE])
    assert next_batch(queue) == [
        {"type": "heard", "text": "hi"},
        say("Tacos tonight. "),
        audio(8),
        say("Enjoy."),
        DONE,
    ]
    assert not queue


def test_say_is_not_joined_past_the_limit() -> None:
    queue = deque([say("a" * (MAX_SAY_CHARS - 1)), say("bb"), say("c")])
    batch = next_batch(queue)
    assert [len(e["text"]) for e in batch] == [MAX_SAY_CHARS - 1, 3]


def test_batch_stops_at_the_end_of_the_turn() -> None:
    queue = deque([say("Bye."), DONE, say("too late")])
    assert next_batch(queue) == [say("Bye."), DONE]
    assert list(queue) == [say("too late")]


def test_batch_is_capped_by_count_and_by_audio() -> None:
    queue = deque(audio(4) for _ in range(MAX_BATCH_EVENTS + 5))
    assert len(next_batch(queue)) == MAX_BATCH_EVENTS
    assert len(queue) == 5

    big = MAX_BATCH_AUDIO_CHARS // 2 + 1
    queue = deque([audio(big), audio(big), audio(big)])
    assert len(next_batch(queue)) == 1  # the second would pass the cap
    assert len(next_batch(queue)) == 1
    # One audio event bigger than the cap still goes out, alone.
    assert next_batch(deque([audio(MAX_BATCH_AUDIO_CHARS + 10)])) == [audio(MAX_BATCH_AUDIO_CHARS + 10)]


# ---------------------------------------------------------------- EventSender


class StubHub:
    """Records posts. `plan` scripts the answers: False/True (cancelled), or an exception to raise."""

    def __init__(self, plan: list[Any] | None = None, delay: float = 0.0) -> None:
        self.posts: list[list[dict[str, Any]]] = []
        self.plan = list(plan or [])
        self.delay = delay

    async def post_events(self, turn_id: str, events: list[dict[str, Any]]) -> bool:
        await asyncio.sleep(self.delay)
        answer = self.plan.pop(0) if self.plan else False
        if isinstance(answer, Exception):
            raise answer
        self.posts.append(list(events))
        return answer


def flat(hub: StubHub) -> list[dict[str, Any]]:
    return [event for post in hub.posts for event in post]


def test_events_arrive_in_order_and_pile_up_into_batches_while_a_post_is_out() -> None:
    async def main() -> StubHub:
        hub = StubHub(delay=0.05)
        sender = EventSender(hub, "t_1", LOG, poll_seconds=0)  # type: ignore[arg-type]
        sender.start()
        sender.emit({"type": "heard", "text": "hi"})
        await asyncio.sleep(0.01)  # the first post is on its way
        for n in range(20):
            sender.emit(audio(4 + n))
        sender.emit(DONE)
        await sender.close()
        return hub

    hub = asyncio.run(main())
    assert hub.posts[0] == [{"type": "heard", "text": "hi"}]  # sent at once, alone
    assert len(hub.posts) == 2  # everything queued meanwhile went out together
    assert flat(hub) == [{"type": "heard", "text": "hi"}, *(audio(4 + n) for n in range(20)), DONE]


def test_nothing_is_sent_after_the_end() -> None:
    async def main() -> tuple[StubHub, bool]:
        hub = StubHub()
        sender = EventSender(hub, "t_1", LOG, poll_seconds=0)  # type: ignore[arg-type]
        sender.start()
        sender.emit(DONE)
        accepted = sender.emit(say("after the end"))
        await sender.close()
        return hub, accepted

    hub, accepted = asyncio.run(main())
    assert accepted is False
    assert flat(hub) == [DONE]


def test_a_cancelled_answer_stops_everything_and_calls_back_once() -> None:
    async def main() -> tuple[StubHub, EventSender, list[str]]:
        hub = StubHub(plan=[False, True], delay=0.01)
        stops: list[str] = []
        sender = EventSender(hub, "t_1", LOG, on_cancel=lambda: stops.append("stop"), poll_seconds=0)  # type: ignore[arg-type]
        sender.start()
        sender.emit(say("One. "))
        await asyncio.sleep(0.05)
        sender.emit(say("Two. "))  # this post is answered "cancelled"
        await asyncio.sleep(0.05)
        dropped = sender.emit(say("Three. "))
        assert dropped is False
        await sender.close()
        return hub, sender, stops

    hub, sender, stops = asyncio.run(main())
    assert sender.cancelled and stops == ["stop"]
    assert len(hub.posts) == 2  # nothing after the hub said stop


def test_an_empty_post_asks_about_a_stop_while_there_is_nothing_to_say() -> None:
    async def main() -> tuple[StubHub, EventSender, list[str]]:
        hub = StubHub(plan=[False, False, True])
        stops: list[str] = []
        sender = EventSender(hub, "t_1", LOG, on_cancel=lambda: stops.append("stop"), poll_seconds=0.03)  # type: ignore[arg-type]
        sender.start()
        sender.emit({"type": "heard", "text": "search the web"})
        await asyncio.sleep(0.3)  # Claude is "thinking": no events
        await sender.close()
        return hub, sender, stops

    hub, sender, stops = asyncio.run(main())
    assert hub.posts == [[{"type": "heard", "text": "search the web"}], [], []]
    assert sender.cancelled and stops == ["stop"]


def test_a_hub_that_refuses_empty_posts_only_loses_the_asking() -> None:
    async def main() -> tuple[StubHub, EventSender]:
        hub = StubHub(plan=[HubRefused(400, "Send { events: [...] }.")])
        sender = EventSender(hub, "t_1", LOG, poll_seconds=0.02)  # type: ignore[arg-type]
        sender.start()
        await asyncio.sleep(0.1)
        sender.emit(DONE)
        await sender.close()
        return hub, sender

    hub, sender = asyncio.run(main())
    assert not sender.failed and not sender.cancelled
    assert hub.posts == [[DONE]]  # no more empty posts after the refusal


def test_a_post_is_retried_and_the_order_holds() -> None:
    async def main() -> StubHub:
        hub = StubHub(plan=[HubUnavailable("HTTP 502"), False])
        sender = EventSender(hub, "t_1", LOG, poll_seconds=0)  # type: ignore[arg-type]
        sender.start()
        sender.emit(say("One. "))
        await asyncio.sleep(0.05)
        sender.emit(say("Two. "))
        sender.emit(DONE)
        await sender.close()
        return hub

    hub = asyncio.run(main())
    assert flat(hub) == [say("One. "), say("Two. "), DONE]


def test_giving_up_on_the_hub_stops_the_turn() -> None:
    async def main() -> tuple[EventSender, list[str]]:
        hub = StubHub(plan=[HubUnavailable("down")] * 10)
        stops: list[str] = []
        sender = EventSender(hub, "t_1", LOG, on_cancel=lambda: stops.append("stop"), poll_seconds=0)  # type: ignore[arg-type]
        sender.start()
        sender.emit(say("One. "))
        await sender.close()
        return sender, stops

    sender, stops = asyncio.run(main())
    assert sender.failed and stops == ["stop"]
