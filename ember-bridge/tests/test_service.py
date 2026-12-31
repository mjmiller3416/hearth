"""The long poll, backing off when the hub is down, and Hearth's tools passing through."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

import ember_bridge.service as service_module
import ember_bridge.tts as tts_module
from ember_bridge.config import Config
from ember_bridge.log import EmberLogger
from ember_bridge.mcp_server import McpSession
from ember_bridge.service import Backoff
from ember_bridge.tools import MAX_TOOL_CALLS_PER_TURN, TurnContext, thinking_label
from conftest import BridgeThread, FakeBrain, FakeStt
from fake_hub import FakeHub
from fake_voice import FakeVoice


def test_backoff_doubles_to_its_ceiling_and_resets() -> None:
    backoff = Backoff(first=1.0, last=30.0)
    waits = [backoff.next() for _ in range(8)]
    for wait, nominal in zip(waits, [1, 2, 4, 8, 16, 30, 30, 30]):
        assert nominal * 0.85 <= wait <= nominal * 1.15
    backoff.reset()
    assert backoff.next() <= 1.15


def test_the_bridge_keeps_asking_which_is_its_heartbeat(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with BridgeThread(config, brain=FakeBrain(), stt=FakeStt()):
        time.sleep(2.6)  # the test bridge waits 1 s per poll
    assert 2 <= len(hub.next_calls) <= 5


def test_when_the_hub_is_down_the_bridge_backs_off_and_picks_up_again(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    hub.down = True
    quick = lambda bridge: setattr(bridge, "backoff", Backoff(first=0.1, last=0.8))  # noqa: E731
    with BridgeThread(config, before=quick, brain=FakeBrain(), stt=FakeStt()):
        time.sleep(2.5)
        attempts = len(hub.next_calls)
        # 0.1 + 0.2 + 0.4 + 0.8 + 0.8 ...: a handful of tries, not a tight loop.
        assert 3 <= attempts <= 9, f"{attempts} tries in 2.5 s"
        gaps = [b - a for a, b in zip(hub.next_calls, hub.next_calls[1:])]
        assert gaps[-1] > gaps[0]  # the waits grew

        hub.down = False
        turn = hub.add_turn(text="are you back")
        events = hub.wait_done(turn, 5)
    assert events[-1]["type"] == "done"


def test_a_refused_token_is_waited_out_not_hammered(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    monkeypatch.setattr(service_module, "REFUSED_WAIT_SECONDS", 0.5)
    with BridgeThread(replace(config, bridge_token="not-the-token"), brain=FakeBrain(), stt=FakeStt()):
        time.sleep(1.3)
    assert 2 <= len(hub.next_calls) <= 4


def test_no_more_turns_are_taken_than_can_be_run_at_once(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    from conftest import reply

    brain = FakeBrain(lambda words: [0.6, *reply("Done.")])
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turns = [hub.add_turn(text=f"question {n}") for n in range(service_module.MAX_TURNS_AT_ONCE + 2)]
        time.sleep(0.3)
        claimed = sum(1 for t in turns if hub.turns[t].state != "queued")
        assert claimed == service_module.MAX_TURNS_AT_ONCE
        for turn in turns:
            hub.wait_done(turn, 10)


def test_hearths_tools_are_offered_as_they_are_and_run_through_the_hub(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    with BridgeThread(config, brain=FakeBrain(), stt=FakeStt()) as running:
        bridge = running.bridge
        assert bridge is not None and running.loop is not None
        offered = {tool["name"]: tool for tool in bridge.registry.descriptors()}
        # Hearth's three (from the fake hub), then the five light tools and the six TV tools.
        assert list(offered) == [
            "get_shopping_list", "set_timer", "add_shopping_item", "lights_list", "lights_power", "lights_brightness",
            "lights_color", "lights_color_temperature", "lights_mode", "tv_status", "tv_power", "tv_button", "tv_input", "tv_open_app",
            "tv_play",
        ]  # fmt: skip
        assert offered["add_shopping_item"]["inputSchema"] == hub.tools[2]["input_schema"]
        assert offered["add_shopping_item"]["description"] == hub.tools[2]["description"]
        assert offered["get_shopping_list"]["annotations"] == {"readOnlyHint": True}

        def call(name: str, arguments: dict[str, Any], context: TurnContext) -> Any:
            session = McpSession(key="k", secret="s", url="http://x", turn=context)
            return asyncio.run_coroutine_threadsafe(bridge.registry.call(session, name, arguments), running.loop).result(10)

        context = TurnContext(turn_id="t_abc")
        listed = call("get_shopping_list", {}, context)
        assert not listed.is_error and json.loads(listed.text) == {"items": [{"name": "milk"}, {"name": "eggs"}]}
        assert hub.tool_calls == [("get_shopping_list", {}, "t_abc")]  # the turn's id went with it

        # A refusal is an answer for Claude to read, marked as one, and says it was not done.
        hub.tool_handler = lambda name, arguments, turn_id: {"ok": False, "status": 409, "error": "The list is locked."}
        refused = call("add_shopping_item", {"name": "bananas"}, context)
        assert refused.is_error and "The list is locked." in refused.text and "NOT done" in refused.text
        assert context.refused == ["add_shopping_item"]

        # A tool the hub doesn't offer is never sent to it.
        unknown = call("get_allowance", {}, context)
        assert unknown.is_error and len(hub.tool_calls) == 2

        # After a stop, and after too many calls, nothing runs.
        stopped = TurnContext(turn_id="t_stop", cancelled=True)
        assert call("get_shopping_list", {}, stopped).is_error
        busy = TurnContext(turn_id="t_busy", calls=MAX_TOOL_CALLS_PER_TURN)
        assert call("get_shopping_list", {}, busy).is_error
        assert len(hub.tool_calls) == 2

        # The lights with no key: a plain answer, and Govee is never called.
        lights = call("lights_power", {"lights": ["all"], "on": True}, TurnContext(turn_id="t_l"))
        assert lights.is_error and "aren't set up" in lights.text
        # The TV not paired: how to pair it.
        tv = call("tv_power", {"on": True}, TurnContext(turn_id="t_tv"))
        assert tv.is_error and "isn't set up" in tv.text and "tv-pair" in tv.text


class Lines(EmberLogger):
    """A logger that keeps what the bridge itself wrote, as (event, fields)."""

    def __init__(self) -> None:
        super().__init__("ember-test", "error")
        self.lines: list[tuple[str, dict[str, Any]]] = []

    def _write(self, level: int, event: str, fields: dict[str, Any]) -> None:
        self.lines.append((event, dict(fields)))


def test_a_background_task_that_dies_says_so(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """Nothing awaits the bridge's background tasks until it stops, so one that ended with an
    error said nothing (the room's volume did, 2026-12-13). The line never carries the
    error's own text: the wall tablet's address has a password in it."""

    async def dies() -> None:
        raise RuntimeError("http://192.0.2.20:2323/?password=the-kiosk-password")

    log = Lines()
    with BridgeThread(config, before=lambda bridge: setattr(bridge, "_sweep", dies), log=log, brain=FakeBrain(), stt=FakeStt()):
        deadline = time.monotonic() + 5
        while not any(event == "bridge.helper_died" for event, _ in log.lines) and time.monotonic() < deadline:
            time.sleep(0.01)
    died = [fields for event, fields in log.lines if event == "bridge.helper_died"]
    assert len(died) == 1, "the task ended and nothing was written"
    assert died[0]["task"] == "ember-sweep" and died[0]["why"] == "RuntimeError"
    assert "test_service.py" in died[0]["where"] and "dies" in died[0]["where"]
    assert "password" not in " ".join(str(value) for value in died[0].values())
    # A task that is only cancelled as the bridge stops is not a death.
    assert {fields["task"] for fields in died} == {"ember-sweep"}


def test_stopping_makes_sure_the_camera_is_off_while_the_tablet_can_still_be_reached(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """`faces.run` switches the camera off as it ends, but the cancel that stops the bridge's
    tasks could land in the middle of that call. The shutdown asks once more, before it
    closes the tablet's connection."""
    order: list[str] = []

    class Camera:
        available = False  # so its `run` isn't started here
        unavailable = "not in this test"

        async def camera_off(self) -> None:
            order.append("camera off")

    def swap(bridge: Any) -> None:
        bridge.faces = Camera()
        close = bridge.wall.aclose

        async def aclose() -> None:
            order.append("tablet closed")
            await close()

        bridge.wall.aclose = aclose

    with BridgeThread(config, before=swap, brain=FakeBrain(), stt=FakeStt()):
        pass
    assert order == ["camera off", "tablet closed"]


@pytest.mark.parametrize(
    ("loaded", "free", "state", "warms"),
    [
        (False, 14_000, "loading", 1),  # unloaded after a quiet spell, and the card is free
        (True, 5_000, "ready", 1),  # its own memory is already counted out of what is free
        (False, 8_000, "card busy", 0),  # another job is using the card: don't take it
        (True, 1_000, "card busy", 0),  # another job wants the card: let the voice unload
        (True, None, "card busy", 0),  # can't tell: leave it alone
    ],
)
def test_the_voice_is_kept_loaded_unless_the_card_is_wanted(
    voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch, loaded: bool, free: int | None, state: str, warms: int
) -> None:
    async def free_mb() -> int | None:
        return free

    async def look() -> str:
        client = tts_module.VoiceClient(config.voice_url, config.voice_token_file, config.voice, EmberLogger())
        try:
            return await client.keep_ready()
        finally:
            await client.aclose()

    monkeypatch.setattr(tts_module, "gpu_free_mb", free_mb)
    voice.loaded = loaded
    assert asyncio.run(look()) == state
    assert voice.warms == warms


def test_the_bridge_loads_the_voice_before_anyone_speaks(
    hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first answer after a quiet spell waited 3 to 10 s for the voice (2026-12-27)."""
    from dataclasses import replace

    async def free_mb() -> int:
        return 20_000

    monkeypatch.setattr(tts_module, "gpu_free_mb", free_mb)
    monkeypatch.setattr(service_module, "READY_CHECK_SECONDS", 0.2)
    voice.loaded = False
    with BridgeThread(replace(config, keep_voice_ready=True), brain=FakeBrain(), stt=FakeStt()):
        time.sleep(0.7)
        assert voice.loaded and voice.warms >= 2  # and it asks again, so it stays loaded
    voice.warms = 0
    with BridgeThread(config, brain=FakeBrain(), stt=FakeStt()):
        time.sleep(0.5)
    assert voice.warms == 0  # only when the setting is on


def test_thinking_labels() -> None:
    titles = {"list_events": "Checking the calendar", "bare_tool": ""}
    assert thinking_label("mcp__ember__list_events", titles) == "Checking the calendar"
    assert thinking_label("mcp__ember__bare_tool", titles) == "Bare tool"
    assert thinking_label("WebSearch", titles) == "Searching the web"
    assert thinking_label("WebFetch", titles) == "Reading a web page"
    assert len(thinking_label("mcp__ember__" + "x" * 200, {})) <= 80
