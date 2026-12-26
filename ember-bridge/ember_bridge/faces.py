"""The wall's camera: who is standing in front of it, so the wall can show that person's page.

Three things, all through the wall tablet's front camera, all decided by Hearth (the bridge
follows `GET /api/ember/bridge/faces`, a long-poll that answers when the mode changes):

- **watch**: a wall screen is awake and has asked for it (it says so every 20 seconds). The
  camera is on, but a still is only fetched while someone is talking to Penelope (`glance`,
  `look_now`), because each fetch can crash the kiosk app (see GLANCE_SECONDS). While Hearth
  marks the watch `steady` (the wall switches to whoever is in front), it looks three times a
  second all the time instead. Each face is compared with the face prints of the people who
  taught the wall; when the same person is seen in two of three looks, Hearth is told (`POST
  /api/ember/bridge/faces/presence`) and the wall switches to their page. Two faces: the
  family's view. That person not seen for 8 seconds (nobody there, or only a face the wall
  doesn't know): back to it. Who was seen in the last few seconds is also kept (`at_wall`),
  so a spoken turn the voice alone can't place can be named by the face at the wall.
- **teach**: someone pressed Teach for a person in Settings → Faces. While they look at the
  wall, fifteen clear looks are each turned into a face print (SFace, 128 numbers), added to
  that person's file in `faces_dir` on this machine, and the counts posted to Hearth.
- **check**: the camera check. Each still is measured (how big, sure, bright and sharp each
  face is) and the numbers posted; nothing is learned.

What never happens: no still is written anywhere or leaves this machine (each is decoded in
memory, used and dropped); Hearth gets names and counts, never a face print; a print can't be
turned back into a picture. "Forget" in Settings deletes the person's file.

Stills come from the kiosk app's motion detection (Fully Kiosk `getCamshot`, 352×288), which
the bridge switches on only while a mode is active and off again after.

Off unless `wall_file` is set (ember_bridge/wall.py), OpenCV is installed and the detector is
in place (`python -m ember_bridge face-model` fetches both models). Without the recogniser's
model the check still works and teach/watch don't.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .hub import HubClient, HubRefused, HubUnavailable
from .log import EmberLogger
from .wall import WallVolume

#: OpenCV's YuNet face detector (2023-03, MIT licence) and SFace recogniser (2021-12,
#: Apache-2.0), from the OpenCV model zoo. `python -m ember_bridge face-model` fetches them
#: and refuses any other bytes.
MODELS = {
    "detector": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "recognizer": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}
MODEL_SHA256 = MODELS["detector"][1]

#: The detector's own score below which a face isn't reported at all.
MIN_SCORE = 0.6
#: OpenCV's CPU threads for finding and printing faces. Its default is one per core (24 on
#: headless-server), and they spin after every still: measured 2026-12-14 on a 352x288 still,
#: 45 ms of CPU for 2 ms of work, about 14 % of a core at three looks a second. Two threads take
#: the same 2 ms for 5 ms of CPU. OpenCV's thread count is for the whole process; nothing else
#: in the bridge uses OpenCV.
CV_THREADS = 2
#: A face narrower than this share of the picture is "come closer". Fully's still is 352 px
#: wide, so 0.17 is about 60 px: recognisers work on 112 px faces.
CLOSE_ENOUGH = 0.17
#: Mean brightness (0 to 255) of the face itself below which it is "too dark".
MIN_LIGHT = 45.0
#: Sharpness (variance of the Laplacian over the face) below which it is "blurry".
MIN_SHARP = 25.0

#: Teaching: this many clear looks make a person known, each at least this share of the
#: picture wide.
TEACH_LOOKS = 15
TEACH_MIN_SIZE = 0.14
#: A person's file keeps at most this many prints (the newest), so teaching again in other
#: light adds to it without growing for ever.
MAX_PRINTS = 60
#: Watching: faces narrower than this are too far to name (about 30 px).
WATCH_MIN_SIZE = 0.085
#: The least similarity (SFace cosine, -1 to 1) that names a person, and how far ahead of the
#: next person it must be. OpenCV's own same-person cutoff is 0.363 for good 112 px faces;
#: these are higher because a wrong page is worse than none. Tune them with `python -m
#: ember_bridge faces` once the family has taught it (it prints how far apart they are).
MATCH_THRESHOLD = 0.45
MATCH_MARGIN = 0.07
#: Of the last three looks, this many must name the same person before the wall is told.
AGREE_LOOKS = 2
#: When the person the wall was told about hasn't been seen for this long, it is told nobody
#: is there. 45 until 2026-12-14 (Mitchell: the page should swap quicker when someone steps
#: away); at three looks a second, 8 seconds is about 24 looks in a row without them.
GONE_SECONDS = 8.0
#: A change the wall didn't get (Hearth unreachable, or no wall screen listening) is said
#: again no sooner than this.
RETELL_SECONDS = 3.0

#: How often a still is taken, by mode. Watching was once a second until 2026-12-14; a look
#: costs ~25 ms (Fully's still over the LAN) plus ~5 ms of detection on the CPU, measured
#: that day, so three a second makes a person's page come up in about a second.
LOOK_SECONDS = {"check": 1.0, "teach": 0.5, "watch": 0.33}
#: Fully Kiosk 1.61.4 has a race in `getCamshot`: it copies the camera's bitmap while the camera
#: may be freeing it, and the whole app then aborts ("cannot access an invalid/free'd bitmap",
#: always on its web server's thread) and the wall reloads. Looking three times a second all
#: day crashed it 60 to 80 times a day (222 crashes 2026-12-22 to 25; Mitchell via Penelope,
#: in the middle of a song). So a watch that isn't `steady` only looks for this long after
#: someone starts talking to her; with AT_WALL_SECONDS it covers a long question too.
GLANCE_SECONDS = 6.0
#: How often a still is taken during a glance.
GLANCE_LOOK_SECONDS = 0.5
#: A turn that arrives with no recent look (a tap on the wall: the bridge hears of it only once
#: the talking is over) waits at most this long for one.
LOOK_NOW_SECONDS = 0.6
#: A person matched in a watch look within this long is "at the wall" for naming a speaker.
AT_WALL_SECONDS = 10.0
#: The camera needs a moment after motion detection starts before Fully has a still.
WARM_UP_SECONDS = 3.0
#: The longest one check or teaching runs, whatever Hearth says (its own limits are shorter).
MAX_CHECK_SECONDS = 240.0
#: How long the long-poll for a change of mode is held open.
WAIT_SECONDS = 25
#: After a failed poll, wait this long before the next (usually Hearth restarting).
RETRY_SECONDS = 3.0
#: A hub without these routes (an older deploy) is asked again this often.
OLD_HUB_SECONDS = 60.0
#: The counts of who is known are posted this often, so a restarted Hearth learns them again.
BOOK_EVERY_SECONDS = 120.0
#: Watching goes on only while Hearth keeps saying so: with no answer from it for this long
#: the camera goes off until it answers again. Hearth's own watch lasts 45 seconds from a
#: wall screen's last "I'm awake".
WATCH_LEASE_SECONDS = 60.0
#: A mode the bridge gave up on because the camera wouldn't start or a look failed is tried
#: again after this long, if Hearth still wants it.
GIVE_UP_SECONDS = 60.0
#: An answer from Hearth that came sooner than this and changed nothing is followed by a
#: pause this long, so no mismatch between the two can become a flat-out loop of requests.
QUICK_ANSWER_SECONDS = 1.0
#: While idle, the camera is checked to be off (and switched off again if the last try
#: failed) this often.
IDLE_SECONDS = 30.0
#: Fully's setting that runs its camera.
CAMERA_SWITCH = "motionDetection"

VERDICTS = ("none", "far", "dark", "blurry", "good", "several")
_KEY = re.compile(r"^[a-z0-9_-]{1,40}$")


def _idle() -> dict[str, Any]:
    return {"mode": "idle", "member": None, "key": "idle", "steady": False}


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
    """One still, measured. `prints` (parallel to `faces`, None where none was made) stay on
    this machine and are never in `for_hub`."""

    faces: list[Face]
    frame_width: int
    frame_height: int
    #: Mean brightness of the whole still (0 to 255): a dark room shows here first.
    light: float
    prints: list[Any] = field(default_factory=list)

    def verdict(self) -> str:
        if not self.faces:
            return "dark" if self.light < MIN_LIGHT / 2 else "none"
        if len(self.faces) > 1:
            return "several"
        return self.faces[0].verdict()

    def for_hub(self) -> dict[str, Any]:
        """What Hearth gets: numbers only, never a picture or a print."""
        return {
            "verdict": self.verdict(),
            "light": round(self.light),
            "faces": [
                {"size": round(f.size, 3), "score": round(f.score, 2), "light": round(f.light), "sharp": round(f.sharp), "verdict": f.verdict()}
                for f in self.faces
            ],
        }


class YuNetDetector:
    """OpenCV's YuNet (finding faces) and, when its model is there, SFace (a print of each).
    Loaded once. `measure` is CPU work: run it off the event loop."""

    def __init__(self, model: Path, recognizer_model: Path | None = None) -> None:
        import cv2  # an optional dependency: FaceCheck reports it missing instead of failing

        cv2.setNumThreads(CV_THREADS)
        self._cv2 = cv2
        self._net = cv2.FaceDetectorYN.create(str(model), "", (320, 320), MIN_SCORE, 0.3, 20)
        self._sface = (
            cv2.FaceRecognizerSF.create(str(recognizer_model), "")
            if recognizer_model is not None and Path(recognizer_model).is_file()
            else None
        )

    def measure(self, jpeg: bytes, prints_from: float | None = None) -> Reading | None:
        """Decode a still in memory and measure its faces. With `prints_from`, faces at least
        that share of the picture wide also get a print. None when the bytes aren't a picture."""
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
            measured: list[tuple[Face, Any]] = []
            for row in [] if found is None else found:
                x, y, w, h = (int(round(float(v))) for v in row[:4])
                x0, y0, x1, y1 = max(0, x), max(0, y), min(width, x + w), min(height, y + h)
                if x1 - x0 < 4 or y1 - y0 < 4:
                    continue
                crop = gray[y0:y1, x0:x1]
                face = Face(
                    size=w / width,
                    width_px=w,
                    score=float(row[14]),
                    light=float(crop.mean()),
                    sharp=float(cv2.Laplacian(crop, cv2.CV_64F).var()),
                )
                print_ = None
                if prints_from is not None and self._sface is not None and face.size >= prints_from:
                    aligned = self._sface.alignCrop(image, row)
                    print_ = np.asarray(self._sface.feature(aligned), dtype=np.float32).reshape(-1).copy()
                    del aligned
                measured.append((face, print_))
            measured.sort(key=lambda fp: fp[0].size, reverse=True)
            return Reading(
                faces=[f for f, _ in measured], frame_width=width, frame_height=height,
                light=float(gray.mean()), prints=[p for _, p in measured],
            )  # fmt: skip
        finally:
            del image  # the still goes no further than this function


