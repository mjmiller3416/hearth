"""The bridge itself: ask the hub for turns, forever, and run each one.

Railway can't reach the home server, so the bridge calls out. Each `GET .../next` waits up to
25 seconds for a turn and is also the bridge's heartbeat: screens show the microphone only
while one arrived in the last 90 seconds. When the hub is down the bridge backs off (1 second
doubling to 30) and keeps trying.
"""

from __future__ import annotations

import asyncio
import os
import random
import signal
import socket
import traceback
from pathlib import Path
from typing import Any

from .brain import Brain
from .config import Config, state_dir
from .govee import GoveeClient
from .hub import DEFAULT_WAIT_SECONDS, HubClient, HubRefused, HubUnavailable
from .log import EmberLogger
from .mcp_server import McpServer
from .stt import Transcriber
from .requests import RequestBox
from .tools import ToolRegistry
from .tv import Television
from .tts import READY_CHECK_SECONDS, VoiceClient
from .turn import Hearing, Parts, RecordingShelf, TurnRunner
from .usage import UsageLog
from .voices import VoiceBook
from .wake import WAKE_WORD
from .volume import VolumeKeeper
from .wall import WallVolume
from .faces import FaceCheck

#: Turns worked on at once (the wall and a phone talking at the same moment).
MAX_TURNS_AT_ONCE = 3
#: Hearth's tool list is fetched again this often (and sooner while it has never loaded).
TOOLS_REFRESH_SECONDS = 300.0
TOOLS_RETRY_SECONDS = 20.0
#: Idle conversations are looked for this often.
SWEEP_SECONDS = 30.0
#: Who has taught Penelope their voice is told to the hub this often (and after every change),
#: so a Hearth that restarted (a deploy) learns it again within two minutes.
VOICES_POST_SECONDS = 120.0
#: Waits between tries while the hub can't be reached: doubling from the first to the last.
BACKOFF_FIRST_SECONDS = 1.0
BACKOFF_LAST_SECONDS = 30.0
#: The wait after the hub refuses the token, or says Ember is off there: nothing will change quickly.
REFUSED_WAIT_SECONDS = 60.0


class Backoff:
    """Waits that double from `first` to `last`, with a little jitter so retries don't line up."""

    def __init__(self, first: float = BACKOFF_FIRST_SECONDS, last: float = BACKOFF_LAST_SECONDS) -> None:
        self.first = first
        self.last = last
        self._next = first

    def reset(self) -> None:
        """The hub answered: start from the short wait again."""
        self._next = self.first

    def next(self) -> float:
        """The next wait, in seconds."""
        wait = self._next
        self._next = min(self.last, self._next * 2)
        return wait * random.uniform(0.85, 1.15)


