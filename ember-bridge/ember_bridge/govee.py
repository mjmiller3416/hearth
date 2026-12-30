"""The home's Govee lights, through Govee's developer API.

Checked against Govee's own reference on 2026-12-08 (developer.govee.com):

* Base URL `https://openapi.api.govee.com`, header `Govee-API-Key: <key>`.
* `GET  /router/api/v1/user/devices`: every device with `sku`, `device` (its id),
  `deviceName`, `type` (`devices.types.light` for a light) and `capabilities`.
  https://developer.govee.com/reference/get-you-devices
* `POST /router/api/v1/device/state` `{requestId, payload: {sku, device}}`: current values,
  each as `{type, instance, state: {value}}`, including `online`.
  https://developer.govee.com/reference/get-devices-status
* `POST /router/api/v1/device/control`
  `{requestId, payload: {sku, device, capability: {type, instance, value}}}`:
  `on_off`/`powerSwitch` 1 or 0, `range`/`brightness` 1 to 100,
  `color_setting`/`colorRgb` 0 to 16777215 (red*65536 + green*256 + blue),
  `color_setting`/`colorTemperatureK` in the device's own range (2000 to 9000 in the examples).
  https://developer.govee.com/reference/control-you-devices
* Limits: devices 30 a minute per account; control 12 a second per account (burst 80) and
  2 a second per device (burst 6); state 30 a minute per device. Past them: HTTP 429.

The API gives no rooms or groups, only each light's name from the Govee Home app. So "the
kitchen lights" works by name: every light whose name contains the word. A light whose name
doesn't say its room gets one from `LIGHT_ROOMS`.

A smart plug (`devices.types.socket`: only `powerSwitch`) counts as a light when its name says
it is one ("Christmas Lights"). Checked against the household's H5083 plug on 2026-12-13.

Getting a key: Govee Home app, Profile, Settings, Apply for API Key. Making a new key
switches the old one off (Govee's policy since 2026-05-15).
https://developer.govee.com/reference/apply-you-govee-api-key
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from .log import EmberLogger

BASE_URL = "https://openapi.api.govee.com"
DEVICES_PATH = "/router/api/v1/user/devices"
STATE_PATH = "/router/api/v1/device/state"
CONTROL_PATH = "/router/api/v1/device/control"

LIGHT_TYPE = "devices.types.light"
#: A smart plug. It is a light when its name says so (`names_a_light`): it switches on and off only.
SOCKET_TYPE = "devices.types.socket"
CAP_ON_OFF = "devices.capabilities.on_off"
CAP_RANGE = "devices.capabilities.range"
CAP_COLOR = "devices.capabilities.color_setting"
CAP_ONLINE = "devices.capabilities.online"

#: How long the list of lights is trusted before it is fetched again.
DEVICES_TTL_SECONDS = 600.0
#: How long one light's state is trusted (the API allows 30 reads a minute per device).
STATE_TTL_SECONDS = 15.0
#: Lights changed at once.
MAX_PARALLEL = 5

#: What every light tool answers while there is no key in the bridge's settings.
NOT_SET_UP = (
    "The lights aren't set up yet. To set them up, a grown-up needs a Govee API key: in the "
    "Govee Home app go to Profile, then Settings, then Apply for API Key. Govee emails the key. "
    "Put it in the Ember bridge's config file as govee_api_key and restart the bridge."
)

#: Color names a person might say, as (red, green, blue).
COLORS: dict[str, tuple[int, int, int]] = {
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 220, 0),
    "orange": (255, 120, 0),
    "purple": (150, 0, 255),
    "violet": (140, 60, 255),
    "pink": (255, 80, 170),
    "magenta": (255, 0, 255),
    "cyan": (0, 255, 255),
    "teal": (0, 160, 150),
    "turquoise": (30, 210, 190),
    "aqua": (0, 255, 255),
    "lime": (130, 255, 0),
    "gold": (255, 190, 0),
    "amber": (255, 150, 0),
    "peach": (255, 170, 120),
    "lavender": (180, 140, 255),
    "indigo": (75, 0, 200),
    "white": (255, 255, 255),
}

#: Names for shades of white, in Kelvin.
TEMPERATURES: dict[str, int] = {
    "candle": 2000,
    "warm": 2700,
    "warm white": 2700,
    "soft white": 3000,
    "neutral": 4000,
    "neutral white": 4000,
    "cool": 5000,
    "cool white": 5000,
    "daylight": 6500,
    "bright white": 6500,
}

#: The wall's light modes as they are until the family changes them on the Lights page, as
#: (brightness in percent, Kelvin, whether lights on a plug come on too or stay as they are).
#: What the family set comes from Hearth (`HubClient.light_modes`); these are for when it can't
#: be asked. Keep them in step with USUAL_MODES in src/lib/govee/types.ts.
MODES: dict[str, tuple[int, int, bool]] = {
    "work": (100, 5000, False),
    "relax": (35, 2700, True),
    "bedtime": (30, 2700, False),
}


#: Words that say what a thing is, not which one or where ("kitchen lights" -> "kitchen").
_LIGHT_WORDS = frozenset({"light", "lights", "lamp", "lamps"})
#: Left out when a request's words are matched against names and rooms. "Tree": the Christmas
#: lights are on one, and "the Christmas tree" is what people call them.
_NOT_A_NAME = _LIGHT_WORDS | {"the", "tree"}

#: The room of a light whose name doesn't say it, by its name in lower case. The Lights page
#: groups by the same rooms: keep this in step with LIGHT_ROOMS in src/lib/govee/types.ts.
LIGHT_ROOMS: dict[str, str] = {"christmas lights": "Living room"}


class GoveeError(Exception):
    """Something to tell the person in plain words (the message is fit to be read out)."""


@dataclass(frozen=True)
class GoveeRequest:
    """One HTTP request to Govee, built but not sent (so tests can check it exactly)."""

    method: str
    url: str
    headers: dict[str, str]
    json: dict[str, Any] | None = None


def _headers(api_key: str) -> dict[str, str]:
    return {"Govee-API-Key": api_key, "Content-Type": "application/json"}


def devices_request(api_key: str) -> GoveeRequest:
    """List the account's devices."""
    return GoveeRequest("GET", BASE_URL + DEVICES_PATH, _headers(api_key))


