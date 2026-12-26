"""The living room TV (a VIZIO SmartCast set), over the home network: on and off, the
remote's buttons, its inputs, and the family's apps (opening them; a Netflix title; a YouTube
video).

Checked against the household's TV on 2026-12-13: model VQM65C-1004, SmartCast API 3.7.3,
answering at `https://<tv>:7345` with its own self-signed certificate.

* `GET /state/device/power_mode`: `ITEMS[0].VALUE` is 1 when the screen is on, 0 when it is
  off. Answers without pairing.
* `PUT /key_command/` `{"KEYLIST": [{"CODESET": 11, "CODE": 1, "ACTION": "KEYPRESS"}]}`:
  a press of the remote's power-on key (CODE 0 is power off, 2 the toggle). Needs the
  `AUTH` header; without it the TV answers `REQUIRES_PAIRING`.
* Pairing, once (`python -m ember_bridge tv-pair <ip>`, then `tv-pin <PIN>`):
  `PUT /pairing/start` `{DEVICE_ID, DEVICE_NAME}` puts a four-digit PIN on the TV and
  answers `PAIRING_REQ_TOKEN`; `PUT /pairing/pair` `{DEVICE_ID, CHALLENGE_TYPE: 1,
  RESPONSE_VALUE: <PIN>, PAIRING_REQ_TOKEN}` answers `AUTH_TOKEN`.

* `GET /menu_native/dynamic/tv_settings/network/network_information` (paired):
  `wlan_mac`, `rj45_mac`, `subnet_mask`, read once at pairing for Wake-on-LAN.

Turned off, the household's TV stops answering about 18 seconds later (its power mode is
Eco). A Wake-on-LAN packet to its Wi-Fi MAC then turns it on, picture and all, within about
4 seconds: sent from WSL to the TV's address and the subnet's broadcast address, both on UDP
port 9 and 7 (checked 2026-12-13, WSL's NAT passes it). That is how "on" works from off; the
power key is for a TV that is still answering.

Apps (2026-12-13, each tried on the TV): `PUT /app/launch` `{VALUE: {NAME_SPACE, APP_ID,
MESSAGE}}` opens one (`APPS`), `GET /app/current` says which is on screen. A Netflix title
opens when Netflix starts fresh with MESSAGE `m=https://api-global.netflix.com/catalog/
titles/movie/<id>&source_type=4` (movies and shows alike); a running Netflix is closed first
through the TV's DIAL server (`DELETE http://<tv>:56789/apps/Netflix/run`). Netflix's
profile screen still comes up and the remote's arrows don't reach it (OK does), so the
person picks their profile. YouTube takes no such link (it lands on its profile screen,
and DIAL's `v=` is ignored); a video plays by casting it to the TV's Chromecast (port 8009)
instead, signed out. The other apps open but take no title.

Inputs (read on the TV 2026-12-21): `GET .../devices/name_input` lists them, each with a socket
name (`NAME`, "HDMI-2") and the name given to it on the TV (`VALUE.NAME`, "XBOX"); `GET
.../devices/current_input` has the one on screen by its given name, and a `HASHVAL`. `PUT
.../devices/current_input` `{REQUEST: "MODIFY", VALUE: "HDMI-2", HASHVAL}` switches (pyvizio's
way). The apps' own input ("SMARTCAST") is reached with the home key.

Off unless `tv_file` names the JSON file the pairing wrote (`host`, `auth_token`,
`device_id`, `name`, `macs`, `broadcast`). The token stays in that file: nothing here logs it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

from .log import EmberLogger

PORT = 7345
POWER_PATH = "/state/device/power_mode"
KEY_PATH = "/key_command/"
PAIR_START_PATH = "/pairing/start"
PAIR_FINISH_PATH = "/pairing/pair"
NETWORK_PATH = "/menu_native/dynamic/tv_settings/network/network_information"
INPUTS_PATH = "/menu_native/dynamic/tv_settings/devices/name_input"
CURRENT_INPUT_PATH = "/menu_native/dynamic/tv_settings/devices/current_input"
LAUNCH_PATH = "/app/launch"
CURRENT_APP_PATH = "/app/current"
#: The TV's DIAL server (used to close Netflix, so a link to a title opens it fresh).
DIAL_PORT = 56789
#: The TV's built-in Chromecast.
CAST_PORT = 8009
YOUTUBE_SEARCH_URL = "https://www.youtube.com/results"
#: After Netflix is closed, before it is opened again on a title.
NETFLIX_CLOSE_SECONDS = 2.0
#: After the TV comes on, before an app is opened on it.
APPS_READY_SECONDS = 4.0
#: How long a TV switched off moments ago is given to finish going to sleep (it took 16 to
#: 18 seconds on 2026-12-13) before it is woken.
SETTLE_SECONDS = 25.0
#: Skipping ahead or back scrubs this long per press before play is pressed.
SCRUB_SECONDS = 2.0
#: Most presses of one button in one go.
MAX_PRESSES = 10
#: Wake-on-LAN's usual ports.
WOL_PORTS = (9, 7)
#: How long a woken TV is given to come back on the network.
WAKE_SECONDS = 20.0
#: The remote's power keys.
POWER_CODESET = 11
POWER_OFF, POWER_ON = 0, 1
#: The TV is on the same network: a request that takes longer than this is not coming back.
TIMEOUT_SECONDS = 5.0
#: How long a change is watched for before it is reported as asked but not seen.
CONFIRM_SECONDS = 10.0
CONFIRM_EVERY_SECONDS = 1.0
#: The name the TV shows in its list of paired devices.
DEVICE_NAME = "Penelope"
DEFAULT_NAME = "the living room TV"

#: What the TV tools answer while there is no pairing.
NOT_SET_UP = (
    "The TV isn't set up yet. A grown-up needs to pair it once from the home server: run "
    "python -m ember_bridge tv-pair with the TV's address while the TV is on, then type the "
    "PIN it shows with python -m ember_bridge tv-pin."
)
ASLEEP = (
    "The TV didn't wake up, so it was NOT turned on. It may be unplugged or off its Wi-Fi; "
    "the remote will still work."
)
#: Paired before the bridge learned the TV's network address: it can't be woken from deep sleep.
NO_MAC = (
    "The TV is fully asleep and Penelope doesn't know how to wake it, so it was NOT turned on. "
    "A grown-up can fix that by pairing it again (python -m ember_bridge tv-pair)."
)
REFUSED_PAIRING = (
    "The TV no longer accepts Penelope's pairing, so this was NOT done. A grown-up needs to pair "
    "it again (python -m ember_bridge tv-pair)."
)


class TvError(Exception):
    """Something to tell the person in plain words (the message is fit to be read out)."""


class _Unreachable(Exception):
    """The TV didn't answer at all (off in Eco mode, unplugged, or at another address)."""


