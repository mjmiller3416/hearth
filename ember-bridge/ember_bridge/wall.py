"""The wall tablet's own volume, set over the home network.

Everything the family hears comes out of the Bluetooth speaker paired to the wall tablet:
music, Penelope's voice, timers. So "the volume" is the tablet's media volume, and a web page
can't set that. The tablet's kiosk app (Fully Kiosk Browser) can: its Remote Admin answers on
the home network at `http://<tablet>:2323`. Off unless `wall_file` names the JSON file with
`tablet_ip` and `remote_admin_password` (Mitchell's `~/.config/hearth-wall/config.json`).

The password travels in the address, as Fully requires: nothing here ever logs an address or
an exception's text.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from .log import EmberLogger

#: Android's media stream.
MUSIC_STREAM = 3
#: How many steps the tablet's media volume has (Android's usual). Fully takes a percentage
#: and rounds it DOWN to a step, so a wanted level is sent half a step higher.
DEFAULT_STEPS = 15
#: "Louder" and "quieter" move this many steps.
NUDGE_STEPS = 1
#: The longest a call may take: the tablet is on the same network.
TIMEOUT_SECONDS = 4.0
#: The last level read is trusted this long.
FRESH_SECONDS = 20.0


class WallVolume:
    """Reads and sets the room's volume, as a percentage, on the tablet.

    The tablet's media volume IS the room's volume (Mitchell, 2026-12-13: "the main source of
    volume control should be the puck"): the puck's dial, "louder", Settings and the day/night
    schedule all set it, and what the tablet reads is what the family hears. The one exception
    is `boost`: while a timer rings, Hearth can ask for the tablet to be no quieter than a
    level of its own (Settings → Volume, "Timers never quieter than"); the room's level is kept
    meanwhile and put back when the ringing stops. Every screen turns its other sounds down to
    the room's level in the page while a boost holds the tablet up (src/lib/volume in Hearth).
    """

    def __init__(self, wall_file: str, log: EmberLogger, client: httpx.AsyncClient | None = None, steps: int = DEFAULT_STEPS) -> None:
        self.path = Path(wall_file).expanduser() if wall_file else None
        self.log = log
        self.steps = max(1, steps)
        self._client = client
        self._lock = asyncio.Lock()
        #: The tablet's own level as last read, and when.
        self._known: tuple[int, float] | None = None
        #: The room's level while a boost holds the tablet above it (None: no boost, the
        #: tablet's level is the room's).
        self._held: int | None = None
        #: The level a ringing timer holds the tablet at, at least (0 = none).
        self.boost = 0
        #: Called with the room's new level (0 to 100) after every change made here.
        self.listeners: list[Callable[[int], None]] = []

    @property
    def configured(self) -> bool:
        return self.path is not None and self.path.is_file()

    def _settings(self) -> tuple[str, str] | None:
        if self.path is None:
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            host, password = str(data["tablet_ip"]).strip(), str(data["remote_admin_password"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return (host, password) if host and password else None

    async def _call(self, command: str, **values: str) -> dict[str, Any] | None:
        settings = self._settings()
        if settings is None:
            return None
        host, password = settings
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
        try:
            response = await self._client.get(
                f"http://{host}:2323/", params={"cmd": command, "password": password, "type": "json", **values}
            )
            body = response.json()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # unreachable, asleep, not JSON. Never the text: it holds the address.
            self.log.warning("wall.unreachable", command=command, why=type(exc).__name__)
            return None
        return body if isinstance(body, dict) else None

    async def fetch(self, command: str, **values: str) -> bytes | None:
        """A Remote Admin command whose answer is not JSON (`getCamshot`: a JPEG). None when it failed.

        An answer that is JSON is Fully saying no (motion detection off, a wrong password), so
        it is treated as a failure too.
        """
        settings = self._settings()
        if settings is None:
            return None
        host, password = settings
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
        try:
            response = await self._client.get(f"http://{host}:2323/", params={"cmd": command, "password": password, **values})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never the text: it holds the address
            self.log.warning("wall.unreachable", command=command, why=type(exc).__name__)
            return None
        body = response.content
        if response.status_code != 200 or not body or body.lstrip()[:1] in (b"{", b"<"):
            self.log.warning("wall.refused", command=command, status=response.status_code)
            return None
        return body

    async def set_switch(self, key: str, on: bool) -> bool:
        """Turn one of Fully's on/off settings on or off. True when Fully said OK."""
        answer = await self._call("setBooleanSetting", key=key, value="true" if on else "false")
        return answer is not None and str(answer.get("status", "")).upper() == "OK"

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def _round(self, percent: float) -> int:
        """`percent` moved to the nearest step the tablet has."""
        step = max(0, min(self.steps, int(percent * self.steps / 100 + 0.5)))
        return int(step * 100 / self.steps)

    async def _read(self) -> int | None:
        info = await self._call("deviceInfo")
        for entry in (info or {}).get("audioVolumes") or []:
            if isinstance(entry, dict) and str(MUSIC_STREAM) in entry:
                try:
                    level = int(entry[str(MUSIC_STREAM)])
                except (TypeError, ValueError):
                    return None
                self._known = (level, time.monotonic())
                return level
        return None

    @property
    def hardware(self) -> int | None:
        """The tablet's own level as last read (None before the first read)."""
        return self._known[0] if self._known else None

    def _room(self, hardware: int) -> int:
        """The room's level, given the tablet's level just read."""
        return hardware if self._held is None else self._held

    async def get(self, fresh: bool = False) -> int | None:
        """The room's level now (0 to 100), or None when the tablet can't be asked."""
        known = self._known
        if not fresh and known is not None and time.monotonic() - known[1] < FRESH_SECONDS:
            return self._room(known[0])
        async with self._lock:
            hardware = await self._read()
            return None if hardware is None else self._room(hardware)

    async def _set_hardware(self, percent: float) -> int | None:
        """Set the tablet's own level; the level it has afterwards, or None."""
        wanted = self._round(percent)
        # Half a step over, so Fully's rounding down lands on the step that was meant.
        send = 0 if wanted <= 0 else min(100, wanted + max(1, 50 // self.steps))
        answer = await self._call("setAudioVolume", level=str(send), stream=str(MUSIC_STREAM))
        if answer is None or str(answer.get("status", "")).upper() != "OK":
            return None
        return await self._read()

    def _tell(self, level: int) -> None:
        for listener in list(self.listeners):
            try:
                listener(level)
            except Exception:  # a listener's trouble is not the caller's
                pass

    async def _set(self, percent: float) -> int | None:
        room = self._round(percent)
        if self.boost <= 0:
            hardware = await self._set_hardware(room)
            if hardware is None:
                return None
            room = hardware  # what the tablet really took
        else:
            # A timer is ringing: the tablet stays up; the room's level is kept for afterwards.
            if await self._set_hardware(max(room, self.boost)) is None:
                return None
            self._held = room
        self._tell(room)
        return room

    async def set_boost(self, level: int) -> int | None:
        """Hold the tablet at `level` at least (a timer is ringing), or let it go (`level` 0:
        the room's level comes back). Returns the room's level, or None when the tablet can't
        be asked."""
        async with self._lock:
            level = max(0, min(100, int(level)))
            if level == self.boost:
                hardware = self.hardware if self._known else await self._read()
                return None if hardware is None else self._room(hardware)
            if level > 0:
                hardware = await self._read() if self._held is None else self.hardware
                if hardware is None:
                    return None
                room = self._room(hardware)
                self.boost = level
                self._held = room
                if self._round(max(room, level)) != hardware:
                    await self._set_hardware(max(room, level))
                return room
            room = self._held
            if room is None:
                self.boost = 0
                return await self._read()
            # The room's level goes back first, and only then is the boost over: a tablet that
            # didn't answer just now stays "held up" and is asked again, instead of being left
            # at the timer's level with the room's own level forgotten.
            if await self._set_hardware(room) is None:
                return None
            self.boost = 0
            self._held = None
            return room

    async def set(self, percent: float) -> int | None:
        """Set the room's level. Returns it afterwards, or None when it failed."""
        async with self._lock:
            return await self._set(max(0.0, min(100.0, float(percent))))

    async def nudge(self, direction: int) -> int | None:
        """One step louder (`direction` > 0) or quieter. Returns the new level, or None."""
        async with self._lock:
            hardware = await self._read()
            if hardware is None:
                return None
            now = self._room(hardware)
            step = 100 / self.steps * NUDGE_STEPS
            return await self._set(max(0.0, min(100.0, now + (step if direction > 0 else -step))))
