"""The lights: the exact requests sent to Govee, checked against a fake Govee.

The shapes asserted here are the ones in Govee's reference (see the top of
`ember_bridge/govee.py` for the pages): the host, the `Govee-API-Key` header, the three
paths, and the `requestId` / `payload` / `capability` bodies.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from ember_bridge import govee
from ember_bridge.govee import (
    MODES,
    NOT_SET_UP,
    GoveeClient,
    GoveeError,
    control_request,
    devices_request,
    lights_from,
    parse_color,
    parse_kelvin,
    pick_lights,
    rgb_to_int,
    room_of,
    state_request,
)
from ember_bridge.hub import HubUnavailable
from ember_bridge.log import EmberLogger
from ember_bridge.mcp_server import McpSession
from ember_bridge.tools import LIGHT_TOOLS, ToolRegistry, TurnContext

LOG = EmberLogger("ember-test", "error")
KEY = "test-govee-key"


def capability(kind: str, instance: str, **parameters: Any) -> dict[str, Any]:
    return {"type": f"devices.capabilities.{kind}", "instance": instance, "parameters": parameters}


def light(name: str, device: str, sku: str = "H6008", color: bool = True) -> dict[str, Any]:
    caps = [
        capability("on_off", "powerSwitch", dataType="ENUM", options=[{"name": "on", "value": 1}, {"name": "off", "value": 0}]),
        capability("range", "brightness", dataType="INTEGER", unit="unit.percent", range={"min": 1, "max": 100, "precision": 1}),
    ]
    if color:
        caps.append(capability("color_setting", "colorRgb", dataType="INTEGER", range={"min": 0, "max": 16777215, "precision": 1}))
        caps.append(capability("color_setting", "colorTemperatureK", dataType="INTEGER", range={"min": 2700, "max": 6500, "precision": 1}))
    return {"sku": sku, "device": device, "deviceName": name, "type": "devices.types.light", "capabilities": caps}


DEVICES = [
    light("Kitchen Strip", "AA:01"),
    light("Kitchen Lamp", "AA:02", color=False),
    light("Lincoln's Room", "AA:03"),
    {"sku": "H7143", "device": "BB:01", "deviceName": "Humidifier", "type": "devices.types.humidifier", "capabilities": [capability("on_off", "powerSwitch")]},
]


class FakeGovee:
    """Answers like Govee's API and keeps every request it was sent."""

    def __init__(self, devices: list[dict[str, Any]] | None = None) -> None:
        self.devices = DEVICES if devices is None else devices
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict[str, Any] | None] = []
        #: Status codes to answer with first (429s), before answering normally.
        self.first_statuses: list[int] = []
        self.power: dict[str, int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content) if request.content else None
        self.bodies.append(body)
        if request.headers.get("Govee-API-Key") != KEY:
            return httpx.Response(401, json={"code": 401, "message": "Unauthorized"})
        if self.first_statuses:
            return httpx.Response(self.first_statuses.pop(0), json={"message": "too many request"})
        path = request.url.path
        if request.method == "GET" and path == "/router/api/v1/user/devices":
            return httpx.Response(200, json={"code": 200, "message": "success", "data": self.devices})
        if request.method == "POST" and path == "/router/api/v1/device/state":
            device = body["payload"]["device"]
            return httpx.Response(
                200,
                json={
                    "requestId": body["requestId"],
                    "msg": "success",
                    "code": 200,
                    "payload": {
                        "sku": body["payload"]["sku"],
                        "device": device,
                        "capabilities": [
                            {"type": "devices.capabilities.online", "instance": "online", "state": {"value": True}},
                            {"type": "devices.capabilities.on_off", "instance": "powerSwitch", "state": {"value": self.power.get(device, 0)}},
                            {"type": "devices.capabilities.range", "instance": "brightness", "state": {"value": 40}},
                            {"type": "devices.capabilities.color_setting", "instance": "colorRgb", "state": {"value": 0xFF8800}},
                            {"type": "devices.capabilities.color_setting", "instance": "colorTemperatureK", "state": {"value": ""}},
                        ],
                    },
                },
            )
        if request.method == "POST" and path == "/router/api/v1/device/control":
            cap = body["payload"]["capability"]
            if cap["instance"] == "powerSwitch":
                self.power[body["payload"]["device"]] = cap["value"]
            return httpx.Response(200, json={"requestId": body["requestId"], "msg": "success", "code": 200, "capability": {**cap, "state": {"status": "success"}}})
        return httpx.Response(404, json={"code": 404, "message": "not found"})

    def controls(self) -> list[dict[str, Any]]:
        return [b["payload"] for r, b in zip(self.requests, self.bodies) if r.url.path.endswith("/device/control")]


