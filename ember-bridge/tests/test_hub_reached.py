"""Whether a failed hub call may have got through, and the bridge's "I changed the lights".

`HubUnavailable.reached` is what a caller reads before it repeats something that isn't safe
to do twice (handing a puck's recording over: a second turn would add the milk twice) or
tells Claude that something "was not done" (a tool call that timed out may well have been).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from ember_bridge.hub import HubClient, HubRefused, HubUnavailable
from ember_bridge.log import EmberLogger
from ember_bridge.mcp_server import McpSession, ToolResult
from ember_bridge.tools import ToolRegistry, TurnContext


def _hub(answer) -> HubClient:
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return HubClient("https://hearth.test/", "tok", EmberLogger("ember-test", "error"), client=client)


async def _failure(answer) -> HubUnavailable:
    hub = _hub(answer)
    try:
        with pytest.raises(HubUnavailable) as caught:
            await hub.list_tools()
    finally:
        await hub.aclose()
    return caught.value


def test_a_connection_that_was_never_made_did_not_reach_hearth() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert asyncio.run(_failure(refuse)).reached is False


def test_an_answer_that_never_came_may_have_reached_hearth() -> None:
    def hang(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert asyncio.run(_failure(hang)).reached is True


@pytest.mark.parametrize(("status", "reached"), [(502, False), (503, False), (429, False), (500, True), (504, True)])
def test_the_hosts_own_errors_during_a_restart_did_not_reach_hearth(status: int, reached: bool) -> None:
    assert asyncio.run(_failure(lambda request: httpx.Response(status))).reached is reached


def test_the_default_is_that_it_may_have() -> None:
    # Callers and tests that build one by hand get the careful answer.
    assert HubUnavailable("down").reached is True


def test_the_bridge_tells_hearth_it_changed_the_lights() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    async def run() -> None:
        hub = _hub(answer)
        try:
            await hub.note_changed(["lights"])
        finally:
            await hub.aclose()

    asyncio.run(run())
    (post,) = seen
    assert post.method == "POST" and post.url.path == "/api/ember/bridge/changed"
    assert post.headers["authorization"] == "Bearer tok"
    assert json.loads(post.content) == {"areas": ["lights"]}


@pytest.mark.parametrize(("status", "raises"), [(404, False), (400, True)])
def test_a_hearth_from_before_that_route_is_fine(status: int, raises: bool) -> None:
    async def run() -> None:
        hub = _hub(lambda request: httpx.Response(status, json={"error": "no"}))
        try:
            await hub.note_changed(["lights"])
        finally:
            await hub.aclose()

    if raises:
        with pytest.raises(HubRefused):
            asyncio.run(run())
    else:
        asyncio.run(run())


# ---------------------------------------------------------------- the light tools tell Hearth


class _Lights:
    """Govee, as far as the registry's light tools need it: what `set_power` answers."""

    def __init__(self, changed: list[str]) -> None:
        self.changed = changed

    async def set_power(self, lights: Any, on: bool) -> dict[str, Any]:
        return {"changed": list(self.changed), "failed": []}


class _NotingHub:
    """A hub that records `note_changed`, or fails it the way a restarting Hearth does."""

    def __init__(self, fails: Exception | None = None) -> None:
        self.noted: list[list[str]] = []
        self.fails = fails

    async def note_changed(self, areas: list[str]) -> None:
        self.noted.append(areas)
        if self.fails is not None:
            raise self.fails


def _switch(hub: _NotingHub, changed: list[str]) -> ToolResult:
    """Run `lights_power` through the registry and let the notice it sends finish."""

    async def run() -> ToolResult:
        registry = ToolRegistry(hub, _Lights(changed), EmberLogger("ember-test", "error"))  # type: ignore[arg-type]
        session = McpSession(key="k", secret="s", url="http://x", turn=TurnContext(turn_id="t_1"))
        result = await registry.call(session, "lights_power", {"lights": ["all"], "on": False})
        for _ in range(5):  # the notice is not waited for by the tool: give it its turn
            await asyncio.sleep(0)
        return result

    return asyncio.run(run())


def test_a_light_change_is_told_to_hearth() -> None:
    hub = _NotingHub()
    result = _switch(hub, ["Kitchen Lamp"])
    assert not result.is_error
    assert hub.noted == [["lights"]]


def test_nothing_changed_tells_hearth_nothing() -> None:
    hub = _NotingHub()
    result = _switch(hub, [])
    assert result.is_error and hub.noted == []


@pytest.mark.parametrize("failure", [HubUnavailable("down", reached=False), HubRefused(500, "no"), RuntimeError("bug")])
def test_a_notice_that_fails_never_fails_the_light_change(failure: Exception) -> None:
    hub = _NotingHub(failure)
    result = _switch(hub, ["Kitchen Lamp"])
    assert not result.is_error and json.loads(result.text)["changed"] == ["Kitchen Lamp"]
    assert hub.noted == [["lights"]]
