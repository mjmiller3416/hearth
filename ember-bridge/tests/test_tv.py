"""The living room TV (ember_bridge/tv.py), against a stand-in for its SmartCast API."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from ember_bridge.log import EmberLogger
from ember_bridge.tools import ToolRegistry, TurnContext
from ember_bridge.tv import Television, TvError, app_named, find_app, magic_packet, network_from, pair_finish, pair_start, read_tv_file, youtube_id

TOKEN = "Zmake-believe-token"
PIN = "4821"


#: What the household's TV answered for its network information (addresses changed).
NETWORK_ITEMS = [
    {"CNAME": "connection_type", "VALUE": "WiFi 5GHz"},
    {"CNAME": "subnet_mask", "VALUE": "255.255.255.0"},
    {"CNAME": "rj45_mac", "VALUE": "24:EE:5D:00:00:01"},
    {"CNAME": "wlan_mac", "VALUE": "24:EE:5D:00:00:02"},
    {"CNAME": "rssi", "VALUE": "Excellent"},
]


#: The household's TV's inputs, as it listed them on 2026-12-21.
INPUT_ITEMS = [
    {"CNAME": key, "TYPE": "T_DEVICE_V1", "NAME": socket, "VALUE": {"METADATA": "", "NAME": label}}
    for key, socket, label in (
        ("cast", "CAST", "SMARTCAST"), ("hdmi1", "HDMI-1", "VIZIO AIO"), ("hdmi2", "HDMI-2", "XBOX"),
        ("hdmi3", "HDMI-3", "HDMI-3"), ("comp", "COMP", "COMP"), ("tuner", "TV", "TV"),
    )
]  # fmt: skip


class FakeTv:
    """A VIZIO SmartCast TV as far as power and pairing go, answering the way the household's
    VQM65C-1004 did on 2026-12-13."""

    def __init__(self, on: bool = False, wakes_after: int = 1) -> None:
        self.on = on
        #: Power reads after a key press before the panel reports the change.
        self.wakes_after = wakes_after
        self._pending: tuple[bool, int] | None = None
        self.asleep = False  # Eco mode: off the network
        self.keys: list[int] = []
        #: Every key pressed, as (codeset, code).
        self.presses: list[tuple[int, int]] = []
        self.launched: list[dict[str, Any]] = []
        self.dial: list[str] = []
        #: Switched off moments ago: answers "off" this many more times, then leaves the network.
        self.settling: int | None = None
        self.app = {"NAME_SPACE": 4, "APP_ID": "1", "MESSAGE": '{"app":"home","bundle":"bundles/home"}'}
        #: The input on screen, by its given name, and whether the TV obeys a change of it.
        self.input = "SMARTCAST"
        self.input_sticks = False
        self.input_changes: list[dict[str, Any]] = []
        self.woken: list[tuple[tuple[str, ...], str, str]] = []
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.asleep:
            raise httpx.ConnectError("no route")
        self.requests.append(request)
        path = request.url.path
        if request.url.port == 56789:
            self.dial.append(f"{request.method} {path}")
            return httpx.Response(200)
        if path == "/results":
            return httpx.Response(200, text='..."videoRenderer":{"videoId":"Xq8uLs0e1ug","thumbnail"...')
        if path == "/app/current":
            return self._ok({"ITEM": {"TYPE": "T_APP_V1", "VALUE": self.app}})
        if path == "/app/launch":
            if request.headers.get("AUTH") != TOKEN:
                return httpx.Response(200, json={"STATUS": {"RESULT": "REQUIRES_PAIRING"}})
            value = json.loads(request.content)["VALUE"]
            self.launched.append(value)
            self.app = {"NAME_SPACE": value["NAME_SPACE"], "APP_ID": value["APP_ID"], "MESSAGE": ""}
            return self._ok({})
        if path == "/state/device/power_mode":
            if self.settling is not None:
                if self.settling <= 0:
                    self.asleep, self.settling = True, None
                    raise httpx.ConnectError("no route")
                self.settling -= 1
            if self._pending is not None:
                wanted, left = self._pending
                if left <= 1:
                    self.on, self._pending = wanted, None
                else:
                    self._pending = (wanted, left - 1)
            return self._ok({"ITEMS": [{"CNAME": "power_mode", "TYPE": "T_VALUE_V1", "VALUE": 1 if self.on else 0}]})
        if path == "/key_command/":
            if request.headers.get("AUTH") != TOKEN:
                return httpx.Response(200, json={"STATUS": {"RESULT": "REQUIRES_PAIRING", "DETAIL": "Authentication token required"}})
            for key in json.loads(request.content)["KEYLIST"]:
                assert key["ACTION"] == "KEYPRESS"
                self.presses.append((key["CODESET"], key["CODE"]))
                if (key["CODESET"], key["CODE"]) == (4, 15):
                    self.input = "SMARTCAST"
                if key["CODESET"] == 11:
                    self.keys.append(key["CODE"])
                    self._pending = (key["CODE"] == 1, self.wakes_after)
            return self._ok({})
        if path == "/menu_native/dynamic/tv_settings/devices/name_input":
            return self._ok({"ITEMS": INPUT_ITEMS})
        if path == "/menu_native/dynamic/tv_settings/devices/current_input":
            if request.method == "PUT":
                body = json.loads(request.content)
                self.input_changes.append(body)
                if not self.input_sticks:
                    self.input = next(i["VALUE"]["NAME"] for i in INPUT_ITEMS if i["NAME"] == body["VALUE"])
                return self._ok({})
            return self._ok({"ITEMS": [{"CNAME": "current_input", "TYPE": "T_STRING_V1", "VALUE": self.input, "HASHVAL": 2023834057}]})
        if path == "/pairing/start":
            body = json.loads(request.content)
            assert body["DEVICE_NAME"] == "Penelope" and body["DEVICE_ID"]
            return self._ok({"ITEM": {"CHALLENGE_TYPE": 1, "PAIRING_REQ_TOKEN": 777}})
        if path == "/pairing/pair":
            body = json.loads(request.content)
            if body["RESPONSE_VALUE"] != PIN or body["PAIRING_REQ_TOKEN"] != 777:
                return httpx.Response(200, json={"STATUS": {"RESULT": "INVALID_PIN"}})
            return self._ok({"ITEM": {"AUTH_TOKEN": TOKEN}})
        if path == "/menu_native/dynamic/tv_settings/network/network_information":
            return self._ok({"ITEMS": NETWORK_ITEMS})
        return httpx.Response(404)

    @staticmethod
    def _ok(extra: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, json={"STATUS": {"RESULT": "SUCCESS", "DETAIL": "Success"}, **extra})


class FakeClock:
    """Time that passes only when the code under test sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def tv_for(fake: FakeTv, tmp_path: Path, token: str = TOKEN, macs: list[str] | None = None, wakes: bool = True, cast: Any = None) -> Television:
    settings = tmp_path / "tv.json"
    data: dict[str, Any] = {"host": "192.0.2.30", "auth_token": token, "device_id": "penelope-x", "name": "the living room TV"}
    if macs is not None:
        data.update(macs=macs, broadcast="192.0.2.255")
    settings.write_text(json.dumps(data))
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    clock = FakeClock()

    def wake(wanted: list[str], host: str, broadcast: str) -> int:
        fake.woken.append((tuple(wanted), host, broadcast))
        if wakes:  # the household's TV comes back on, picture and all
            fake.asleep, fake.on = False, True
        return len(wanted) * 4

    return Television(str(settings), EmberLogger("ember-test", "error"), client=client, sleep=clock.sleep, clock=clock, wake=wake, cast=cast)