def state_request(api_key: str, sku: str, device: str, request_id: str | None = None) -> GoveeRequest:
    """Read one device's current state."""
    body = {"requestId": request_id or str(uuid.uuid4()), "payload": {"sku": sku, "device": device}}
    return GoveeRequest("POST", BASE_URL + STATE_PATH, _headers(api_key), body)


def control_request(
    api_key: str, sku: str, device: str, capability: str, instance: str, value: Any, request_id: str | None = None
) -> GoveeRequest:
    """Change one thing on one device."""
    body = {
        "requestId": request_id or str(uuid.uuid4()),
        "payload": {
            "sku": sku,
            "device": device,
            "capability": {"type": capability, "instance": instance, "value": value},
        },
    }
    return GoveeRequest("POST", BASE_URL + CONTROL_PATH, _headers(api_key), body)


def rgb_to_int(red: int, green: int, blue: int) -> int:
    """Govee's color number: red*65536 + green*256 + blue, each 0 to 255."""
    for part in (red, green, blue):
        if not isinstance(part, int) or isinstance(part, bool) or not 0 <= part <= 255:
            raise GoveeError("Each of red, green and blue must be a whole number from 0 to 255.")
    return (red << 16) | (green << 8) | blue


def int_to_rgb(value: int) -> tuple[int, int, int]:
    """The other way round."""
    return ((value >> 16) & 255, (value >> 8) & 255, value & 255)