def _status(body: Any) -> str:
    """The `STATUS.RESULT` of a SmartCast answer ("SUCCESS", "REQUIRES_PAIRING", ...)."""
    status = body.get("STATUS") if isinstance(body, dict) else None
    result = status.get("RESULT") if isinstance(status, dict) else None
    return str(result or "").upper()


def _item(body: Any) -> dict[str, Any]:
    """The answer's single item (`ITEM`, or the first of `ITEMS`)."""
    if not isinstance(body, dict):
        return {}
    item = body.get("ITEM")
    if isinstance(item, dict):
        return item
    items = body.get("ITEMS")
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0]
    return {}


def power_from(body: Any) -> bool | None:
    """On (True) or off (False) from a `power_mode` answer; None when it doesn't say."""
    if _status(body) != "SUCCESS":
        return None
    value = _item(body).get("VALUE")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value == 1


def key_body(code: int) -> dict[str, Any]:
    """One press of a power key."""
    return {"KEYLIST": [{"CODESET": POWER_CODESET, "CODE": code, "ACTION": "KEYPRESS"}]}


def _mac_bytes(mac: str) -> bytes | None:
    digits = re.sub(r"[^0-9a-fA-F]", "", mac or "")
    return bytes.fromhex(digits) if len(digits) == 12 else None


def magic_packet(mac: str) -> bytes:
    """Wake-on-LAN's magic packet: six 0xFF bytes, then the MAC sixteen times."""
    raw = _mac_bytes(mac)
    if raw is None:
        raise ValueError("not a MAC address")
    return b"\xff" * 6 + raw * 16


def send_wake(macs: list[str], host: str, broadcast: str) -> int:
    """Send the magic packet for every MAC to the TV's address and the broadcast address.
    Returns how many were sent (a send that fails is skipped)."""
    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for mac in macs:
            if _mac_bytes(mac) is None:
                continue
            for target in dict.fromkeys(t for t in (host, broadcast) if t):
                for port in WOL_PORTS:
                    try:
                        sock.sendto(magic_packet(mac), (target, port))
                        sent += 1
                    except OSError:
                        pass
    return sent


def network_from(body: Any, host: str) -> dict[str, Any]:
    """`{macs, broadcast}` from the TV's network information (Wi-Fi's MAC first when that is
    how it is connected). {} when it doesn't say."""
    values: dict[str, str] = {}
    for item in (body.get("ITEMS") if isinstance(body, dict) else None) or []:
        if isinstance(item, dict) and isinstance(item.get("CNAME"), str) and isinstance(item.get("VALUE"), str):
            values[item["CNAME"]] = item["VALUE"]
    macs = [values[key] for key in ("wlan_mac", "rj45_mac") if _mac_bytes(values.get(key, ""))]
    if "wifi" not in values.get("connection_type", "").lower():
        macs.reverse()
    if not macs:
        return {}
    out: dict[str, Any] = {"macs": macs}
    try:
        out["broadcast"] = str(ipaddress.ip_network(f"{host}/{values.get('subnet_mask') or '255.255.255.0'}", strict=False).broadcast_address)
    except ValueError:
        pass
    return out


