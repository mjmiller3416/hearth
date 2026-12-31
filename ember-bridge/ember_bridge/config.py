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
from dataclasses import dataclass, field, fields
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
DEFAULT_VOICE_TOKEN_FILE = "/mnt/d/Dev/gpu-workers/.local/voice-worker.json"
#: The ESPHome native API's port on a Voice PE puck.
DEFAULT_SATELLITE_PORT = 6053
#: Where the bridge serves a puck its speech (the puck fetches it over plain HTTP).
DEFAULT_SATELLITE_AUDIO_PORT = 8455
#: The formats a puck can be served: FLAC is what its stock firmware is built to decode.
SATELLITE_AUDIO_FORMATS = ("flac", "wav")
#: Where each person's voice fingerprint and recordings are kept (ember_bridge/voices.py).
DEFAULT_VOICES_DIR = "~/.local/share/hearth-ember/voices"
#: The speaker embedding model (README: "Who is speaking"). Missing: voices are off.
DEFAULT_SPEAKER_MODEL = "~/.local/share/hearth-ember/models/wespeaker_en_voxceleb_resnet34_LM.onnx"
#: The face detector for the camera check (ember_bridge/faces.py).
DEFAULT_FACE_MODEL = "~/.local/share/hearth-ember/models/face_detection_yunet_2023mar.onnx"
#: The face recogniser (face prints) and where each person's prints are kept.
DEFAULT_FACE_RECOGNIZER_MODEL = "~/.local/share/hearth-ember/models/face_recognition_sface_2021dec.onnx"
DEFAULT_FACES_DIR = "~/.local/share/hearth-ember/faces"


class ConfigError(Exception):
    """The settings file is missing something the bridge can't run without, or isn't valid."""