def parse_color(color: Any = None, rgb: Any = None) -> tuple[int, int, int]:
    """A color from a name ("teal"), a hex code ("#ff8800") or three numbers."""
    if rgb is not None:
        if not isinstance(rgb, (list, tuple)) or len(rgb) != 3:
            raise GoveeError("Give rgb as three numbers: red, green, blue.")
        red, green, blue = rgb
        rgb_to_int(red, green, blue)
        return red, green, blue
    if not isinstance(color, str) or not color.strip():
        raise GoveeError("Say which color.")
    name = re.sub(r"\s+", " ", color.strip().lower())
    hex_code = re.fullmatch(r"#?([0-9a-f]{6})", name)
    if hex_code:
        return int_to_rgb(int(hex_code.group(1), 16))
    for candidate in (name, name.removeprefix("light ").removeprefix("dark ").removeprefix("bright ")):
        if candidate in COLORS:
            return COLORS[candidate]
    raise GoveeError(f"I don't know the color {color.strip()}. Try one of: {', '.join(sorted(COLORS))}.")


def parse_kelvin(kelvin: Any = None, preset: Any = None) -> int:
    """A color temperature in Kelvin from a number or a name ("warm white")."""
    if kelvin is not None:
        if isinstance(kelvin, bool) or not isinstance(kelvin, (int, float)):
            raise GoveeError("Give the color temperature in Kelvin as a number, such as 2700.")
        return int(kelvin)
    if isinstance(preset, str) and preset.strip():
        name = re.sub(r"\s+", " ", preset.strip().lower())
        if name in TEMPERATURES:
            return TEMPERATURES[name]
        raise GoveeError(f"I don't know the white called {preset.strip()}. Try warm, neutral, cool or daylight.")
    raise GoveeError("Say how warm or cool: a name like warm or daylight, or a number in Kelvin.")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def names_a_light(name: str) -> bool:
    """True when a plug's name says lights are on it ("Christmas Lights", "Desk Lamp")."""
    return any(word in _LIGHT_WORDS for word in _words(name))


def room_of(name: str) -> str:
    """The room a light is in: `LIGHT_ROOMS` when its name is there, else its name without a
    number or the word "light" at the end ("Master Bedroom 2" -> "Master Bedroom",
    "Living room light" -> "Living room"). The same rule as `roomOf` on the Lights page."""
    name = re.sub(r"\s+", " ", name.strip())
    known = LIGHT_ROOMS.get(name.lower())
    if known:
        return known
    room = re.sub(r"[\s#-]*\d+$", "", name).strip() or name
    plain = re.sub(r"\s+(?:lights?|lamps?)$", "", room, flags=re.IGNORECASE).strip()
    return plain or room


@dataclass
class Light:
    """One Govee light as the device list describes it."""

    name: str
    sku: str
    device: str
    #: capability instance -> its `parameters` (ranges and options).
    capabilities: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def room(self) -> str:
        """The room it is in (`room_of`)."""
        return room_of(self.name)

    def can(self, instance: str) -> bool:
        """True when the light has this control (powerSwitch, brightness, colorRgb, colorTemperatureK)."""
        return instance in self.capabilities

    @property
    def only_switches(self) -> bool:
        """True for lights on a plug: on and off, no brightness or color."""
        return not any(self.can(one) for one in ("brightness", "colorRgb", "colorTemperatureK"))

    def limits(self, instance: str, low: int, high: int) -> tuple[int, int]:
        """The range the light accepts for a control, or the given one when it doesn't say."""
        box = self.capabilities.get(instance, {}).get("range")
        if isinstance(box, dict) and isinstance(box.get("min"), int) and isinstance(box.get("max"), int):
            return box["min"], box["max"]
        return low, high