def read_tv_file(path: Path) -> dict[str, Any]:
    """The pairing file as a dict ({} when it is missing or unreadable)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_tv_file(path: Path, data: dict[str, Any]) -> None:
    """Write the pairing file whole, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tv-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2)
            out.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _http(client: httpx.AsyncClient | None) -> httpx.AsyncClient:
    # The TV's certificate is its own, self-signed: there is nothing to check it against.
    # Connect quickly: the TV is on the same network, and a TV asleep never answers at all.
    return client or httpx.AsyncClient(verify=False, timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=1.5))


@dataclass(frozen=True)
class App:
    """One app the TV can open: its name, how SmartCast launches it, and what people call it."""

    key: str
    name: str
    name_space: int
    app_id: str
    #: What people say for it, after `tidy_name` ("disney plus", "disney").
    aliases: tuple[str, ...] = ()


#: The family's apps (Mitchell, 2026-12-13). Launch ids are Vizio's own table
#: (scfs.vizio.com/appservice/app_availability_prod.json, Prime's MT5586 entry); every one was
#: opened on the household's TV that evening. Add one by finding it in that table.
APPS: dict[str, App] = {
    "netflix": App("netflix", "Netflix", 3, "1", ("netflix",)),
    "youtube": App("youtube", "YouTube", 5, "1", ("youtube", "you tube")),
    "prime": App("prime", "Prime Video", 3, "3", ("prime video", "prime", "amazon prime", "amazon prime video", "amazon")),
    "disney": App("disney", "Disney+", 2, "75", ("disney plus", "disney", "disney+")),
    "paramount": App("paramount", "Paramount+", 2, "37", ("paramount plus", "paramount", "paramount+")),
    "peacock": App("peacock", "Peacock", 2, "88", ("peacock",)),
    "max": App("max", "Max", 2, "128", ("max", "hbo max", "hbo")),
}

#: How the TV reports each app on screen (`/app/current`), which is not always how it is
#: launched (Max is launched as namespace 2 and reported as namespace 4 with a web address).
_ON_SCREEN: dict[tuple[int, str], str] = {
    (3, "1"): "Netflix", (5, "1"): "YouTube", (3, "3"): "Prime Video", (4, "75"): "Disney+",
    (4, "37"): "Paramount+", (4, "88"): "Peacock", (4, "128"): "Max", (2, "75"): "Disney+",
    (2, "37"): "Paramount+", (2, "88"): "Peacock", (2, "128"): "Max",
}  # fmt: skip

#: The remote's buttons Penelope may press: (codeset, code), from pyvizio's table. Play, pause,
#: skipping and both volumes were tried on the household's TV (in Max; the volume reaches the
#: sound bar). The arrows do NOT reach Netflix (tried on its profile screen); OK does.
BUTTONS: dict[str, tuple[int, int]] = {
    "play": (2, 3),
    "pause": (2, 2),
    "skip_ahead": (2, 0),
    "skip_back": (2, 1),
    "volume_up": (5, 1),
    "volume_down": (5, 0),
    "mute": (5, 4),
    "home": (4, 15),
    "back": (4, 0),
    "ok": (3, 2),
    "up": (3, 8),
    "down": (3, 0),
    "left": (3, 1),
    "right": (3, 7),
}


#: Apps where "play" is the OK button. Max took the play key four times without starting a
#: paused movie, and OK started it (2026-12-25). OK can also pause, so it is pressed once.
OK_TO_PLAY = frozenset({"Max"})


def tidy_name(text: str) -> str:
    """Lower case, "+" as "plus", no punctuation: the form app aliases are written in."""
    text = (text or "").lower().replace("+", " plus ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", text)).strip()


def find_app(wanted: Any) -> App:
    """The app a request names ("Disney+", "amazon prime", "netflix")."""
    said = tidy_name(wanted) if isinstance(wanted, str) else ""
    said = re.sub(r"^(?:the )|(?: app)$", "", said).strip()
    for app in APPS.values():
        if said == app.key or said in app.aliases:
            return app
    raise TvError(f"I can't open {wanted} on the TV. I can open: {', '.join(a.name for a in APPS.values())}.")