def client_for(fake: FakeGovee, key: str = KEY) -> GoveeClient:
    sleeps: list[float] = []

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = GoveeClient(key, LOG, client=httpx.AsyncClient(transport=httpx.MockTransport(fake)), sleep=no_sleep)
    client.sleeps = sleeps  # type: ignore[attr-defined]
    return client


# ---------------------------------------------------------------- request building


def test_devices_request() -> None:
    request = devices_request(KEY)
    assert (request.method, request.url) == ("GET", "https://openapi.api.govee.com/router/api/v1/user/devices")
    assert request.headers == {"Govee-API-Key": KEY, "Content-Type": "application/json"}
    assert request.json is None


def test_state_request() -> None:
    request = state_request(KEY, "H7143", "52:8B:D4:AD:FC:45:5D:FE", request_id="uuid")
    assert (request.method, request.url) == ("POST", "https://openapi.api.govee.com/router/api/v1/device/state")
    assert request.headers["Govee-API-Key"] == KEY
    assert request.json == {"requestId": "uuid", "payload": {"sku": "H7143", "device": "52:8B:D4:AD:FC:45:5D:FE"}}


@pytest.mark.parametrize(
    ("capability_type", "instance", "value"),
    [
        ("devices.capabilities.on_off", "powerSwitch", 0),
        ("devices.capabilities.on_off", "powerSwitch", 1),
        ("devices.capabilities.range", "brightness", 50),
        ("devices.capabilities.color_setting", "colorRgb", 255),
        ("devices.capabilities.color_setting", "colorTemperatureK", 2700),
    ],
)
def test_control_request(capability_type: str, instance: str, value: int) -> None:
    request = control_request(KEY, "H605C", "64:09:C5:32:37:36:2D:13", capability_type, instance, value, request_id="uuid")
    assert (request.method, request.url) == ("POST", "https://openapi.api.govee.com/router/api/v1/device/control")
    assert request.headers == {"Govee-API-Key": KEY, "Content-Type": "application/json"}
    assert request.json == {
        "requestId": "uuid",
        "payload": {
            "sku": "H605C",
            "device": "64:09:C5:32:37:36:2D:13",
            "capability": {"type": capability_type, "instance": instance, "value": value},
        },
    }


def test_each_request_gets_its_own_request_id() -> None:
    first = control_request(KEY, "H1", "d", govee.CAP_ON_OFF, "powerSwitch", 1).json
    second = control_request(KEY, "H1", "d", govee.CAP_ON_OFF, "powerSwitch", 1).json
    assert first and second and first["requestId"] != second["requestId"]


def test_colors() -> None:
    assert rgb_to_int(255, 0, 0) == 16711680
    assert rgb_to_int(0, 0, 255) == 255
    assert rgb_to_int(255, 255, 255) == 16777215
    assert parse_color("Red") == (255, 0, 0)
    assert parse_color("#ff8800") == (255, 136, 0)
    assert parse_color("FF8800") == (255, 136, 0)
    assert parse_color("light blue") == (0, 0, 255)
    assert parse_color(rgb=[1, 2, 3]) == (1, 2, 3)
    for bad in ({"color": "sparkly"}, {"rgb": [1, 2]}, {"rgb": [1, 2, 300]}, {}):
        with pytest.raises(GoveeError):
            parse_color(**bad)


