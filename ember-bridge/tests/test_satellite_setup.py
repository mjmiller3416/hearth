"""Giving a puck its encryption key (`adopt`) and the pucks' lines in `check`, against a fake puck."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import stat
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest

from ember_bridge.__main__ import main
from ember_bridge.config import SatelliteConfig, load_config
from ember_bridge.log import EmberLogger
from ember_bridge.satellite import LinkError, PuckInfo
from ember_bridge.satellite_setup import ZERO_KEY, adopt, check_satellites


class AdoptablePuck:
    """A puck's API as adoption meets it: which keys it lets in, and whether it keeps a new one."""

    def __init__(self, key: str | None = None) -> None:
        #: The key in its flash. None: fresh from the box (or factory reset).
        self.key = key
        #: False: firmware from before the all-zeros key (it only takes a first key unencrypted).
        self.takes_zero_key = True
        self.reachable = True
        self.keeps_keys = True
        #: The key each connection was made with ("" = none), in order.
        self.attempts: list[str] = []

    def factory(self, settings: SatelliteConfig, noise_psk: str | None) -> "_Connection":
        return _Connection(self, settings.encryption_key if noise_psk is None else noise_psk)


class _Connection:
    def __init__(self, puck: AdoptablePuck, used: str) -> None:
        self.puck = puck
        self.used = used

    async def connect(self, on_lost: Callable[[bool], Awaitable[None]]) -> None:
        puck = self.puck
        puck.attempts.append(self.used)
        if not puck.reachable:
            raise LinkError("unreachable")
        if puck.key is None:
            if self.used == "" or (self.used == ZERO_KEY and puck.takes_zero_key):
                return
            raise LinkError("bad_key" if puck.takes_zero_key else "no_encryption")
        if self.used == "":
            raise LinkError("needs_key")
        if self.used != puck.key:
            raise LinkError("bad_key")

    async def device_info(self) -> PuckInfo:
        return PuckInfo(name="home-assistant-voice-0a1b2c", friendly_name="Home Assistant Voice", esphome_version="2026.9.0", firmware="26.9.0", voice_flags=1)

    async def set_key(self, key: str) -> bool:
        if not self.puck.keeps_keys:
            return False
        self.puck.key = key
        return True

    async def disconnect(self) -> None:
        return None


def settings_file(tmp_path: Path, **entry: Any) -> Path:
    path = tmp_path / "config.json"
    data = {"bridge_token": "eb_keep-me", "model": "haiku", "satellites": [{"name": "kitchen", "host": "192.168.1.60", **entry}]}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def fresh_log() -> EmberLogger:
    """A logger made now, so its lines go to the stdout this test is capturing."""
    return EmberLogger(f"ember-setup-test-{secrets.token_hex(4)}", "info")


def run_adopt(path: Path, puck: AdoptablePuck, name: str = "kitchen") -> int:
    return asyncio.run(adopt(name, fresh_log(), path=path, link_factory=puck.factory))


def test_a_new_puck_is_given_a_key_that_is_saved_and_never_shown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = settings_file(tmp_path)
    puck = AdoptablePuck()
    assert run_adopt(path, puck) == 0

    key = puck.key
    assert key is not None and len(base64.b64decode(key)) == 32 and key != ZERO_KEY
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["satellites"] == [{"name": "kitchen", "host": "192.168.1.60", "encryption_key": key}]
    assert saved["bridge_token"] == "eb_keep-me" and saved["model"] == "haiku", "the other settings are kept"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert load_config(path).satellites[0].encryption_key == key
    # The all-zeros key to get in (so the real one travels encrypted), then the real one to be sure.
    assert puck.attempts == [ZERO_KEY, key]
    shown = capsys.readouterr()
    assert key not in shown.out + shown.err and "adopt.done" in shown.out


def test_firmware_from_before_the_zero_key_is_adopted_unencrypted(tmp_path: Path) -> None:
    puck = AdoptablePuck()
    puck.takes_zero_key = False
    assert run_adopt(settings_file(tmp_path), puck) == 0
    assert puck.attempts == [ZERO_KEY, "", puck.key]


