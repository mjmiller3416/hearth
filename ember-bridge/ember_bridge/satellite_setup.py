"""Setting a Voice PE puck up from the command line (docs/ember-satellite.md).

NEVER RUN ON A REAL PUCK. Written from ESPHome's source; tested against a fake.

* `python -m ember_bridge adopt <name>` gives a puck its API encryption key. The stock
  firmware ships without one ("Uses key set by Home Assistant"): until a client sets one, it
  accepts a connection made with the well-known all-zeros key (and, on older firmware, an
  unencrypted one). Whoever connects first sets the key, it is stored in the puck's flash,
  and only a factory reset removes it. Adoption is that first connection: it makes a random
  key, saves it in the bridge's settings, hands it to the puck, and connects once more with
  it to be sure. The key is never printed.
* `python -m ember_bridge check` ends with one line per configured puck.

Nothing here is imported unless a puck is configured or `adopt` is run.
"""

from __future__ import annotations

import asyncio
import base64
import secrets
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from .config import Config, ConfigError, SatelliteConfig, load_config, read_raw, write_raw
from .log import EmberLogger
from .satellite import EsphomeLink, LinkError, PuckInfo

#: 32 zero bytes in base64: the key an unprovisioned ESPHome device accepts
#: (`aioesphomeapi.ZERO_NOISE_PSK`). With it the real key travels encrypted.
ZERO_KEY = base64.b64encode(bytes(32)).decode("ascii")
#: How long one connection attempt may take here (a person is waiting at a terminal).
ATTEMPT_SECONDS = 10.0

#: Makes a connection: (the puck's settings, the key to connect with or None for the configured one).
SetupLinkFactory = Callable[[SatelliteConfig, "str | None"], Any]

_HINTS = {
    "unreachable": "it didn't answer: is it powered, on Wi-Fi, and is `host` its address?",
    "needs_key": "it already has an encryption key and none is configured: factory reset it, then adopt it",
    "bad_key": "it has a different encryption key than the configured one: factory reset it, then adopt it again",
    "no_encryption": "it answered without encryption: its firmware has no API encryption, or no key yet (run adopt)",
    "no_library": "aioesphomeapi isn't installed: install requirements.txt into the bridge's venv",
    "timeout": "it didn't answer in time",
}


def _hint(reason: str) -> str:
    return _HINTS.get(reason, reason)


async def _hello(link: Any) -> PuckInfo:
    """Connect and ask the puck who it is. Raises LinkError (timeouts included)."""

    async def on_lost(_expected: bool) -> None:
        return None

    try:
        await asyncio.wait_for(link.connect(on_lost), ATTEMPT_SECONDS)
        return await asyncio.wait_for(link.device_info(), ATTEMPT_SECONDS)
    except asyncio.TimeoutError as exc:
        raise LinkError("timeout") from exc


async def _probe(factory: SetupLinkFactory, settings: SatelliteConfig, key: str | None) -> tuple[PuckInfo | None, str]:
    """Try one connection. Returns (who answered, "") or (None, why not)."""
    link: Any = None
    try:
        link = factory(settings, key)
        return await _hello(link), ""
    except LinkError as exc:
        return None, exc.reason
    finally:
        if link is not None:
            await link.disconnect()


