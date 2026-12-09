"""The bridge's settings: a JSON file in the home directory, never in the repo.

`~/.config/hearth-ember/config.json` (or the file named by `HEARTH_EMBER_CONFIG`). The six keys
a person sets are in `config.example.json`; the rest have defaults that suit headless-server.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

#: Where the settings live unless `HEARTH_EMBER_CONFIG` names another file.
DEFAULT_CONFIG_PATH = "~/.config/hearth-ember/config.json"
#: Hearth in production.
DEFAULT_HUB_URL = "https://hearth-production-e964.up.railway.app"
#: The Qwen3-TTS voice worker, as WSL reaches it (Windows' 127.0.0.1:8000 is not reachable from
#: WSL in NAT mode; the tailnet address is).
DEFAULT_VOICE_URL = "https://headless-server.taile6320f.ts.net:8451"
#: The file the voice worker's bearer token is read from at runtime (key `token`).
DEFAULT_VOICE_TOKEN_FILE = "/mnt/d/Dev/character-ai/rp-app/.local/voice-worker.json"


class ConfigError(Exception):
    """The settings file is missing something the bridge can't run without, or isn't valid."""


@dataclass(frozen=True)
class Config:
    """Everything the bridge reads from its settings file."""

    # --- the keys in config.example.json ---
    #: Hearth's address.
    hub_url: str = DEFAULT_HUB_URL
    #: The bridge's bearer token (make one with `python -m ember_bridge token`).
    bridge_token: str = ""
    #: The Claude model: an alias (`haiku`, `sonnet`) or a full model id.
    model: str = "haiku"
    #: The voice worker's voice. Always sent: the worker's own default belongs to another app.
    voice: str = "Narrator"
    #: The faster-whisper model, run on the CPU.
    stt_model: str = "small.en"
    #: Govee developer API key. Empty: the light tools answer that the lights aren't set up.
    govee_api_key: str = ""

    # --- optional, with defaults that suit headless-server ---
    #: Claude's effort level (low, medium, high). Empty: the model's own default.
    effort: str = ""
    #: The voice worker's address.
    voice_url: str = DEFAULT_VOICE_URL
    #: The JSON file holding the voice worker's bearer token under `token`.
    voice_token_file: str = DEFAULT_VOICE_TOKEN_FILE
    #: The headless Claude Code CLI.
    claude_command: str = "~/.local/bin/claude"
    #: CPU threads for speech to text.
    stt_threads: int = 8
    #: Ask the voice worker to load its model as soon as a wake-listening recording arrives,
    #: before knowing whether it was for Ember. False: only once the wake word was heard.
    warm_on_wake: bool = True
    #: debug, info, warning or error. Debug writes what was said and answered to the journal.
    log_level: str = "info"

    def claude_path(self) -> str:
        """The CLI's path with `~` expanded."""
        return str(Path(self.claude_command).expanduser())


def config_path() -> Path:
    """The settings file in use."""
    return Path(os.environ.get("HEARTH_EMBER_CONFIG") or DEFAULT_CONFIG_PATH).expanduser()


def state_dir() -> Path:
    """Where the bridge keeps its own working files (Claude's empty folder, MCP config files)."""
    explicit = os.environ.get("HEARTH_EMBER_STATE")
    if explicit:
        return Path(explicit).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    return (Path(xdg).expanduser() if xdg else Path("~/.local/state").expanduser()) / "hearth-ember"


def read_raw(path: Path | None = None) -> dict[str, Any]:
    """The settings file as a dict ({} when there is none)."""
    path = path or config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise ConfigError(f"{path} isn't valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a JSON object.")
    return data


def load_config(path: Path | None = None) -> Config:
    """Read the settings. Unknown keys are ignored; a key of the wrong type is an error."""
    raw = read_raw(path)
    known = {f.name: f for f in fields(Config)}
    values: dict[str, Any] = {}
    for key, value in raw.items():
        field = known.get(key)
        if field is None or value is None:
            continue
        default = field.default
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"`{key}` must be true or false.")
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ConfigError(f"`{key}` must be a whole number.")
        elif not isinstance(value, str):
            raise ConfigError(f"`{key}` must be text.")
        values[key] = value.strip() if isinstance(value, str) else value
    config = Config(**values)
    if not config.hub_url.startswith(("http://", "https://")):
        raise ConfigError("`hub_url` must start with http:// or https://.")
    return Config(**{**values, "hub_url": config.hub_url.rstrip("/")})


def write_raw(data: dict[str, Any], path: Path | None = None) -> Path:
    """Write the settings file whole, readable by its owner only, without a half-written moment."""
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".config-", suffix=".tmp")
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
    return path


def token_digest(token: str) -> str:
    """The SHA-256 digest Hearth keeps for a token (hex), as `HEARTH_EMBER_BRIDGE_SHA256` takes it."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def make_token(path: Path | None = None) -> str:
    """Put a new random bridge token in the settings file and return ONLY its digest.

    The other settings are kept. The token itself is never returned or printed: Hearth needs
    the digest, and the bridge reads the token from the file.
    """
    path = path or config_path()
    data = read_raw(path)
    token = "eb_" + secrets.token_urlsafe(32)
    data["bridge_token"] = token
    data.setdefault("hub_url", DEFAULT_HUB_URL)
    write_raw(data, path)
    return token_digest(token)
