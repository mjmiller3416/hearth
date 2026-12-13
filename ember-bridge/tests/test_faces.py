"""The wall's camera (ember_bridge/faces.py), against stand-ins for the tablet, the hub and the models."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from ember_bridge import faces as faces_mod
from ember_bridge.faces import CAMERA_SWITCH, MODEL_SHA256, TEACH_LOOKS, Face, FaceBook, FaceCheck, Presence, Reading
from ember_bridge.hub import HubUnavailable
from ember_bridge.log import EmberLogger

SECRET = "the-kiosk-password"
JPEG = b"\xff\xd8\xff\xe0 a still \xff\xd9"
LOG = EmberLogger("ember-test", "error")
RNG = np.random.default_rng(7)
#: Each person's "true" face print; looks are that plus a little noise.
PEOPLE = {key: RNG.normal(size=128) for key in ("ollie", "lincoln", "maryann")}


def look_of(key: str, noise: float = 0.3) -> np.ndarray:
    return PEOPLE[key] + RNG.normal(scale=noise, size=128)


class FakeTablet:
    """Fully Kiosk's Remote Admin, as far as the camera goes."""

    def __init__(self) -> None:
        self.camera = False
        self.switches: list[bool] = []
        self.stills = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        if query.get("password") != SECRET:
            return httpx.Response(200, json={"status": "Error", "statustext": "Please login"})
        if query["cmd"] == "setBooleanSetting" and query["key"] == CAMERA_SWITCH:
            self.camera = query["value"] == "true"
            self.switches.append(self.camera)
            return httpx.Response(200, json={"status": "OK"})
        if query["cmd"] == "getCamshot":
            if not self.camera:
                return httpx.Response(200, json={"status": "Error", "statustext": "Motion detection is disabled"})
            self.stills += 1
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        return httpx.Response(200, json={"status": "Error"})


class FakeHub:
    """The hub's camera calls. A check is wanted for `wanted_for` readings."""

    def __init__(self, wanted_for: int = 3, modes: list[dict[str, Any]] | None = None) -> None:
        self.readings: list[dict[str, Any]] = []
        self.presence: list[tuple[str | None, bool]] = []
        self.books: list[dict[str, Any]] = []
        self.wanted_for = wanted_for
        #: What `face_mode` answers, in turn (the last one repeats).
        self.modes = modes or [{"wanted": False}]
        self.asked: list[str] = []

    async def face_mode(self, have: str, wait: int) -> dict[str, Any]:
        self.asked.append(have)
        answer = self.modes.pop(0) if len(self.modes) > 1 else self.modes[0]
        await asyncio.sleep(0.01)
        return answer

    async def post_face_reading(self, reading: dict[str, Any]) -> dict[str, Any]:
        self.readings.append(reading)
        if len(self.readings) < self.wanted_for:
            return {"wanted": True, "mode": "check", "key": "check:"}
        return {"wanted": False, "ended": "stopped"}

    async def post_face_presence(self, member: str | None, several: bool) -> None:
        self.presence.append((member, several))

    async def post_face_book(self, summary: dict[str, Any]) -> None:
        self.books.append(summary)


class FakeDetector:
    """One face per still, getting closer each look; with prints when asked, from `who`."""

    def __init__(self, who: list[str | None] | None = None) -> None:
        self.seen: list[bytes] = []
        self.who = who

    def measure(self, jpeg: bytes, prints_from: float | None = None) -> Reading:
        self.seen.append(jpeg)
        if self.who is not None:
            key = self.who[min(len(self.seen) - 1, len(self.who) - 1)]
            if key is None:
                return Reading(faces=[], frame_width=352, frame_height=288, light=110.0)
            keys = key.split("+")
            return Reading(
                faces=[Face(size=0.25, width_px=88, score=0.9, light=120.0, sharp=150.0) for _ in keys],
                frame_width=352, frame_height=288, light=110.0,
                prints=[look_of(k) if prints_from is not None else None for k in keys],
            )  # fmt: skip
        size = min(0.1 * len(self.seen), 0.5)
        return Reading(
            faces=[Face(size=size, width_px=int(size * 352), score=0.9, light=120.0, sharp=150.0)],
            frame_width=352, frame_height=288, light=110.0,
        )  # fmt: skip


