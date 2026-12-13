"""Command line: `python -m ember_bridge [run | token | check | adopt <name> | tv-pair <ip> | tv-pin <PIN>]`.

* `run` (the default): serve turns until stopped. This is what the systemd unit starts.
* `token`: put a new random bridge token in the config file and print ONLY its SHA-256
  digest, for Hearth's `HEARTH_EMBER_BRIDGE_SHA256`.
* `check`: look at each piece (config, hub, Claude, voice, speech model, lights, and any
  Voice PE pucks) and say what is ready. Prints no secrets.
* `adopt <name>`: give the Voice PE puck called `<name>` in the config its API encryption
  key, and save the key in the config (docs/ember-satellite.md). The key is never printed.
* `tv-pair <ip>`: ask the living room TV (VIZIO SmartCast) to show a pairing PIN.
  `tv-pin <PIN>`: finish with the PIN it shows; the token goes into the TV's own file
  (`tv_file`, set in the config if it wasn't) and is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path

from .config import Config, ConfigError, config_path, load_config, make_token, token_digest
from .log import EmberLogger


def _run(config: Config, log: EmberLogger) -> int:
    """Serve turns until stopped."""
    from .service import Bridge

    if not config.bridge_token:
        log.error("config.no_token", hint="run `python -m ember_bridge token` and give Hearth the digest")
        return 2
    asyncio.run(Bridge(config, log).run())
    return 0


def _token() -> int:
    """Make a bridge token; print only its digest."""
    digest = make_token()
    # The command's whole output: the digest and nothing else. It is not a secret; the token
    # itself stays in the config file and is never shown.
    sys.stdout.write(digest + "\n")
    return 0


async def _check(config: Config, log: EmberLogger) -> int:
    """Report what is ready, one line each. Returns 0 when everything needed to run is."""
    from .hub import HubClient, HubRefused, HubUnavailable
    from .tts import VoiceClient, VoiceError

    ok = True

    def line(name: str, good: bool, detail: str) -> None:
        nonlocal ok
        ok = ok and good
        (log.info if good else log.error)(f"check.{name}", ready=good, detail=detail)

    line("config", bool(config.bridge_token), f"{config_path()}" + ("" if config.bridge_token else " has no bridge_token"))
    if config.bridge_token:
        log.info("check.digest", sha256=token_digest(config.bridge_token))

    hub = HubClient(config.hub_url, config.bridge_token, log)
    try:
        tools = await hub.list_tools()
        line("hub", True, f"{config.hub_url} answered with {len(tools)} tools")
    except HubRefused as exc:
        hint = "Ember is off there (no digest set)" if exc.status == 404 else "the token isn't one Hearth accepts"
        line("hub", False, f"{config.hub_url} said {exc.status}: {hint}")
    except HubUnavailable as exc:
        line("hub", False, f"{config.hub_url} can't be reached ({exc})")
    finally:
        await hub.aclose()

    claude = config.claude_path()
    try:
        version = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
        line("claude", bool(version), f"{claude}: {version or 'no answer'}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        line("claude", False, f"{claude}: {type(exc).__name__}")

    voice = VoiceClient(config.voice_url, config.voice_token_file, config.voice, log)
    try:
        health = await voice.health()
        names = [str(v) for v in health.get("voices") or []]
        known = config.voice.casefold() in [n.casefold() for n in names]
        line("voice", known, f"{config.voice_url} is up, model loaded: {health.get('loaded')}, voice {config.voice}: {'found' if known else 'NOT in ' + ', '.join(names)}")
        line("voice_token", os.access(config.voice_token_file, os.R_OK), config.voice_token_file)
    except VoiceError as exc:
        line("voice", False, f"{config.voice_url} can't be reached ({exc}); replies will be text only")
    finally:
        await voice.aclose()

    try:
        from faster_whisper.utils import download_model

        download_model(config.stt_model, local_files_only=True)
        line("stt", True, f"{config.stt_model} is in the Hugging Face cache")
    except Exception:
        # Not an error: the first start downloads it.
        log.warning("check.stt", ready=False, detail=f"{config.stt_model} isn't downloaded yet; the first start fetches it")

    from .tv import Television

    tv = Television(config.tv_file, log)
    if tv.configured:
        from .tv import TvError

        try:
            state = await tv.status()
            log.info("check.tv", ready=True, detail=f"paired; {'on' if state['on'] else 'off'}" + ("" if state.get("answering", True) else ", not answering (asleep in Eco mode?)"))
        except TvError as exc:
            log.warning("check.tv", ready=False, detail=str(exc))
        finally:
            await tv.aclose()
    else:
        log.info("check.tv", ready=False, detail="not paired: the TV tools say how (tv-pair <ip>, then tv-pin <PIN>)")

    log.info("check.lights", ready=bool(config.govee_api_key), detail="Govee key set" if config.govee_api_key else "no govee_api_key: the light tools will say the lights aren't set up")

    # Who is speaking: optional. Without it every turn simply has no recognised speaker.
    from .voices import VoiceBook

    book = VoiceBook(Path(config.voices_dir), Path(config.speaker_model), log)
    known = book.summary()
    if known["available"]:
        ready = sorted(k for k, v in known["members"].items() if v["ready"])
        log.info("check.voices", ready=True, detail=f"voice model loaded; voices known: {', '.join(ready) or 'none yet'}")
    else:
        log.warning("check.voices", ready=False, detail=f"{book.unavailable}: nobody is recognised by voice (python -m ember_bridge voice-model)")

    # The camera check: optional, and only with the wall tablet's settings file.
    from .faces import FaceCheck
    from .wall import WallVolume

    faces = FaceCheck(
        None, WallVolume(config.wall_file, log), Path(config.face_model), log,  # type: ignore[arg-type]
        faces_dir=config.faces_dir, recognizer_model=config.face_recognizer_model,
    )  # fmt: skip
    if not faces.available:
        log.warning("check.faces", ready=False, detail=f"{faces.unavailable}: no camera")
    elif not faces.can_recognise:
        log.warning("check.faces", ready=False, detail="camera check only: the recogniser isn't installed (python -m ember_bridge face-model)")
    else:
        known = sorted(k for k, v in faces.book.summary()["members"].items() if v["ready"])
        log.info("check.faces", ready=True, detail=f"camera ready; faces known: {', '.join(known) or 'none yet'}")

    if config.satellites:
        # Only with pucks configured: this is what brings the ESPHome client in.
        from .satellite_setup import check_satellites

        await check_satellites(config, log)
    return 0 if ok else 1


def _faces(config: Config, log: EmberLogger) -> int:
    """`faces`: who has taught the wall their face, and how far apart everyone's prints are,
    which is how MATCH_THRESHOLD and MATCH_MARGIN in faces.py are judged. Numbers only."""
    import json as _json

    from .faces import MATCH_MARGIN, MATCH_THRESHOLD, FaceBook

    book = FaceBook(Path(config.faces_dir), log)
    sys.stdout.write(_json.dumps({
        "threshold": MATCH_THRESHOLD, "margin": MATCH_MARGIN,
        "known": book.summary()["members"], "separation": book.separation(),
    }, indent=2) + "\n")  # fmt: skip
    return 0


def _usage(config: Config, log: EmberLogger, what: str, days: list[str], last: int) -> int:
    """`usage`: print what was kept of real use (the latest day, or `--day`s). `usage replay`:
    transcribe the kept recordings again with today's speech model and settings and print the
    ones that come out differently, which is how a change to the hearing is tried on what the
    family really said."""
    from . import usage
    from .wake import WAKE_WORD, after_name, strip_wake

    if not config.usage_dir:
        sys.stderr.write("Nothing is kept: set usage_dir in the config.\n")
        return 2
    folder = Path(config.usage_dir).expanduser()
    if what not in ("", "replay", "screens"):
        sys.stderr.write("usage, usage replay or usage screens\n")
        return 2
    if what == "":
        usage.show(folder, days or None, last)
        return 0
    if what == "screens":
        return asyncio.run(_usage_screens(config, log, folder, days))
    from .stt import Transcriber

    stt = Transcriber(
        config.stt_model, log, threads=config.stt_threads, device=config.stt_device,
        gpu_model=config.stt_gpu_model, hint=f"{WAKE_WORD},",
    )  # fmt: skip

    def transcribe(data: bytes, hint: str) -> str:
        stt.hint = hint or f"{WAKE_WORD},"
        return stt.transcribe_wav(data)

    usage.replay(folder, days or None, transcribe, lambda words, heard: after_name(words) if heard == "named" else strip_wake(words))
    return 0


async def _usage_screens(config: Config, log: EmberLogger, folder: Path, days: list[str]) -> int:
    """`usage screens`: fetch the screens' record of use from Hearth (today, or `--day`s),
    keep it beside the voice record and print a summary."""
    from . import usage
    from .hub import HubClient, HubRefused, HubUnavailable

    hub = HubClient(config.hub_url, config.bridge_token, log)
    try:
        for day in days or [""]:
            try:
                response = await hub._request("GET", "/api/ember/bridge/usage", params={"day": day} if day else {}, timeout=60.0)
            except HubUnavailable as exc:
                sys.stderr.write(f"Hearth can't be reached: {exc}\n")
                return 1
            if response.status_code != 200:
                sys.stderr.write(f"Hearth said {response.status_code}\n")
                return 1
            body = response.json()
            events = [e for e in body.get("events", []) if isinstance(e, dict)]
            path = usage.keep_screens(folder, str(body.get("day")), events)
            print(f"{body.get('day')}: kept in {path}")
            print("\n".join(usage.summarize_screens(events)))
            if not days:
                print(f"Days Hearth has: {', '.join(body.get('days', []))}")
    except HubRefused as exc:
        sys.stderr.write(f"Hearth refused: {exc}\n")
        return 1
    finally:
        await hub.aclose()
    return 0


def _tv_file(config: Config) -> Path:
    """The TV's pairing file: `tv_file` from the config, else tv.json beside the config."""
    return Path(config.tv_file).expanduser() if config.tv_file else config_path().parent / "tv.json"