def test_color_temperatures() -> None:
    assert parse_kelvin(kelvin=3000) == 3000
    assert parse_kelvin(preset="Warm White") == 2700
    assert parse_kelvin(preset="daylight") == 6500
    for bad in ({"preset": "spooky"}, {}, {"kelvin": "hot"}):
        with pytest.raises(GoveeError):
            parse_kelvin(**bad)


def test_only_lights_are_listed() -> None:
    lights = lights_from(DEVICES)
    assert [l.name for l in lights] == ["Kitchen Strip", "Kitchen Lamp", "Lincoln's Room"]
    assert lights[0].can("colorRgb") and not lights[1].can("colorRgb")
    assert lights[0].limits("colorTemperatureK", 2000, 9000) == (2700, 6500)


def plug(name: str, device: str) -> dict[str, Any]:
    """A smart plug as Govee lists the household's H5083: a socket with a power switch and nothing else."""
    return {"sku": "H5083", "device": device, "deviceName": name, "type": "devices.types.socket", "capabilities": [capability("on_off", "powerSwitch")]}


#: The living room as it is: the light named for the room, and the Christmas lights on a plug.
HOME = [
    light("Living room light", "CC:01", sku="H16B0"),
    light("Dining Room 1", "CC:02"),
    light("Dining Room 2", "CC:03"),
    plug("Christmas Lights", "CC:04"),
    plug("Fish Tank", "CC:05"),
]


def test_a_plug_named_as_a_light_is_a_light_and_any_other_plug_is_left_alone() -> None:
    lights = lights_from(HOME)
    assert [l.name for l in lights] == ["Living room light", "Dining Room 1", "Dining Room 2", "Christmas Lights"]
    tree = lights[-1]
    assert tree.can("powerSwitch") and not tree.can("brightness") and not tree.can("colorRgb")
    # "All the lights" never reaches whatever else is on a plug.
    assert "Fish Tank" not in [l.name for l in pick_lights(lights, ["all"])]


def test_rooms_come_from_names_and_the_christmas_lights_are_in_the_living_room() -> None:
    assert room_of("Master Bedroom 2") == "Master Bedroom"
    assert room_of("Living room light") == "Living room"
    assert room_of("Hallway") == "Hallway"
    assert room_of("Lamp") == "Lamp"  # nothing left without the word: the name is the room
    assert room_of("Christmas Lights") == "Living room"
    assert [l.room for l in lights_from(HOME)] == ["Living room", "Dining Room", "Dining Room", "Living room"]


def test_a_lights_own_name_picks_it_alone_and_a_room_picks_everything_in_it() -> None:
    lights = lights_from(HOME)
    names = lambda wanted: [l.name for l in pick_lights(lights, wanted)]  # noqa: E731
    assert names(["christmas lights"]) == ["Christmas Lights"]
    assert names(["the Christmas tree"]) == ["Christmas Lights"]
    assert names(["christmas"]) == ["Christmas Lights"]
    # The light's exact name: that light, and the tree stays lit.
    assert names(["living room light"]) == ["Living room light"]
    assert names(["the living room light"]) == ["Living room light"]
    # The room: everything in it.
    assert names(["living room lights"]) == ["Living room light", "Christmas Lights"]
    assert names(["living room"]) == ["Living room light", "Christmas Lights"]
    assert names(["dining room lights"]) == ["Dining Room 1", "Dining Room 2"]
    with pytest.raises(GoveeError, match="no light called fish tank"):
        pick_lights(lights, ["fish tank"])