def wall_for(tablet: FakeTablet, tmp_path: Path) -> Any:
    from ember_bridge.wall import WallVolume

    settings = tmp_path / "wall.json"
    settings.write_text(json.dumps({"tablet_ip": "192.0.2.20", "remote_admin_password": SECRET}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(tablet.handle))
    return WallVolume(str(settings), LOG, client=client)


def check_for(hub: Any, wall: Any, detector: Any, tmp_path: Path, **kw: Any) -> FaceCheck:
    return FaceCheck(hub, wall, Path("/nowhere.onnx"), LOG, detector=lambda: detector, look_seconds=0.0,
                     warm_up_seconds=0.0, faces_dir=tmp_path / "faces", **kw)  # fmt: skip


# ---------------------------------------------------------------------- the camera check


def test_off_without_the_tablet_or_the_model(tmp_path: Path) -> None:
    from ember_bridge.wall import WallVolume

    assert not FaceCheck(FakeHub(), WallVolume("", LOG), tmp_path / "m.onnx", LOG).available
    missing = FaceCheck(FakeHub(), wall_for(FakeTablet(), tmp_path), tmp_path / "m.onnx", LOG)
    assert not missing.available and "face-model" in missing.unavailable


def test_a_check_measures_reports_numbers_and_turns_the_camera_off(tmp_path: Path) -> None:
    tablet, hub, detector = FakeTablet(), FakeHub(wanted_for=3), FakeDetector()
    summary = asyncio.run(check_for(hub, wall_for(tablet, tmp_path), detector, tmp_path).check(asyncio.Event()))
    assert tablet.switches == [True, False] and not tablet.camera
    assert tablet.stills == 3 and detector.seen == [JPEG] * 3
    # The hub got numbers and words only: no picture, nothing about what a face looks like.
    assert [r["verdict"] for r in hub.readings] == ["far", "good", "good"]
    for reading in hub.readings:
        assert set(reading) == {"verdict", "light", "faces"}
        for face in reading["faces"]:
            assert set(face) == {"size", "score", "light", "sharp", "verdict"}
    assert summary["looks"] == 3 and summary["frame"] == "352x288"
    assert summary["ended"] == "stopped" and summary["unreachable"] == 0


def test_the_bridge_ends_a_check_itself(tmp_path: Path) -> None:
    tablet = FakeTablet()
    check = check_for(FakeHub(wanted_for=10_000), wall_for(tablet, tmp_path), FakeDetector(), tmp_path, max_seconds=0.2)
    summary = asyncio.run(asyncio.wait_for(check.check(asyncio.Event()), 5.0))
    assert tablet.switches[-1] is False and not tablet.camera and summary["ended"] == "bridge_limit"


def test_a_check_carries_on_while_hearth_restarts(tmp_path: Path) -> None:
    class Restarting(FakeHub):
        async def post_face_reading(self, reading: dict[str, Any]) -> dict[str, Any]:
            self.readings.append(reading)
            if len(self.readings) in (2, 3):
                raise HubUnavailable("HTTP 502")
            if len(self.readings) < 5:
                return {"wanted": True, "mode": "check", "key": "check:"}
            return {"wanted": False, "ended": "time_up"}

    tablet, hub = FakeTablet(), Restarting()
    summary = asyncio.run(check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), tmp_path).check(asyncio.Event()))
    assert len(hub.readings) == 5 and summary["unreachable"] == 2 and summary["ended"] == "time_up"
    assert tablet.switches == [True, False]


def test_the_camera_goes_off_when_measuring_fails(tmp_path: Path) -> None:
    class Broken:
        def measure(self, jpeg: bytes, prints_from: float | None = None) -> Reading:
            raise RuntimeError("no")

    tablet = FakeTablet()
    with pytest.raises(RuntimeError):
        asyncio.run(check_for(FakeHub(), wall_for(tablet, tmp_path), Broken(), tmp_path).check(asyncio.Event()))
    assert tablet.switches == [True, False]


def test_a_still_fully_refuses_is_reported_unseen(tmp_path: Path) -> None:
    class CameraOff(FakeTablet):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if dict(request.url.params).get("cmd") == "getCamshot":
                return httpx.Response(200, json={"status": "Error", "statustext": "Motion detection is disabled"})
            return super().handle(request)

    hub = FakeHub(wanted_for=2)
    summary = asyncio.run(check_for(hub, wall_for(CameraOff(), tmp_path), FakeDetector(), tmp_path).check(asyncio.Event()))
    assert [r["verdict"] for r in hub.readings] == ["unseen", "unseen"] and summary["failed"] == 2


