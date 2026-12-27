"""Text to speech through the Qwen3-TTS voice worker on headless-server.

The worker (`POST /speak {text, voice, format: "pcm"}`) streams signed 16-bit little-endian
mono PCM at 24 kHz while it is still generating. `POST /warm` loads its model when it has
unloaded after 30 idle minutes. `/health` and `/voices` need no token.

`Speaker` says a turn's sentences one after another: it asks for the next sentence while the
current one is still arriving (the worker takes jobs first in, first out), but relays the
audio strictly in order, so two sentences never mix.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable

import httpx

from .log import EmberLogger

#: The worker's sample rate (its `X-Sample-Rate` header says the same).
AUDIO_RATE = 24_000
#: How often `VoiceClient.keep_ready` looks: well inside the worker's 30 idle minutes.
READY_CHECK_SECONDS = 600.0
#: Free graphics memory (MB) needed to load the voice when nobody has asked for it: its own
#: 8 GB and some to spare, so it never takes a card another job is using.
READY_LOAD_FREE_MB = 12_000
#: Under this much free, something else wants the card: a loaded voice is left to unload.
READY_HOLD_FREE_MB = 3_000
#: The most PCM in one `audio` event: one second. The hub takes up to about 64 KB.
MAX_AUDIO_EVENT_BYTES = 48_000
#: How long to wait for a sentence's first audio before giving up on speech for the turn.
#: A warm worker answers in under half a second; a model reloading from Windows' file cache
#: takes 3 to 5 seconds. Past this the screen's own voice says the reply instead.
FIRST_AUDIO_TIMEOUT = 6.0
#: The longest gap allowed inside a sentence once its audio has started.
CHUNK_TIMEOUT = 8.0
#: Sentences sent to the worker at once: the one being relayed and the one after it.
LOOKAHEAD = 2


def longest_seconds(text: str) -> float:
    """The most audio a sentence can honestly need. The model now and then misses the end of a
    line and babbles on (55 seconds of it over a two-line answer, 2026-12-25); past this the
    sentence is cut off. Speech runs at about 0.07 seconds a letter; a digit is a whole word."""
    digits = sum(ch.isdigit() for ch in text)
    return 3.0 + 0.12 * (len(text) - digits) + 0.6 * digits


class VoiceError(Exception):
    """The voice worker refused or failed a request."""


async def gpu_free_mb() -> int | None:
    """Free memory on the graphics card in MB, as the driver sees it (Windows' use included,
    which torch in WSL can't see). None when it can't be read."""
    command = shutil.which("nvidia-smi") or "/usr/lib/wsl/lib/nvidia-smi"  # not on a service's PATH
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            command, "--query-gpu=memory.free", "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        out, _ = await asyncio.wait_for(process.communicate(), 10.0)
        return int(out.split()[0])
    except (OSError, ValueError, IndexError, asyncio.TimeoutError):
        return None
    finally:
        if process is not None and process.returncode is None:
            process.kill()


class VoiceClient:
    """Calls to the voice worker. The bearer token is read from its file when needed."""

    def __init__(
        self,
        base_url: str,
        token_file: str,
        voice: str,
        log: EmberLogger,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token_file = token_file
        self.voice = voice
        self.log = log
        #: The voices the family can step through, and the file the choice is kept in (`offer`).
        self.choices: list[str] = []
        self._choice_file: Path | None = None
        self._token: str | None = None
        self._token_mtime: float | None = None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=3.0),
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=120.0),
        )

    def offer(self, choices: str, keep_in: Path) -> None:
        """Let the voice be changed by asking: `choices` are the names on offer (separated by
        commas), `keep_in` the file the choice is kept in across restarts. The voice last
        chosen is taken up again when it is still on offer."""
        self.choices = [name.strip() for name in choices.split(",") if name.strip()]
        self._choice_file = keep_in
        try:
            kept = keep_in.read_text(encoding="utf-8").strip()
        except OSError:
            return
        if kept in self.choices:
            self.voice = kept

    def step(self, by: int) -> tuple[str, int, int] | None:
        """Move to the next voice on offer (`by` -1: the one before). Returns (its name, its
        place counted from 1, how many there are), or None when there is nothing to choose from."""
        if len(self.choices) < 2:
            return None
        known = {name.casefold(): index for index, name in enumerate(self.choices)}
        at = known.get(self.voice.casefold())
        place = 0 if at is None else (at + by) % len(self.choices)
        self.voice = self.choices[place]
        if self._choice_file is not None:
            try:
                self._choice_file.parent.mkdir(parents=True, exist_ok=True)
                self._choice_file.write_text(self.voice + "\n", encoding="utf-8")
            except OSError as exc:
                self.log.warning("voice.choice_not_kept", why=type(exc).__name__)
        self.log.info("voice.chosen", voice=self.voice, place=place + 1, of=len(self.choices))
        return self.voice, place + 1, len(self.choices)

    async def aclose(self) -> None:
        """Close the connections."""
        await self._client.aclose()

    def _auth(self) -> dict[str, str]:
        """The Authorization header, re-read when the token file changes. Never logged."""
        try:
            mtime = os.stat(self.token_file).st_mtime
            if self._token is None or mtime != self._token_mtime:
                with open(self.token_file, encoding="utf-8") as handle:
                    token = json.load(handle).get("token")
                self._token = token if isinstance(token, str) and token else None
                self._token_mtime = mtime
        except (OSError, ValueError):
            self._token = None
        if not self._token:
            raise VoiceError("the voice worker's token file can't be read")
        return {"Authorization": f"Bearer {self._token}"}

    async def health(self) -> dict[str, Any]:
        """The worker's `/health` (no token needed)."""
        try:
            response = await self._client.get(self.base_url + "/health", timeout=5.0)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise VoiceError(type(exc).__name__) from exc

    async def warm(self) -> dict[str, Any] | None:
        """Ask the worker to get ready (load its model if it unloaded).

        Returns its answer (`loading` is true when the model had to be loaded), or None when
        the worker can't be reached or refused: speech will not work for this turn.
        """
        try:
            response = await self._client.post(self.base_url + "/warm", headers=self._auth(), timeout=5.0)
            if response.status_code != 200:
                self.log.warning("voice.warm_refused", status=response.status_code)
                return None
            return response.json()
        except (httpx.HTTPError, ValueError, VoiceError) as exc:
            self.log.warning("voice.unreachable", why=type(exc).__name__)
            return None

    async def keep_ready(self) -> str:
        """Keep the worker's model loaded through quiet hours, unless the card is wanted.

        The worker unloads after 30 idle minutes and takes 3 to 10 seconds to load again, which
        the first short command after a quiet spell had to wait for (2026-12-27). A `/warm`
        counts as use. Returns what was done: "ready", "loading", "card busy" or "unreachable".
        """
        try:
            loaded = bool((await self.health()).get("loaded", True))
        except VoiceError:
            return "unreachable"
        free = await gpu_free_mb()
        if free is None or free < (READY_HOLD_FREE_MB if loaded else READY_LOAD_FREE_MB):
            return "card busy"
        if await self.warm() is None:
            return "unreachable"
        return "ready" if loaded else "loading"

    @asynccontextmanager
    async def stream(self, text: str) -> AsyncIterator[AsyncIterator[bytes]]:
        """Speak `text`: yields the PCM as it arrives. Leaving early cancels it on the worker."""
        body = {"text": text, "voice": self.voice, "format": "pcm"}
        try:
            async with self._client.stream(
                "POST",
                self.base_url + "/speak",
                headers=self._auth(),
                json=body,
                timeout=httpx.Timeout(CHUNK_TIMEOUT + FIRST_AUDIO_TIMEOUT + 30.0, connect=3.0),
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise VoiceError(f"HTTP {response.status_code}")
                yield response.aiter_bytes()
        except httpx.HTTPError as exc:
            raise VoiceError(type(exc).__name__) from exc


def _cancel_once(task: "asyncio.Task[Any] | None") -> None:
    """Cancel a task unless it is already being cancelled.

    A second cancel would land in the middle of the first one's clean-up, which is where the
    connection to the worker is closed: the worker would never learn the sentence was dropped.
    """
    if task is not None and not task.done() and task.cancelling() == 0:
        task.cancel()


class _Job:
    """One sentence on its way through the worker."""

    def __init__(self, text: str) -> None:
        self.text = text
        #: PCM chunks, then None at the end, or an Exception.
        self.chunks: asyncio.Queue[bytes | None | Exception] = asyncio.Queue()
        #: Set once the worker has taken the request (or it failed).
        self.opened = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        #: Bytes of this sentence already relayed.
        self.sent = 0


class Speaker:
    """Speaks one turn: sentences in, `audio` events out, in order.

    `emit` receives each event dict and returns False when the turn has stopped. `ready` is
    the `/warm` call started when the turn arrived: when it reports the worker unreachable,
    speech is skipped at once instead of waiting out a timeout.
    """

    def __init__(
        self,
        voice: VoiceClient,
        emit: Callable[[dict[str, Any]], bool],
        log: EmberLogger,
        ready: "asyncio.Future[dict[str, Any] | None] | None" = None,
        first_audio_timeout: float = FIRST_AUDIO_TIMEOUT,
        chunk_timeout: float = CHUNK_TIMEOUT,
        on_first_audio: Callable[[], None] | None = None,
    ) -> None:
        self.voice = voice
        self.emit = emit
        self.log = log
        self.ready = ready
        self.first_audio_timeout = first_audio_timeout
        self.chunk_timeout = chunk_timeout
        self.on_first_audio = on_first_audio
        #: PCM bytes relayed so far.
        self.bytes_sent = 0
        #: Speech gave up part-way (or never started): the remaining sentences are not spoken.
        self.failed = False
        self._pieces: asyncio.Queue[str | None] = asyncio.Queue()
        self._jobs: asyncio.Queue[_Job | None] = asyncio.Queue()
        self._slots = asyncio.Semaphore(LOOKAHEAD)
        self._pumps: set[asyncio.Task[None]] = set()
        self._requester: asyncio.Task[None] | None = None
        self._relayer: asyncio.Task[None] | None = None
        self._finished = False

    def start(self) -> None:
        """Begin (call once, from the event loop)."""
        self._requester = asyncio.create_task(self._request_loop(), name="ember-tts-request")
        self._relayer = asyncio.create_task(self._relay_loop(), name="ember-tts-relay")

    def say(self, text: str) -> None:
        """Queue one sentence (already cleaned for speech). Empty text is skipped."""
        if text and not self._finished:
            self._pieces.put_nowait(text)

    async def finish(self) -> bool:
        """No more sentences: wait until the last one is relayed. True when any audio went out."""
        if not self._finished:
            self._finished = True
            self._pieces.put_nowait(None)
        if self._relayer is not None:
            await self._relayer
        return self.bytes_sent > 0

    def cancel(self) -> None:
        """Stop at once: drop what is queued and hang up on the worker."""
        self._finished = True
        for task in (self._requester, self._relayer, *self._pumps):
            _cancel_once(task)

    # ------------------------------------------------------------------ requests

    async def _request_loop(self) -> None:
        """Send sentences to the worker in order, at most LOOKAHEAD at a time."""
        try:
            if self.ready is not None:
                try:
                    if await self.ready is None:
                        self.failed = True
                except Exception:  # the warm call itself blew up: let /speak decide
                    pass
            while True:
                text = await self._pieces.get()
                if text is None:
                    break
                if self.failed:
                    continue
                await self._slots.acquire()
                if self.failed:
                    self._slots.release()
                    continue
                job = self._open(text, holds_slot=True)
                await self._jobs.put(job)
                # The next request goes out only once the worker has this one in its queue.
                await job.opened.wait()
        finally:
            await self._jobs.put(None)

    def _open(self, text: str, holds_slot: bool) -> _Job:
        """Start streaming one sentence from the worker into its own buffer."""
        job = _Job(text)
        job.task = asyncio.create_task(self._pump(job, holds_slot), name="ember-tts-pump")
        self._pumps.add(job.task)
        job.task.add_done_callback(self._pumps.discard)
        return job

    async def _pump(self, job: _Job, holds_slot: bool) -> None:
        """Read one sentence's PCM from the worker into the job's queue."""
        try:
            async with self.voice.stream(job.text) as chunks:
                job.opened.set()
                async for chunk in chunks:
                    if chunk:
                        job.chunks.put_nowait(chunk)
            job.chunks.put_nowait(None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # VoiceError, or anything the stream raised mid-way
            job.chunks.put_nowait(exc)
        finally:
            job.opened.set()
            if holds_slot:
                self._slots.release()

    # ------------------------------------------------------------------ relay

    async def _relay_loop(self) -> None:
        """Relay each sentence's audio in order. One retry for a sentence that failed unheard."""
        while True:
            job = await self._jobs.get()
            if job is None:
                return
            if self.failed:
                self._drop(job)
                continue
            outcome = await self._relay(job)
            if outcome == "error" and job.sent == 0:
                self.log.warning("voice.retry")
                again = self._open(job.text, holds_slot=False)
                outcome = await self._relay(again)
            if outcome != "ok":
                self.failed = True
                self.log.warning("voice.gave_up", why=outcome, spoken_bytes=self.bytes_sent)

    def _drop(self, job: _Job) -> None:
        """Hang up on a sentence that will not be spoken."""
        _cancel_once(job.task)

    async def _relay(self, job: _Job) -> str:
        """Turn one sentence's PCM into `audio` events. Returns "ok", "timeout", "error" or "stopped"."""
        timeout = self.first_audio_timeout
        carry = b""
        most = int(longest_seconds(job.text) * AUDIO_RATE) * 2
        while True:
            try:
                item = await asyncio.wait_for(job.chunks.get(), timeout)
            except asyncio.TimeoutError:
                self._drop(job)
                return "timeout"
            if item is None:
                return "ok"  # a stray odd byte in `carry` is not a whole sample: dropped
            if isinstance(item, Exception):
                self.log.warning("voice.error", why=str(item) or type(item).__name__)
                return "error"
            timeout = self.chunk_timeout
            data = carry + item
            usable = len(data) - (len(data) % 2)
            carry = data[usable:]
            for start in range(0, usable, MAX_AUDIO_EVENT_BYTES):
                piece = data[start : min(start + MAX_AUDIO_EVENT_BYTES, usable)]
                if self.bytes_sent == 0 and self.on_first_audio is not None:
                    self.on_first_audio()
                delivered = self.emit(
                    {"type": "audio", "rate": AUDIO_RATE, "b64": base64.b64encode(piece).decode("ascii")}
                )
                if not delivered:
                    self._drop(job)
                    return "stopped"
                job.sent += len(piece)
                self.bytes_sent += len(piece)
                if job.sent >= most:
                    self._drop(job)  # hanging up is what stops the model
                    self.log.warning("voice.ran_on", chars=len(job.text), seconds=round(job.sent / 2 / AUDIO_RATE, 1))
                    return "ok"  # the next sentence is a fresh start for the model
