"""Hearth's volume settings on the wall tablet (ember_bridge/volume.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ember_bridge.log import EmberLogger
from ember_bridge.volume import VolumeKeeper, floor_of

from test_wall import FakeTablet, wall_for


class VolumeHub:
    """Hearth's /api/ember/bridge/volume, as far as the keeper goes."""

    def __init__(self, answers: list[dict[str, Any]]) -> None:
        self.answers = answers
        self.reports: list[tuple[int, int, str | None]] = []

    async def volume_wanted(self, known: int, period: str, wait: int = 25) -> dict[str, Any]:
        return self.answers.pop(0)

    async def post_volume(self, master: int, hardware: int, done: str | None = None) -> None:
        self.reports.append((master, hardware, done))


def settings(fixed: dict[str, int | None] | None = None) -> dict[str, Any]:
    return {"schedule": {"enabled": True}, "fixed": {"chime": None, "voice": None, "music": None, **(fixed or {})}}


def test_floor_of_takes_the_loudest_fixed_level() -> None:
    assert floor_of(settings()) == 0
    assert floor_of(settings({"chime": 70, "music": 30})) == 70
    assert floor_of({"fixed": {"chime": "loud", "voice": 120}}) == 0


def test_the_schedule_sets_the_master_once_per_period(tmp_path: Path) -> None:
    tablet = FakeTablet(46)
    wall = wall_for(tablet, tmp_path)
    log = EmberLogger("ember-test", "error")
    state = tmp_path / "state" / "volume.json"
    night = {"period": "night", "level": 20, "key": "2026-12-13 night 20"}
    hub = VolumeHub([{"version": 2, "settings": settings(), "scheduled": night, "request": None, "levels": {"master": 46}}])

    async def first() -> int:
        keeper = VolumeKeeper(hub, wall, log, state)  # type: ignore[arg-type]
        await keeper.apply(hub.answers.pop(0))
        return tablet.level

    assert asyncio.run(first()) == 20
    # The dial turned it up afterwards; a restart sees the same period and leaves it alone.
    tablet.step = 9  # 60

    async def after_restart() -> int:
        keeper = VolumeKeeper(VolumeHub([]), wall, log, state)  # type: ignore[arg-type]
        await keeper.apply({"version": 3, "settings": settings(), "scheduled": night, "request": None})
        return tablet.level

    assert asyncio.run(after_restart()) == 60


def test_a_fixed_level_and_a_slider_request(tmp_path: Path) -> None:
    tablet = FakeTablet(33)
    wall = wall_for(tablet, tmp_path)
    hub = VolumeHub([])
    keeper = VolumeKeeper(hub, wall, EmberLogger("ember-test", "error"), tmp_path / "volume.json")  # type: ignore[arg-type]

    async def scenario() -> list[Any]:
        await keeper.apply({"version": 2, "settings": settings({"chime": 73}), "scheduled": None, "request": None, "levels": {"master": 33}})
        out: list[Any] = [tablet.level, await wall.get()]
        await keeper.apply({"version": 3, "settings": settings({"chime": 73}), "scheduled": None, "request": {"id": "r1", "master": 13}})
        out += [tablet.level, await wall.get()]
        # The same request again (an answer that crossed the report) is not done twice.
        tablet.step = 6
        await keeper.apply({"version": 3, "settings": settings({"chime": 73}), "scheduled": None, "request": {"id": "r1", "master": 13}})
        out.append(tablet.level)
        return out

    assert asyncio.run(scenario()) == [73, 33, 73, 13, 40]
    assert hub.reports[0] == (13, 73, "r1")
