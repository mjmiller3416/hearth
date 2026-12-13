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