def app_named(value: dict[str, Any]) -> str | None:
    """The app's name from `/app/current`'s value; "the TV's home screen" for the home page."""
    try:
        where = (int(value.get("NAME_SPACE")), str(value.get("APP_ID")))
    except (TypeError, ValueError):
        return None
    if where == (4, "1") and "home" in str(value.get("MESSAGE") or ""):
        return "the TV's home screen"
    return _ON_SCREEN.get(where)


@dataclass(frozen=True)
class TvInput:
    """One of the TV's inputs: its menu key ("hdmi2"), its socket ("HDMI-2") and the name given
    to it on the TV ("XBOX"; the socket's own name when nobody gave it one)."""

    key: str
    socket: str
    label: str

    @property
    def said(self) -> str:
        """How it is told to a person: "XBOX (HDMI-2)", or just "HDMI-3"."""
        return self.label if self.label.lower() == self.socket.lower() else f"{self.label} ({self.socket})"


#: The apps' own input: not a socket, reached with the remote's home key.
APPS_INPUT = "cast"
#: What people call inputs, beside the names the TV itself has for them (`_input_name`'s form).
_INPUT_ALIASES: dict[str, tuple[str, ...]] = {
    APPS_INPUT: ("smartcast", "apps", "home", "homescreen"),
    "tuner": ("tv", "livetv", "antenna", "cable", "tuner"),
    "comp": ("comp", "composite", "component", "av"),
}
_INPUT_NUMBERS = {"one": "1", "two": "2", "to": "2", "too": "2", "three": "3", "four": "4"}


def _input_name(text: Any) -> str:
    """The form input names are compared in: "HDMI two", "HDMI-2" and "hdmi 2 input" are "hdmi2"."""
    said = tidy_name(text) if isinstance(text, str) else ""
    said = re.sub(r"^(?:the )|(?: input)$", "", said)
    said = re.sub(r"^hdmi (one|two|to|too|three|four)$", lambda m: f"hdmi{_INPUT_NUMBERS[m.group(1)]}", said)
    return said.replace(" ", "")


def inputs_from(body: Any) -> list[TvInput]:
    """The TV's inputs from its `name_input` answer ([] when it doesn't say)."""
    found = []
    for item in (body.get("ITEMS") if isinstance(body, dict) else None) or []:
        if not isinstance(item, dict) or not isinstance(item.get("CNAME"), str) or not isinstance(item.get("NAME"), str):
            continue
        value = item.get("VALUE")
        label = value.get("NAME") if isinstance(value, dict) else value
        found.append(TvInput(item["CNAME"], item["NAME"], label.strip() if isinstance(label, str) and label.strip() else item["NAME"]))
    return found


def find_input(wanted: Any, inputs: list[TvInput]) -> TvInput:
    """The input a request names. The names given on the TV come first, then the sockets, then
    what people call them."""
    said = _input_name(wanted)
    if said:
        for names in (lambda i: (i.label,), lambda i: (i.socket, i.key), lambda i: _INPUT_ALIASES.get(i.key, ())):
            for entry in inputs:
                if said in [_input_name(name) for name in names(entry)]:
                    return entry
    raise TvError(f"The TV has no input called {wanted}. Its inputs are: {', '.join(i.said for i in inputs)}.")


def netflix_id(title: Any) -> str:
    """A Netflix title's number from itself or a netflix.com/title/ or /watch/ address."""
    text = str(title or "").strip()
    found = re.search(r"netflix\.com/(?:[a-z-]+/)?(?:title|watch)/(\d{5,10})", text) or re.fullmatch(r"(\d{5,10})", text)
    if not found:
        raise TvError("Give the Netflix title's number, from its netflix.com/title/ address.")
    return found.group(1)


def youtube_id(video: str) -> str | None:
    """A video id from a youtube.com / youtu.be address; None for anything else, which is
    then searched for.

    A bare id is not taken as one (2026-12-13). It was, when it was 11 characters with a
    capital or a digit: "Beetlejuice", "Ratatouille" and "Oppenheimer" are that, and were
    cast as videos that don't exist. A real id said as words finds its video by search.
    """
    found = re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})", video.strip())
    return found.group(1) if found else None


def cast_youtube(host: str, video_id: str) -> None:
    """Play a video on the TV's built-in Chromecast with YouTube's own cast receiver (blocking:
    run it in a thread). pychromecast is imported here so nothing loads it until a video is
    asked for. Checked 2026-12-13: about 8 seconds, and YouTube plays it signed out."""
    import pychromecast  # type: ignore[import-not-found]
    from pychromecast.controllers.youtube import YouTubeController  # type: ignore[import-not-found]

    cast = pychromecast.get_chromecast_from_host((host, CAST_PORT, None, None, None))
    try:
        cast.wait(timeout=10)
        controller = YouTubeController()
        cast.register_handler(controller)
        controller.play_video(video_id)
    finally:
        cast.disconnect(timeout=5)