def test_only_a_light_word_asks_which_lights_instead_of_picking_one() -> None:
    """"lights" used to be looked for in the names once nothing else was left of the request,
    and found the one light with that word in its name: "turn the lights off" switched the
    Christmas lights and nothing else."""
    lights = lights_from(HOME)
    for vague in ("lights", "light", "the lights", "the light", "lamp", "the tree", "tree"):
        with pytest.raises(GoveeError, match='Say which lights.*"all".*Living room light.*Christmas Lights'):
            pick_lights(lights, [vague])
    # One vague name among good ones refuses the lot: nothing is half done.
    with pytest.raises(GoveeError, match="Say which lights"):
        pick_lights(lights, ["living room", "lights"])
    # A light whose whole name is such a word is still that light.
    lamp = lights_from([{**HOME[0], "deviceName": "Lamp", "device": "AA:99"}, *HOME])
    assert [l.name for l in pick_lights(lamp, ["the lamp"])] == ["Lamp"]


def test_the_christmas_lights_switch_and_say_they_cannot_dim() -> None:
    fake = FakeGovee(HOME)
    client = client_for(fake)
    done = asyncio.run(client.set_power(["christmas lights"], True))
    assert done == {"changed": ["Christmas Lights"], "failed": []}
    assert fake.controls() == [
        {"sku": "H5083", "device": "CC:04", "capability": {"type": "devices.capabilities.on_off", "instance": "powerSwitch", "value": 1}}
    ]
    # Dimming the room dims the light that can, and says which one can't.
    dimmed = asyncio.run(client.set_brightness(["living room"], 40))
    assert dimmed == {"changed": ["Living room light"], "failed": [], "without": ["Christmas Lights"]}
    alone = asyncio.run(client.set_brightness(["christmas lights"], 40))
    assert alone["changed"] == [] and [f["name"] for f in alone["failed"]] == ["Christmas Lights"]
    listed = {entry["name"]: entry for entry in asyncio.run(client.describe())}
    assert listed["Christmas Lights"]["room"] == "Living room" and listed["Christmas Lights"]["can"] == []


def test_picking_lights_by_name_word_or_all() -> None:
    lights = lights_from(DEVICES)
    assert [l.name for l in pick_lights(lights, ["all"])] == ["Kitchen Strip", "Kitchen Lamp", "Lincoln's Room"]
    assert [l.name for l in pick_lights(lights, "all")] == ["Kitchen Strip", "Kitchen Lamp", "Lincoln's Room"]
    assert [l.name for l in pick_lights(lights, ["kitchen lamp"])] == ["Kitchen Lamp"]
    assert [l.name for l in pick_lights(lights, ["the kitchen lights"])] == ["Kitchen Strip", "Kitchen Lamp"]
    assert [l.name for l in pick_lights(lights, ["Lincoln's room", "kitchen strip"])] == ["Lincoln's Room", "Kitchen Strip"]
    with pytest.raises(GoveeError, match="no light called garage.*Kitchen Strip"):
        pick_lights(lights, ["garage"])
    with pytest.raises(GoveeError):
        pick_lights(lights, [])


# ---------------------------------------------------------------- the client against a fake Govee


def test_the_device_list_is_cached() -> None:
    fake = FakeGovee()

    async def main() -> None:
        client = client_for(fake)
        assert len(await client.lights()) == 3
        assert len(await client.lights()) == 3
        await client.set_power(["all"], True)

    asyncio.run(main())
    listings = [r for r in fake.requests if r.url.path.endswith("/user/devices")]
    assert len(listings) == 1
    assert listings[0].headers["Govee-API-Key"] == KEY


def test_turning_everything_on_sends_one_control_per_light() -> None:
    fake = FakeGovee()
    outcome = asyncio.run(client_for(fake).set_power(["all"], True))
    assert outcome == {"changed": ["Kitchen Strip", "Kitchen Lamp", "Lincoln's Room"], "failed": []}
    sent = sorted(fake.controls(), key=lambda p: p["device"])
    assert [p["device"] for p in sent] == ["AA:01", "AA:02", "AA:03"]  # never the humidifier
    assert all(p["capability"] == {"type": "devices.capabilities.on_off", "instance": "powerSwitch", "value": 1} for p in sent)
    assert all(p["sku"] == "H6008" for p in sent)


