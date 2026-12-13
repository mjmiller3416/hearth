"""The camera check: can the wall's camera make out a face well enough to tell who is there?

A first step towards the wall switching to the person standing in front of it (Hearth's
personal pages). Before anyone's face is learned, this measures whether it could be: someone
starts the check on the wall (Settings → Camera check), stands in front of it, and the wall
says what the camera makes of them ("come a little closer", "too dark", "clear enough").

How it works, and what it never does:

- Nothing looks until a person starts a check on a screen. The bridge long-polls Hearth
  (`GET /api/ember/bridge/faces`) and only when a check is wanted turns on the kiosk app's
  motion detection (Fully Kiosk: its camera), which is what lets the bridge ask for a still
  (`getCamshot`, 352×288). It turns it off again when the check ends, after three minutes, or
  when the bridge starts or stops.
- Each still is decoded in memory, its faces measured (OpenCV's YuNet detector, on the CPU)
  and thrown away. No picture is written anywhere, nothing about what a face looks like is
  computed or kept (no face prints), and nobody is recognised. Only numbers go to Hearth:
  how big each face is, how sure the detector was, how bright and how sharp it is.
- The journal gets one line per check with the same kind of numbers, so the family's real
  distances and light can be judged before face recognition is built (or not).

Off unless `wall_file` is set (the tablet's address and password, ember_bridge/wall.py), the
model is in place (`python -m ember_bridge face-model`) and OpenCV is installed.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .hub import HubClient, HubRefused, HubUnavailable
from .log import EmberLogger
from .wall import WallVolume

#: OpenCV's YuNet face detector (2023-03, MIT licence), from the OpenCV model zoo.
#: `python -m ember_bridge face-model` fetches it and refuses any other bytes.
MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"

#: The detector's own score below which a face isn't reported at all.
MIN_SCORE = 0.6
#: A face narrower than this share of the picture is "come closer". Fully's still is 352 px
#: wide, so 0.17 is about 60 px: recognisers work on 112 px faces, and more than doubling a
#: small face mostly invents detail.
CLOSE_ENOUGH = 0.17
#: Mean brightness (0 to 255) of the face itself below which it is "too dark".
MIN_LIGHT = 45.0
#: Sharpness (variance of the Laplacian over the face) below which it is "blurry".
MIN_SHARP = 25.0

#: How often a still is taken during a check.
LOOK_SECONDS = 1.0
#: The camera needs a moment after motion detection starts before Fully has a still.
WARM_UP_SECONDS = 3.0
#: The longest one check runs, whatever Hearth says (Hearth's own limit is three minutes).
MAX_CHECK_SECONDS = 240.0
#: How long the long-poll for "a check is wanted" is held open.
WAIT_SECONDS = 25
#: After a failed poll, wait this long before the next. Short: a failed poll is usually Hearth
#: restarting for a new version, and until the bridge asks again the screens say it isn't
#: watching.
RETRY_SECONDS = 3.0
#: A hub without the camera check (an older deploy, or one mid-deploy) is asked again this often.
OLD_HUB_SECONDS = 60.0
#: Fully's setting that runs its camera.
CAMERA_SWITCH = "motionDetection"

VERDICTS = ("none", "far", "dark", "blurry", "good", "several")


@dataclass(frozen=True)
class Face:
    """One face in one still, as numbers."""

    #: Width as a share of the picture's width (0 to 1).
    size: float
    #: Width in pixels of the still.
    width_px: int
    #: The detector's confidence (0 to 1).
    score: float
    #: Mean brightness of the face (0 to 255).
    light: float
    #: Variance of the Laplacian over the face: higher is sharper.
    sharp: float

    def verdict(self) -> str:
        """What a person standing there should hear about this face."""
        if self.size < CLOSE_ENOUGH:
            return "far"
        if self.light < MIN_LIGHT:
            return "dark"
        if self.sharp < MIN_SHARP:
            return "blurry"
        return "good"


@dataclass
class Reading:
    """One still, measured."""

    faces: list[Face]
    frame_width: int
    frame_height: int
    #: Mean brightness of the whole still (0 to 255): a dark room shows here first.
    light: float

    def verdict(self) -> str:
        if not self.faces:
            return "dark" if self.light < MIN_LIGHT / 2 else "none"
        if len(self.faces) > 1:
            return "several"
        return self.faces[0].verdict()

    def for_hub(self) -> dict[str, Any]:
        """What Hearth gets: numbers only, never a picture."""
        return {
            "verdict": self.verdict(),
            "light": round(self.light),
            "faces": [
                {"size": round(f.size, 3), "score": round(f.score, 2), "light": round(f.light), "sharp": round(f.sharp), "verdict": f.verdict()}
                for f in self.faces
            ],
        }


class YuNetDetector:
    """OpenCV's YuNet face detector, loaded once. `measure` is CPU work: run it off the event loop."""

    def __init__(self, model: Path) -> None:
        import cv2  # an optional dependency: FaceCheck reports it missing instead of failing

        self._cv2 = cv2
        self._net = cv2.FaceDetectorYN.create(str(model), "", (320, 320), MIN_SCORE, 0.3, 20)

    def measure(self, jpeg: bytes) -> Reading | None:
        """Decode a still in memory and measure its faces. None when it isn't a picture."""
        import numpy as np

        cv2 = self._cv2
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return None
        try:
            height, width = image.shape[:2]
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            self._net.setInputSize((width, height))
            _, found = self._net.detect(image)
            faces: list[Face] = []
            for row in [] if found is None else found:
                x, y, w, h = (int(round(float(v))) for v in row[:4])
                x0, y0, x1, y1 = max(0, x), max(0, y), min(width, x + w), min(height, y + h)
                if x1 - x0 < 4 or y1 - y0 < 4:
                    continue
                crop = gray[y0:y1, x0:x1]
                faces.append(
                    Face(
                        size=w / width,
                        width_px=w,
                        score=float(row[14]),
                        light=float(crop.mean()),
                        sharp=float(cv2.Laplacian(crop, cv2.CV_64F).var()),
                    )
                )
            faces.sort(key=lambda f: f.size, reverse=True)
            return Reading(faces=faces, frame_width=width, frame_height=height, light=float(gray.mean()))
        finally:
            del image  # the still goes no further than this function