def sd_notify(message: str) -> None:
    """Tell systemd something (READY=1, WATCHDOG=1). A no-op outside systemd."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode("ascii"), address)
    except OSError:
        pass


class Bridge:
    """Everything wired together. The pieces can be handed in (tests do), or are built from the config."""

    def __init__(
        self,
        config: Config,
        log: EmberLogger,
        *,
        hub: HubClient | None = None,
        stt: Hearing | None = None,
        voice: VoiceClient | None = None,
        govee: GoveeClient | None = None,
        brain: Any = None,
        poll_wait: int = DEFAULT_WAIT_SECONDS,
        satellite_links: Any = None,
        voices: VoiceBook | None = None,
    ) -> None:
        self.config = config
        self.log = log
        self.poll_wait = poll_wait
        self.hub = hub or HubClient(config.hub_url, config.bridge_token, log)
        self.stt = stt or Transcriber(
            config.stt_model, log, threads=config.stt_threads, device=config.stt_device,
            gpu_model=config.stt_gpu_model, hint=f"{WAKE_WORD},",
        )  # fmt: skip
        self.voice = voice or VoiceClient(config.voice_url, config.voice_token_file, config.voice, log)
        if config.voice_choices:
            self.voice.offer(config.voice_choices, state_dir() / "voice")
        self.govee = govee or GoveeClient(config.govee_api_key, log)
        #: The wall tablet's own volume (ember_bridge/wall.py); not set up unless `wall_file` is.
        self.wall = WallVolume(config.wall_file, log)
        #: The wall's camera check (ember_bridge/faces.py); not set up without `wall_file` and its model.
        self.faces = FaceCheck(
            self.hub, self.wall, Path(config.face_model), log,
            faces_dir=config.faces_dir, recognizer_model=config.face_recognizer_model,
        )  # fmt: skip
        #: Hearth's volume settings on the tablet (ember_bridge/volume.py); off without `wall_file`.
        self.volume = VolumeKeeper(self.hub, self.wall, log, state_dir() / "volume.json")
        #: The living room TV (ember_bridge/tv.py); its tools say how to pair it until `tv_file` is set.
        self.tv = Television(config.tv_file, log)
        self.registry = ToolRegistry(self.hub, self.govee, log, RequestBox(config.requests_dir, log), self.wall, self.tv)
        #: The record of real use (ember_bridge/usage.py); keeps nothing unless `usage_dir` is set.
        self.usage = UsageLog(config.usage_dir, config.usage_days, log)
        self.mcp = McpServer(self.registry.call, log)
        self.brain = brain or Brain(config, self.mcp, self.registry, log)
        self.voices = voices or VoiceBook(
            Path(config.voices_dir), Path(config.speaker_model), log,
            threshold=config.speaker_threshold, margin=config.speaker_margin,
        )  # fmt: skip
        self.backoff = Backoff()
        self._slots = asyncio.Semaphore(MAX_TURNS_AT_ONCE)
        self._turns: set[asyncio.Task[None]] = set()
        self._helpers: list[asyncio.Task[None]] = []
        self._stopping = asyncio.Event()
        #: Turns taken from the hub since the bridge started.
        self.turns_taken = 0
        #: True once the bridge has its tools and is asking the hub for turns.
        self.ready = False
        #: Turns that ended in a pass (`Parts.passed`): one set, shared by the turn loop that
        #: answers a relayed turn and the puck's run that waits for it.
        self.passed: set[str] = set()
        #: Turns that ended in something done without a word (`Parts.acted`), shared the same way.
        self.acted: set[str] = set()
        #: A puck's recordings while Hearth carries their turns (`Parts.recordings`), shared the
        #: same way: the puck's run puts each in, the turn loop takes it back out.
        self.recordings = RecordingShelf()
        #: What was last said aloud in each conversation (`Parts.said_aloud`).
        self.said_aloud: dict[str, tuple[str, float]] = {}
        #: The Voice PE pucks (docs/ember-satellite.md). None unless `satellites` is configured.
        self.satellites: Any = None
        #: Makes the connection to a puck; tests hand in a fake. None: the real ESPHome client.
        self._satellite_links = satellite_links

    # ------------------------------------------------------------------ lifecycle

    async def run(self) -> None:
        """Serve turns until `stop()` (or SIGTERM / SIGINT)."""
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(signum, self.stop)
            except (NotImplementedError, RuntimeError, ValueError):
                pass  # not the main thread (tests): stop() is called directly
        self.mcp.start(loop)
        # Hearth's tools first, so the first turn's Claude process starts with the whole list.
        try:
            await asyncio.wait_for(self.registry.refresh(), 10.0)
        except asyncio.TimeoutError:
            self.log.warning("tools.refresh_failed", why="timeout")
        self._helpers = [
            asyncio.create_task(self._keep_tools_fresh(), name="ember-tools"),
            asyncio.create_task(self._sweep(), name="ember-sweep"),
            asyncio.create_task(self._watchdog(), name="ember-watchdog"),
            asyncio.create_task(self._load_stt(), name="ember-stt-load"),
            asyncio.create_task(self._keep_voices_posted(), name="ember-voices"),
        ]
        if self.config.keep_voice_ready:
            self._helpers.append(asyncio.create_task(self._keep_voice_ready(), name="ember-voice-ready"))
        if self.faces.available:
            self._helpers.append(asyncio.create_task(self.faces.run(self._stopping), name="ember-faces"))
        if self.volume.available:
            self._helpers.append(asyncio.create_task(self.volume.run(self._stopping), name="ember-volume"))
        for task in self._helpers:
            task.add_done_callback(self._helper_ended)
        self.log.info(
            "bridge.start", hub=self.config.hub_url, model=self.config.model, voice=self.config.voice,
            stt=self.config.stt_model, lights=self.govee.configured, voices=self.voices.available,
            stt_device=self.config.stt_device, usage=self.usage.on, wall_volume=self.wall.configured,
            camera_check=self.faces.available or self.faces.unavailable,
        )  # fmt: skip
        self._start_satellites()
        self.ready = True
        sd_notify("READY=1")
        try:
            await self._poll()
        finally:
            sd_notify("STOPPING=1")
            await self._shutdown()

    def stop(self) -> None:
        """Ask the bridge to stop (safe to call from a signal handler)."""
        self._stopping.set()

    def _helper_ended(self, task: asyncio.Task[Any]) -> None:
        """Say so when a background task ends with an error.

        Nothing awaits these tasks until the bridge stops, so one that died said nothing and
        its job just stopped being done: the room's volume did on 2026-12-13, and the wall's
        camera could the same way. Only the error's type and where it was raised are written,
        never its text: the tablet's address holds a password (wall.py).
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        frames = traceback.extract_tb(exc.__traceback__)
        where = f"{Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}" if frames else None
        self.log.error("bridge.helper_died", task=task.get_name(), why=type(exc).__name__, where=where)

    async def _shutdown(self) -> None:
        for task in self._helpers:
            task.cancel()
        for task in list(self._turns):
            task.cancel()
        await asyncio.gather(*self._helpers, *self._turns, return_exceptions=True)
        # `faces.run` switches the camera off as it ends, but the cancel above can land in the
        # middle of that call (it sees the stop first and is already on its way out). Make
        # sure, while the tablet's connection is still open (2026-12-13).
        try:
            await self.faces.camera_off()
        except Exception as exc:
            self.log.warning("faces.camera_off_failed", why=type(exc).__name__)
        self.brain.close()
        self.mcp.stop()
        await self.voice.aclose()
        await self.govee.aclose()
        await self.wall.aclose()
        await self.tv.aclose()
        await self.hub.aclose()
        self.log.info("bridge.stop", turns=self.turns_taken)

    # ------------------------------------------------------------------ helpers

    def _start_satellites(self) -> None:
        """Serve the configured Voice PE pucks, beside the hub's turns.

        With no pucks configured this does nothing at all: the module is not even imported,
        so nothing it needs (aioesphomeapi) has to be installed. A failure to start is
        logged and the bridge carries on serving the hub.
        """
        if not self.config.satellites:
            return
        try:
            from .satellite import SatelliteManager
            from .satellite_audio import speech_detectors

            parts = Parts(
                self.config, self.hub, self.stt, self.brain, self.voice, self.registry, self.log, self.voices,
                passed=self.passed, acted=self.acted, usage=self.usage, at_wall=self._at_wall,
                glance=self.faces.glance, look_now=self.faces.look_now, recordings=self.recordings,
                said_aloud=self.said_aloud,
            )  # fmt: skip
            # Real pucks hear with the speech detector; tests' fake pucks send tones, so a test
            # that hands in its own links (`satellite_links`) hears by loudness alone.
            speech = speech_detectors(self.log) if self._satellite_links is None else None
            self.satellites = SatelliteManager(parts, link_factory=self._satellite_links, speech=speech)
        except Exception as exc:
            self.log.error("satellites.unavailable", why=type(exc).__name__, detail=str(exc)[:200])
            return
        task = asyncio.create_task(self.satellites.run(), name="ember-satellites")
        task.add_done_callback(self._helper_ended)
        self._helpers.append(task)

    def _at_wall(self) -> set[str]:
        """Who the wall's camera has seen in the last few seconds (empty without a camera)."""
        return self.faces.at_wall() if self.faces.available else set()

    async def _load_stt(self) -> None:
        """Load the speech model in the background so the first recording doesn't wait for it."""
        load = getattr(self.stt, "load", None)
        if load is None:
            return
        try:
            await asyncio.to_thread(load)
        except Exception as exc:  # no model, no disk, no network for the first download
            self.log.error("stt.load_failed", why=type(exc).__name__, detail=str(exc)[:200])

    async def _keep_tools_fresh(self) -> None:
        """Fetch Hearth's tool list, and the lights' names, again every few minutes (sooner while
        Hearth's list has never loaded)."""
        await self.registry.refresh_lights()
        while True:
            await asyncio.sleep(TOOLS_REFRESH_SECONDS if self.registry.loaded else TOOLS_RETRY_SECONDS)
            await self.registry.refresh()
            await self.registry.refresh_lights()

    async def _keep_voices_posted(self) -> None:
        """Tell the hub who has taught Penelope their voice: now, then every few minutes."""
        while True:
            await self.hub.post_voices(self.voices.summary())
            await asyncio.sleep(VOICES_POST_SECONDS)

    async def _keep_voice_ready(self) -> None:
        """Keep the voice loaded between questions, however long the quiet."""
        before = ""
        while True:
            state = await self.voice.keep_ready()
            if state != before:
                self.log.info("voice.keep_ready", state=state)
                before = state
            await asyncio.sleep(READY_CHECK_SECONDS)

    async def _sweep(self) -> None:
        """Drop conversations nobody has used for ten minutes."""
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            self.brain.sweep()

    async def _watchdog(self) -> None:
        """Tell systemd the event loop is alive (the unit sets WatchdogSec)."""
        while True:
            sd_notify("WATCHDOG=1")
            await asyncio.sleep(20.0)

    # ------------------------------------------------------------------ the loop

    async def _wait_or_stop(self, seconds: float) -> None:
        """Sleep, but wake at once when the bridge is asked to stop."""
        try:
            await asyncio.wait_for(self._stopping.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _next_turn(self) -> dict[str, Any] | None:
        """One long poll, given up at once when the bridge is asked to stop."""
        poll = asyncio.create_task(self.hub.next_turn(self.poll_wait))
        stop = asyncio.create_task(self._stopping.wait())
        try:
            await asyncio.wait({poll, stop}, return_when=asyncio.FIRST_COMPLETED)
            if poll.done():
                return poll.result()
            return None
        finally:
            for task in (poll, stop):
                if not task.done():
                    task.cancel()
            await asyncio.gather(poll, stop, return_exceptions=True)

    async def _poll(self) -> None:
        """Ask for turns until stopped. A turn is only asked for when there is room to run it."""
        down = False
        while not self._stopping.is_set():
            await self._slots.acquire()
            handed_over = False
            try:
                try:
                    turn = await self._next_turn()
                except HubRefused as exc:
                    # 401: the token isn't one Hearth knows. 404: Ember is switched off there.
                    self.log.error("hub.refused", status=exc.status, hint="check bridge_token and HEARTH_EMBER_BRIDGE_SHA256")
                    await self._wait_or_stop(REFUSED_WAIT_SECONDS)
                    continue
                except HubUnavailable as exc:
                    wait = self.backoff.next()
                    if not down:
                        self.log.warning("hub.down", why=str(exc))
                    down = True
                    self.log.debug("hub.retry", seconds=round(wait, 1))
                    await self._wait_or_stop(wait)
                    continue
                if down:
                    self.log.info("hub.back")
                    down = False
                self.backoff.reset()
                if turn is None:
                    continue
                self.turns_taken += 1
                task = asyncio.create_task(self._run_turn(turn), name=f"ember-turn-{turn.get('id')}")
                self._turns.add(task)
                handed_over = True
            finally:
                if not handed_over:
                    self._slots.release()

    async def _run_turn(self, turn: dict[str, Any]) -> None:
        """Run one turn and give its slot back."""
        try:
            parts = Parts(
                self.config, self.hub, self.stt, self.brain, self.voice, self.registry, self.log, self.voices,
                hush_pucks=self.satellites.hush if self.satellites is not None else None,
                passed=self.passed, acted=self.acted, usage=self.usage, at_wall=self._at_wall,
                glance=self.faces.glance, look_now=self.faces.look_now, recordings=self.recordings,
                said_aloud=self.said_aloud,
            )  # fmt: skip
            await TurnRunner(parts, turn).run()
        finally:
            self._slots.release()
            task = asyncio.current_task()
            if task is not None:
                self._turns.discard(task)