class Television:
    """Reads whether the TV is on, switches it on or off, presses its remote's buttons and opens
    its apps."""

    def __init__(
        self,
        tv_file: str,
        log: EmberLogger,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        wake: Callable[[list[str], str, str], int] = send_wake,
        cast: Callable[[str, str], Any] | None = None,
        web: httpx.AsyncClient | None = None,
    ) -> None:
        self.wake = wake
        #: Plays a YouTube video on the TV's built-in Chromecast: (host, video id). Runs in a thread.
        self.cast = cast or cast_youtube
        self.path = Path(tv_file).expanduser() if tv_file else None
        self.log = log
        self.sleep = sleep
        self.clock = clock
        self._client = client
        self._owns_client = client is None
        #: For anything that isn't the TV (YouTube's search). Its own client, because the
        #: TV's has certificate checks off. A test's one fake client serves both.
        self._web = web or client
        self._owns_web = self._web is None
        #: One change at a time: two "turn it on"s at once would press the key twice.
        self._lock = asyncio.Lock()

    def _settings(self) -> tuple[str, str, str] | None:
        """(host, auth token, name), or None when the TV isn't paired."""
        if self.path is None:
            return None
        data = read_tv_file(self.path)
        host, token = str(data.get("host") or "").strip(), str(data.get("auth_token") or "").strip()
        name = str(data.get("name") or "").strip() or DEFAULT_NAME
        return (host, token, name) if host and token else None

    @property
    def configured(self) -> bool:
        """True when the pairing file has an address and a token."""
        return self._settings() is not None

    async def aclose(self) -> None:
        """Close the connections this object opened."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        if self._web is not None and self._owns_web:
            await self._web.aclose()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = _http(None)
        return self._client

    def _web_http(self) -> httpx.AsyncClient:
        """The client for the open internet, which checks certificates as usual.

        YouTube's search went out on the TV's client until 2026-12-13, and that one has the
        checks off (the TV's certificate is self-signed): anything on the way could have
        answered as youtube.com and chosen what plays on the family's TV.
        """
        if self._web is None:
            self._web = httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0))
        return self._web

    async def _request(self, method: str, host: str, path: str, token: str, body: Any = None) -> Any:
        """One request to the TV. Raises `_Unreachable` when it doesn't answer."""
        try:
            response = await self._http().request(
                method, f"https://{host}:{PORT}{path}", headers={"AUTH": token}, json=body
            )
            return response.json()
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            # Never the exception's text: it carries the request, and the request the token.
            self.log.info("tv.unreachable", path=path, why=type(exc).__name__)
            raise _Unreachable from exc

    async def _power(self, host: str, token: str) -> bool | None:
        return power_from(await self._request("GET", host, POWER_PATH, token))

    def _require(self) -> tuple[str, str, str]:
        settings = self._settings()
        if settings is None:
            raise TvError(NOT_SET_UP)
        return settings

    async def _keys(self, host: str, token: str, keys: list[tuple[int, int]]) -> None:
        """Press remote buttons, in order."""
        body = {"KEYLIST": [{"CODESET": codeset, "CODE": code, "ACTION": "KEYPRESS"} for codeset, code in keys]}
        try:
            answer = await self._request("PUT", host, KEY_PATH, token, body)
        except _Unreachable:
            raise TvError("The TV isn't answering, so this was NOT done. It may be off.") from None
        self._check(answer)

    def _check(self, answer: Any) -> None:
        """Raise when the TV refused a command."""
        result = _status(answer)
        if result in ("REQUIRES_PAIRING", "INVALID_AUTH", "AUTH_REQUIRED", "BLOCKED"):
            self.log.warning("tv.refused", result=result)
            raise TvError(REFUSED_PAIRING)
        if result != "SUCCESS":
            self.log.warning("tv.refused", result=result)
            raise TvError("The TV refused that, so it was NOT done.")

    async def _wake(self, host: str, token: str) -> bool | None:
        """Wake a TV that is off the network; its power state once it answers again."""
        data = read_tv_file(self.path) if self.path else {}
        macs = [m for m in data.get("macs") or [] if isinstance(m, str)]
        if not macs:
            raise TvError(NO_MAC)
        sent = self.wake(macs, host, str(data.get("broadcast") or ""))
        self.log.info("tv.wake", packets=sent)
        ends = self.clock() + WAKE_SECONDS
        while self.clock() < ends:
            await self.sleep(CONFIRM_EVERY_SECONDS)
            try:
                return await self._power(host, token)
            except _Unreachable:
                continue
        self.log.warning("tv.did_not_wake")
        raise TvError(ASLEEP)

    async def _gone(self, host: str, token: str) -> bool:
        """Wait for a TV that is switching off to leave the network. True once it has."""
        ends = self.clock() + SETTLE_SECONDS
        while self.clock() < ends:
            await self.sleep(CONFIRM_EVERY_SECONDS)
            try:
                if await self._power(host, token) is True:
                    return False  # someone turned it on meanwhile
            except _Unreachable:
                return True
        return False

    # ------------------------------------------------------------------ what the tools do

    async def status(self) -> dict[str, Any]:
        """`{tv, on, app, input, inputs}` (`app`: what is on screen when known, left out while
        another input is showing), or `{tv, on: false, answering: false}` when it doesn't answer."""
        host, token, name = self._require()
        try:
            on = await self._power(host, token)
        except _Unreachable:
            return {"tv": name, "on": False, "answering": False, "note": "The TV is off."}
        if on is None:
            raise TvError("The TV answered, but not with whether it is on.")
        out: dict[str, Any] = {"tv": name, "on": on}
        if on:
            inputs, showing = await self._inputs(host, token)
            if inputs:
                out["inputs"] = [i.said for i in inputs]
            if showing:
                out["input"] = showing.said
            app = await self._current_app(host, token) if showing is None or showing.key == APPS_INPUT else None
            if app:
                out["app"] = app
        return out

    async def _inputs(self, host: str, token: str) -> tuple[list[TvInput], TvInput | None]:
        """The TV's inputs and the one on screen ([] and None for what it doesn't say)."""
        try:
            inputs = inputs_from(await self._request("GET", host, INPUTS_PATH, token))
            return inputs, self._showing(await self._request("GET", host, CURRENT_INPUT_PATH, token), inputs)
        except _Unreachable:
            return [], None

    @staticmethod
    def _showing(answer: Any, inputs: list[TvInput]) -> TvInput | None:
        """The input a `current_input` answer names (by its given name on the household's TV)."""
        value = _item(answer).get("VALUE")
        if not isinstance(value, str):
            return None
        try:
            return find_input(value, inputs)
        except TvError:
            return None

    async def _current_app(self, host: str, token: str) -> str | None:
        """The app on screen, by its name in `APPS` ("the TV's home screen" for the home page)."""
        try:
            value = _item(await self._request("GET", host, CURRENT_APP_PATH, token)).get("VALUE")
        except _Unreachable:
            return None
        return app_named(value) if isinstance(value, dict) else None

    async def set_power(self, on: bool) -> dict[str, Any]:
        """Turn the TV on or off. Already that way: nothing is pressed.

        On from off: a TV off the network (asleep, the usual case) is woken with Wake-on-LAN,
        which turns it on. A TV that answers "off" was switched off moments ago and is going
        to sleep: pressing power-on then was ignored, and the Wake-on-LAN after it brought the
        TV back with its sound but no picture (2026-12-13). So it is left to finish going to
        sleep first and then woken the usual way."""
        host, token, name = self._require()
        async with self._lock:
            try:
                now = await self._power(host, token)
            except _Unreachable:
                if not on:
                    return {"tv": name, "on": False, "changed": False, "note": "It was already off."}
                now = None
                if await self._wake(host, token) is True:
                    self.log.info("tv.power", on=True, by="wake")
                    return {"tv": name, "on": True, "changed": True}
            if now is on:
                return {"tv": name, "on": on, "changed": False, "note": f"It was already {'on' if on else 'off'}."}
            if on and now is False:
                self.log.info("tv.settling")
                if await self._gone(host, token):
                    if await self._wake(host, token) is True:
                        self.log.info("tv.power", on=True, by="wake")
                        return {"tv": name, "on": True, "changed": True}
            await self._keys(host, token, [(POWER_CODESET, POWER_ON if on else POWER_OFF)])
            self.log.info("tv.power", on=on, by="key")
            ends = self.clock() + CONFIRM_SECONDS
            while self.clock() < ends:
                await self.sleep(CONFIRM_EVERY_SECONDS)
                try:
                    if await self._power(host, token) is on:
                        return {"tv": name, "on": on, "changed": True}
                except _Unreachable:
                    if not on:
                        return {"tv": name, "on": False, "changed": True}
            self.log.warning("tv.not_confirmed", on=on)
            raise TvError(f"The TV didn't turn {'on' if on else 'off'}, so this was NOT done. The remote will still work.")

    async def _ready(self, host: str, token: str) -> None:
        """Turn the TV on first when it is off (opening an app on a dark TV does nothing)."""
        try:
            on = await self._power(host, token)
        except _Unreachable:
            on = False
        if on is not True:
            await self.set_power(True)
            await self.sleep(APPS_READY_SECONDS)

    async def press(self, button: Any, times: Any = 1) -> dict[str, Any]:
        """Press one of `BUTTONS`, `times` times. Skipping ahead or back scrubs until play is
        pressed (Max kept fast-forwarding), so play follows it after `SCRUB_SECONDS` a press."""
        host, token, name = self._require()
        if not isinstance(button, str) or button not in BUTTONS:
            raise TvError(f"There is no TV button called {button}. The buttons are: {', '.join(BUTTONS)}.")
        count = times if isinstance(times, int) and not isinstance(times, bool) else 1
        count = max(1, min(MAX_PRESSES, count))
        if button in ("skip_ahead", "skip_back"):
            await self._keys(host, token, [BUTTONS[button]])
            await self.sleep(SCRUB_SECONDS * count)
            await self._keys(host, token, [BUTTONS["play"]])
        else:
            pressed = button
            if button == "play" and await self._current_app(host, token) in OK_TO_PLAY:
                pressed, count = "ok", 1
            await self._keys(host, token, [BUTTONS[pressed]] * count)
        self.log.info("tv.button", button=button, times=count)
        return {"tv": name, "pressed": button, "times": count}

    async def set_input(self, wanted: Any) -> dict[str, Any]:
        """Switch the TV to an input, by the name given to it on the TV ("Xbox"), its socket
        ("HDMI 2") or what people call it (the TV is turned on first if it is off). Reported
        done only once the TV says that input is showing."""
        host, token, name = self._require()
        await self._ready(host, token)
        async with self._lock:
            try:
                inputs = inputs_from(await self._request("GET", host, INPUTS_PATH, token))
                if not inputs:
                    raise TvError("The TV didn't say which inputs it has, so this was NOT done.")
                entry = find_input(wanted, inputs)
                current = await self._request("GET", host, CURRENT_INPUT_PATH, token)
                if self._showing(current, inputs) == entry:
                    return {"tv": name, "input": entry.said, "changed": False, "note": "It was already on that input."}
                if entry.key == APPS_INPUT:
                    await self._keys(host, token, [BUTTONS["home"]])
                else:
                    # The hash says which value is being changed: always the one just read.
                    body = {"REQUEST": "MODIFY", "VALUE": entry.socket, "HASHVAL": _item(current).get("HASHVAL")}
                    self._check(await self._request("PUT", host, CURRENT_INPUT_PATH, token, body))
            except _Unreachable:
                raise TvError("The TV isn't answering, so the input may not have changed.") from None
            self.log.info("tv.input", input=entry.key)
            ends = self.clock() + CONFIRM_SECONDS
            while self.clock() < ends:
                await self.sleep(CONFIRM_EVERY_SECONDS)
                try:
                    if self._showing(await self._request("GET", host, CURRENT_INPUT_PATH, token), inputs) == entry:
                        return {"tv": name, "input": entry.said, "changed": True}
                except _Unreachable:
                    continue
            self.log.warning("tv.input_not_confirmed", input=entry.key)
            raise TvError(f"The TV didn't switch to {entry.said}. The remote will still work.")

    async def open_app(self, app: Any) -> dict[str, Any]:
        """Open one of `APPS` (the TV is turned on first if it is off)."""
        host, token, name = self._require()
        entry = find_app(app)
        await self._ready(host, token)
        await self._launch(host, token, entry, None)
        return {"tv": name, "opened": entry.name}

    async def _launch(self, host: str, token: str, app: App, message: str | None) -> None:
        body = {"VALUE": {"NAME_SPACE": app.name_space, "APP_ID": app.app_id, "MESSAGE": message}}
        try:
            answer = await self._request("PUT", host, LAUNCH_PATH, token, body)
        except _Unreachable:
            raise TvError("The TV isn't answering, so the app was NOT opened.") from None
        self._check(answer)
        self.log.info("tv.app", app=app.key, deep_link=message is not None)

    async def play_netflix(self, title: Any) -> dict[str, Any]:
        """Open Netflix on one title (its id, or a netflix.com/title or /watch address). Netflix
        follows the link only when it starts fresh, so a running Netflix is closed first (DIAL).
        It may still ask whose profile it is: the person picks that with the remote."""
        host, token, name = self._require()
        title_id = netflix_id(title)
        await self._ready(host, token)
        try:
            await self._http().delete(f"http://{host}:{DIAL_PORT}/apps/Netflix/run", timeout=4.0)
        except httpx.HTTPError:
            pass  # not running, or DIAL asleep: the launch below still opens it
        await self.sleep(NETFLIX_CLOSE_SECONDS)
        message = f"m=https://api-global.netflix.com/catalog/titles/movie/{title_id}&source_type=4"
        await self._launch(host, token, APPS["netflix"], message)
        return {"tv": name, "opened": "Netflix", "title_id": title_id, "note": "Netflix may first ask whose profile it is."}

    async def play_youtube(self, video: Any) -> dict[str, Any]:
        """Play a YouTube video (a youtube.com or youtu.be address, or words to search for) by
        casting it to the TV's built-in Chromecast. It plays signed out, as a phone's cast
        without a YouTube account would."""
        host, token, name = self._require()
        if not isinstance(video, str) or not video.strip():
            raise TvError("Say which YouTube video: what to search for, or its address.")
        video_id = youtube_id(video) or await self._youtube_search(video)
        await self._ready(host, token)
        try:
            await asyncio.to_thread(self.cast, host, video_id)
        except Exception as exc:  # the cast library's own errors
            self.log.warning("tv.cast_failed", why=type(exc).__name__)
            raise TvError("The video couldn't be sent to the TV, so it is NOT playing.") from None
        self.log.info("tv.youtube")
        return {"tv": name, "playing": "YouTube", "video_id": video_id}

    async def _youtube_search(self, words: str) -> str:
        """The first video YouTube's own search page lists for `words` (only the words go out)."""
        try:
            response = await self._web_http().get(
                YOUTUBE_SEARCH_URL, params={"search_query": words.strip()[:120]},
                headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US"}, timeout=8.0,
            )  # fmt: skip
        except httpx.HTTPError:
            raise TvError("YouTube's search couldn't be reached, so nothing is playing.") from None
        found = re.search(r'"videoRenderer":\{"videoId":"([\w-]{11})"', response.text) or re.search(r'"videoId":"([\w-]{11})"', response.text)
        if not found:
            raise TvError(f"YouTube found nothing for {words.strip()}.")
        return found.group(1)


# ------------------------------------------------------------------ pairing (the command line)


async def pair_start(host: str, path: Path, client: httpx.AsyncClient | None = None) -> None:
    """Ask the TV to show a PIN, and keep what finishing needs in the pairing file."""
    data = read_tv_file(path)
    device_id = str(data.get("device_id") or f"penelope-{uuid.uuid4().hex[:12]}")
    http = _http(client)
    try:
        response = await http.put(
            f"https://{host}:{PORT}{PAIR_START_PATH}", json={"DEVICE_ID": device_id, "DEVICE_NAME": DEVICE_NAME}
        )
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise TvError(f"The TV at {host} didn't answer ({type(exc).__name__}). Is it on, and is that its address?") from None
    finally:
        if client is None:
            await http.aclose()
    item = _item(body)
    if _status(body) != "SUCCESS" or not isinstance(item.get("PAIRING_REQ_TOKEN"), int):
        raise TvError(f"The TV wouldn't start pairing ({_status(body) or 'no answer'}). Turn it on and try again.")
    data.update(
        host=host,
        device_id=device_id,
        pending={"pairing_req_token": item["PAIRING_REQ_TOKEN"], "challenge_type": int(item.get("CHALLENGE_TYPE") or 1)},
    )
    data.setdefault("name", DEFAULT_NAME)
    write_tv_file(path, data)


async def pair_finish(pin: str, path: Path, client: httpx.AsyncClient | None = None) -> None:
    """Send the PIN the TV shows; keep the token it answers with."""
    data = read_tv_file(path)
    pending = data.get("pending")
    if not isinstance(pending, dict) or not data.get("host") or not data.get("device_id"):
        raise TvError("No pairing is waiting: run tv-pair with the TV's address first.")
    http = _http(client)
    try:
        response = await http.put(
            f"https://{data['host']}:{PORT}{PAIR_FINISH_PATH}",
            json={
                "DEVICE_ID": data["device_id"],
                "CHALLENGE_TYPE": pending.get("challenge_type", 1),
                "RESPONSE_VALUE": pin.strip(),
                "PAIRING_REQ_TOKEN": pending.get("pairing_req_token"),
            },
        )
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise TvError(f"The TV didn't answer ({type(exc).__name__}).") from None
    finally:
        if client is None:
            await http.aclose()
    token = _item(body).get("AUTH_TOKEN")
    if _status(body) != "SUCCESS" or not isinstance(token, str) or not token:
        raise TvError(f"The TV didn't accept that PIN ({_status(body) or 'no answer'}). Run tv-pair again for a new one.")
    data.pop("pending", None)
    data["auth_token"] = token
    data.update(await learn_network(data["host"], token, client))
    write_tv_file(path, data)


async def learn_network(host: str, token: str, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """The TV's MACs and broadcast address, for waking it ({} when it won't say)."""
    http = _http(client)
    try:
        response = await http.get(f"https://{host}:{PORT}{NETWORK_PATH}", headers={"AUTH": token})
        return network_from(response.json(), host)
    except (httpx.HTTPError, ValueError):
        return {}
    finally:
        if client is None:
            await http.aclose()