def test_a_puck_already_adopted_is_left_alone(tmp_path: Path) -> None:
    path = settings_file(tmp_path, encryption_key="b25lIGtleSB0aGF0IGlzIGFscmVhZHkgc2V0ISEhISE=")
    before = path.read_text(encoding="utf-8")
    puck = AdoptablePuck(key="b25lIGtleSB0aGF0IGlzIGFscmVhZHkgc2V0ISEhISE=")
    assert run_adopt(path, puck) == 0
    assert puck.attempts == [puck.key] and path.read_text(encoding="utf-8") == before


def test_a_puck_with_someone_elses_key_needs_a_factory_reset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = settings_file(tmp_path)
    puck = AdoptablePuck(key="c29tZW9uZSBlbHNlJ3Mga2V5ISEhISEhISEhISEhISE=")
    assert run_adopt(path, puck) == 1
    assert puck.key == "c29tZW9uZSBlbHNlJ3Mga2V5ISEhISEhISEhISEhISE=", "its key is untouched"
    assert "encryption_key" not in json.loads(path.read_text(encoding="utf-8"))["satellites"][0], "no key is left claimed"
    assert "factory reset" in capsys.readouterr().out


def test_a_puck_that_is_off_changes_nothing(tmp_path: Path) -> None:
    path = settings_file(tmp_path)
    puck = AdoptablePuck()
    puck.reachable = False
    assert run_adopt(path, puck) == 1
    assert puck.attempts == [ZERO_KEY], "no point trying another way in"
    assert "encryption_key" not in json.loads(path.read_text(encoding="utf-8"))["satellites"][0]


def test_a_puck_that_refuses_the_key_changes_nothing(tmp_path: Path) -> None:
    path = settings_file(tmp_path)
    puck = AdoptablePuck()
    puck.keeps_keys = False  # firmware built with a key in its YAML
    assert run_adopt(path, puck) == 1
    assert puck.key is None and "encryption_key" not in json.loads(path.read_text(encoding="utf-8"))["satellites"][0]


def test_an_adoption_cut_short_is_finished_with_the_key_already_saved(tmp_path: Path) -> None:
    # The key is saved before the puck is given it. If the first run died in between, the
    # settings hold a key the puck never got: the next run hands over that same key.
    saved = "dGhlIGtleSBzYXZlZCBieSB0aGUgZmlyc3QgcnVuISE="
    path = settings_file(tmp_path, encryption_key=saved)
    puck = AdoptablePuck()
    assert run_adopt(path, puck) == 0
    assert puck.key == saved and puck.attempts == [saved, ZERO_KEY, saved]
    assert load_config(path).satellites[0].encryption_key == saved


def test_adopt_wants_a_name_that_is_in_the_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = settings_file(tmp_path)
    puck = AdoptablePuck()
    assert run_adopt(path, puck, name="garage") == 2 and puck.attempts == []
    monkeypatch.setenv("HEARTH_EMBER_CONFIG", str(path))
    assert main(["adopt"]) == 2


def test_check_says_how_each_puck_is(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "satellite_audio_url": "http://192.168.1.55:8455",
                "satellites": [
                    {"name": "kitchen", "host": "192.168.1.60", "encryption_key": "a2l0Y2hlbiBrZXkgYTJsMFkyaGxiaUJyWlhrZ1lUSnM="},
                    {"name": "den", "host": "192.168.1.61"},
                ],
            }
        ),
        encoding="utf-8",
    )
    config = load_config(path)
    puck = AdoptablePuck(key="a2l0Y2hlbiBrZXkgYTJsMFkyaGxiaUJyWlhrZ1lUSnM=")  # the den's puck has this key too: none is configured for it
    asyncio.run(check_satellites(config, fresh_log(), link_factory=puck.factory))
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if "check.satellite" in line]
    assert len(lines) == 3
    assert "check.satellite_audio ready=True" in lines[0] and "http://192.168.1.55:8455" in lines[0]
    assert "check.satellite ready=True" in lines[1] and "kitchen at 192.168.1.60:6053" in lines[1] and "firmware 26.9.0" in lines[1]
    assert "check.satellite ready=False" in lines[2] and "den at 192.168.1.61:6053" in lines[2] and "factory reset" in lines[2]
    assert "a2l0Y2hlbiBrZXkg" not in out