def test_not_paired_says_how(tmp_path: Path) -> None:
    tv = Television("", EmberLogger("ember-test", "error"))
    assert not tv.configured
    with pytest.raises(TvError, match="tv-pair"):
        asyncio.run(tv.set_power(True))
    (tmp_path / "half.json").write_text(json.dumps({"host": "192.0.2.30", "pending": {"pairing_req_token": 1}}))
    assert not Television(str(tmp_path / "half.json"), EmberLogger("ember-test", "error")).configured


def test_turning_it_on_presses_power_on_and_waits_to_see_it(tmp_path: Path) -> None:
    fake = FakeTv(on=False, wakes_after=3)
    tv = tv_for(fake, tmp_path)
    assert asyncio.run(tv.status()) == {"tv": "the living room TV", "on": False}
    assert asyncio.run(tv.set_power(True)) == {"tv": "the living room TV", "on": True, "changed": True}
    assert fake.keys == [1] and fake.on
    # Every request carries the token in the AUTH header, and only there.
    assert all(r.headers["AUTH"] == TOKEN and TOKEN not in str(r.url) for r in fake.requests)


def test_turning_it_off(tmp_path: Path) -> None:
    fake = FakeTv(on=True)
    assert asyncio.run(tv_for(fake, tmp_path).set_power(False))["changed"] is True
    assert fake.keys == [0] and not fake.on


