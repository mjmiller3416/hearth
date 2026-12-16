"""The wall tablet's own volume (ember_bridge/wall.py), against a stand-in for its kiosk app."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from ember_bridge.log import EmberLogger
from ember_bridge.wall import WallVolume

SECRET = "the-kiosk-password"


class FakeTablet:
    """Fully Kiosk's Remote Admin, as far as volume goes: 15 steps, a percentage rounded DOWN."""

    def __init__(self, level: int = 46) -> None:
        self.step = round(level * 15 / 100)
        self.requests: list[dict[str, str]] = []
        self.down = False

    @property
    def level(self) -> int:
        return int(self.step * 100 / 15)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError(f"refused {request.url}")
        query = dict(request.url.params)
        self.requests.append(query)
        if query.get("password") != SECRET:
            return httpx.Response(200, json={"status": "Error", "statustext": "Please login"})
        if query["cmd"] == "setAudioVolume":
            self.step = int(int(query["level"]) * 15 / 100)
            return httpx.Response(200, json={"status": "OK"})
        return httpx.Response(200, json={"audioVolumes": [{"4": 28}, {"3": self.level}, {"1": 33}]})


def wall_for(tablet: FakeTablet, tmp_path: Path, log: Any = None) -> WallVolume:
    settings = tmp_path / "wall.json"
    settings.write_text(json.dumps({"tablet_ip": "192.0.2.20", "remote_admin_password": SECRET}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(tablet.handle))
    return WallVolume(str(settings), log or EmberLogger("ember-test", "error"), client=client)


def test_not_set_up_does_nothing(tmp_path: Path) -> None:
    wall = WallVolume("", EmberLogger("ember-test", "error"))
    assert not wall.configured and asyncio.run(wall.get()) is None and asyncio.run(wall.nudge(1)) is None
    assert not WallVolume(str(tmp_path / "missing.json"), EmberLogger("ember-test", "error")).configured


def test_louder_and_quieter_move_one_step_each(tmp_path: Path) -> None:
    tablet = FakeTablet(46)
    wall = wall_for(tablet, tmp_path)
    heard: list[int] = []
    wall.listeners.append(heard.append)

    async def scenario() -> list[int | None]:
        return [await wall.get(), await wall.nudge(1), await wall.nudge(1), await wall.nudge(-1), await wall.set(100), await wall.nudge(1), await wall.set(0), await wall.nudge(-1)]

    assert asyncio.run(scenario()) == [46, 53, 60, 53, 100, 100, 0, 0]
    assert heard == [53, 60, 53, 100, 100, 0, 0], "whoever shows the level is told after every change"
    assert all(q["stream"] == "3" for q in tablet.requests if q["cmd"] == "setAudioVolume"), "the media stream"


def test_a_wanted_level_lands_on_the_nearest_step(tmp_path: Path) -> None:
    tablet = FakeTablet(0)
    wall = wall_for(tablet, tmp_path)
    # 15 steps: a level half way between two steps takes the upper one (50 % is 53, not 46).
    assert [asyncio.run(wall.set(wanted)) for wanted in (50, 30, 70, 7, 3)] == [53, 33, 73, 6, 0]


def test_an_unreachable_tablet_fails_quietly_and_never_logs_the_password(tmp_path: Path, caplog: Any) -> None:
    tablet = FakeTablet(46)
    tablet.down = True
    wall = wall_for(tablet, tmp_path, EmberLogger("ember-test", "debug"))
    with caplog.at_level("DEBUG"):
        assert asyncio.run(wall.nudge(1)) is None and asyncio.run(wall.set(40)) is None
    assert "wall.unreachable" in caplog.text
    assert SECRET not in caplog.text and "192.0.2.20" not in caplog.text


def test_a_wrong_password_is_a_failure_not_a_level(tmp_path: Path) -> None:
    tablet = FakeTablet(46)
    settings = tmp_path / "wall.json"
    settings.write_text(json.dumps({"tablet_ip": "192.0.2.20", "remote_admin_password": "wrong"}))
    wall = WallVolume(str(settings), EmberLogger("ember-test", "error"), client=httpx.AsyncClient(transport=httpx.MockTransport(tablet.handle)))
    assert asyncio.run(wall.get()) is None and asyncio.run(wall.set(80)) is None and tablet.level == 46


class MusicHub:
    """Hearth, as far as the music tools go: it names the speaker the music went to."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.speakers: list[str | None] = []
        self.speaker = "Hearth Wall"

    async def list_tools(self) -> list[dict[str, Any]]:
        return [{"name": "play_music", "description": "x"}, {"name": "control_music", "description": "x"}]

    async def call_tool(
        self, turn_id: str | None, name: str, arguments: dict[str, Any], device: str | None = None, speaker: str | None = None
    ) -> dict[str, Any]:
        self.calls.append((name, arguments))
        self.speakers.append(speaker)
        return {"ok": True, "status": 200, "result": {"done": arguments.get("action", "play"), "speaker": self.speaker}}


def test_music_carried_to_another_speaker_keeps_its_own_volume(tmp_path: Path) -> None:
    """ "Louder" moves the wall's volume while the music is the wall's (or nobody knows whose);
    music sent to another speaker is turned up there, by Hearth, as before."""
    from ember_bridge.govee import GoveeClient
    from ember_bridge.tools import ToolRegistry, TurnContext

    log = EmberLogger("ember-test", "error")
    tablet, hub = FakeTablet(46), MusicHub()

    async def scenario() -> list[int]:
        wall = wall_for(tablet, tmp_path)
        registry = ToolRegistry(hub, GoveeClient("", log), log, None, wall)  # type: ignore[arg-type]
        await registry.refresh()
        levels = []
        louder = {"action": "louder"}
        await registry.run(TurnContext(turn_id="t_1"), "control_music", louder)  # nothing known: the wall's
        levels.append(tablet.level)
        await registry.run(TurnContext(turn_id="t_2"), "play_music", {"query": "Oasis", "kind": "artist"})
        await registry.run(TurnContext(turn_id="t_3"), "control_music", louder)  # on the wall: the wall's
        levels.append(tablet.level)
        hub.speaker = "Dining Room Echo Dot"
        await registry.run(TurnContext(turn_id="t_4"), "control_music", {"action": "move", "speaker": "dining room"})
        await registry.run(TurnContext(turn_id="t_5"), "control_music", louder)  # elsewhere: Hearth's
        levels.append(tablet.level)
        await wall.aclose()
        return levels

    levels = asyncio.run(scenario())
    assert levels[0] > 46 and levels[1] > levels[0] and levels[2] == levels[1]
    assert [call for call in hub.calls if call[1] == {"action": "louder"}] == [("control_music", {"action": "louder"})]


def test_the_tablet_is_the_room_level(tmp_path: Path) -> None:
    """No pretend level: what the dial and "louder" set is what the tablet plays at."""
    tablet = FakeTablet(33)
    wall = wall_for(tablet, tmp_path)

    async def scenario() -> list[Any]:
        out: list[Any] = [await wall.set(60), tablet.level]
        tablet.step = 12  # someone pressed the speaker's own buttons: 80
        out += [await wall.get(fresh=True)]
        return out

    assert asyncio.run(scenario()) == [60, 60, 80]


def test_a_ringing_timer_holds_the_tablet_up_and_gives_the_level_back(tmp_path: Path) -> None:
    """Settings → Volume, "Timers never quieter than": while one rings the tablet is at least that
    loud, the dial still moves the room's level, and the ring's end puts that level back."""
    tablet = FakeTablet(20)
    wall = wall_for(tablet, tmp_path)
    heard: list[int] = []
    wall.listeners.append(heard.append)

    async def scenario() -> list[Any]:
        out: list[Any] = [await wall.set_boost(60), tablet.level, await wall.get(fresh=True)]
        out += [await wall.nudge(1), tablet.level]  # the dial during the ring: the room's level moves
        out += [await wall.set(80), tablet.level]  # louder than the ring: the tablet follows
        out += [await wall.set(13), tablet.level]
        out += [await wall.set_boost(0), tablet.level, await wall.get(fresh=True)]
        return out

    assert asyncio.run(scenario()) == [20, 60, 20, 26, 60, 80, 80, 13, 60, 13, 13, 13]
    assert heard == [26, 80, 13]


def test_a_ring_quieter_than_the_room_changes_nothing(tmp_path: Path) -> None:
    tablet = FakeTablet(80)
    wall = wall_for(tablet, tmp_path)

    async def scenario() -> list[Any]:
        return [await wall.set_boost(40), tablet.level, await wall.set_boost(0), tablet.level]

    assert asyncio.run(scenario()) == [80, 80, 80, 80]


def test_a_ring_that_ends_while_the_tablet_is_away_is_ended_again(tmp_path: Path) -> None:
    """The tablet's Wi-Fi blinks as a ring ends: the room's level is not forgotten and the
    tablet is not left at the timer's level. The next try puts the room's level back."""
    tablet = FakeTablet(20)
    wall = wall_for(tablet, tmp_path)

    async def scenario() -> list[Any]:
        out: list[Any] = [await wall.set_boost(60), tablet.level]
        tablet.down = True
        out += [await wall.set_boost(0), wall.boost]  # no answer: still held up, still remembered
        tablet.down = False
        out += [await wall.get(fresh=True), tablet.level]  # the room's level is still 20
        out += [await wall.set_boost(0), wall.boost, tablet.level]
        return out

    assert asyncio.run(scenario()) == [20, 60, None, 60, 20, 60, 20, 0, 20]


def test_only_a_voice_named_speaker_reaches_hearth(tmp_path: Path) -> None:
    """Hearth plays explicit songs only for a parent the VOICE named: the bridge sends who
    spoke with a tool call only then. A lens, a puck's owner or the camera alone send nobody."""
    from ember_bridge.govee import GoveeClient
    from ember_bridge.tools import ToolRegistry, TurnContext

    log = EmberLogger("ember-test", "error")
    hub = MusicHub()
    song = {"query": "American Idiot", "kind": "track", "artist": "Green Day"}
    turns = [
        {"speaker": {"key": "maryann", "name": "Maryann", "role": "adult", "by_voice": True}},
        {"speaker": {"key": "mitchell", "name": "Mitchell", "role": "adult", "by_voice": True, "by_face": True}},
        {"speaker": {"key": "mitchell", "name": "Mitchell", "role": "adult", "by_voice": False, "by_face": True}},
        {"speaker": {"key": "mitchell", "name": "Mitchell", "role": "adult"}},
        {},
    ]

    async def scenario() -> None:
        registry = ToolRegistry(hub, GoveeClient("", log), log, None, wall_for(FakeTablet(46), tmp_path))  # type: ignore[arg-type]
        await registry.refresh()
        for i, turn in enumerate(turns):
            await registry.run(TurnContext(turn_id=f"t_{i}", turn=turn), "play_music", song)
        await registry.run(TurnContext(turn_id=None, device="living room", turn=turns[0]), "play_music", song)

    asyncio.run(scenario())
    assert hub.speakers == ["maryann", "mitchell", None, None, None, "maryann"]
