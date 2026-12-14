"""Every hub call the bridge makes exists on the real HubClient.

The tests of each part (volume, faces, the pucks) hand it a fake hub, so a
method lost from hub.py (the volume calls were, in a merge on 2026-12-13, and
the wall's volume stopped following Hearth unnoticed) passes them all. This
reads the bridge's own code for `hub.<name>(` and checks the client has each.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from ember_bridge.hub import HubClient, HubUnavailable
from ember_bridge.log import EmberLogger

SOURCE = Path(__file__).resolve().parent.parent / "ember_bridge"
CALL = re.compile(r"\bhub\.([a-z][a-z0-9_]*)\(")


def test_every_hub_call_exists() -> None:
    called = {name for path in SOURCE.glob("*.py") for name in CALL.findall(path.read_text(encoding="utf-8"))}
    assert called, "found no hub calls: has the pattern stopped matching?"
    missing = sorted(name for name in called if not callable(getattr(HubClient, name, None)))
    assert not missing, f"the bridge calls hub methods HubClient doesn't have: {missing}"


def test_volume_calls_reach_hearth() -> None:
    asyncio.run(_volume_round_trip())


async def _volume_round_trip() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"version": 3, "settings": {}})
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    hub = HubClient("https://hearth.test/", "tok", EmberLogger("ember-test", "error"), client=client)
    try:
        assert (await hub.volume_wanted(2, "2026-12-13 day 40", 60, 25))["version"] == 3
        await hub.post_volume(30, 49, "abc")
    finally:
        await hub.aclose()
    get, post = seen
    assert get.url.path == "/api/ember/bridge/volume"
    assert get.url.params["known"] == "2" and get.url.params["alarm"] == "60" and get.url.params["period"] == "2026-12-13 day 40"
    assert get.headers["authorization"] == "Bearer tok"
    assert json.loads(post.content) == {"master": 30, "hardware": 49, "done": "abc"}


def _hub(answer) -> HubClient:
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return HubClient("https://hearth.test/", "tok", EmberLogger("ember-test", "error"), client=client)


def test_camera_calls_reach_hearth() -> None:
    """The camera's four calls, as Hearth's routes take them (src/app/api/ember/bridge/faces/**)."""
    asyncio.run(_faces_round_trip())


async def _faces_round_trip() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/presence"):
            return httpx.Response(200, json={"told": 0})
        if request.url.path.endswith("/book"):
            return httpx.Response(204)
        return httpx.Response(200, json={"wanted": True, "mode": "watch", "member": None, "key": "watch:", "forget": []})

    hub = _hub(answer)
    try:
        assert (await hub.face_mode("teach:ollie", 25))["key"] == "watch:"
        assert (await hub.post_face_reading({"verdict": "good", "light": 110.0, "faces": []}))["mode"] == "watch"
        # How many wall screens heard it comes back: 0 is "say it again" (faces.py).
        assert await hub.post_face_presence("ollie", False) == 0
        await hub.post_face_book({"ready_at": 15, "members": {}, "available": True})
    finally:
        await hub.aclose()
    mode, reading, presence, book = seen
    assert mode.method == "GET" and mode.url.path == "/api/ember/bridge/faces"
    assert mode.url.params["have"] == "teach:ollie" and mode.url.params["wait"] == "25"
    assert reading.method == "POST" and reading.url.path == "/api/ember/bridge/faces"
    assert json.loads(reading.content) == {"verdict": "good", "light": 110.0, "faces": []}
    assert presence.method == "POST" and presence.url.path == "/api/ember/bridge/faces/presence"
    assert json.loads(presence.content) == {"member": "ollie", "several": False}
    assert book.method == "POST" and book.url.path == "/api/ember/bridge/faces/book"
    assert json.loads(book.content) == {"ready_at": 15, "members": {}, "available": True}
    assert all(r.headers["authorization"] == "Bearer tok" for r in seen)


@pytest.mark.parametrize(("body", "told"), [({"told": 2}, 2), ({"told": 0}, 0), ({}, None), ({"told": True}, None), ([0], None)])
def test_how_many_screens_heard_who_is_there(body: object, told: int | None) -> None:
    async def run() -> int | None:
        hub = _hub(lambda request: httpx.Response(200, json=body))
        try:
            return await hub.post_face_presence(None, False)
        finally:
            await hub.aclose()

    assert asyncio.run(run()) == told
    # A Hearth that answers with no body at all didn't say.
    async def empty() -> int | None:
        hub = _hub(lambda request: httpx.Response(204))
        try:
            return await hub.post_face_presence(None, False)
        finally:
            await hub.aclose()

    assert asyncio.run(empty()) is None


def test_an_answer_that_is_json_but_not_an_object_is_never_an_attribute_error() -> None:
    """`response.json().get(...)` on a list was an AttributeError that no caller catches: in
    `next_turn` it ended the bridge. It is now what a body that isn't JSON at all already was
    in each call: the hub unavailable, "not cancelled", "no screens"."""

    async def run() -> None:
        hub = _hub(lambda request: httpx.Response(200, json=["not", "an", "object"]))
        try:
            with pytest.raises(HubUnavailable):
                await hub.next_turn(1)
            with pytest.raises(HubUnavailable):
                await hub.list_tools()
            with pytest.raises(HubUnavailable):
                await hub.face_mode("idle", 1)
            assert await hub.post_events("t_1", []) is False
            assert await hub.relay_event("wall", "wake") == 0
        finally:
            await hub.aclose()

    asyncio.run(run())