def test_already_that_way_presses_nothing(tmp_path: Path) -> None:
    fake = FakeTv(on=True)
    result = asyncio.run(tv_for(fake, tmp_path).set_power(True))
    assert result["changed"] is False and "already on" in result["note"] and fake.keys == []


def test_a_change_not_seen_is_a_failure(tmp_path: Path) -> None:
    fake = FakeTv(on=False, wakes_after=1000)
    with pytest.raises(TvError, match="didn't turn on"):
        asyncio.run(tv_for(fake, tmp_path).set_power(True))


def test_on_just_after_off_waits_for_it_to_sleep_then_wakes_it(tmp_path: Path) -> None:
    # 2026-12-13: power-on pressed while the TV was going to sleep was ignored, and the
    # Wake-on-LAN after it brought back the sound without the picture.
    fake = FakeTv(on=False)
    fake.settling = 6
    result = asyncio.run(tv_for(fake, tmp_path, macs=["24:EE:5D:00:00:02"]).set_power(True))
    assert result == {"tv": "the living room TV", "on": True, "changed": True}
    assert fake.keys == [] and len(fake.woken) == 1


def test_asleep_it_is_woken_over_the_network(tmp_path: Path) -> None:
    fake = FakeTv(on=False)
    fake.asleep = True
    tv = tv_for(fake, tmp_path, macs=["24:EE:5D:00:00:02", "24:EE:5D:00:00:01"])
    # Off is already true of a TV that isn't answering.
    assert asyncio.run(tv.set_power(False))["changed"] is False
    assert asyncio.run(tv.status())["answering"] is False
    assert asyncio.run(tv.set_power(True)) == {"tv": "the living room TV", "on": True, "changed": True}
    assert fake.woken == [(("24:EE:5D:00:00:02", "24:EE:5D:00:00:01"), "192.0.2.30", "192.0.2.255")]
    assert fake.keys == []  # waking turned it on; no key needed


def test_asleep_and_not_waking(tmp_path: Path) -> None:
    fake = FakeTv(on=False)
    fake.asleep = True
    with pytest.raises(TvError, match="didn't wake up"):
        asyncio.run(tv_for(fake, tmp_path, macs=["24:EE:5D:00:00:02"], wakes=False).set_power(True))
    # Paired without its MAC: it can't be woken, and she says how to fix that.
    with pytest.raises(TvError, match="pairing it again"):
        asyncio.run(tv_for(fake, tmp_path).set_power(True))


