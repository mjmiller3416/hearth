"""The room's volume, as Hearth's Settings → Volume describes it (the family's ask, 2026-12-13).

Hearth keeps the settings: a day and a night master level with their start times, and an
optional fixed level for timers and chimes, Penelope's voice and music. Hearth can't reach the
tablet; this does, through `WallVolume` (Fully Kiosk's Remote Admin on the home network):

- it long-polls `GET /api/ember/bridge/volume`, which answers when the settings change, when a
  level is asked for on a screen's slider, or when the schedule's part of the day starts;
- the loudest fixed level becomes the tablet's floor (`WallVolume.floor`), so a fixed level can
  be louder than the master; the screens turn each sound down to its level themselves;
- the schedule sets the master once per period (its key is written to the state folder, so a
  restart doesn't undo a turn of the dial made since);
- after every change made anywhere (the dial, "louder", this) the levels go back to Hearth,
  which hands them to every screen with its timers poll.

Off unless the wall's volume is set up (`wall_file`). Hearth's model is src/lib/volume there.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from .hub import HubClient, HubRefused, HubUnavailable
from .log import EmberLogger
from .wall import WallVolume

#: How long one long-poll is held.
WAIT_SECONDS = 25
#: After a failure, the next try waits this long; a hub without the route, longer.
RETRY_SECONDS = 5.0
OLD_HUB_SECONDS = 600.0
#: The tablet is read this often anyway, so a change at its own buttons reaches Hearth.
READ_EVERY_SECONDS = 300.0
KINDS = ("chime", "voice", "music")


def floor_of(settings: dict[str, Any]) -> int:
    """The loudest fixed level in Hearth's settings (0 when none)."""
    fixed = settings.get("fixed") if isinstance(settings, dict) else None
    levels = [fixed.get(kind) for kind in KINDS] if isinstance(fixed, dict) else []
    return max([0] + [int(v) for v in levels if isinstance(v, (int, float)) and 0 <= v <= 100])


class VolumeKeeper:
    """Follows Hearth's volume settings on the wall tablet. See the module's notes."""

    def __init__(self, hub: HubClient, wall: WallVolume, log: EmberLogger, state_file: Path) -> None:
        self.hub = hub
        self.wall = wall
        self.log = log
        self.state_file = state_file
        self._version = 0
        self._period = ""
        self._applied = self._read_applied()
        self._done: set[str] = set()
        self._report: asyncio.Task[None] | None = None
        self._seeded = False

    @property
    def available(self) -> bool:
        return self.wall.configured

    def _read_applied(self) -> str:
        try:
            return str(json.loads(self.state_file.read_text(encoding="utf-8")).get("applied") or "")
        except (OSError, ValueError, AttributeError):
            return ""

    def _write_applied(self, key: str) -> None:
        self._applied = key
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps({"applied": key}), encoding="utf-8")
        except OSError as exc:
            self.log.warning("volume.state_not_written", why=type(exc).__name__)

    def _changed(self, master: int) -> None:
        """A WallVolume listener: report every change, whoever made it."""
        self.report_soon()

    def report_soon(self, done: str | None = None) -> None:
        """Send the levels to Hearth in the background."""
        self._report = asyncio.ensure_future(self.report(done))

    async def report(self, done: str | None = None) -> None:
        master = await self.wall.get()
        hardware = self.wall.hardware
        if master is None or hardware is None:
            return
        try:
            await self.hub.post_volume(master, hardware, done)
        except (HubUnavailable, HubRefused) as exc:
            self.log.debug("volume.report_failed", why=str(exc))

    async def apply(self, answer: dict[str, Any]) -> None:
        """Act on one answer from Hearth: the floor, the schedule's level, a level asked for."""
        settings = answer.get("settings") if isinstance(answer.get("settings"), dict) else {}
        if not self._seeded:
            # At start: the master Hearth last knew (a floor can hold the tablet above it).
            levels = answer.get("levels")
            master = levels.get("master") if isinstance(levels, dict) else None
            if isinstance(master, (int, float)):
                self.wall.seed(int(master))
            self._seeded = True
        version = answer.get("version")
        if isinstance(version, int):
            self._version = version
        floor = floor_of(settings)
        if floor != self.wall.floor:
            master = await self.wall.set_floor(floor)
            self.log.info("volume.floor", floor=floor, master=master, hardware=self.wall.hardware)
        scheduled = answer.get("scheduled")
        if isinstance(scheduled, dict) and isinstance(scheduled.get("key"), str):
            key = scheduled["key"]
            self._period = key
            level = scheduled.get("level")
            if key != self._applied and isinstance(level, (int, float)):
                result = await self.wall.set(float(level))
                if result is not None:
                    self._write_applied(key)
                    self.log.info("volume.scheduled", period=scheduled.get("period"), level=result)
        else:
            self._period = ""
        request = answer.get("request")
        if isinstance(request, dict) and isinstance(request.get("id"), str) and request["id"] not in self._done:
            level = request.get("master")
            if isinstance(level, (int, float)):
                result = await self.wall.set(float(level))
                if result is not None:
                    self._done.add(request["id"])
                    self.log.info("volume.set_from_screen", level=result)
                    await self.report(request["id"])

    async def run(self, stopping: asyncio.Event) -> None:
        """Follow Hearth until `stopping` is set."""
        if not self.available:
            return
        self.wall.listeners.append(self._changed)
        last_read = 0.0
        loop = asyncio.get_running_loop()
        try:
            while not stopping.is_set():
                try:
                    answer = await self.hub.volume_wanted(self._version, self._period, WAIT_SECONDS)
                    await self.apply(answer)
                    if loop.time() - last_read > READ_EVERY_SECONDS:
                        last_read = loop.time()
                        await self.report()
                except asyncio.CancelledError:
                    raise
                except HubRefused as exc:
                    self.log.warning("volume.refused", status=exc.status)
                    await _sleep_or_stop(stopping, OLD_HUB_SECONDS if exc.status == 404 else RETRY_SECONDS)
                except HubUnavailable as exc:
                    self.log.debug("volume.hub_unavailable", why=str(exc))
                    await _sleep_or_stop(stopping, RETRY_SECONDS)
        finally:
            if self._changed in self.wall.listeners:
                self.wall.listeners.remove(self._changed)

async def _sleep_or_stop(stopping: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stopping.wait(), seconds)
    except asyncio.TimeoutError:
        pass
