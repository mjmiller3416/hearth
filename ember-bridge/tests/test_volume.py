"""Hearth's volume settings on the wall tablet (ember_bridge/volume.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from ember_bridge.log import EmberLogger
from ember_bridge.volume import VolumeKeeper, alarm_of

from test_wall import FakeTablet, wall_for


class VolumeHub:
    """Hearth's /api/ember/bridge/volume, as far as the keeper goes."""

    def __init__(self, answers: list[dict[str, Any]]) -> None:
        self.answers = answers
        self.reports: list[tuple[int, int, str | None]] = []

    async def volume_wanted(self, known: int, period: str, alarm: int = 0, wait: int = 25) -> dict[str, Any]:
        return self.answers.pop(0)

    async def post_volume(self, master: int, hardware: int, done: str | None = None) -> None:
        self.reports.append((master, hardware, done))


def settings(alarm: int | None = None) -> dict[str, Any]:
    return {"schedule": {"enabled": True}, "alarm": alarm}


def test_alarm_of_reads_only_a_real_level() -> None:
    assert alarm_of({}) == 0 and alarm_of({"alarm": None}) == 0 and alarm_of({"alarm": "loud"}) == 0
    assert alarm_of({"alarm": 70}) == 70 and alarm_of({"alarm": 120}) == 0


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


def test_a_slider_request_is_done_once(tmp_path: Path) -> None:
    tablet = FakeTablet(33)
    wall = wall_for(tablet, tmp_path)
    hub = VolumeHub([])
    keeper = VolumeKeeper(hub, wall, EmberLogger("ember-test", "error"), tmp_path / "volume.json")  # type: ignore[arg-type]

    async def scenario() -> list[Any]:
        await keeper.apply({"version": 2, "settings": settings(73), "scheduled": None, "request": None})
        out: list[Any] = [tablet.level]  # a timer level alone, nothing ringing: the tablet stays
        await keeper.apply({"version": 3, "settings": settings(73), "scheduled": None, "request": {"id": "r1", "master": 13}})
        out.append(tablet.level)
        # The same request again (an answer that crossed the report) is not done twice.
        tablet.step = 6
        await keeper.apply({"version": 3, "settings": settings(73), "scheduled": None, "request": {"id": "r1", "master": 13}})
        out.append(tablet.level)
        return out

    assert asyncio.run(scenario()) == [33, 13, 40]
    assert hub.reports[0] == (13, 13, "r1")


def test_a_ringing_timer_raises_the_tablet_and_a_restart_puts_it_back(tmp_path: Path) -> None:
    tablet = FakeTablet(20)
    log = EmberLogger("ember-test", "error")
    state = tmp_path / "state" / "volume.json"

    async def ring() -> list[Any]:
        keeper = VolumeKeeper(VolumeHub([]), wall_for(tablet, tmp_path), log, state)  # type: ignore[arg-type]
        await keeper.apply({"version": 2, "settings": settings(73), "scheduled": None, "request": None, "alarm": 73})
        return [tablet.level, json.loads(state.read_text())["held"]]

    assert asyncio.run(ring()) == [73, 20]

    async def restart_after_the_ring() -> list[Any]:
        # The bridge stopped mid-ring; the ring is over when it comes back.
        keeper = VolumeKeeper(VolumeHub([]), wall_for(tablet, tmp_path), log, state)  # type: ignore[arg-type]
        await keeper.apply({"version": 3, "settings": settings(73), "scheduled": None, "request": None, "alarm": None})
        return [tablet.level, "held" in json.loads(state.read_text())]

    assert asyncio.run(restart_after_the_ring()) == [20, False]

    async def ring_and_stop() -> list[Any]:
        wall = wall_for(tablet, tmp_path)
        keeper = VolumeKeeper(VolumeHub([]), wall, log, state)  # type: ignore[arg-type]
        await keeper.apply({"version": 4, "settings": settings(73), "scheduled": None, "request": None, "alarm": 73})
        out: list[Any] = [tablet.level, await wall.get()]
        await keeper.apply({"version": 4, "settings": settings(73), "scheduled": None, "request": None, "alarm": None})
        return out + [tablet.level]

    assert asyncio.run(ring_and_stop()) == [73, 20, 20]


def test_a_ring_with_the_tablet_away_is_tried_again_and_never_left_loud(tmp_path: Path) -> None:
    tablet = FakeTablet(20)
    log = EmberLogger("ember-test", "error")
    state = tmp_path / "state" / "volume.json"
    ringing = {"version": 2, "settings": settings(73), "scheduled": None, "request": None, "alarm": 73}
    quiet = {**ringing, "alarm": None}

    async def scenario() -> list[Any]:
        keeper = VolumeKeeper(VolumeHub([]), wall_for(tablet, tmp_path), log, state)  # type: ignore[arg-type]
        tablet.down = True
        await keeper.apply(ringing)
        out: list[Any] = [keeper._retry, keeper.wall.boost]  # asked again after a pause, nothing held yet
        tablet.down = False
        keeper._retry = False
        await keeper.apply(ringing)
        out += [keeper._retry, tablet.level]
        # The ring ends while the tablet is away: the level to go back to is kept.
        tablet.down = True
        await keeper.apply(quiet)
        out += [keeper._retry, keeper.wall.boost, json.loads(state.read_text()).get("held")]
        tablet.down = False
        keeper._retry = False
        await keeper.apply(quiet)
        return out + [keeper._retry, tablet.level, "held" in json.loads(state.read_text())]

    assert asyncio.run(scenario()) == [True, 0, False, 73, True, 73, 20, False, 20, False]


def test_the_dial_turned_during_a_ring_is_what_a_restart_puts_back(tmp_path: Path) -> None:
    tablet = FakeTablet(20)
    log = EmberLogger("ember-test", "error")
    state = tmp_path / "state" / "volume.json"

    async def ring_and_turn() -> list[Any]:
        wall = wall_for(tablet, tmp_path)
        keeper = VolumeKeeper(VolumeHub([]), wall, log, state)  # type: ignore[arg-type]
        wall.listeners.append(keeper._changed)  # as `run` does
        await keeper.apply({"version": 2, "settings": settings(73), "scheduled": None, "request": None, "alarm": 73})
        await wall.set(40)  # the puck's dial, mid-ring
        await asyncio.sleep(0)
        return [tablet.level, json.loads(state.read_text())["held"]]

    assert asyncio.run(ring_and_turn()) == [73, 40]

    async def restart_after_the_ring() -> int:
        keeper = VolumeKeeper(VolumeHub([]), wall_for(tablet, tmp_path), log, state)  # type: ignore[arg-type]
        await keeper.apply({"version": 3, "settings": settings(73), "scheduled": None, "request": None, "alarm": None})
        return tablet.level

    assert asyncio.run(restart_after_the_ring()) == 40