def test_the_magic_packet_and_the_network_information() -> None:
    packet = magic_packet("24:ee:5d:19:c1:aa")
    assert len(packet) == 102 and packet[:6] == b"\xff" * 6 and packet[6:12] == bytes.fromhex("24ee5d19c1aa")
    assert network_from({"ITEMS": NETWORK_ITEMS}, "192.168.1.209") == {
        "macs": ["24:EE:5D:00:00:02", "24:EE:5D:00:00:01"], "broadcast": "192.168.1.255",
    }  # fmt: skip
    wired = [dict(i, VALUE="Ethernet") if i["CNAME"] == "connection_type" else i for i in NETWORK_ITEMS]
    assert network_from({"ITEMS": wired}, "192.168.1.209")["macs"][0] == "24:EE:5D:00:00:01"
    assert network_from({"STATUS": {"RESULT": "SUCCESS"}}, "192.168.1.209") == {}


def test_a_token_the_tv_no_longer_knows(tmp_path: Path) -> None:
    fake = FakeTv(on=False)
    with pytest.raises(TvError, match="pair it again"):
        asyncio.run(tv_for(fake, tmp_path, token="forgotten").set_power(True))
    assert fake.keys == []


def test_pairing_keeps_the_token_in_an_owner_only_file(tmp_path: Path) -> None:
    fake = FakeTv()
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    path = tmp_path / "cfg" / "tv.json"
    asyncio.run(pair_start("192.0.2.30", path, client))
    assert read_tv_file(path)["pending"]["pairing_req_token"] == 777
    with pytest.raises(TvError, match="PIN"):
        asyncio.run(pair_finish("0000", path, client))
    asyncio.run(pair_finish(PIN, path, client))
    data = read_tv_file(path)
    assert data["auth_token"] == TOKEN and data["host"] == "192.0.2.30" and "pending" not in data
    assert data["macs"] == ["24:EE:5D:00:00:02", "24:EE:5D:00:00:01"] and data["broadcast"] == "192.0.2.255"
    assert path.stat().st_mode & 0o077 == 0
    assert Television(str(path), EmberLogger("ember-test", "error")).configured


def test_the_tools_run_it(tmp_path: Path) -> None:
    fake = FakeTv(on=False)
    registry = ToolRegistry(hub=None, govee=None, log=EmberLogger("ember-test", "error"), tv=tv_for(fake, tmp_path))  # type: ignore[arg-type]
    turn = TurnContext(turn_id=None)
    on = asyncio.run(registry.run(turn, "tv_power", {"on": True}))
    assert not on.is_error and json.loads(on.text)["on"] is True
    status = asyncio.run(registry.run(turn, "tv_status", {}))
    said = json.loads(status.text)
    assert said["on"] is True and said["app"] == "the TV's home screen" and said["input"] == "SMARTCAST (CAST)"
    assert asyncio.run(registry.run(turn, "tv_power", {})).is_error
    assert [t["name"] for t in turn.tools] == ["tv_power", "tv_status", "tv_power"]


def test_play_is_ok_in_max(tmp_path: Path) -> None:
    fake = FakeTv(on=True)
    tv = tv_for(fake, tmp_path)
    fake.app = {"NAME_SPACE": 4, "APP_ID": "128", "MESSAGE": ""}
    asyncio.run(tv.press("play", 3))
    assert fake.presses == [(3, 2)]
    asyncio.run(tv.press("pause"))
    fake.app = {"NAME_SPACE": 3, "APP_ID": "1", "MESSAGE": ""}
    asyncio.run(tv.press("play"))
    assert fake.presses == [(3, 2), (2, 2), (2, 3)]


def test_buttons(tmp_path: Path) -> None:
    fake = FakeTv(on=True)
    tv = tv_for(fake, tmp_path)
    assert asyncio.run(tv.press("pause"))["pressed"] == "pause"
    asyncio.run(tv.press("volume_up", 3))
    # Skipping scrubs until play is pressed (Max kept fast-forwarding), so play follows.
    asyncio.run(tv.press("skip_ahead"))
    assert fake.presses == [(2, 2), (5, 1), (5, 1), (5, 1), (2, 0), (2, 3)]
    with pytest.raises(TvError, match="no TV button"):
        asyncio.run(tv.press("eject"))
    asyncio.run(tv.press("mute", 99))
    assert fake.presses[-10:] == [(5, 4)] * 10