@dataclass(frozen=True)
class SatelliteConfig:
    """One Voice PE puck the bridge talks to (docs/ember-satellite.md)."""

    #: A short name for the logs and the command line ("kitchen").
    name: str
    #: The puck's address on the home network. An IP address: mDNS names don't cross into WSL.
    host: str
    #: The ESPHome native API's port.
    port: int = DEFAULT_SATELLITE_PORT
    #: The puck's API encryption key (base64, 32 bytes), set with `python -m ember_bridge adopt`.
    #: Empty: the puck has no key yet. Kept out of `repr` so it can't land in a log line.
    encryption_key: str = field(default="", repr=False)
    #: Where the puck is, in words Claude can use ("kitchen speaker"). Empty: the name.
    room: str = ""
    #: Whose puck it is (a household member's first name), when it belongs to one person.
    speaker: str = ""
    #: The id of the wake word the puck should listen for, out of the ones built into its
    #: firmware ("okay_nabu", "hey_jarvis", "hey_mycroft" on the stock one; "penelope" on a
    #: custom build with ember-bridge/wake-word/penelope.json). Empty: leave it
    #: as the puck has it.
    wake_word: str = ""
    #: The kind of Hearth screen that speaks for this puck ("wall"): the puck only hears,
    #: and that screen shows the turn and says the answer through its own speaker (the
    #: wall's Bluetooth speaker). Empty, or no such screen open: the puck answers itself.
    speak_on: str = ""
    #: Who listens for the name. "" or "puck": the puck's own small wake word model (stock
    #: behavior). "server": the puck sends its microphone all the time and the bridge listens
    #: (ember_bridge/ear.py): it hears the name through noise the puck's model can't, waits
    #: through a pause, and listens again for a few seconds after every answer. Needs the
    #: firmware in ember-bridge/firmware (its `ember_listen` action); without it, or without
    #: the detector's model file, the puck is served the stock way.
    hearing: str = ""

    def label(self) -> str:
        """What a turn from this puck calls its device."""
        return self.room or self.name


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
    #: The faster-whisper model run on the CPU (the only one, or the one behind the GPU's).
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
    #: "cpu", or "cuda" to put `stt_gpu_model` on the graphics card in front of the CPU model
    #: (ten times quicker and better over music; the CPU model answers when the card is full).
    stt_device: str = "cpu"
    stt_gpu_model: str = "large-v3-turbo"
    #: Ask the voice worker to load its model as soon as a wake-listening recording arrives,
    #: before knowing whether it was for Ember. False: only once the wake word was heard.
    warm_on_wake: bool = True
    #: Keep the voice worker's model loaded through quiet hours too, so the first answer after
    #: one doesn't wait for it (`VoiceClient.keep_ready`). Holds about 8 GB of the graphics
    #: card, and lets go while another job needs it.
    keep_voice_ready: bool = False
    #: debug, info, warning or error. Debug writes what was said and answered to the journal.
    log_level: str = "info"

    # --- who is speaking (ember_bridge/voices.py) ---
    #: Where each person's voice fingerprint and recordings are kept. Never leaves this machine.
    voices_dir: str = DEFAULT_VOICES_DIR
    #: The speaker embedding model file. Missing: voice recognition is off and Settings says so.
    speaker_model: str = DEFAULT_SPEAKER_MODEL
    #: The least similarity (0 to 1) that names a person. Lower = names people more often,
    #: and wrongly more often.
    speaker_threshold: float = 0.50
    #: How far the best match must be ahead of the next person's.
    speaker_margin: float = 0.15

    # --- Voice PE pucks (docs/ember-satellite.md). None configured: nothing below is used ---
    #: The pucks to serve. Empty: the bridge behaves exactly as it does without this feature.
    satellites: tuple[SatelliteConfig, ...] = ()
    #: The address a puck fetches speech from, as the PUCK reaches it: the Windows machine's
    #: LAN address and the forwarded port, e.g. `http://192.168.1.55:8455`.
    satellite_audio_url: str = ""
    #: Where the bridge listens for those fetches inside WSL. 127.0.0.1 is enough: Windows
    #: relays its own localhost into WSL, and the port forward on Windows targets that.
    satellite_audio_bind: str = "127.0.0.1"
    satellite_audio_port: int = DEFAULT_SATELLITE_AUDIO_PORT
    #: flac (what the stock firmware decodes) or wav (needs firmware built with the WAV decoder).
    satellite_audio_format: str = "flac"

    # --- hearing on the server (ember_bridge/ear.py), for pucks with `"hearing": "server"` ---
    #: The name detector's weights. Empty: the file in the repo (wake-word/penelope-ear.npz).
    ear_model: str = ""
    #: The score at or above which the name was said. 0: what the model file says. Higher =
    #: fewer false wakes and more misses.
    ear_threshold: float = 0.0
    #: How many looks in a row (a quarter second apart) must agree. 0: what the model file
    #: says. 1 = quickest and hears the most in loud rooms; 2 = far fewer false wakes.
    ear_looks: int = 0
    #: True: the microphone channel without noise suppression may set her off as well (the
    #: better score of the two channels counts, as it did until 2026-12-15). It may hear a
    #: name the noise suppression has smeared, and it is where a third or more of the false
    #: wakes came from.
    ear_both_channels: bool = False
    #: CPU threads for the detector (it looks four times a second while there is sound).
    ear_threads: int = 2
    #: How long such a puck keeps listening after an answer that asked nothing, so the next
    #: thing can be said without the name. 0: only after a question (the stock behavior).
    follow_up_seconds: float = 6.0

    # --- a record of real use (ember_bridge/usage.py) ---
    #: The folder every question is written down in, with its recording: what was heard, said
    #: and done. The family's voices, so this machine only. Empty: nothing is kept.
    #: Voices the family can step through by asking ("Penelope, change your voice"): names
    #: on the voice worker, separated by commas. Empty: `voice` is the only one.
    voice_choices: str = ""
    usage_dir: str = ""
    #: Days of it kept.
    usage_days: int = 30

    # --- the wall tablet's volume (ember_bridge/wall.py) ---
    #: The JSON file with the wall tablet's address and its kiosk app's Remote Admin password
    #: (`tablet_ip`, `remote_admin_password`). With it "louder" and a puck's dial change the
    #: tablet's own volume, which is what the Bluetooth speaker follows. Empty: music's only.
    wall_file: str = ""

    # --- the living room TV (ember_bridge/tv.py) ---
    #: The JSON file the TV's pairing wrote (`python -m ember_bridge tv-pair <ip>`, then
    #: `tv-pin <PIN>`, which also sets this). Empty: the TV tools say how to pair it.
    tv_file: str = ""
    #: The face detector for the camera check (ember_bridge/faces.py), which also needs
    #: `wall_file`. Missing: no check, and Settings says the home server isn't watching.
    face_model: str = DEFAULT_FACE_MODEL
    #: The face recogniser for teaching and watching (Settings → Faces). Missing: only the
    #: camera check works.
    face_recognizer_model: str = DEFAULT_FACE_RECOGNIZER_MODEL
    #: Where each person's face prints are kept (one owner-only file each). Never leaves
    #: this machine.
    faces_dir: str = DEFAULT_FACES_DIR

    # --- the request box (ember_bridge/requests.py, request-box/README.md) ---
    #: The folder a problem or an idea told to Penelope is written into, for the home server's
    #: job to work on. Empty: she has no such tool.
    requests_dir: str = ""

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