def test_brightness_color_and_temperature_bodies() -> None:
    fake = FakeGovee()

    async def main() -> None:
        client = client_for(fake)
        await client.set_brightness(["kitchen strip"], 30)
        await client.set_color(["kitchen strip"], color="red")
        await client.set_temperature(["kitchen strip"], preset="candle")  # 2000 K: below this light's 2700

    asyncio.run(main())
    assert [p["capability"] for p in fake.controls()] == [
        {"type": "devices.capabilities.range", "instance": "brightness", "value": 30},
        {"type": "devices.capabilities.color_setting", "instance": "colorRgb", "value": 16711680},
        {"type": "devices.capabilities.color_setting", "instance": "colorTemperatureK", "value": 2700},
    ]


def test_a_light_that_cannot_do_it_is_reported_not_faked() -> None:
    fake = FakeGovee()
    outcome = asyncio.run(client_for(fake).set_color(["kitchen"], color="blue"))
    assert outcome["changed"] == ["Kitchen Strip"]
    assert outcome["failed"] == [{"name": "Kitchen Lamp", "why": "Kitchen Lamp can't do that."}]
    assert [p["device"] for p in fake.controls()] == ["AA:01"]


def test_listing_reads_each_lights_state() -> None:
    fake = FakeGovee()
    fake.power["AA:01"] = 1
    described = asyncio.run(client_for(fake).describe())
    assert described[0] == {
        "name": "Kitchen Strip", "room": "Kitchen Strip", "model": "H6008", "online": True, "on": True, "brightness": 40,
        "rgb": [255, 136, 0], "can": ["brightness", "color", "color temperature"],
    }  # fmt: skip
    assert described[1]["on"] is False and described[1]["can"] == ["brightness"]
    states = [b["payload"] for r, b in zip(fake.requests, fake.bodies) if r.url.path.endswith("/device/state")]
    assert sorted(p["device"] for p in states) == ["AA:01", "AA:02", "AA:03"]


def test_a_429_is_waited_out_once_then_reported() -> None:
    fake = FakeGovee()
    fake.first_statuses = [429]

    async def once() -> Any:
        client = client_for(fake)
        return await client.lights(), client

    lights, client = asyncio.run(once())
    assert len(lights) == 3 and client.sleeps  # type: ignore[attr-defined]

    fake.first_statuses = [429, 429]
    with pytest.raises(GoveeError, match="too often"):
        asyncio.run(client_for(fake).lights())


def test_a_refused_key_says_so() -> None:
    fake = FakeGovee()
    with pytest.raises(GoveeError, match="refused the API key"):
        asyncio.run(client_for(fake, key="wrong").lights())


def test_bursts_are_slowed_to_govees_limits() -> None:
    """Ten changes to one light in a row: the per-device bucket (burst 4, 1.5 a second) makes the rest wait."""
    fake = FakeGovee([light("Lamp", "AA:01")])
    now = [0.0]

    async def main() -> list[float]:
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        client = GoveeClient(KEY, LOG, client=httpx.AsyncClient(transport=httpx.MockTransport(fake)), clock=lambda: now[0], sleep=fake_sleep)
        for level in range(10, 110, 10):
            await client.set_brightness(["lamp"], level)
        return sleeps

    sleeps = asyncio.run(main())
    assert len(fake.controls()) == 10
    assert len(sleeps) == 6 and all(s > 0 for s in sleeps)  # the first four go at once
    assert now[0] == pytest.approx(6 / 1.5, rel=0.05)  # 10 changes take about 4 seconds, not 0


# ---------------------------------------------------------------- the tools Claude sees


class NoHub:
    #: What the family set the modes to do, an error to raise, or None (an older Hearth).
    modes: Any = None

    async def list_tools(self) -> list[dict[str, Any]]:
        return []

    async def light_modes(self) -> dict[str, Any] | None:
        if isinstance(self.modes, Exception):
            raise self.modes
        return self.modes