@pytest.mark.parametrize(
    ("said", "socket"),
    [("Xbox", "HDMI-2"), ("the xbox", "HDMI-2"), ("HDMI 2", "HDMI-2"), ("hdmi two", "HDMI-2"), ("hdmi to", "HDMI-2"),
     ("HDMI-3 input", "HDMI-3"), ("antenna", "TV"), ("vizio aio", "HDMI-1")],
)  # fmt: skip
def test_changing_the_input(tmp_path: Path, said: str, socket: str) -> None:
    fake = FakeTv(on=True)
    result = asyncio.run(tv_for(fake, tmp_path).set_input(said))
    assert result["changed"] is True and socket in result["input"]
    assert fake.input_changes == [{"REQUEST": "MODIFY", "VALUE": socket, "HASHVAL": 2023834057}]


def test_the_input_through_the_tool_and_back_to_the_apps(tmp_path: Path) -> None:
    fake = FakeTv(on=False)
    fake.asleep = True
    tv = tv_for(fake, tmp_path, macs=["24:EE:5D:00:00:02"])
    registry = ToolRegistry(hub=None, govee=None, log=EmberLogger("ember-test", "error"), tv=tv)  # type: ignore[arg-type]
    turn = TurnContext(turn_id=None)
    done = asyncio.run(registry.run(turn, "tv_input", {"input": "Xbox"}))
    assert not done.is_error and fake.woken  # turned on first
    status = asyncio.run(tv.status())
    assert status["input"] == "XBOX (HDMI-2)" and "app" not in status and "HDMI-3" in status["inputs"]
    assert asyncio.run(tv.set_input("hdmi 2"))["changed"] is False
    # The apps aren't a socket: the home key goes back to them.
    assert asyncio.run(tv.set_input("SmartCast"))["changed"] is True
    assert fake.presses == [(4, 15)] and len(fake.input_changes) == 1


def test_an_input_that_isnt_there_or_doesnt_change(tmp_path: Path) -> None:
    fake = FakeTv(on=True)
    tv = tv_for(fake, tmp_path)
    for wrong in ("PlayStation", "", None):
        with pytest.raises(TvError, match=r"XBOX \(HDMI-2\)"):
            asyncio.run(tv.set_input(wrong))
    assert fake.input_changes == []
    fake.input_sticks = True
    with pytest.raises(TvError, match="didn't switch"):
        asyncio.run(tv.set_input("Xbox"))


def test_opening_an_app_turns_the_tv_on_first(tmp_path: Path) -> None:
    fake = FakeTv(on=False)
    fake.asleep = True
    tv = tv_for(fake, tmp_path, macs=["24:EE:5D:00:00:02"])
    assert asyncio.run(tv.open_app("Disney+")) == {"tv": "the living room TV", "opened": "Disney+"}
    assert fake.launched == [{"NAME_SPACE": 2, "APP_ID": "75", "MESSAGE": None}] and fake.woken
    assert asyncio.run(tv.status())["app"] == "Disney+"
    with pytest.raises(TvError, match="can't open"):
        asyncio.run(tv.open_app("Crunchyroll"))


def test_a_netflix_title_closes_netflix_then_opens_it_on_the_title(tmp_path: Path) -> None:
    fake = FakeTv(on=True)
    result = asyncio.run(tv_for(fake, tmp_path).play_netflix("https://www.netflix.com/title/80057281"))
    assert result["title_id"] == "80057281"
    assert fake.dial == ["DELETE /apps/Netflix/run"]
    assert fake.launched == [{
        "NAME_SPACE": 3, "APP_ID": "1",
        "MESSAGE": "m=https://api-global.netflix.com/catalog/titles/movie/80057281&source_type=4",
    }]  # fmt: skip
    with pytest.raises(TvError, match="number"):
        asyncio.run(tv_for(fake, tmp_path).play_netflix("White Christmas"))