def _tv_pair(config: Config, log: EmberLogger, command: str, value: str) -> int:
    """`tv-pair <ip>` puts a PIN on the TV; `tv-pin <PIN>` finishes and turns the TV tools on."""
    from .config import read_raw, write_raw
    from .tv import TvError, pair_finish, pair_start

    path = _tv_file(config)
    if not value:
        sys.stderr.write("tv-pair <the TV's address>, then tv-pin <the PIN it shows>\n")
        return 2
    try:
        if command == "tv-pair":
            asyncio.run(pair_start(value, path))
            sys.stdout.write("The TV should now show a PIN. Finish with: python -m ember_bridge tv-pin <PIN>\n")
            return 0
        asyncio.run(pair_finish(value, path))
    except TvError as exc:
        log.error("tv.pair", detail=str(exc))
        return 1
    if not config.tv_file:
        raw = read_raw()
        raw["tv_file"] = str(path)
        write_raw(raw)
    sys.stdout.write(f"Paired. The token is in {path}. Restart the bridge so Penelope picks it up.\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(prog="python -m ember_bridge", description="Ember's bridge for Hearth.")
    parser.add_argument("command", nargs="?", default="run", choices=("run", "token", "check", "adopt", "voice-model", "face-model", "faces", "usage", "tv-pair", "tv-pin"))
    parser.add_argument("name", nargs="?", default="", help="for adopt: the puck's name in the config. For usage: `replay` or `screens`. For tv-pair: the TV's address; for tv-pin: its PIN")
    parser.add_argument("--day", action="append", default=[], help="for usage: a day (YYYY-MM-DD); may be given more than once")
    parser.add_argument("--last", type=int, default=0, help="for usage: only the last N lines")
    args = parser.parse_args(argv)

    if args.command == "token":
        try:
            return _token()
        except ConfigError as exc:
            sys.stderr.write(f"{exc}\n")
            return 2

    log = EmberLogger()
    try:
        config = load_config()
    except ConfigError as exc:
        log.error("config.invalid", detail=str(exc))
        return 2
    log.set_level(config.log_level)
    if args.command == "check":
        return asyncio.run(_check(config, log))
    if args.command == "voice-model":
        from .voices import install_model

        return 0 if install_model(Path(config.speaker_model), log) else 1
    if args.command == "face-model":
        from .faces import install_model as install_face_model

        got = install_face_model(Path(config.face_model), log, "detector")
        got = install_face_model(Path(config.face_recognizer_model), log, "recognizer") and got
        return 0 if got else 1
    if args.command == "faces":
        return _faces(config, log)
    if args.command == "usage":
        return _usage(config, log, args.name, args.day, args.last)
    if args.command in ("tv-pair", "tv-pin"):
        return _tv_pair(config, log, args.command, args.name)
    if args.command == "adopt":
        if not args.name:
            log.error("adopt.no_name", detail="say which puck: python -m ember_bridge adopt <name>")
            return 2
        from .satellite_setup import adopt

        return asyncio.run(adopt(args.name, log))
    return _run(config, log)


if __name__ == "__main__":
    raise SystemExit(main())