def test_verdicts() -> None:
    def face(**kw: float) -> Face:
        return Face(**{"size": 0.25, "width_px": 88, "score": 0.9, "light": 120.0, "sharp": 150.0, **kw})  # type: ignore[arg-type]

    assert face().verdict() == "good"
    assert face(size=0.1).verdict() == "far"
    assert face(light=20.0).verdict() == "dark"
    assert face(sharp=5.0).verdict() == "blurry"
    assert Reading([], 352, 288, light=100.0).verdict() == "none"
    assert Reading([], 352, 288, light=10.0).verdict() == "dark"
    assert Reading([face(), face()], 352, 288, light=100.0).verdict() == "several"


# ---------------------------------------------------------------------- face prints


def test_the_book_names_the_right_person_and_keeps_its_files_private(tmp_path: Path) -> None:
    book = FaceBook(tmp_path / "faces", LOG)
    assert not book.anyone and book.match(look_of("ollie")).key is None
    for key in PEOPLE:
        book.add(key, [look_of(key) for _ in range(TEACH_LOOKS)])
    for key in PEOPLE:
        match = book.match(look_of(key))
        assert match.key == key and match.margin > 0.07 and set(match.scores) == set(PEOPLE)
    # A stranger is nobody.
    assert book.match(RNG.normal(size=128)).key is None
    summary = book.summary()
    assert summary["members"]["ollie"]["prints"] == TEACH_LOOKS and summary["members"]["ollie"]["ready"]
    # One owner-only file per person, in an owner-only folder; read back the same.
    folder = tmp_path / "faces"
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(folder / "ollie.json").st_mode) == 0o600
    again = FaceBook(folder, LOG)
    assert again.match(look_of("lincoln")).key == "lincoln"
    sep = again.separation()["ollie"]
    assert sep["own_median"] > sep["others_max"]
    again.forget("ollie")
    assert not (folder / "ollie.json").exists() and "ollie" not in again.summary()["members"]
    assert FaceBook(folder, LOG).match(look_of("ollie")).key is None


def test_the_book_keeps_only_the_newest_prints(tmp_path: Path) -> None:
    book = FaceBook(tmp_path / "faces", LOG)
    total = book.add("ollie", [look_of("ollie") for _ in range(faces_mod.MAX_PRINTS + 10)])
    assert total == faces_mod.MAX_PRINTS


def test_presence_needs_two_looks_and_patience_to_go() -> None:
    p = Presence()
    assert p.look(1, ["ollie"], now=0.0) is None  # one look is not enough
    assert p.look(1, ["ollie"], now=1.0) == ("ollie", False)
    assert p.look(1, ["ollie"], now=2.0) is None  # said once
    assert p.look(1, [None], now=3.0) is None  # someone unknown: no change
    assert p.look(0, [], now=10.0) is None  # gone, but not for long
    assert p.look(0, [], now=2.0 + faces_mod.GONE_SECONDS + 1) == (None, False)
    # Two faces: the family's view.
    assert p.look(2, ["ollie", "lincoln"], now=100.0) is None
    assert p.look(2, ["ollie", None], now=101.0) == (None, True)
    # From several back to one person.
    p.look(1, ["lincoln"], now=102.0)
    assert p.look(1, ["lincoln"], now=103.0) == ("lincoln", False)


# ---------------------------------------------------------------------- teach and watch, following Hearth


async def _run_until(check: FaceCheck, done: Any, seconds: float = 5.0) -> None:
    stopping = asyncio.Event()
    task = asyncio.create_task(check.run(stopping))
    try:
        for _ in range(int(seconds / 0.02)):
            if done():
                break
            await asyncio.sleep(0.02)
    finally:
        stopping.set()
        await asyncio.wait_for(task, 5.0)