#: The kinds of Hearth screen a puck can speak on (Hearth's `useDeviceClass()`), and "" for none.
SCREEN_KINDS = frozenset({"", "wall", "phone", "personal"})


#: Who listens for a puck's wake word: the puck itself ("" or "puck"), or the bridge ("server").
HEARING_KINDS = frozenset({"", "puck", "server"})


def _satellites(value: Any) -> tuple[SatelliteConfig, ...]:
    """The `satellites` list from the settings file, checked entry by entry."""
    if not isinstance(value, list):
        raise ConfigError("`satellites` must be a list.")
    found: list[SatelliteConfig] = []
    for index, entry in enumerate(value):
        where = f"`satellites[{index}]`"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be an object with `name` and `host`.")
        texts: dict[str, str] = {}
        for key in ("name", "host", "encryption_key", "room", "speaker", "wake_word", "speak_on", "hearing"):
            item = entry.get(key)
            if item is None:
                item = ""
            if not isinstance(item, str):
                raise ConfigError(f"{where}: `{key}` must be text.")
            texts[key] = item.strip()
        if not texts["name"] or not texts["host"]:
            raise ConfigError(f"{where} needs a `name` and a `host`.")
        if texts["speak_on"] not in SCREEN_KINDS:
            raise ConfigError(f"{where}: `speak_on` must be one of {', '.join(sorted(k for k in SCREEN_KINDS if k))}, or empty.")
        if texts["hearing"] not in HEARING_KINDS:
            raise ConfigError(f"{where}: `hearing` must be puck or server, or empty.")
        port = entry.get("port", DEFAULT_SATELLITE_PORT)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ConfigError(f"{where}: `port` must be a whole number from 1 to 65535.")
        if any(texts["name"].casefold() == other.name.casefold() for other in found):
            raise ConfigError(f"{where}: two satellites are called {texts['name']}.")
        found.append(SatelliteConfig(port=port, **texts))
    return tuple(found)


def load_config(path: Path | None = None) -> Config:
    """Read the settings. Unknown keys are ignored; a key of the wrong type is an error."""
    raw = read_raw(path)
    known = {f.name: f for f in fields(Config)}
    values: dict[str, Any] = {}
    for key, value in raw.items():
        field = known.get(key)
        if field is None or value is None:
            continue
        if key == "satellites":
            values[key] = _satellites(value)
            continue
        default = field.default
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"`{key}` must be true or false.")
        elif isinstance(default, float):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigError(f"`{key}` must be a number.")
            value = float(value)
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ConfigError(f"`{key}` must be a whole number.")
        elif not isinstance(value, str):
            raise ConfigError(f"`{key}` must be text.")
        values[key] = value.strip() if isinstance(value, str) else value
    config = Config(**values)
    if not config.hub_url.startswith(("http://", "https://")):
        raise ConfigError("`hub_url` must start with http:// or https://.")
    if config.satellite_audio_url and not config.satellite_audio_url.startswith(("http://", "https://")):
        raise ConfigError("`satellite_audio_url` must start with http:// or https://.")
    if config.satellite_audio_format not in SATELLITE_AUDIO_FORMATS:
        raise ConfigError(f"`satellite_audio_format` must be one of: {', '.join(SATELLITE_AUDIO_FORMATS)}.")
    if config.stt_device not in ("cpu", "cuda"):
        raise ConfigError("`stt_device` must be cpu or cuda.")
    if not 1 <= config.usage_days <= 3650:
        raise ConfigError("`usage_days` must be a whole number from 1 to 3650.")
    if not 0 <= config.follow_up_seconds <= 30:
        raise ConfigError("`follow_up_seconds` must be from 0 to 30.")
    if not 1 <= config.ear_threads <= 16:
        raise ConfigError("`ear_threads` must be a whole number from 1 to 16.")
    if not 0 <= config.ear_looks <= 4:
        raise ConfigError("`ear_looks` must be a whole number from 0 to 4.")
    if not 0 <= config.satellite_audio_port <= 65535:
        raise ConfigError("`satellite_audio_port` must be a whole number from 0 to 65535.")
    return Config(**{**values, "hub_url": config.hub_url.rstrip("/"), "satellite_audio_url": config.satellite_audio_url.rstrip("/")})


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
