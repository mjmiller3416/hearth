"""The camera check (ember_bridge/faces.py), against stand-ins for the tablet, the hub and the detector."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from ember_bridge.faces import CAMERA_SWITCH, MODEL_SHA256, Face, FaceCheck, Reading
from ember_bridge.log import EmberLogger
from ember_bridge.wall import WallVolume

SECRET = "the-kiosk-password"
JPEG = b"\xff\xd8\xff\xe0 a still \xff\xd9"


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
    """The hub's two camera-check calls."""

    def __init__(self, wanted_for: int = 3) -> None:
        self.readings: list[dict[str, Any]] = []
        self.wanted_for = wanted_for

    async def face_check_wanted(self, wait: int) -> bool:
        return True

    async def post_face_reading(self, reading: dict[str, Any]) -> str | None:
        self.readings.append(reading)
        return None if len(self.readings) < self.wanted_for else "stopped"


class FakeDetector:
    """Says there is one face, getting closer each look."""

    def __init__(self) -> None:
        self.seen: list[bytes] = []

    def measure(self, jpeg: bytes) -> Reading:
        self.seen.append(jpeg)
        size = 0.1 * len(self.seen)
        return Reading(
            faces=[Face(size=size, width_px=int(size * 352), score=0.9, light=120.0, sharp=150.0)],
            frame_width=352, frame_height=288, light=110.0,
        )  # fmt: skip


def wall_for(tablet: FakeTablet, tmp_path: Path) -> WallVolume:
    settings = tmp_path / "wall.json"
    settings.write_text(json.dumps({"tablet_ip": "192.0.2.20", "remote_admin_password": SECRET}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(tablet.handle))
    return WallVolume(str(settings), EmberLogger("ember-test", "error"), client=client)


def check_for(hub: Any, wall: WallVolume, detector: Any, **kw: Any) -> FaceCheck:
    return FaceCheck(hub, wall, Path("/nowhere.onnx"), EmberLogger("ember-test", "error"), detector=lambda: detector,
                     look_seconds=0.0, warm_up_seconds=0.0, **kw)  # fmt: skip


def test_off_without_the_tablet_or_the_model(tmp_path: Path) -> None:
    log = EmberLogger("ember-test", "error")
    assert not FaceCheck(FakeHub(), WallVolume("", log), tmp_path / "m.onnx", log).available
    wall = wall_for(FakeTablet(), tmp_path)
    missing = FaceCheck(FakeHub(), wall, tmp_path / "m.onnx", log)
    assert not missing.available and "face-model" in missing.unavailable


def test_a_check_measures_reports_numbers_and_turns_the_camera_off(tmp_path: Path) -> None:
    tablet, hub, detector = FakeTablet(), FakeHub(wanted_for=3), FakeDetector()
    summary = asyncio.run(check_for(hub, wall_for(tablet, tmp_path), detector).check(asyncio.Event()))
    # The camera came on for the check and went off at its end.
    assert tablet.switches == [True, False] and not tablet.camera
    assert tablet.stills == 3 and detector.seen == [JPEG] * 3
    # The hub got numbers and words only: no picture, nothing about what a face looks like.
    assert [r["verdict"] for r in hub.readings] == ["far", "good", "good"]
    for reading in hub.readings:
        assert set(reading) == {"verdict", "light", "faces"}
        for face in reading["faces"]:
            assert set(face) == {"size", "score", "light", "sharp", "verdict"}
            assert all(isinstance(v, (int, float, str)) for v in face.values())
    assert summary["looks"] == 3 and summary["faces"] == 3 and summary["frame"] == "352x288"
    # The journal says why it ended, in Hearth's word.
    assert summary["ended"] == "stopped" and summary["unreachable"] == 0


def test_the_bridge_ends_a_check_itself(tmp_path: Path) -> None:
    tablet, hub = FakeTablet(), FakeHub(wanted_for=10_000)
    check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), max_seconds=0.2)
    summary = asyncio.run(asyncio.wait_for(check.check(asyncio.Event()), 5.0))
    assert tablet.switches[-1] is False and not tablet.camera and summary["ended"] == "bridge_limit"


def test_a_check_carries_on_while_hearth_restarts(tmp_path: Path) -> None:
    """Readings Hearth can't take (a deploy) are counted and the check goes on."""
    from ember_bridge.hub import HubUnavailable

    class Restarting(FakeHub):
        async def post_face_reading(self, reading: dict[str, Any]) -> str | None:
            self.readings.append(reading)
            if len(self.readings) in (2, 3):
                raise HubUnavailable("HTTP 502")
            return None if len(self.readings) < 5 else "time_up"

    tablet, hub = FakeTablet(), Restarting()
    summary = asyncio.run(check_for(hub, wall_for(tablet, tmp_path), FakeDetector()).check(asyncio.Event()))
    assert len(hub.readings) == 5 and summary["unreachable"] == 2 and summary["ended"] == "time_up"
    assert tablet.switches == [True, False]


def test_the_camera_goes_off_when_measuring_fails(tmp_path: Path) -> None:
    class Broken:
        def measure(self, jpeg: bytes) -> Reading:
            raise RuntimeError("no")

    tablet = FakeTablet()
    with pytest.raises(RuntimeError):
        asyncio.run(check_for(FakeHub(), wall_for(tablet, tmp_path), Broken()).check(asyncio.Event()))
    assert tablet.switches == [True, False]


def test_a_still_fully_refuses_is_reported_unseen(tmp_path: Path) -> None:
    class CameraOff(FakeTablet):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if dict(request.url.params).get("cmd") == "getCamshot":
                return httpx.Response(200, json={"status": "Error", "statustext": "Motion detection is disabled"})
            return super().handle(request)

    hub = FakeHub(wanted_for=2)
    summary = asyncio.run(check_for(hub, wall_for(CameraOff(), tmp_path), FakeDetector()).check(asyncio.Event()))
    assert [r["verdict"] for r in hub.readings] == ["unseen", "unseen"] and summary["failed"] == 2


def test_verdicts() -> None:
    def face(**kw: float) -> Face:
        values = {"size": 0.25, "width_px": 88, "score": 0.9, "light": 120.0, "sharp": 150.0, **kw}
        return Face(**values)  # type: ignore[arg-type]

    assert face().verdict() == "good"
    assert face(size=0.1).verdict() == "far"
    assert face(light=20.0).verdict() == "dark"
    assert face(sharp=5.0).verdict() == "blurry"
    assert Reading([], 352, 288, light=100.0).verdict() == "none"
    assert Reading([], 352, 288, light=10.0).verdict() == "dark"
    assert Reading([face(), face()], 352, 288, light=100.0).verdict() == "several"


def test_the_real_detector_on_a_blank_still() -> None:
    """With the model installed: a still with nobody in it has no faces, and is measured in memory."""
    cv2 = pytest.importorskip("cv2")
    import hashlib

    import numpy as np

    from ember_bridge.config import DEFAULT_FACE_MODEL
    from ember_bridge.faces import YuNetDetector

    model = Path(DEFAULT_FACE_MODEL).expanduser()
    if not model.is_file() or hashlib.sha256(model.read_bytes()).hexdigest() != MODEL_SHA256:
        pytest.skip("face model not installed")
    ok, jpeg = cv2.imencode(".jpg", np.full((288, 352, 3), 128, np.uint8))
    reading = YuNetDetector(model).measure(jpeg.tobytes())
    assert ok and reading is not None and reading.faces == [] and (reading.frame_width, reading.frame_height) == (352, 288)
    assert YuNetDetector(model).measure(b"not a picture") is None