def _entry(raw: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The satellite's own object in the settings file."""
    entries = raw.get("satellites")
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if isinstance(entry, dict) and str(entry.get("name") or "").strip().casefold() == name.casefold():
            return entry
    return None


async def adopt(name: str, log: EmberLogger, path: Path | None = None, link_factory: SetupLinkFactory | None = None) -> int:
    """Give the named puck an encryption key and save it in the settings. 0 when it is set."""
    factory: SetupLinkFactory = link_factory or EsphomeLink
    try:
        raw = read_raw(path)
        config = load_config(path)
    except ConfigError as exc:
        log.error("adopt.config", detail=str(exc))
        return 2
    entry = _entry(raw, name)
    settings = next((s for s in config.satellites if s.name.casefold() == name.casefold()), None)
    if entry is None or settings is None:
        known = ", ".join(s.name for s in config.satellites) or "none"
        log.error("adopt.unknown", detail=f'no satellite called "{name}" in the settings (there: {known}). Add it with its `name` and `host` first.')
        return 2

    # Already done? (Also how a run that was interrupted half-way finishes.)
    if settings.encryption_key:
        info, why = await _probe(factory, settings, None)
        if info is not None:
            log.info("adopt.already", satellite=settings.name, device=info.name, firmware=info.firmware, detail="the configured key works")
            return 0
        if why not in ("bad_key", "needs_key", "failed"):
            log.error("adopt.failed", satellite=settings.name, detail=_hint(why))
            return 1

    # The key is saved BEFORE the puck is given it: a key the puck took and the bridge lost
    # could only be undone by a factory reset.
    had_key = bool(settings.encryption_key)
    key = settings.encryption_key or base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    if not had_key:
        entry["encryption_key"] = key
        write_raw(raw, path)

    # The all-zeros key first (the real key then travels encrypted); firmware older than
    # ESPHome 2026.8 only takes it over an unencrypted connection.
    kept, why = False, "unreachable"
    for first_key in (ZERO_KEY, ""):
        link: Any = None
        try:
            link = factory(settings, first_key)
            await _hello(link)
            kept = bool(await asyncio.wait_for(link.set_key(key), ATTEMPT_SECONDS))
            why = "" if kept else "the puck refused the key"
        except LinkError as exc:
            why = exc.reason
        except asyncio.TimeoutError:
            why = "timeout"
        finally:
            if link is not None:
                await link.disconnect()
        if kept or why in ("unreachable", "timeout", "no_library"):
            break

    if not kept:
        if not had_key:
            # The puck never took it: don't leave the settings claiming a key.
            entry.pop("encryption_key", None)
            write_raw(raw, path)
        log.error("adopt.failed", satellite=settings.name, detail=_hint(why))
        return 1

    # Once more with the new key, to be sure of it. The puck drops other connections when
    # its key changes, so give it a moment.
    info, why = None, "unreachable"
    with_key = replace(settings, encryption_key=key)
    for _attempt in range(3):
        info, why = await _probe(factory, with_key, None)
        if info is not None:
            break
        await asyncio.sleep(1.0)
    if info is None:
        log.error("adopt.unverified", satellite=settings.name, detail=f"the puck took the key, but connecting with it failed ({_hint(why)}). The key is saved; run `check`.")
        return 1
    log.info("adopt.done", satellite=settings.name, device=info.name, firmware=info.firmware, esphome=info.esphome_version, detail="the key is set on the puck and saved in the settings")
    return 0


async def check_satellites(config: Config, log: EmberLogger, link_factory: SetupLinkFactory | None = None) -> None:
    """One `check.satellite` line per puck, and one for the address speech is fetched from.

    A puck that is off is a warning, not a failure: the bridge runs without it.
    """
    factory: SetupLinkFactory = link_factory or EsphomeLink
    if config.satellite_audio_url:
        log.info(
            "check.satellite_audio", ready=True,
            detail=f"pucks fetch speech from {config.satellite_audio_url} ({config.satellite_audio_format}); "
            f"the bridge listens on {config.satellite_audio_bind}:{config.satellite_audio_port}",
        )  # fmt: skip
    else:
        log.warning("check.satellite_audio", ready=False, detail="satellite_audio_url isn't set: a puck would hear nothing")
    for settings in config.satellites:
        info, why = await _probe(factory, settings, None)
        where = f"{settings.name} at {settings.host}:{settings.port}"
        if info is None:
            log.warning("check.satellite", ready=False, detail=f"{where}: {_hint(why)}")
            continue
        voice = "yes" if info.voice_flags & 1 else "NO"
        encrypted = "yes" if settings.encryption_key else "NO (run adopt)"
        log.info(
            "check.satellite", ready=True,
            detail=f"{where}: {info.friendly_name or info.name}, firmware {info.firmware or '?'}, "
            f"ESPHome {info.esphome_version or '?'}, voice assistant: {voice}, encrypted: {encrypted}",
        )  # fmt: skip