def _unit(vector: Any) -> Any:
    import numpy as np

    v = np.asarray(vector, dtype=np.float32).reshape(-1)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


@dataclass(frozen=True)
class FaceMatch:
    """Who a print looks like, and how sure."""

    key: str | None
    score: float
    margin: float
    #: Every taught person's score, for the journal.
    scores: dict[str, float]


class FaceBook:
    """Everyone's face prints, one owner-only JSON file per person in `folder`."""

    def __init__(self, folder: Path, log: EmberLogger) -> None:
        self.folder = Path(folder).expanduser()
        self.log = log
        self._people: dict[str, dict[str, Any]] = {}
        self._matrices: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        if not self.folder.is_dir():
            return
        for path in sorted(self.folder.glob("*.json")):
            key = path.stem
            if not _KEY.match(key):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    # A list or a number is JSON too; without this it was an AttributeError
                    # that stopped the bridge at start (2026-12-13).
                    raise ValueError("not an object")
                prints = [list(map(float, p)) for p in data.get("prints", []) if isinstance(p, list) and len(p) == 128]
            except (OSError, ValueError, TypeError):
                self.log.warning("faces.book_unreadable", member=key)
                continue
            if prints:
                self._people[key] = {"prints": prints[-MAX_PRINTS:], "updated": str(data.get("updated", ""))[:40]}
                self._index(key)

    def _index(self, key: str) -> None:
        import numpy as np

        self._matrices[key] = np.stack([_unit(p) for p in self._people[key]["prints"]])

    def _write(self, key: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        path = self.folder / f"{key}.json"
        temp = path.with_name(path.name + ".part")
        temp.write_text(json.dumps(self._people[key]), encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, path)

    def add(self, key: str, prints: list[Any]) -> int:
        """Add prints to a person. Returns how many they have now."""
        if not _KEY.match(key or "") or not prints:
            return len(self._people.get(key, {}).get("prints", []))
        person = self._people.setdefault(key, {"prints": [], "updated": ""})
        person["prints"] = (person["prints"] + [[round(float(x), 6) for x in _unit(p)] for p in prints])[-MAX_PRINTS:]
        person["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._index(key)
        self._write(key)
        return len(person["prints"])

    def forget(self, key: str) -> None:
        """Delete everything kept for a person."""
        if not _KEY.match(key or ""):
            return
        self._people.pop(key, None)
        self._matrices.pop(key, None)
        (self.folder / f"{key}.json").unlink(missing_ok=True)

    def summary(self) -> dict[str, Any]:
        """Counts only, for Hearth: who is known and from how many looks."""
        return {
            "ready_at": TEACH_LOOKS,
            "members": {
                key: {"prints": len(p["prints"]), "ready": len(p["prints"]) >= TEACH_LOOKS, "updated": p["updated"] or None}
                for key, p in sorted(self._people.items())
            },
        }

    @property
    def anyone(self) -> bool:
        return bool(self._matrices)

    def match(self, print_: Any) -> FaceMatch:
        """The taught person this print is most like. Each person scores the mean of their
        three closest prints, so one odd look neither makes nor breaks a match."""
        import numpy as np

        if print_ is None or not self._matrices:
            return FaceMatch(None, 0.0, 0.0, {})
        v = _unit(print_)
        scores: dict[str, float] = {}
        for key, matrix in self._matrices.items():
            sims = np.sort(matrix @ v)[::-1]
            scores[key] = round(float(sims[: min(3, sims.size)].mean()), 3)
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        best, score = ranked[0]
        margin = score - (ranked[1][1] if len(ranked) > 1 else 0.0)
        named = best if score >= MATCH_THRESHOLD and margin >= MATCH_MARGIN else None
        return FaceMatch(named, score, round(margin, 3), scores)

    def separation(self) -> dict[str, Any]:
        """How far apart the taught people are: each person's prints scored against the rest of
        their own (leaving each one out) and against everyone else's."""
        import numpy as np

        out: dict[str, Any] = {}
        for key, matrix in self._matrices.items():
            own, others = [], []
            for i in range(matrix.shape[0]):
                rest = np.delete(matrix, i, axis=0)
                if rest.shape[0]:
                    own.append(float(np.sort(rest @ matrix[i])[::-1][:3].mean()))
                for other, om in self._matrices.items():
                    if other != key:
                        others.append(float(np.sort(om @ matrix[i])[::-1][:3].mean()))
            out[key] = {
                "prints": int(matrix.shape[0]),
                "own_min": round(min(own), 3) if own else None,
                "own_median": round(statistics.median(own), 3) if own else None,
                "others_max": round(max(others), 3) if others else None,
                "others_median": round(statistics.median(others), 3) if others else None,
            }
        return out


class Presence:
    """Turns look after look into "this person is here", with some patience: the same person
    in AGREE_LOOKS of the last three looks, two faces in as many, or what the wall was told
    not seen for GONE_SECONDS. `look` returns the change to tell Hearth as (member, several),
    or None.

    "Not seen" means that person (or, after "several", two faces) wasn't in a look: nobody
    there, or only a face the wall can't name. Until 2026-12-13 it meant no face at all, so
    when the person it had named walked off and someone it was never taught stood there, the
    wall kept the first person's page for as long as the second stayed.
    """

    def __init__(self, told: str | None = None) -> None:
        self.recent: deque[str | None] = deque(maxlen=3)
        #: What Hearth was last told: a member's key, "several", None (nobody), or "?" when
        #: that isn't known (a new session, or a change that didn't arrive): whatever is seen
        #: next is then said, "nobody" included.
        self.told: str | None = told
        #: When what Hearth was told was last seen to be so (None before the first look).
        self.seen_at: float | None = None
        #: Nothing is said before this (set by `untold`).
        self.not_before = 0.0

    def look(self, faces: int, names: list[str | None], now: float | None = None) -> tuple[str | None, bool] | None:
        now = time.monotonic() if now is None else now
        if self.seen_at is None:
            self.seen_at = now
        if faces >= 2:
            seen: str | None = "several"
        elif faces == 1:
            seen = (names[0] if names else None) or "unknown"
        else:
            seen = None
        self.recent.append(seen)
        if seen is not None and seen == self.told:
            self.seen_at = now
        if now < self.not_before:
            return None
        if seen not in (None, "unknown") and list(self.recent).count(seen) >= AGREE_LOOKS and self.told != seen:
            self.told, self.seen_at = seen, now
            return (None, True) if seen == "several" else (seen, False)
        if self.told is not None and seen in (None, "unknown") and now - self.seen_at >= GONE_SECONDS:
            self.told = None
            return (None, False)
        return None

    def untold(self, now: float | None = None) -> None:
        """The last change didn't reach a wall screen: say what is seen again, soon."""
        self.told = "?"
        self.not_before = (time.monotonic() if now is None else now) + RETELL_SECONDS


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
    #: own (bridge_limit, bridge_stopping, camera_wont_start, refused_N, mode_changed, error).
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


def mode_of(answer: dict[str, Any] | None) -> dict[str, Any]:
    """Hearth's answer as a mode: idle, check, teach (with the member) or watch."""
    if not isinstance(answer, dict) or answer.get("wanted") is not True:
        return _idle()
    mode = answer.get("mode")
    if mode not in ("check", "teach", "watch"):
        mode = "check"  # a hub from before the modes only ever wanted a check
    member = answer.get("member") if mode == "teach" else None
    if mode == "teach" and not (isinstance(member, str) and _KEY.match(member)):
        return _idle()
    key = answer.get("key")
    return {
        "mode": mode,
        "member": member,
        "key": key if isinstance(key, str) and key else f"{mode}:{member or ''}",
        #: A watch that looks all the time, not only while someone is talking to Penelope.
        "steady": mode == "watch" and answer.get("steady") is True,
    }


class FaceCheck:
    """The wall's camera, run as Hearth asks: `run` until the bridge stops."""

    def __init__(
        self,
        hub: HubClient,
        wall: WallVolume,
        model: Path,
        log: EmberLogger,
        detector: Callable[[], Any] | None = None,
        look_seconds: float | None = None,
        warm_up_seconds: float = WARM_UP_SECONDS,
        max_seconds: float = MAX_CHECK_SECONDS,
        faces_dir: Path | str = "~/.local/share/hearth-ember/faces",
        recognizer_model: Path | str | None = None,
    ) -> None:
        self.hub = hub
        self.wall = wall
        self.model = Path(model).expanduser()
        self.recognizer_model = Path(recognizer_model).expanduser() if recognizer_model else None
        self.log = log.child(part="faces")
        self.look_seconds = look_seconds
        self.warm_up_seconds = warm_up_seconds
        self.max_seconds = max_seconds
        self._make_detector = detector or (lambda: YuNetDetector(self.model, self.recognizer_model))
        self._detector: Any = None
        self.book = FaceBook(Path(faces_dir), self.log)
        self.mode: dict[str, Any] = _idle()
        #: The key of a mode the bridge ended itself (its own time limit, a camera that won't
        #: start, a look that failed): ignored until Hearth's mode moves on, or, when
        #: `_expired_until` is set, until then.
        self._expired: str | None = None
        self._expired_until: float | None = None
        self._changed = asyncio.Event()
        #: True or False once the tablet has said so; None while it isn't known (before the
        #: first "off", and after any call to the tablet that failed).
        self._camera_on: bool | None = None
        #: The looks of the teaching under way and whose they are. Here, not inside the
        #: session, so a "forget" for that person can drop them.
        self._teach: list[Any] = []
        self._teach_for: str | None = None
        #: Held while a person's prints are written or deleted, so a "forget" and the end of
        #: a teaching of the same person happen one after the other.
        self._book_lock = asyncio.Lock()
        #: When Hearth last answered the follower, and when the counts were last posted.
        self._heard_at = time.monotonic()
        self._book_at = 0.0
        #: Each person matched in a watch look, and when (monotonic): see `at_wall`.
        self._seen_at: dict[str, float] = {}
        #: A watch that isn't steady looks until this moment (monotonic); `glance` moves it on.
        self._glance_until = 0.0
        #: Set by `glance` and by a change of mode: ends the watch's wait for something to do.
        self._nudge = asyncio.Event()
        #: When a watch look last got a still, and an event set at each one (`look_now`).
        self._looked_at: float | None = None
        self._looked = asyncio.Event()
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

    @property
    def can_recognise(self) -> bool:
        """Teaching and watching also need the recogniser's model."""
        return self.available and self.recognizer_model is not None and self.recognizer_model.is_file()

    def at_wall(self, now: float | None = None) -> set[str]:
        """The people the camera has named in front of the wall in the last AT_WALL_SECONDS.

        Only while watching (the camera is off otherwise, so this is empty soon after). Used to
        name who is speaking when the voice alone isn't sure (turn.decide_speaker).
        """
        now = time.monotonic() if now is None else now
        return {key for key, at in self._seen_at.items() if now - at <= AT_WALL_SECONDS}

    def glance(self, seconds: float = GLANCE_SECONDS) -> None:
        """Someone is talking to Penelope: look at who is at the wall for the next few seconds.

        Does nothing unless Hearth has the camera watching (a wall is awake, someone is taught).
        """
        if self.mode["mode"] == "watch":
            self._glance_until = max(self._glance_until, time.monotonic() + seconds)
            self._nudge.set()

    async def look_now(self) -> None:
        """Make sure `at_wall` rests on a recent look, waiting LOOK_NOW_SECONDS at most for one."""
        if self.mode["mode"] != "watch" or not self.book.anyone:
            return
        if self._looked_at is not None and time.monotonic() - self._looked_at <= AT_WALL_SECONDS:
            return
        self._looked.clear()
        self.glance(LOOK_NOW_SECONDS)
        try:
            await asyncio.wait_for(self._looked.wait(), LOOK_NOW_SECONDS)
        except asyncio.TimeoutError:
            pass  # the camera is still starting, or the tablet didn't answer

    def _interval(self, mode: str) -> float:
        if self.look_seconds is not None:
            return self.look_seconds
        if mode == "watch" and not self.mode["steady"]:
            return GLANCE_LOOK_SECONDS
        return LOOK_SECONDS.get(mode, 1.0)

    def set_mode(self, mode: dict[str, Any]) -> None:
        """What Hearth wants now. A mode the bridge has already ended itself stays ended until
        Hearth's mode moves on (to idle too), or until its time to try again has come.

        Until 2026-12-13 only another mode cleared an ended one, and every mode's key is a
        constant ("watch:", "check:", "teach:<member>"): Hearth going idle and asking again
        an hour later was ignored, so one camera hiccup ended watching until the bridge was
        restarted.
        """
        if self._expired is not None:
            retry = self._expired_until is not None and time.monotonic() >= self._expired_until
            if mode["key"] == self._expired and not retry:
                mode = _idle()
            else:
                self._expired, self._expired_until = None, None
        self._become(mode)

    def _become(self, mode: dict[str, Any]) -> None:
        if mode["key"] != self.mode["key"]:
            self.mode = mode
            self._changed.set()
            self._nudge.set()

    def _end_mode(self, key: str, retry_after: float | None = None) -> None:
        """The bridge ends a mode itself and goes idle. With `retry_after`, the mode is taken
        up again after that many seconds if Hearth still wants it (a camera that wouldn't
        start); without, only once Hearth's mode has moved on (the bridge's own time limit)."""
        if key != "idle":
            self._expired = key
            self._expired_until = None if retry_after is None else time.monotonic() + retry_after
        self._become(_idle())

    # ------------------------------------------------------------------ following Hearth

    async def _post_book(self) -> None:
        try:
            await self.hub.post_face_book({**self.book.summary(), "available": self.can_recognise})
        except (HubUnavailable, HubRefused) as exc:
            self.log.debug("faces.book_post_failed", why=str(exc)[:120])

    async def _follow(self, stopping: asyncio.Event) -> None:
        """Keep `self.mode` in step with Hearth, and carry out any "forget".

        Nothing but the bridge stopping ends this (2026-12-13): an error nobody foresaw used
        to end it without a word, and the camera then did whatever Hearth had last asked.
        """
        while not stopping.is_set():
            try:
                await self._follow_once(stopping)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.error("faces.follow_failed", why=type(exc).__name__, detail=str(exc)[:200])
                self._watch_lease()
                await _sleep_or_stop(stopping, RETRY_SECONDS)

    async def _follow_once(self, stopping: asyncio.Event) -> None:
        """One request to Hearth for the mode, and what its answer asks for."""
        if time.monotonic() - self._book_at > BOOK_EVERY_SECONDS:
            await self._post_book()
            self._book_at = time.monotonic()
        # A mode the bridge ended itself is still the one it "has": Hearth then holds the
        # request until its own mode changes. Sending "idle" there made Hearth answer at once
        # with the ended mode, over and over, with no pause (2026-12-13).
        have = self._expired or self.mode["key"]
        asked = time.monotonic()
        try:
            answer = await self.hub.face_mode(have, WAIT_SECONDS)
        except HubRefused as exc:
            self.log.warning("faces.refused", status=exc.status)
            self._become(_idle())
            await _sleep_or_stop(stopping, OLD_HUB_SECONDS if exc.status == 404 else RETRY_SECONDS)
            return
        except HubUnavailable as exc:
            # Hearth restarting, usually. Keep doing what it last asked (watching only for so
            # long), ask again soon, and tell it who is known once it answers (a restart
            # forgets).
            self.log.debug("faces.hub_unavailable", why=str(exc))
            self._book_at = 0.0
            self._watch_lease()
            await _sleep_or_stop(stopping, RETRY_SECONDS)
            return
        self._heard_at = time.monotonic()
        forget = [k for k in answer.get("forget") or [] if isinstance(k, str) and _KEY.match(k)]
        if forget:
            for key in forget:
                async with self._book_lock:  # not while a teaching's prints are being written
                    self.book.forget(key)
                    if key == self._teach_for:
                        # Looks gathered before the "forget" must not come back as prints
                        # when the teaching reaches fifteen (2026-12-13). Emptied in place:
                        # a look that is being taken right now holds this same list.
                        self._teach.clear()
                self.log.info("faces.forgot", member=key)
            await self._post_book()
        before = self.mode["key"]
        self.set_mode(mode_of(answer))
        if not forget and self.mode["key"] == before and time.monotonic() - asked < QUICK_ANSWER_SECONDS:
            await _sleep_or_stop(stopping, QUICK_ANSWER_SECONDS)

    def _watch_lease(self) -> None:
        """Stop watching when Hearth hasn't answered for WATCH_LEASE_SECONDS.

        Hearth's own watch runs out 45 seconds after a wall screen last asked; while Hearth
        can't be reached the bridge never hears that, and the camera stayed on for as long as
        the outage lasted (2026-12-13). A check or a teaching carries on through a restart on
        purpose and has its own limit. Hearth's next answer starts the watch again.
        """
        quiet = time.monotonic() - self._heard_at
        if self.mode["mode"] == "watch" and quiet > WATCH_LEASE_SECONDS:
            self.log.warning("faces.watch_lease_over", seconds=round(quiet))
            self._become(_idle())

    # ------------------------------------------------------------------ the camera

    async def _camera(self, on: bool) -> bool:
        """Switch the tablet's camera on or off. True when the tablet said it did.

        A call that fails leaves the camera not known to be either way (a timed-out "on" can
        still have reached the tablet), so the next "off" is really sent. Until 2026-12-13 a
        failure was remembered as "off", and an "off" that failed was never tried again.
        """
        if self._camera_on is on:
            return True
        self._camera_on = None  # not known while the call is in the air, or if it is cancelled there
        ok = await self.wall.set_switch(CAMERA_SWITCH, on)
        self._camera_on = on if ok else None
        return ok

    async def camera_off(self) -> None:
        """The camera off, unless the tablet has already said it is. For the bridge's shutdown:
        `run` switches it off as it ends, but a cancel that lands in the middle of that call
        (service.py cancels its tasks as it stops) left the camera on (2026-12-13)."""
        if self.available and self._camera_on is not False:
            await self._camera(False)

    async def run(self, stopping: asyncio.Event) -> None:
        """Follow Hearth and run the camera as it asks, until `stopping` is set."""
        if not self.available:
            return
        # A crash may have left the camera on: the first idle pass below switches it off.
        self._camera_on = None
        follower = asyncio.create_task(self._follow(stopping), name="ember-faces-follow")
        try:
            while not stopping.is_set():
                # Cleared before the mode is read, never after an await: a mode that arrived
                # while the camera was being switched off was wiped out here and sat unseen
                # for the whole wait (2026-12-13).
                self._changed.clear()
                if self.mode["mode"] == "idle":
                    await self._camera(False)
                    await _wait_any(stopping, self._changed, IDLE_SECONDS)
                    continue
                try:
                    await self._session(stopping)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # a bad still or model: the camera off, this mode over for now, carry on
                    self.log.error("faces.session_failed", why=type(exc).__name__, detail=str(exc)[:200])
                    await self._camera(False)
                    self._end_mode(self.mode["key"], GIVE_UP_SECONDS)
                    await _sleep_or_stop(stopping, RETRY_SECONDS)
        finally:
            follower.cancel()
            await asyncio.gather(follower, return_exceptions=True)
            self._camera_on = None  # whatever was last heard, say it once more on the way out
            await self._camera(False)

    async def check(self, stopping: asyncio.Event) -> dict[str, Any]:
        """One camera check by itself, with no follower (tests). Returns its summary."""
        self.mode = {"mode": "check", "member": None, "key": "check:"}
        try:
            summary = await self._session(stopping)
        finally:
            await self._camera(False)
        return summary or {}

    async def _session(self, stopping: asyncio.Event) -> dict[str, Any] | None:
        """Looks, for as long as the mode isn't idle. Returns the last check's summary."""
        if self._detector is None:
            self._detector = await asyncio.to_thread(self._make_detector)
        tally: CheckTally | None = None
        self._teach, self._teach_for = [], None
        teach_started = 0.0
        # What Hearth was last told isn't known here (an earlier session may have named
        # someone who has since left), so the first thing seen is said, "nobody" included.
        presence = Presence(told="?")
        last: dict[str, Any] | None = None

        def end_check(why: str) -> None:
            nonlocal tally, last
            if tally is not None:
                tally.ended = tally.ended or why
                last = tally.summary()
                self.log.info("faces.check_ended", **last)
                tally = None

        try:
            if not await self._camera(True):
                self.log.warning("faces.camera_wont_start")
                if self.mode["mode"] == "check":
                    tally = CheckTally()
                    end_check("camera_wont_start")
                self._end_mode(self.mode["key"], GIVE_UP_SECONDS)
                return last
            await _sleep_or_stop(stopping, self.warm_up_seconds)
            while not stopping.is_set() and self.mode["mode"] != "idle":
                mode, member, key = self.mode["mode"], self.mode["member"], self.mode["key"]
                if mode != "check":
                    end_check("mode_changed")
                if mode != "teach" or member != self._teach_for:
                    self._teach, self._teach_for, teach_started = [], (member if mode == "teach" else None), time.monotonic()
                began = time.monotonic()
                if mode == "check":
                    if tally is None:
                        tally = CheckTally()
                        self.log.info("faces.check_started")
                    if time.monotonic() - tally.started > self.max_seconds:
                        end_check("bridge_limit")
                        self._end_mode(key)
                        break
                    answer = await self._look_check(tally)
                    if answer is not None and answer.get("ended"):
                        end_check(str(answer["ended"])[:40])
                        self.set_mode(mode_of(answer))
                elif mode == "teach" and member:
                    if time.monotonic() - teach_started > self.max_seconds:
                        self._end_mode(key)
                        break
                    await self._look_teach(member, self._teach)
                elif mode == "watch":
                    if not self.mode["steady"] and began >= self._glance_until:
                        # Nobody is talking to her: no still is fetched until someone is.
                        # Nothing is awaited between reading the mode and this clear, so
                        # neither a new mode nor a glance can be wiped out unseen.
                        self._nudge.clear()
                        await _wait_any(stopping, self._nudge, IDLE_SECONDS)
                        continue
                    await self._look_watch(presence)
                await _sleep_or_stop(stopping, max(0.0, self._interval(mode) - (time.monotonic() - began)))
            if tally is not None:
                end_check("bridge_stopping" if stopping.is_set() else "mode_changed")
        except BaseException:
            if tally is not None:
                tally.ended = tally.ended or "error"
            raise
        finally:
            end_check("mode_changed")
        return last

    async def _still(self, prints_from: float | None) -> Reading | None:
        still = await self.wall.fetch("getCamshot")
        if not still:
            return None
        try:
            if prints_from is None:
                return await asyncio.to_thread(self._detector.measure, still)
            return await asyncio.to_thread(self._detector.measure, still, prints_from)
        finally:
            del still

    async def _report(self, report: dict[str, Any], tally: CheckTally | None = None) -> dict[str, Any] | None:
        """Post one look. Returns Hearth's answer, or None when it couldn't be reached."""
        try:
            return await self.hub.post_face_reading(report)
        except HubUnavailable:
            # Hearth restarting, usually: it keeps the check on disk, so carry on.
            if tally is not None:
                tally.unreachable += 1
            return None
        except HubRefused as exc:
            self.log.warning("faces.reading_refused", status=exc.status)
            return {"wanted": False, "ended": f"refused_{exc.status}"}

    async def _look_check(self, tally: CheckTally) -> dict[str, Any] | None:
        reading = await self._still(None)
        if reading is None:
            tally.failed += 1
            report: dict[str, Any] = {"verdict": "unseen"}
        else:
            tally.add(reading)
            report = reading.for_hub()
        return await self._report(report, tally)

    async def _look_teach(self, member: str, teach: list[Any]) -> None:
        reading = await self._still(TEACH_MIN_SIZE)
        report: dict[str, Any] = {"verdict": "unseen"} if reading is None else reading.for_hub()
        if reading is not None and len(reading.faces) == 1 and reading.prints and reading.prints[0] is not None:
            face = reading.faces[0]
            if face.light >= MIN_LIGHT and face.sharp >= MIN_SHARP:
                teach.append(reading.prints[0])
        done = len(teach) >= TEACH_LOOKS
        if done:
            async with self._book_lock:  # a "forget" for this person waits, then wins
                total = await asyncio.to_thread(self.book.add, member, list(teach))
            self.log.info("faces.taught", member=member, looks=len(teach), prints=total)
            teach.clear()
            await self._post_book()
        report["teach"] = {"member": member, "looks": TEACH_LOOKS if done else len(teach), "needed": TEACH_LOOKS, "done": done}
        answer = await self._report(report)
        if answer is not None:
            self.set_mode(mode_of(answer))

    async def _look_watch(self, presence: Presence) -> None:
        if not self.book.anyone:
            return
        reading = await self._still(WATCH_MIN_SIZE)
        if reading is None:
            return
        matches = [self.book.match(p) if p is not None else None for p in reading.prints]
        now = time.monotonic()
        for found in matches:
            if found is not None and found.key:
                self._seen_at[found.key] = now
        self._looked_at = now
        self._looked.set()
        change = presence.look(len(reading.faces), [m.key if m else None for m in matches])
        if change is None:
            return
        member, several = change
        best = next((m for m in matches if m is not None), None)
        self.log.info(
            "faces.presence", member=member, several=several, faces=len(reading.faces),
            width_px=reading.faces[0].width_px if reading.faces else None,
            score=best.score if best else None, margin=best.margin if best else None,
            scores=best.scores if best else None,
        )  # fmt: skip
        try:
            told = await self.hub.post_face_presence(member, several)
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("faces.presence_post_failed", why=str(exc)[:120])
            presence.untold()  # say it again at a look that agrees
            return
        if told == 0:
            # Hearth took it but no wall screen was listening (its page reconnects for up to
            # half a minute after a deploy). Until 2026-12-13 that change was never said
            # again, and the person stood at a wall that didn't know them.
            self.log.debug("faces.presence_unheard", member=member, several=several)
            presence.untold()


async def _sleep_or_stop(stopping: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stopping.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def _wait_any(a: asyncio.Event, b: asyncio.Event, seconds: float) -> None:
    tasks = [asyncio.create_task(a.wait()), asyncio.create_task(b.wait())]
    try:
        await asyncio.wait(tasks, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def install_model(target: Path, log: EmberLogger, which: str = "detector") -> bool:
    """Download one of MODELS to `target`, keeping it only if its SHA-256 matches."""
    import httpx

    url, sha = MODELS[which]
    target = Path(target).expanduser()
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == sha:
        log.info("faces.model_present", model=which, path=str(target))
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as res:
            res.raise_for_status()
            with partial.open("wb") as out:
                for chunk in res.iter_bytes():
                    digest.update(chunk)
                    out.write(chunk)
    except (httpx.HTTPError, OSError) as exc:
        partial.unlink(missing_ok=True)
        log.error("faces.model_download_failed", model=which, detail=type(exc).__name__)
        return False
    if digest.hexdigest() != sha:
        partial.unlink(missing_ok=True)
        log.error("faces.model_mismatch", model=which, detail="the download's SHA-256 is not the expected one; nothing kept")
        return False
    os.replace(partial, target)
    log.info("faces.model_installed", model=which, path=str(target))
    return True