def call(registry: ToolRegistry, name: str, arguments: dict[str, Any]) -> Any:
    session = McpSession(key="k", secret="s", url="http://x", turn=TurnContext(turn_id="t_1"))
    return asyncio.run(registry.call(session, name, arguments))


def test_without_a_key_every_light_tool_says_how_to_set_the_lights_up() -> None:
    fake = FakeGovee()
    registry = ToolRegistry(NoHub(), client_for(fake, key=""), LOG)  # type: ignore[arg-type]
    samples = {
        "lights_list": {},
        "lights_power": {"lights": ["all"], "on": True},
        "lights_brightness": {"lights": ["all"], "percent": 50},
        "lights_color": {"lights": ["all"], "color": "red"},
        "lights_color_temperature": {"lights": ["all"], "preset": "warm"},
        "lights_mode": {"lights": ["all"], "mode": "work"},
    }
    assert set(samples) == {tool["name"] for tool in LIGHT_TOOLS}
    for name, arguments in samples.items():
        result = call(registry, name, arguments)
        assert result.is_error and result.text == NOT_SET_UP, name
    assert "Apply for API Key" in NOT_SET_UP and "Govee Home app" in NOT_SET_UP
    assert fake.requests == []  # nothing was sent to Govee


def test_the_modes_are_the_walls_own() -> None:
    """The same usual levels as the Lights page's buttons (USUAL_MODES in types.ts)."""
    types = (Path(__file__).parents[2] / "src/lib/govee/types.ts").read_text(encoding="utf-8")
    for mode, (brightness, kelvin, plugs) in MODES.items():
        assert f'{mode}: usual({brightness}, {kelvin}, "{"on" if plugs else "leave"}")' in types, mode


def test_a_mode_does_what_the_family_set_it_to() -> None:
    """On, off or left alone, brightness, white or color, light by light, as Hearth says."""

    def setting(power: str, brightness: int = 50, kelvin: int | None = 3500, rgb: list[int] | None = None) -> dict[str, Any]:
        return {"power": power, "brightness": brightness, "kelvin": kelvin, "rgb": rgb}

    plug = {
        "sku": "H5083", "device": "PL:01", "deviceName": "Christmas Lights", "type": "devices.types.socket",
        "capabilities": [capability("on_off", "powerSwitch")],
    }  # fmt: skip
    relax = {
        "everywhere": setting("on"),
        "plugs": "off",
        "lights": {"DE:01": setting("off"), "HA:01": setting("leave"), "BE:01": setting("on", 12, None, [255, 0, 0])},
    }
    fake = FakeGovee([light("Kitchen", "KI:01"), light("Den", "DE:01"), light("Hallway", "HA:01"), light("Bedroom", "BE:01"), plug])
    hub = NoHub()
    registry = ToolRegistry(hub, client_for(fake), LOG)  # type: ignore[arg-type]

    def run(lights: list[str], **more: Any) -> tuple[Any, dict[str, list[tuple[str, int]]]]:
        before = len(fake.controls())
        result = call(registry, "lights_mode", {"lights": lights, "mode": "relax", **more})
        sent: dict[str, list[tuple[str, int]]] = {}
        for one in fake.controls()[before:]:
            sent.setdefault(one["device"], []).append((one["capability"]["instance"], one["capability"]["value"]))
        return result, sent

    hub.modes = {"relax": relax}
    result, sent = run(["all"])
    assert sent == {
        "KI:01": [("powerSwitch", 1), ("brightness", 50), ("colorTemperatureK", 3500)],
        "DE:01": [("powerSwitch", 0)],
        "BE:01": [("powerSwitch", 1), ("brightness", 12), ("colorRgb", 0xFF0000)],
        "PL:01": [("powerSwitch", 0)],
    }
    told = json.loads(result.text)
    assert told["off"] == ["Den", "Christmas Lights"] and told["without"] == ["Hallway"] and not result.is_error
    # Hearth restarting: what it last said still holds. Only the light left alone: say so.
    hub.modes = HubUnavailable("ConnectError")
    assert run(["kitchen"], percent=20)[1] == {"KI:01": [("powerSwitch", 1), ("brightness", 20), ("colorTemperatureK", 3500)]}
    result, sent = run(["hallway"])
    assert result.is_error and sent == {}
    # Never reached at all: the usual levels.
    lost = NoHub()
    lost.modes = HubUnavailable("ConnectError")
    registry = ToolRegistry(lost, client_for(fake), LOG)  # type: ignore[arg-type]
    assert run(["kitchen"])[1] == {"KI:01": [("powerSwitch", 1), ("brightness", 35), ("colorTemperatureK", 2700)]}


