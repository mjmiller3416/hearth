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
    """Reads and sets the room's MASTER volume, as a percentage, on the tablet.

    The master is the level the family sets (the puck's dial, "louder", Settings, the day/night
    schedule). The tablet itself is set to the louder of the master and `floor`, the loudest
    fixed level in Hearth's volume settings (Settings → Volume): a sound with a fixed level
    louder than the master is then possible, and every screen turns each sound down to its own
    level in the page (src/lib/volume in Hearth). With no fixed level (`floor` 0, the default)
    the master IS the tablet's volume, as before.
    """

    def __init__(self, wall_file: str, log: EmberLogger, client: httpx.AsyncClient | None = None, steps: int = DEFAULT_STEPS) -> None:
        self.path = Path(wall_file).expanduser() if wall_file else None
        self.log = log
        self.steps = max(1, steps)
        self._client = client
        self._lock = asyncio.Lock()
        #: The tablet's own level as last read, and when.
        self._known: tuple[int, float] | None = None
        #: The master level, once known; with no floor it is the tablet's level.
        self._master: int | None = None
        #: The tablet level last set here (a different reading means someone else changed it).
        self._hardware_set: int | None = None
        #: The tablet never goes below this (the loudest fixed level; 0 = none).
        self.floor = 0
        #: Called with the new MASTER level (0 to 100) after every change made here.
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

    def _master_from(self, hardware: int) -> int:
        """The master, given the tablet's level just read."""
        if self.floor <= 0 or self._master is None:
            self._master = hardware
        elif self._hardware_set is not None and hardware != self._hardware_set:
            # Changed at the tablet or the speaker: that is the level the room wants now.
            self._master = hardware
        return self._master

    def seed(self, master: int) -> None:
        """The master as Hearth last knew it, at start (the tablet alone can't tell it when a floor holds it up)."""
        if self._master is None:
            self._master = max(0, min(100, int(master)))

    async def get(self, fresh: bool = False) -> int | None:
        """The master level now (0 to 100), or None when the tablet can't be asked."""
        known = self._known
        if not fresh and known is not None and time.monotonic() - known[1] < FRESH_SECONDS:
            return self._master_from(known[0])
        async with self._lock:
            hardware = await self._read()
            return None if hardware is None else self._master_from(hardware)

    async def _set_hardware(self, percent: float) -> int | None:
        """Set the tablet's own level; the level it has afterwards, or None."""
        wanted = self._round(percent)
        # Half a step over, so Fully's rounding down lands on the step that was meant.
        send = 0 if wanted <= 0 else min(100, wanted + max(1, 50 // self.steps))
        answer = await self._call("setAudioVolume", level=str(send), stream=str(MUSIC_STREAM))
        if answer is None or str(answer.get("status", "")).upper() != "OK":
            return None
        level = await self._read()
        if level is not None:
            self._hardware_set = level
        return level

    async def _set(self, percent: float) -> int | None:
        master = self._round(percent)
        hardware = await self._set_hardware(max(master, self.floor))
        if hardware is None:
            return None
        self._master = hardware if self.floor <= 0 else master
        for listener in list(self.listeners):
            try:
                listener(self._master)
            except Exception:  # a listener's trouble is not the caller's
                pass
        return self._master

    async def set_floor(self, floor: int) -> int | None:
        """A new floor (Hearth's fixed levels changed): the tablet moves to the louder of the
        master and it. Returns the master, or None when the tablet can't be asked."""
        async with self._lock:
            hardware = self.hardware if self._known else await self._read()
            if hardware is None:
                return None
            new = max(0, min(100, int(floor)))
            # The master is read with a floor in force (old or new), so a seeded or held master stands.
            self.floor = max(self.floor, new)
            master = self._master_from(hardware)
            self.floor = new
            if self._round(max(master, self.floor)) != hardware:
                return await self._set(master)
            return master

    async def set(self, percent: float) -> int | None:
        """Set the level. Returns the level the tablet has afterwards, or None when it failed."""
        async with self._lock:
            return await self._set(max(0.0, min(100.0, float(percent))))

    async def nudge(self, direction: int) -> int | None:
        """One step louder (`direction` > 0) or quieter. Returns the new level, or None."""
        async with self._lock:
            hardware = await self._read()
            if hardware is None:
                return None
            now = self._master_from(hardware)
            step = 100 / self.steps * NUDGE_STEPS
            return await self._set(max(0.0, min(100.0, now + (step if direction > 0 else -step))))