def test_teaching_a_person_keeps_prints_here_and_tells_hearth_only_counts(tmp_path: Path) -> None:
    class TeachHub(FakeHub):
        async def post_face_reading(self, reading: dict[str, Any]) -> dict[str, Any]:
            self.readings.append(reading)
            if reading.get("teach", {}).get("done"):
                return {"wanted": False}
            return {"wanted": True, "mode": "teach", "member": "ollie", "key": "teach:ollie"}

    tablet = FakeTablet()
    hub = TeachHub(modes=[{"wanted": True, "mode": "teach", "member": "ollie", "key": "teach:ollie"}, {"wanted": False, "key": "idle"}])
    check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(who=["ollie"]), tmp_path)
    asyncio.run(_run_until(check, lambda: any(r.get("teach", {}).get("done") for r in hub.readings)))
    progress = [r["teach"]["looks"] for r in hub.readings]
    assert progress[:3] == [1, 2, 3] and progress[-1] == TEACH_LOOKS
    assert (tmp_path / "faces" / "ollie.json").exists()
    assert FaceBook(tmp_path / "faces", LOG).match(look_of("ollie")).key == "ollie"
    # Hearth got counts and numbers, never a print.
    assert any(b["members"].get("ollie", {}).get("ready") for b in hub.books)
    for reading in hub.readings:
        assert set(reading) <= {"verdict", "light", "faces", "teach"}
        assert all(isinstance(v, (int, float, str)) for f in reading["faces"] for v in f.values())
    assert tablet.switches[-1] is False


def test_watching_names_the_person_and_says_when_they_are_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(faces_mod, "GONE_SECONDS", 0.0)
    book = FaceBook(tmp_path / "faces", LOG)
    for key in PEOPLE:
        book.add(key, [look_of(key) for _ in range(TEACH_LOOKS)])
    tablet = FakeTablet()
    hub = FakeHub(modes=[{"wanted": True, "mode": "watch", "key": "watch:"}])
    who = ["ollie", "ollie", "ollie", "lincoln+maryann", "lincoln+maryann", None, None, "maryann", "maryann"]
    check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(who=who), tmp_path)
    asyncio.run(_run_until(check, lambda: len(hub.presence) >= 4))
    assert hub.presence[:4] == [("ollie", False), (None, True), (None, False), ("maryann", False)]
    assert tablet.switches[0] is False and tablet.switches[-1] is False  # off at the start and the end


def test_watching_with_nobody_taught_takes_no_stills(tmp_path: Path) -> None:
    tablet = FakeTablet()
    hub = FakeHub(modes=[{"wanted": True, "mode": "watch", "key": "watch:"}])
    detector = FakeDetector(who=["ollie"])
    check = check_for(hub, wall_for(tablet, tmp_path), detector, tmp_path)
    asyncio.run(_run_until(check, lambda: False, seconds=0.3))
    assert detector.seen == [] and hub.presence == []


def test_forget_from_hearth_deletes_the_file(tmp_path: Path) -> None:
    FaceBook(tmp_path / "faces", LOG).add("ollie", [look_of("ollie") for _ in range(TEACH_LOOKS)])
    hub = FakeHub(modes=[{"wanted": False, "key": "idle", "forget": ["ollie"]}, {"wanted": False, "key": "idle"}])
    check = check_for(hub, wall_for(FakeTablet(), tmp_path), FakeDetector(), tmp_path)
    asyncio.run(_run_until(check, lambda: not (tmp_path / "faces" / "ollie.json").exists()))
    assert not (tmp_path / "faces" / "ollie.json").exists()
    assert hub.books and "ollie" not in hub.books[-1]["members"]


# ---------------------------------------------------------------------- the real models


def _model(name: str, sha: str) -> Path:
    import hashlib

    path = Path(f"~/.local/share/hearth-ember/models/{name}").expanduser()
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        pytest.skip(f"{name} not installed")
    return path


def test_the_real_models_on_a_blank_still() -> None:
    """With the models installed: a still with nobody in it has no faces, measured in memory."""
    cv2 = pytest.importorskip("cv2")
    from ember_bridge.faces import MODELS, YuNetDetector

    detector = YuNetDetector(
        _model("face_detection_yunet_2023mar.onnx", MODEL_SHA256),
        _model("face_recognition_sface_2021dec.onnx", MODELS["recognizer"][1]),
    )
    ok, jpeg = cv2.imencode(".jpg", np.full((288, 352, 3), 128, np.uint8))
    reading = detector.measure(jpeg.tobytes(), 0.1)
    assert ok and reading is not None and reading.faces == [] and reading.prints == []
    assert detector.measure(b"not a picture") is None
