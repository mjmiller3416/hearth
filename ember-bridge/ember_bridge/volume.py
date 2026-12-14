"""The room's volume, as Hearth's Settings → Volume describes it (2026-12-13).

The tablet's media volume is the room's one level (`WallVolume`, Fully Kiosk's Remote Admin on
the home network), and the puck's dial is its main control. Hearth keeps what Settings adds: a
day and a night level with their start times, and "Timers never quieter than" a level. Hearth
can't reach the tablet; this does:

- it long-polls `GET /api/ember/bridge/volume`, which answers when the settings change, when a
  level is asked for on a screen's slider, when the schedule's part of the day starts, or when
  a timer starts or stops ringing;
- the schedule sets the room's level once per period (its key is written to the state folder,
  so a restart doesn't undo a turn of the dial made since);
- while a timer rings, Hearth sends `alarm` (its level) and the tablet is held at least that
  loud (`WallVolume.set_boost`); the room's level comes back when it stops. The level held is
  written down too, so a restart in the middle of a ring doesn't leave the room loud;
- after every change made anywhere (the dial, "louder", this) the levels go back to Hearth,
  which hands them to every screen with its timers poll.

Off unless the wall's volume is set up (`wall_file`). Hearth's model is src/lib/volume there.
(Until 2026-12-13 evening, "fixed levels" for music and voice held the tablet up permanently;
the dial then moved only a pretend level and music didn't follow it. Gone.)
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


def alarm_of(answer: dict[str, Any]) -> int:
    """The level a ringing timer wants the tablet held at (0: nothing is ringing)."""
    level = answer.get("alarm")
    return int(level) if isinstance(level, (int, float)) and 0 < level <= 100 else 0


class VolumeKeeper:
    """Follows Hearth's volume settings on the wall tablet. See the module's notes."""

    def __init__(self, hub: HubClient, wall: WallVolume, log: EmberLogger, state_file: Path) -> None:
        self.hub = hub
        self.wall = wall
        self.log = log
        self.state_file = state_file
        self._version = 0
        self._period = ""
        state = self._read_state()
        self._applied = str(state.get("applied") or "")
        held = state.get("held")
        #: The room's level written down while a ring held the tablet up (a restart puts it back).
        self._held: int | None = int(held) if isinstance(held, (int, float)) and 0 <= held <= 100 else None
        self._done: set[str] = set()
        self._report: asyncio.Task[None] | None = None
        #: The tablet didn't answer for a ring just now: the loop waits a moment before it
        #: asks Hearth again (which would answer at once, the ring still being unsettled).
        self._retry = False

    @property
    def available(self) -> bool:
        return self.wall.configured

    def _read_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_state(self) -> None:
        state: dict[str, Any] = {"applied": self._applied}
        if self._held is not None:
            state["held"] = self._held
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(state), encoding="utf-8")
        except OSError as exc:
            self.log.warning("volume.state_not_written", why=type(exc).__name__)

    def _changed(self, level: int) -> None:
        """A WallVolume listener: report every change, whoever made it."""
        if self._held is not None and self.wall.boost > 0 and level != self._held:
            # The dial was turned while a timer rings: that is the level a restart puts back.
            self._held = level
            self._write_state()
        self.report_soon()

    def report_soon(self, done: str | None = None) -> None:
        """Send the levels to Hearth in the background."""
        self._report = asyncio.ensure_future(self.report(done))

    async def report(self, done: str | None = None) -> None:
        level = await self.wall.get()
        hardware = self.wall.hardware
        if level is None or hardware is None:
            return
        try:
            await self.hub.post_volume(level, hardware, done)
        except (HubUnavailable, HubRefused) as exc:
            self.log.debug("volume.report_failed", why=str(exc))

    async def _ring(self, alarm: int) -> bool:
        """Hold the tablet up for a ringing timer, or let it go. False when the tablet couldn't
        be asked: nothing is forgotten, and the next answer from Hearth tries again."""
        if self._held is not None and self.wall.boost == 0:
            # The bridge stopped while a ring held the tablet up: the room's level first.
            if await self.wall.set(self._held) is None:
                return False
            self.log.info("volume.restored", level=self._held)
            self._held = None
            self._write_state()
        if alarm == self.wall.boost:
            return True
        room = await self.wall.set_boost(alarm)
        if room is None:
            return False
        self._held = room if alarm > 0 else None
        self._write_state()
        self.log.info("volume.ringing" if alarm else "volume.ring_over", alarm=alarm, level=room, hardware=self.wall.hardware)
        self.report_soon()
        return True

    async def apply(self, answer: dict[str, Any]) -> None:
        """Act on one answer from Hearth."""
        version = answer.get("version")
        if isinstance(version, int):
            self._version = version
        if not await self._ring(alarm_of(answer)):
            self._retry = True
        scheduled = answer.get("scheduled")
        if isinstance(scheduled, dict) and isinstance(scheduled.get("key"), str):
            key = scheduled["key"]
            self._period = key
            level = scheduled.get("level")
            if key != self._applied and isinstance(level, (int, float)):
                result = await self.wall.set(float(level))
                if result is not None:
                    self._applied = key
                    self._write_state()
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
                    answer = await self.hub.volume_wanted(self._version, self._period, self.wall.boost, WAIT_SECONDS)
                    await self.apply(answer)
                    if self._retry:
                        # Hearth answers at once while a ring is unsettled; without this pause
                        # an unreachable tablet made a tight loop of requests for the whole ring.
                        self._retry = False
                        await _sleep_or_stop(stopping, RETRY_SECONDS)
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
                except Exception as exc:  # never let the room's volume die quietly again
                    self.log.warning("volume.failed", why=type(exc).__name__)
                    await _sleep_or_stop(stopping, RETRY_SECONDS)
        finally:
            if self._changed in self.wall.listeners:
                self.wall.listeners.remove(self._changed)


async def _sleep_or_stop(stopping: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stopping.wait(), seconds)
    except asyncio.TimeoutError:
        pass