def test_youtube_is_searched_then_cast(tmp_path: Path) -> None:
    fake = FakeTv(on=True)
    sent: list[tuple[str, str]] = []
    tv = tv_for(fake, tmp_path, cast=lambda host, video: sent.append((host, video)))
    assert asyncio.run(tv.play_youtube("bing crosby white christmas"))["video_id"] == "Xq8uLs0e1ug"
    asyncio.run(tv.play_youtube("https://www.youtube.com/watch?v=jNQXAC9IVRw"))
    assert sent == [("192.0.2.30", "Xq8uLs0e1ug"), ("192.0.2.30", "jNQXAC9IVRw")]
    search = [r for r in fake.requests if r.url.path == "/results"]
    assert len(search) == 1 and search[0].url.params["search_query"] == "bing crosby white christmas"
    assert "AUTH" not in search[0].headers  # the TV's token never goes to YouTube


def test_a_title_that_happens_to_look_like_a_video_id_is_searched_for(tmp_path: Path) -> None:
    """Eleven characters with a capital passed as a YouTube id: "Beetlejuice", "Ratatouille"
    and "Oppenheimer" were cast as videos that don't exist."""
    for title in ("Beetlejuice", "Ratatouille", "Oppenheimer", "dQw4w9WgXcQ"):
        assert youtube_id(title) is None
    fake = FakeTv(on=True)
    sent: list[tuple[str, str]] = []
    tv = tv_for(fake, tmp_path, cast=lambda host, video: sent.append((host, video)))
    assert asyncio.run(tv.play_youtube("Beetlejuice"))["video_id"] == "Xq8uLs0e1ug"
    assert sent == [("192.0.2.30", "Xq8uLs0e1ug")]
    search = [r for r in fake.requests if r.url.path == "/results"]
    assert len(search) == 1 and search[0].url.params["search_query"] == "Beetlejuice"


def test_youtubes_search_never_goes_out_on_the_tvs_unchecked_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The TV's client has certificate checks off (its certificate is self-signed). The search
    used the same client, so whatever answered as youtube.com was believed."""
    fake = FakeTv(on=True)
    made: list[tuple[dict[str, Any], list[str]]] = []
    real = httpx.AsyncClient

    def make(**options: Any) -> httpx.AsyncClient:
        paths: list[str] = []
        made.append((options, paths))

        def handle(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return fake.handle(request)

        return real(transport=httpx.MockTransport(handle))

    settings = tmp_path / "tv.json"
    settings.write_text(json.dumps({"host": "192.0.2.30", "auth_token": TOKEN, "device_id": "penelope-x", "name": "the living room TV"}))
    clock = FakeClock()
    monkeypatch.setattr(httpx, "AsyncClient", make)
    tv = Television(str(settings), EmberLogger("ember-test", "error"), sleep=clock.sleep, clock=clock, cast=lambda host, video: None)

    async def play() -> dict[str, Any]:
        try:
            return await tv.play_youtube("bing crosby white christmas")
        finally:
            await tv.aclose()

    assert asyncio.run(play())["video_id"] == "Xq8uLs0e1ug"
    searched = [options for options, paths in made if "/results" in paths]
    assert len(searched) == 1 and searched[0].get("verify", True) is not False
    unchecked = [paths for options, paths in made if options.get("verify") is False]
    assert len(unchecked) == 1 and unchecked[0] and "/results" not in unchecked[0]  # the TV's own, and only the TV's


def test_app_names() -> None:
    assert find_app("amazon prime").name == "Prime Video" and find_app("HBO Max").name == "Max"
    assert find_app("paramount plus").name == "Paramount+" and find_app("the Netflix app").name == "Netflix"
    assert app_named({"NAME_SPACE": 4, "APP_ID": "128", "MESSAGE": "https://vizio.play.max.com/"}) == "Max"
    assert youtube_id("white christmas") is None and youtube_id("youtu.be/jNQXAC9IVRw") == "jNQXAC9IVRw"
