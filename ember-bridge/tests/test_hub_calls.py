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

from ember_bridge.hub import HubClient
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