@dataclass
class CheckTally:
    """One check's numbers, for the journal."""

    started: float = field(default_factory=time.monotonic)
    looks: int = 0
    failed: int = 0
    verdicts: dict[str, int] = field(default_factory=dict)
    widths: list[int] = field(default_factory=list)
    scores: list[float] = field(default_factory=list)
    lights: list[float] = field(default_factory=list)
    sharps: list[float] = field(default_factory=list)
    frame: str = ""
    #: Readings Hearth couldn't take (it was restarting, usually for a new version).
    unreachable: int = 0
    #: Why the check ended: Hearth's word (stopped, time_up, not_started), or the bridge's
    #: own (bridge_limit, bridge_stopping, camera_wont_start, refused, error).
    ended: str = ""

    def add(self, reading: Reading) -> None:
        self.looks += 1
        self.frame = f"{reading.frame_width}x{reading.frame_height}"
        verdict = reading.verdict()
        self.verdicts[verdict] = self.verdicts.get(verdict, 0) + 1
        for face in reading.faces:
            self.widths.append(face.width_px)
            self.scores.append(face.score)
            self.lights.append(face.light)
            self.sharps.append(face.sharp)

    def summary(self) -> dict[str, Any]:
        def median(values: list[float]) -> float | None:
            return round(statistics.median(values), 2) if values else None

        return {
            "ended": self.ended or "unknown",
            "seconds": round(time.monotonic() - self.started),
            "unreachable": self.unreachable,
            "looks": self.looks,
            "failed": self.failed,
            "frame": self.frame,
            "verdicts": dict(sorted(self.verdicts.items())),
            "faces": len(self.widths),
            "width_px_median": median([float(w) for w in self.widths]),
            "width_px_max": max(self.widths) if self.widths else None,
            "score_median": median(self.scores),
            "light_median": median(self.lights),
            "sharp_median": median(self.sharps),
        }


