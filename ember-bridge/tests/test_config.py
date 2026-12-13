"""The settings file and the `token` command."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ember_bridge.config import DEFAULT_HUB_URL, Config, ConfigError, load_config, make_token, token_digest
from ember_bridge.log import EmberLogger

ROOT = Path(__file__).resolve().parent.parent


def run_cli(config_file: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ember_bridge", *args],
        cwd=ROOT,
        env={"HEARTH_EMBER_CONFIG": str(config_file), "PATH": "/usr/bin:/bin", "HOME": str(config_file.parent)},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_defaults_when_there_is_no_file(tmp_path: Path) -> None:
    config = load_config(tmp_path / "missing.json")
    assert config == Config()
    assert config.hub_url == DEFAULT_HUB_URL == "https://hearth-production-e964.up.railway.app"
    assert (config.model, config.voice, config.stt_model) == ("haiku", "Narrator", "small.en")
    assert config.bridge_token == "" and config.govee_api_key == ""


def test_the_example_file_holds_exactly_the_documented_keys() -> None:
    example = json.loads((ROOT / "config.example.json").read_text())
    assert list(example) == ["hub_url", "bridge_token", "model", "voice", "stt_model", "govee_api_key"]
    assert example["bridge_token"] == "" and example["govee_api_key"] == ""  # no secrets in the repo
    assert Config(**example) == Config()


def test_values_are_read_and_tidied(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"hub_url": "http://localhost:3000/ ", "model": "sonnet", "warm_on_wake": False, "something_else": 1}))
    config = load_config(path)
    assert config.hub_url == "http://localhost:3000"
    assert config.model == "sonnet" and config.warm_on_wake is False


def test_the_settings_for_hearing_better_are_off_until_set(tmp_path: Path) -> None:
    config = Config()
    assert (config.stt_device, config.stt_gpu_model, config.usage_dir, config.usage_days, config.wall_file) == ("cpu", "large-v3-turbo", "", 30, "")
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"stt_device": "cuda", "usage_dir": "~/usage", "usage_days": 14, "wall_file": "~/wall.json"}))
    config = load_config(path)
    assert (config.stt_device, config.usage_dir, config.usage_days, config.wall_file) == ("cuda", "~/usage", 14, "~/wall.json")


@pytest.mark.parametrize(
    "bad",
    ['{"model": 5}', '{"warm_on_wake": "yes"}', '{"hub_url": "hearth"}', "[1, 2]", "{nope", '{"stt_device": "gpu"}', '{"usage_days": 0}', '{"usage_days": "30"}'],
)
def test_bad_files_are_refused(tmp_path: Path, bad: str) -> None:
    path = tmp_path / "config.json"
    path.write_text(bad)
    with pytest.raises(ConfigError):
        load_config(path)


def test_make_token_writes_the_token_and_returns_only_its_digest(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "config.json"
    digest = make_token(path)
    saved = json.loads(path.read_text())
    token = saved["bridge_token"]
    assert re.fullmatch(r"eb_[A-Za-z0-9_-]{43}", token)
    assert digest == hashlib.sha256(token.encode()).hexdigest() == token_digest(token)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)  # what Hearth's HEARTH_EMBER_BRIDGE_SHA256 accepts
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert saved["hub_url"] == DEFAULT_HUB_URL


def test_make_token_keeps_the_other_settings_and_makes_a_new_token_each_time(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"govee_api_key": "keep-me", "model": "sonnet", "bridge_token": "old"}))
    first = make_token(path)
    second = make_token(path)
    saved = json.loads(path.read_text())
    assert first != second
    assert saved["govee_api_key"] == "keep-me" and saved["model"] == "sonnet"
    assert saved["bridge_token"] != "old" and token_digest(saved["bridge_token"]) == second


def test_the_token_command_prints_only_the_digest(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    done = run_cli(path, "token")
    assert done.returncode == 0, done.stderr
    token = json.loads(path.read_text())["bridge_token"]
    assert done.stdout == token_digest(token) + "\n"
    assert done.stderr == ""
    assert token not in done.stdout + done.stderr


def test_run_refuses_to_start_without_a_token(tmp_path: Path) -> None:
    done = run_cli(tmp_path / "config.json", "run")
    assert done.returncode == 2
    assert "config.no_token" in done.stdout


def test_the_logger_never_writes_a_secret_or_audio(capsys: pytest.CaptureFixture[str]) -> None:
    log = EmberLogger("ember-test-secrets", "debug")
    log.info("something", bridge_token="eb_abc", govee_api_key="xyz", authorization="Bearer abc", b64="AAAA", audio_b64="BBBB", chars=12, first_audio=1.25)
    out = capsys.readouterr().out
    for secret in ("eb_abc", "xyz", "Bearer abc", "AAAA", "BBBB"):
        assert secret not in out
    assert "chars=12" in out and "first_audio=1.25" in out
    assert out.count("[hidden]") == 5


def test_words_are_logged_at_debug_only(capsys: pytest.CaptureFixture[str]) -> None:
    log = EmberLogger("ember-test-levels", "info")
    log.debug("turn.heard_words", text="what is for dinner")
    log.info("turn.heard", chars=18)
    out = capsys.readouterr().out
    assert "dinner" not in out and "chars=18" in out