def test_a_mode_switches_on_and_sets_brightness_and_white() -> None:
    plug = {
        "sku": "H5083", "device": "PL:01", "deviceName": "Christmas Lights", "type": "devices.types.socket",
        "capabilities": [capability("on_off", "powerSwitch")],
    }  # fmt: skip

    def run(mode: str, lights: list[str], **more: Any) -> tuple[Any, dict[str, list[tuple[str, int]]]]:
        fake = FakeGovee([light("Living room light", "LR:01"), light("Den Lamp", "DE:01", color=False), plug])
        registry = ToolRegistry(NoHub(), client_for(fake), LOG)  # type: ignore[arg-type]
        result = call(registry, "lights_mode", {"lights": lights, "mode": mode, **more})
        sent: dict[str, list[tuple[str, int]]] = {}
        for one in fake.controls():
            sent.setdefault(one["device"], []).append((one["capability"]["instance"], one["capability"]["value"]))
        return result, sent

    result, sent = run("work", ["Living room light"])
    assert not result.is_error
    assert sent == {"LR:01": [("powerSwitch", 1), ("brightness", 100), ("colorTemperatureK", 5000)]}
    # The whole house: work leaves the plug alone, and a lamp without whites is still lit.
    result, sent = run("work", ["all"])
    assert json.loads(result.text) == {"changed": ["Living room light", "Den Lamp"], "failed": [], "without": ["Christmas Lights"]}
    assert "PL:01" not in sent and sent["DE:01"] == [("powerSwitch", 1), ("brightness", 100)]
    # Relax switches the plug on, as the wall's button does; a brightness said with it wins.
    result, sent = run("relax", ["all"], percent=30)
    assert sent["PL:01"] == [("powerSwitch", 1)] and sent["LR:01"][1:] == [("brightness", 30), ("colorTemperatureK", 2700)]
    result, sent = run("work", ["Christmas Lights"])
    assert result.is_error and sent == {}
    result, sent = run("party", ["all"])
    assert result.is_error and "work, relax, bedtime" in result.text and sent == {}


def test_light_tools_end_to_end_through_the_registry() -> None:
    fake = FakeGovee()
    registry = ToolRegistry(NoHub(), client_for(fake), LOG)  # type: ignore[arg-type]
    listed = call(registry, "lights_list", {})
    assert not listed.is_error and [l["name"] for l in json.loads(listed.text)["lights"]] == ["Kitchen Strip", "Kitchen Lamp", "Lincoln's Room"]
    done = call(registry, "lights_power", {"lights": ["kitchen"], "on": False})
    assert not done.is_error and json.loads(done.text) == {"changed": ["Kitchen Strip", "Kitchen Lamp"], "failed": []}
    nothing = call(registry, "lights_color", {"lights": ["kitchen lamp"], "color": "red"})
    assert nothing.is_error  # the only light named can't change color: a failure, not a success
    missing = call(registry, "lights_power", {"lights": ["garage"], "on": True})
    assert missing.is_error and "no light called garage" in missing.text
    bad = call(registry, "lights_power", {"lights": ["all"]})
    assert bad.is_error
