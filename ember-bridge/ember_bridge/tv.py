"""The living room TV (a VIZIO SmartCast set), switched on and off over the home network.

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
    return client or httpx.AsyncClient(verify=False, timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=3.0))


class Television:
    """Reads whether the TV is on and switches it on or off."""

    def __init__(
        self,
        tv_file: str,
        log: EmberLogger,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        wake: Callable[[list[str], str, str], int] = send_wake,
    ) -> None:
        self.wake = wake
        self.path = Path(tv_file).expanduser() if tv_file else None
        self.log = log
        self.sleep = sleep
        self.clock = clock
        self._client = client
        self._owns_client = client is None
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

    async def _request(self, method: str, host: str, path: str, token: str, body: Any = None) -> Any:
        """One request to the TV. Raises `_Unreachable` when it doesn't answer."""
        if self._client is None:
            self._client = _http(None)
        try:
            response = await self._client.request(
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

    async def status(self) -> dict[str, Any]:
        """`{tv, on}`, or `{tv, on: false, answering: false}` when it doesn't answer."""
        host, token, name = self._require()
        try:
            on = await self._power(host, token)
        except _Unreachable:
            return {"tv": name, "on": False, "answering": False, "note": "The TV isn't answering: it is off and fully asleep, or unplugged."}
        if on is None:
            raise TvError("The TV answered, but not with whether it is on.")
        return {"tv": name, "on": on}

    async def set_power(self, on: bool) -> dict[str, Any]:
        """Turn the TV on or off. Already that way: nothing is pressed."""
        host, token, name = self._require()
        async with self._lock:
            try:
                now = await self._power(host, token)
            except _Unreachable:
                if not on:
                    return {"tv": name, "on": False, "changed": False, "note": "The TV isn't answering, so it is already off."}
                now = await self._wake(host, token)
                if now is True:
                    return {"tv": name, "on": True, "changed": True}
            if now is on:
                return {"tv": name, "on": on, "changed": False, "note": f"It was already {'on' if on else 'off'}."}
            try:
                answer = await self._request("PUT", host, KEY_PATH, token, key_body(POWER_ON if on else POWER_OFF))
            except _Unreachable:
                raise TvError("The TV stopped answering, so this was NOT done.") from None
            result = _status(answer)
            if result in ("REQUIRES_PAIRING", "INVALID_AUTH", "AUTH_REQUIRED", "BLOCKED"):
                self.log.warning("tv.refused", result=result)
                raise TvError(REFUSED_PAIRING)
            if result != "SUCCESS":
                self.log.warning("tv.refused", result=result)
                raise TvError("The TV refused that, so it was NOT done.")
            self.log.info("tv.power", on=on)
            # Waking takes the panel a few seconds; the key's "success" says only that it was pressed.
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
            return {"tv": name, "on": on, "changed": True, "note": "The TV took the button press but hasn't shown the change yet."}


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