class FaceCheck:
    """Runs camera checks when a screen asks for one. `run` until the bridge stops."""

    def __init__(
        self,
        hub: HubClient,
        wall: WallVolume,
        model: Path,
        log: EmberLogger,
        detector: Callable[[], Any] | None = None,
        look_seconds: float = LOOK_SECONDS,
        warm_up_seconds: float = WARM_UP_SECONDS,
        max_seconds: float = MAX_CHECK_SECONDS,
    ) -> None:
        self.hub = hub
        self.wall = wall
        self.model = Path(model).expanduser()
        self.log = log.child(part="faces")
        self.look_seconds = look_seconds
        self.warm_up_seconds = warm_up_seconds
        self.max_seconds = max_seconds
        self._make_detector = detector or (lambda: YuNetDetector(self.model))
        self._detector: Any = None
        self.unavailable = ""
        if not wall.configured:
            self.unavailable = "wall_file isn't set, or the file is missing"
        elif detector is None and not self.model.is_file():
            self.unavailable = "the face model isn't installed (python -m ember_bridge face-model)"
        elif detector is None:
            try:
                import cv2  # noqa: F401
            except ImportError:
                self.unavailable = "OpenCV isn't installed (opencv-python-headless)"

    @property
    def available(self) -> bool:
        return not self.unavailable

    async def run(self, stopping: asyncio.Event) -> None:
        """Wait for checks and run them, until `stopping` is set."""
        if not self.available:
            return
        # A crash mid-check may have left the camera on.
        await self.wall.set_switch(CAMERA_SWITCH, False)
        while not stopping.is_set():
            try:
                wanted = await self.hub.face_check_wanted(WAIT_SECONDS)
            except asyncio.CancelledError:
                raise
            except HubRefused as exc:
                self.log.warning("faces.refused", status=exc.status)
                await _sleep_or_stop(stopping, OLD_HUB_SECONDS if exc.status == 404 else RETRY_SECONDS)
                continue
            except HubUnavailable as exc:
                self.log.debug("faces.hub_unavailable", why=str(exc))
                await _sleep_or_stop(stopping, RETRY_SECONDS)
                continue
            if wanted:
                await self.check(stopping)

    async def check(self, stopping: asyncio.Event) -> dict[str, Any]:
        """One check: the camera on, a still a second measured and reported, the camera off."""
        tally = CheckTally()
        self.log.info("faces.check_started")
        try:
            if self._detector is None:
                self._detector = await asyncio.to_thread(self._make_detector)
            if not await self.wall.set_switch(CAMERA_SWITCH, True):
                self.log.warning("faces.camera_wont_start")
                tally.ended = "camera_wont_start"
                return tally.summary()
            await _sleep_or_stop(stopping, self.warm_up_seconds)
            while not stopping.is_set() and time.monotonic() - tally.started < self.max_seconds:
                began = time.monotonic()
                still = await self.wall.fetch("getCamshot")
                reading = await asyncio.to_thread(self._detector.measure, still) if still else None
                del still
                if reading is None:
                    tally.failed += 1
                    report: dict[str, Any] = {"verdict": "unseen"}
                else:
                    tally.add(reading)
                    report = reading.for_hub()
                try:
                    ended = await self.hub.post_face_reading(report)
                except HubUnavailable:
                    # Hearth restarting, usually: it keeps the check on disk, so carry on. The
                    # bridge's own limit still ends it.
                    tally.unreachable += 1
                    ended = None
                except HubRefused as exc:
                    self.log.warning("faces.reading_refused", status=exc.status)
                    ended = f"refused_{exc.status}"
                if ended:
                    tally.ended = ended
                    break
                await _sleep_or_stop(stopping, max(0.0, self.look_seconds - (time.monotonic() - began)))
            if not tally.ended:
                tally.ended = "bridge_stopping" if stopping.is_set() else "bridge_limit"
        except BaseException:
            tally.ended = tally.ended or "error"
            raise
        finally:
            await self.wall.set_switch(CAMERA_SWITCH, False)
            summary = tally.summary()
            self.log.info("faces.check_ended", **summary)
        return summary


async def _sleep_or_stop(stopping: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stopping.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


def install_model(target: Path, log: EmberLogger) -> bool:
    """Download the face detector to `target`, keeping it only if its SHA-256 is MODEL_SHA256."""
    import httpx

    target = Path(target).expanduser()
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == MODEL_SHA256:
        log.info("faces.model_present", path=str(target))
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    try:
        with httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=60.0) as res:
            res.raise_for_status()
            with partial.open("wb") as out:
                for chunk in res.iter_bytes():
                    digest.update(chunk)
                    out.write(chunk)
    except (httpx.HTTPError, OSError) as exc:
        partial.unlink(missing_ok=True)
        log.error("faces.model_download_failed", detail=type(exc).__name__)
        return False
    if digest.hexdigest() != MODEL_SHA256:
        partial.unlink(missing_ok=True)
        log.error("faces.model_mismatch", detail="the download's SHA-256 is not the expected one; nothing kept")
        return False
    os.replace(partial, target)
    log.info("faces.model_installed", path=str(target))
    return True