def lights_from(devices: Any) -> list[Light]:
    """The lights in a device list (Govee's `data` array): the lights, and the plugs named as
    lights. Other kinds of device are left out."""
    lights: list[Light] = []
    for item in devices if isinstance(devices, list) else []:
        if not isinstance(item, dict) or not item.get("sku") or not item.get("device"):
            continue
        capabilities: dict[str, dict[str, Any]] = {}
        for cap in item.get("capabilities") or []:
            if isinstance(cap, dict) and isinstance(cap.get("instance"), str):
                parameters = cap.get("parameters")
                capabilities[cap["instance"]] = parameters if isinstance(parameters, dict) else {}
        kind = item.get("type")
        name = item.get("deviceName")
        name = name.strip() if isinstance(name, str) and name.strip() else str(item["sku"])
        is_light = (
            kind == LIGHT_TYPE
            # A device with no type is taken for a light when it has a light's controls.
            or (kind is None and ("brightness" in capabilities or "colorRgb" in capabilities))
            # A plug is a light when its name says so; any other plug is left alone, so "all
            # the lights off" never switches off whatever else is plugged in around the house.
            or (kind == SOCKET_TYPE and names_a_light(name))
        )
        if not is_light or "powerSwitch" not in capabilities:
            continue
        lights.append(
            Light(
                name=name,
                sku=str(item["sku"]),
                device=str(item["device"]),
                capabilities=capabilities,
            )
        )
    return lights


def pick_lights(lights: list[Light], wanted: Any) -> list[Light]:
    """The lights a request names: "all", or names. A light's exact name picks that one light
    ("living room light"); otherwise every light whose name or room has the words ("the living
    room lights": the light named for the room and the Christmas lights that are in it)."""
    if isinstance(wanted, str):
        wanted = [wanted]
    if not isinstance(wanted, list) or not wanted or not all(isinstance(w, str) and w.strip() for w in wanted):
        raise GoveeError('Say which lights: their names, or "all".')
    if not lights:
        raise GoveeError("There are no Govee lights on this account yet.")
    if any(w.strip().lower() in ("all", "everything", "every light", "all lights", "all the lights") for w in wanted):
        return list(lights)
    chosen: list[Light] = []
    for want in wanted:
        target = [w for w in _words(want) if w != "the"]
        exact = [light for light in lights if [w for w in _words(light.name) if w != "the"] == target]
        # "kitchen lights" -> every light whose name, or whose room, has the word "kitchen".
        asked = [w for w in _words(want) if w not in _NOT_A_NAME]
        if not exact and not asked:
            # Only a light word ("lights", "the lamp"): which ones was never said. Until
            # 2026-12-13 the bare word was then looked for in the names, and "lights" switched
            # the one light that has the word in its name (the Christmas lights) and no other.
            names = ", ".join(light.name for light in lights)
            raise GoveeError(f'Say which lights: their names, or "all". The lights are: {names}.')
        partial = [
            light
            for light in lights
            if all(word in _words(light.name) for word in asked) or all(word in _words(light.room) for word in asked)
        ]
        found = exact or partial
        if not found:
            names = ", ".join(light.name for light in lights)
            raise GoveeError(f"There is no light called {want.strip()}. The lights are: {names}.")
        for light in found:
            if light not in chosen:
                chosen.append(light)
    return chosen


def mode_setting(mode: str, setup: Any, light: Light) -> dict[str, Any]:
    """What a mode does to one light: `power` (on, off or leave), `brightness`, and `kelvin` or `rgb`.

    The same choice as `settingFor` in src/lib/govee/types.ts: the light's own setting, else
    `plugs` for one that only switches, else `everywhere`. Hearth checks a setup before it
    keeps it; one that still isn't whole falls back on the usual levels."""
    brightness, kelvin, plugs_on = MODES[mode]
    usual = {
        "power": ("on" if plugs_on else "leave") if light.only_switches else "on",
        "brightness": brightness,
        "kelvin": kelvin,
        "rgb": None,
    }
    if not isinstance(setup, dict):
        return usual
    own = setup.get("lights")
    setting = own.get(light.device) if isinstance(own, dict) else None
    if setting is None:
        setting = setup.get("everywhere")
        if isinstance(setting, dict) and light.only_switches:
            setting = {**setting, "power": setup.get("plugs")}
    whole = isinstance(setting, dict) and setting.get("power") in ("on", "off", "leave") and isinstance(setting.get("brightness"), int)
    return setting if whole else usual


class _Bucket:
    """A token bucket: `rate` a second, at most `burst` saved up."""

    def __init__(self, rate: float, burst: float, clock: Callable[[], float]) -> None:
        self.rate = rate
        self.burst = burst
        self.clock = clock
        self.tokens = burst
        self.stamp = clock()

    def delay(self) -> float:
        """Take one token; returns how long to wait before using it."""
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + (now - self.stamp) * self.rate)
        self.stamp = now
        self.tokens -= 1.0
        return 0.0 if self.tokens >= 0 else -self.tokens / self.rate


class GoveeClient:
    """Lists, reads and changes the lights, with a cached device list and Govee's rate limits kept."""

    def __init__(
        self,
        api_key: str,
        log: EmberLogger,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.log = log
        self.clock = clock
        self.sleep = sleep
        self._client = client
        self._owns_client = client is None
        self._lights: list[Light] | None = None
        self._lights_at = 0.0
        self._states: dict[str, tuple[float, dict[str, Any]]] = {}
        self._gate = asyncio.Semaphore(MAX_PARALLEL)
        # Kept under Govee's published limits on purpose.
        self._account_control = _Bucket(rate=10.0, burst=20.0, clock=clock)
        self._account_devices = _Bucket(rate=20.0 / 60.0, burst=5.0, clock=clock)
        self._device_control: dict[str, _Bucket] = {}
        self._device_state: dict[str, _Bucket] = {}

    @property
    def configured(self) -> bool:
        """True when a key is set."""
        return bool(self.api_key)

    async def aclose(self) -> None:
        """Close the connections this client opened."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0))
        return self._client

    async def _send(self, request: GoveeRequest, bucket: _Bucket | None = None) -> dict[str, Any]:
        """Send one request, waiting for a rate-limit slot first. One more try after a 429."""
        for attempt in (1, 2):
            if bucket is not None:
                wait = bucket.delay()
                if wait > 0:
                    await self.sleep(wait)
            try:
                response = await self._http().request(
                    request.method, request.url, headers=request.headers, json=request.json
                )
            except httpx.HTTPError as exc:
                self.log.warning("govee.unreachable", why=type(exc).__name__)
                raise GoveeError("I couldn't reach Govee just now.") from exc
            if response.status_code == 429:
                self.log.warning("govee.rate_limited", attempt=attempt)
                if attempt == 1:
                    try:
                        pause = float(response.headers.get("Retry-After", "1"))
                    except ValueError:
                        pause = 1.0
                    await self.sleep(min(max(pause, 0.5), 3.0))
                    continue
                raise GoveeError("Govee says the lights were changed too often. Try again in a minute.")
            if response.status_code == 401:
                raise GoveeError("Govee refused the API key. A grown-up needs to check govee_api_key in Ember's config.")
            try:
                body = response.json()
            except ValueError:
                body = None
            code = body.get("code") if isinstance(body, dict) else None
            if response.status_code != 200 or (isinstance(code, int) and code != 200):
                detail = (body.get("msg") or body.get("message")) if isinstance(body, dict) else None
                self.log.warning("govee.refused", status=response.status_code, code=code)
                raise GoveeError(f"Govee refused that{': ' + str(detail)[:120] if detail else ''}.")
            return body if isinstance(body, dict) else {}
        raise GoveeError("Govee says the lights were changed too often. Try again in a minute.")

    def _require_key(self) -> None:
        if not self.configured:
            raise GoveeError(NOT_SET_UP)

    async def lights(self, refresh: bool = False) -> list[Light]:
        """The account's lights (cached for ten minutes)."""
        self._require_key()
        fresh = self._lights is not None and self.clock() - self._lights_at < DEVICES_TTL_SECONDS
        if fresh and not refresh:
            return list(self._lights or [])
        body = await self._send(devices_request(self.api_key), self._account_devices)
        self._lights = lights_from(body.get("data"))
        self._lights_at = self.clock()
        self.log.info("govee.lights", count=len(self._lights))
        return list(self._lights)

    def known(self) -> list[Light]:
        """The lights as last fetched, without asking Govee (empty before the first time)."""
        return list(self._lights or [])

    async def state(self, light: Light) -> dict[str, Any]:
        """One light's current values: `online`, `on`, `brightness`, `rgb`, `kelvin` (those it reports)."""
        self._require_key()
        cached = self._states.get(light.device)
        if cached and self.clock() - cached[0] < STATE_TTL_SECONDS:
            return dict(cached[1])
        bucket = self._device_state.setdefault(light.device, _Bucket(rate=20.0 / 60.0, burst=5.0, clock=self.clock))
        async with self._gate:
            body = await self._send(state_request(self.api_key, light.sku, light.device), bucket)
        state: dict[str, Any] = {}
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
        for cap in payload.get("capabilities") or []:
            if not isinstance(cap, dict) or not isinstance(cap.get("state"), dict):
                continue
            value = cap["state"].get("value")
            instance = cap.get("instance")
            if value == "" or value is None:
                continue  # Govee: an empty value means this control can't be read back
            if instance == "online":
                state["online"] = bool(value)
            elif instance == "powerSwitch":
                state["on"] = value == 1
            elif instance == "brightness" and isinstance(value, (int, float)):
                state["brightness"] = int(value)
            elif instance == "colorRgb" and isinstance(value, int):
                state["rgb"] = list(int_to_rgb(value))
            elif instance == "colorTemperatureK" and isinstance(value, (int, float)) and value:
                state["kelvin"] = int(value)
        self._states[light.device] = (self.clock(), state)
        return dict(state)

    async def control(self, light: Light, capability: str, instance: str, value: Any) -> None:
        """Change one thing on one light."""
        self._require_key()
        if not light.can(instance):
            raise GoveeError(f"{light.name} can't do that.")
        device_bucket = self._device_control.setdefault(light.device, _Bucket(rate=1.5, burst=4.0, clock=self.clock))
        async with self._gate:
            wait = device_bucket.delay()
            if wait > 0:
                await self.sleep(wait)
            await self._send(
                control_request(self.api_key, light.sku, light.device, capability, instance, value),
                self._account_control,
            )
        self._states.pop(light.device, None)

    # ------------------------------------------------------------------ what the tools do

    async def describe(self) -> list[dict[str, Any]]:
        """Every light with its name, its room, whether it is on, and what it can do (nothing
        listed: it only switches on and off)."""

        async def one(light: Light) -> dict[str, Any]:
            entry: dict[str, Any] = {"name": light.name, "room": light.room, "model": light.sku}
            try:
                entry.update(await self.state(light))
            except GoveeError as exc:
                entry["state_unknown"] = str(exc)
            entry["can"] = [
                label
                for instance, label in (
                    ("brightness", "brightness"),
                    ("colorRgb", "color"),
                    ("colorTemperatureK", "color temperature"),
                )
                if light.can(instance)
            ]
            return entry

        return list(await asyncio.gather(*(one(light) for light in await self.lights())))

    async def apply(self, wanted: Any, capability: str, instance: str, value_for: Callable[[Light], Any]) -> dict[str, Any]:
        """Make one change on every light the request names. Reports which changed and which didn't.

        A plug that only switches (the Christmas lights') is left out of a room's brightness or
        color and named under `without`: nobody expects it to dim, and calling it a failure had
        her say so every time. Asked for alone it still fails, and so does any real lamp that
        can't do what was asked."""
        lights = pick_lights(await self.lights(), wanted)
        able = [light for light in lights if light.can(instance) or not light.only_switches]
        without = [light.name for light in lights if light not in able] if able else []
        lights = able or lights

        async def one(light: Light) -> tuple[str, str | None]:
            try:
                await self.control(light, capability, instance, value_for(light))
                return light.name, None
            except GoveeError as exc:
                return light.name, str(exc)

        outcomes = await asyncio.gather(*(one(light) for light in lights))
        changed = [name for name, problem in outcomes if problem is None]
        failed = [{"name": name, "why": problem} for name, problem in outcomes if problem is not None]
        return {"changed": changed, "failed": failed, **({"without": without} if without else {})}

    async def set_power(self, wanted: Any, on: bool) -> dict[str, Any]:
        """Turn lights on or off."""
        return await self.apply(wanted, CAP_ON_OFF, "powerSwitch", lambda light: 1 if on else 0)

    async def set_brightness(self, wanted: Any, percent: Any) -> dict[str, Any]:
        """Set brightness, 1 to 100 (kept inside each light's own range)."""
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            raise GoveeError("Give the brightness as a number from 1 to 100.")

        def value(light: Light) -> int:
            low, high = light.limits("brightness", 1, 100)
            return max(low, min(high, int(round(percent))))

        return await self.apply(wanted, CAP_RANGE, "brightness", value)

    async def set_mode(self, wanted: Any, mode: Any, percent: Any = None, setup: Any = None) -> dict[str, Any]:
        """Put lights into one of the wall's modes, exactly as the Lights page's button does.

        `setup`: what the family set the mode to do (`ModeSetup` in src/lib/govee/types.ts);
        without one, the usual levels (`MODES`). `percent`: another brightness, when the person
        named one. Reports like `apply`: a light the mode leaves as it is goes under `without`,
        and one it switches off under `off` as well as `changed`."""
        name = mode.strip().lower() if isinstance(mode, str) else ""
        if name not in MODES:
            raise GoveeError(f"The light modes are {', '.join(MODES)}.")
        if percent is not None and (isinstance(percent, bool) or not isinstance(percent, (int, float))):
            raise GoveeError("Give the brightness as a number from 1 to 100.")
        chosen = pick_lights(await self.lights(), wanted)
        settings = {light.device: mode_setting(name, setup, light) for light in chosen}
        without = [light.name for light in chosen if settings[light.device]["power"] == "leave"]
        lights = [light for light in chosen if settings[light.device]["power"] != "leave"]
        if not lights:
            raise GoveeError(f"{name.capitalize()} mode leaves {' and '.join(without)} as it is.")

        async def one(light: Light) -> tuple[str, str | None]:
            setting = settings[light.device]
            try:
                if setting["power"] == "off":
                    await self.control(light, CAP_ON_OFF, "powerSwitch", 0)
                    return light.name, None
                await self.control(light, CAP_ON_OFF, "powerSwitch", 1)
                if light.can("brightness"):
                    low, high = light.limits("brightness", 1, 100)
                    brightness = setting["brightness"] if percent is None else int(round(percent))
                    await self.control(light, CAP_RANGE, "brightness", max(low, min(high, brightness)))
                if setting.get("rgb") and light.can("colorRgb"):
                    await self.control(light, CAP_COLOR, "colorRgb", rgb_to_int(*setting["rgb"]))
                elif setting.get("kelvin") and light.can("colorTemperatureK"):
                    low, high = light.limits("colorTemperatureK", 2000, 9000)
                    await self.control(light, CAP_COLOR, "colorTemperatureK", max(low, min(high, setting["kelvin"])))
                return light.name, None
            except GoveeError as exc:
                return light.name, str(exc)

        outcomes = await asyncio.gather(*(one(light) for light in lights))
        changed = [light for light, problem in outcomes if problem is None]
        failed = [{"name": light, "why": problem} for light, problem in outcomes if problem is not None]
        off = [light.name for light in lights if settings[light.device]["power"] == "off" and light.name in changed]
        return {"changed": changed, "failed": failed, **({"off": off} if off else {}), **({"without": without} if without else {})}

    async def set_color(self, wanted: Any, color: Any = None, rgb: Any = None) -> dict[str, Any]:
        """Set a color by name, hex code or red, green, blue."""
        number = rgb_to_int(*parse_color(color, rgb))
        return await self.apply(wanted, CAP_COLOR, "colorRgb", lambda light: number)

    async def set_temperature(self, wanted: Any, kelvin: Any = None, preset: Any = None) -> dict[str, Any]:
        """Set a shade of white by Kelvin or by name (kept inside each light's own range)."""
        target = parse_kelvin(kelvin, preset)

        def value(light: Light) -> int:
            low, high = light.limits("colorTemperatureK", 2000, 9000)
            return max(low, min(high, target))

        return await self.apply(wanted, CAP_COLOR, "colorTemperatureK", value)
