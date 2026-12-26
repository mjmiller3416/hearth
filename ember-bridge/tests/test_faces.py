"""The wall's camera (ember_bridge/faces.py), against stand-ins for the tablet, the hub and the models."""

from __future__ import annotations

import asyncio
import time
import json
import logging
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
    """The hub's camera calls. A check is wanted for `wanted_for` readings.

    `face_mode` behaves as Hearth does: it answers at once when the bridge has another mode
    than Hearth's (or a "forget" is waiting), and otherwise holds the request until the mode
    changes (`want`) or `hold` seconds have passed.
    """

    def __init__(self, wanted_for: int = 3, modes: list[dict[str, Any]] | None = None, hold: float = 5.0) -> None:
        self.readings: list[dict[str, Any]] = []
        self.presence: list[tuple[str | None, bool]] = []
        self.books: list[dict[str, Any]] = []
        self.wanted_for = wanted_for
        #: What Hearth wants: the first is its mode now. One that carries "forget" is
        #: answered once, then the next takes over.
        self.modes = modes or [{"wanted": False}]
        self.hold = hold
        #: The `have` of every request, in order.
        self.asked: list[str] = []
        #: How many wall screens hear a presence (0: none is listening).
        self.screens = 1

    def want(self, *modes: dict[str, Any]) -> None:
        """Hearth's mode from now on."""
        self.modes = list(modes)

    async def face_mode(self, have: str, wait: int) -> dict[str, Any]:
        self.asked.append(have)
        await asyncio.sleep(0.001)
        held = 0.0
        while True:
            answer = self.modes[0]
            if answer.get("forget") or faces_mod.mode_of(answer)["key"] != have or held >= self.hold:
                break
            await asyncio.sleep(0.005)
            held += 0.005
        if answer.get("forget") and len(self.modes) > 1:
            self.modes.pop(0)
        return answer

    async def post_face_reading(self, reading: dict[str, Any]) -> dict[str, Any]:
        self.readings.append(reading)
        if len(self.readings) < self.wanted_for:
            return {"wanted": True, "mode": "check", "key": "check:"}
        return {"wanted": False, "ended": "stopped"}

    async def post_face_presence(self, member: str | None, several: bool) -> int | None:
        self.presence.append((member, several))
        return self.screens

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


def wall_for(tablet: FakeTablet, tmp_path: Path, handler: Any = None) -> Any:
    from ember_bridge.wall import WallVolume

    settings = tmp_path / "wall.json"
    settings.write_text(json.dumps({"tablet_ip": "192.0.2.20", "remote_admin_password": SECRET}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler or tablet.handle))
    return WallVolume(str(settings), LOG, client=client)


def check_for(hub: Any, wall: Any, detector: Any, tmp_path: Path, **kw: Any) -> FaceCheck:
    options = {"look_seconds": 0.0, "warm_up_seconds": 0.0, "faces_dir": tmp_path / "faces", **kw}
    return FaceCheck(hub, wall, Path("/nowhere.onnx"), LOG, detector=lambda: detector, **options)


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
    assert p.look(0, [], now=2.0 + faces_mod.GONE_SECONDS - 1) is None  # gone, but not for long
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
                self.want({"wanted": False, "key": "idle"})
                return {"wanted": False}
            return {"wanted": True, "mode": "teach", "member": "ollie", "key": "teach:ollie"}

    tablet = FakeTablet()
    hub = TeachHub(modes=[{"wanted": True, "mode": "teach", "member": "ollie", "key": "teach:ollie"}])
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
    hub = FakeHub(modes=[STEADY])
    who = ["ollie", "ollie", "ollie", "lincoln+maryann", "lincoln+maryann", None, None, "maryann", "maryann"]
    check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(who=who), tmp_path)
    asyncio.run(_run_until(check, lambda: len(hub.presence) >= 4))
    assert hub.presence[:4] == [("ollie", False), (None, True), (None, False), ("maryann", False)]
    assert tablet.switches[0] is False and tablet.switches[-1] is False  # off at the start and the end
    # Everyone named in a look is "at the wall" for a while, for naming a speaker.
    assert {"ollie", "lincoln", "maryann"} <= check.at_wall()
    assert check.at_wall(now=time.monotonic() + faces_mod.AT_WALL_SECONDS + 1) == set()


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


# ---------------------------------------------------------------------- what the 2026-12-13 review found

WATCH = {"wanted": True, "mode": "watch", "key": "watch:"}
TEACH = {"wanted": True, "mode": "teach", "member": "ollie", "key": "teach:ollie"}
#: The watch while Hearth's face switch is on: looks all the time.
STEADY = {"wanted": True, "mode": "watch", "key": "watch:steady", "steady": True}
IDLE = {"wanted": False, "key": "idle"}


def _switch(request: httpx.Request) -> str | None:
    """"true" or "false" when the request switches the camera, else None."""
    query = dict(request.url.params)
    return query.get("value") if query.get("cmd") == "setBooleanSetting" else None


class WontStartOnce(FakeTablet):
    """Says no to the first "on"."""

    refused = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        if _switch(request) == "true" and not self.refused:
            self.refused += 1
            return httpx.Response(200, json={"status": "Error", "statustext": "no camera"})
        return super().handle(request)


class SlowOff(FakeTablet):
    """Takes its time over an "off" while `slow` is set."""

    slow = False
    offs_started = 0

    async def handle_slowly(self, request: httpx.Request) -> httpx.Response:
        if self.slow and _switch(request) == "false":
            self.offs_started += 1
            await asyncio.sleep(0.3)
        return self.handle(request)


def _taught(tmp_path: Path) -> None:
    """Everyone in PEOPLE has taught the wall their face."""
    book = FaceBook(tmp_path / "faces", LOG)
    for key in PEOPLE:
        book.add(key, [look_of(key) for _ in range(TEACH_LOOKS)])


class Running:
    """`check.run` as a task, for the length of an `async with`."""

    def __init__(self, check: FaceCheck) -> None:
        self.check = check
        self.stopping = asyncio.Event()

    async def __aenter__(self) -> "Running":
        self.task = asyncio.create_task(self.check.run(self.stopping))
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        self.stopping.set()
        await asyncio.wait_for(self.task, 5.0)


async def _until(done: Any, seconds: float = 3.0) -> bool:
    for _ in range(int(seconds / 0.01)):
        if done():
            return True
        await asyncio.sleep(0.01)
    return bool(done())


def test_a_mode_the_bridge_gave_up_on_is_not_asked_for_flat_out_and_comes_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The camera wouldn't start once. The bridge then asked Hearth for the mode with no pause
    (it said it had "idle", Hearth answered "watch" at once, the bridge ignored it, and again),
    and never watched after: only another mode cleared the one it had given up on, and Hearth
    going idle isn't one."""
    monkeypatch.setattr(faces_mod, "QUICK_ANSWER_SECONDS", 0.2)

    async def scenario() -> None:
        # Hearth holds a request 0.05 s here (25 s for real) when the bridge has its mode.
        tablet, hub = WontStartOnce(), FakeHub(modes=[WATCH], hold=0.05)
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), tmp_path)
        async with Running(check):
            assert await _until(lambda: tablet.refused == 1)
            before = len(hub.asked)
            await asyncio.sleep(0.5)
            assert len(hub.asked) - before <= 6, f"{len(hub.asked) - before} requests in half a second"
            assert hub.asked[-1] == "watch:" and not tablet.camera
            # Hearth's watch runs out, and later a wall screen asks again.
            hub.want(IDLE)
            assert await _until(lambda: hub.asked[-1] == "idle")
            hub.want(WATCH)
            assert await _until(lambda: tablet.camera), "the bridge never watched again"

    asyncio.run(scenario())


def test_a_camera_that_would_not_start_is_tried_again_while_hearth_still_wants_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A wall that is awake all day keeps Hearth's mode at "watch": it never moves on, so the
    bridge has to try again by itself."""
    monkeypatch.setattr(faces_mod, "GIVE_UP_SECONDS", 0.3)
    monkeypatch.setattr(faces_mod, "QUICK_ANSWER_SECONDS", 0.02)

    async def scenario() -> None:
        tablet, hub = WontStartOnce(), FakeHub(modes=[WATCH], hold=0.1)
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), tmp_path)
        async with Running(check):
            assert await _until(lambda: tablet.camera), "it was never tried again"
            assert tablet.refused == 1

    asyncio.run(scenario())


def test_watching_stops_while_hearth_cannot_be_reached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hearth's own watch ends 45 s after a wall last asked. The bridge can't hear that while
    Hearth is unreachable, and the camera stayed on for the whole outage."""
    monkeypatch.setattr(faces_mod, "WATCH_LEASE_SECONDS", 0.3)
    monkeypatch.setattr(faces_mod, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(faces_mod, "QUICK_ANSWER_SECONDS", 0.02)

    class GoesAway(FakeHub):
        down = False

        async def face_mode(self, have: str, wait: int) -> dict[str, Any]:
            if self.down:
                self.asked.append(have)
                await asyncio.sleep(0.001)
                raise HubUnavailable("ConnectError")
            return await super().face_mode(have, wait)

    async def scenario() -> None:
        tablet, hub = FakeTablet(), GoesAway(modes=[WATCH], hold=0.05)
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), tmp_path)
        async with Running(check):
            assert await _until(lambda: tablet.camera)
            hub.down = True
            assert await _until(lambda: not tablet.camera), "the camera stayed on with Hearth gone"
            assert check.mode["mode"] == "idle"
            hub.down = False
            assert await _until(lambda: tablet.camera), "watching didn't start again when Hearth came back"

    asyncio.run(scenario())


def test_an_on_whose_answer_was_lost_is_followed_by_an_off(tmp_path: Path) -> None:
    """A timed-out "on" can still have reached the tablet. It was remembered as "off", so no
    "off" was sent and the camera ran until the bridge stopped."""

    class LostAnswer(FakeTablet):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if _switch(request) == "true":
                self.camera = True
                self.switches.append(True)
                raise httpx.ReadTimeout("the answer never came")
            return super().handle(request)

    async def scenario() -> None:
        tablet, hub = LostAnswer(), FakeHub(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), tmp_path)
        async with Running(check):
            assert await _until(lambda: True in tablet.switches)
            assert await _until(lambda: not tablet.camera), "no off followed the on that timed out"
            assert tablet.switches[-2:] == [True, False]

    asyncio.run(scenario())


def test_an_off_that_failed_is_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(faces_mod, "IDLE_SECONDS", 0.1)

    class StaysOn(FakeTablet):
        #: How many "off"s it says no to.
        deaf = 1

        def handle(self, request: httpx.Request) -> httpx.Response:
            if _switch(request) == "false" and self.camera and self.deaf:
                self.deaf -= 1
                return httpx.Response(200, json={"status": "Error"})
            return super().handle(request)

    async def scenario() -> None:
        tablet, hub = StaysOn(), FakeHub(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), tmp_path)
        async with Running(check):
            assert await _until(lambda: tablet.camera)
            hub.want(IDLE)
            assert await _until(lambda: tablet.deaf == 0)
            assert await _until(lambda: not tablet.camera), "the off was never tried again"

    asyncio.run(scenario())


def test_a_cancel_in_the_middle_of_the_last_off_still_ends_with_the_camera_off(tmp_path: Path) -> None:
    """As the bridge stops, `run` sees the stop and switches the camera off, and service.py
    cancels its tasks: a cancel that lands inside that last call left the camera on.
    `camera_off` is what the shutdown calls after."""

    async def scenario() -> None:
        tablet, hub = SlowOff(), FakeHub(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path, tablet.handle_slowly), FakeDetector(), tmp_path)
        stopping = asyncio.Event()
        task = asyncio.create_task(check.run(stopping))
        assert await _until(lambda: tablet.camera)
        tablet.slow = True
        stopping.set()
        assert await _until(lambda: tablet.offs_started == 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert tablet.camera, "the cancel came too late to show anything"
        await check.camera_off()
        assert not tablet.camera
        await check.camera_off()  # and nothing more is sent once it is known to be off
        assert tablet.offs_started == 2

    asyncio.run(scenario())


def test_an_error_nobody_foresaw_does_not_end_the_following(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(faces_mod, "RETRY_SECONDS", 0.05)

    class Odd(FakeHub):
        async def face_mode(self, have: str, wait: int) -> dict[str, Any]:
            if not self.asked:
                self.asked.append(have)
                raise RuntimeError("something new")
            return await super().face_mode(have, wait)

    async def scenario() -> None:
        tablet, hub = FakeTablet(), Odd(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(), tmp_path)
        async with Running(check):
            assert await _until(lambda: tablet.camera), "the follower ended with the first error"

    asyncio.run(scenario())


def test_the_person_named_is_gone_when_only_someone_unknown_is_left() -> None:
    """Ollie walks off and someone the wall was never taught stands there: the wall kept
    Ollie's page for as long as they stayed."""
    p = Presence()
    p.look(1, ["ollie"], now=0.0)
    assert p.look(1, ["ollie"], now=1.0) == ("ollie", False)
    gone = 1.0 + faces_mod.GONE_SECONDS
    assert all(p.look(1, [None], now=float(t)) is None for t in range(2, int(gone)))
    assert p.look(1, [None], now=gone) == (None, False)
    assert p.look(1, [None], now=gone + 1.0) is None  # said once
    # Seen again in time, he stays.
    q = Presence()
    q.look(1, ["ollie"], now=0.0)
    q.look(1, ["ollie"], now=1.0)
    assert q.look(1, ["ollie"], now=40.0) is None
    assert q.look(1, [None], now=1.0 + faces_mod.GONE_SECONDS) is None


def test_a_presence_that_does_not_know_what_was_told_says_nobody_too() -> None:
    p = Presence(told="?")
    assert p.look(0, [], now=10.0) is None
    assert p.look(0, [], now=10.0 + faces_mod.GONE_SECONDS) == (None, False)
    assert p.look(0, [], now=11.0 + faces_mod.GONE_SECONDS) is None
    # Someone who is there is named as ever, with no "nobody" first.
    q = Presence(told="?")
    assert q.look(1, ["ollie"], now=0.0) is None
    assert q.look(1, ["ollie"], now=1.0) == ("ollie", False)


def test_a_change_that_was_not_heard_is_said_again_but_not_at_every_look() -> None:
    p = Presence()
    p.look(1, ["ollie"], now=0.0)
    assert p.look(1, ["ollie"], now=1.0) == ("ollie", False)
    p.untold(now=1.0)
    assert p.look(1, ["ollie"], now=2.0) is None
    assert p.look(1, ["ollie"], now=1.0 + faces_mod.RETELL_SECONDS) == ("ollie", False)
    assert p.look(1, ["ollie"], now=2.0 + faces_mod.RETELL_SECONDS) is None


def test_a_new_watch_tells_the_wall_when_nobody_is_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An earlier watch may have named someone who left while the camera was off: each watch
    began as if the wall had been told "nobody", so it never was."""
    monkeypatch.setattr(faces_mod, "GONE_SECONDS", 0.0)
    FaceBook(tmp_path / "faces", LOG).add("ollie", [look_of("ollie") for _ in range(TEACH_LOOKS)])
    hub = FakeHub(modes=[STEADY])
    check = check_for(hub, wall_for(FakeTablet(), tmp_path), FakeDetector(who=[None]), tmp_path)
    asyncio.run(_run_until(check, lambda: bool(hub.presence), seconds=2.0))
    assert hub.presence == [(None, False)]


def test_a_presence_no_wall_screen_heard_is_said_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a deploy the wall's page takes up to half a minute to listen again. Hearth then
    answers `told: 0`; the bridge dropped that answer and the person was never named."""
    monkeypatch.setattr(faces_mod, "RETELL_SECONDS", 0.05)
    FaceBook(tmp_path / "faces", LOG).add("ollie", [look_of("ollie") for _ in range(TEACH_LOOKS)])

    async def scenario() -> None:
        hub = FakeHub(modes=[STEADY])
        hub.screens = 0
        check = check_for(hub, wall_for(FakeTablet(), tmp_path), FakeDetector(who=["ollie"]), tmp_path, look_seconds=0.01)
        async with Running(check):
            assert await _until(lambda: len(hub.presence) >= 2), "it was said once and never again"
            said = len(hub.presence)
            hub.screens = 1
            assert await _until(lambda: len(hub.presence) == said + 1)
            await asyncio.sleep(0.3)
            assert len(hub.presence) == said + 1  # heard now: not said again
        assert set(hub.presence) == {("ollie", False)}

    asyncio.run(scenario())


def test_a_forget_in_the_middle_of_a_teaching_drops_the_looks_gathered_so_far(tmp_path: Path) -> None:
    """The looks were kept, and at fifteen they became that person's prints again."""

    class ForgetMidway(FakeHub):
        async def post_face_reading(self, reading: dict[str, Any]) -> dict[str, Any]:
            self.readings.append(reading)
            if len(self.readings) == 4:
                self.want({**TEACH, "forget": ["ollie"]}, TEACH)
            if reading.get("teach", {}).get("done"):
                self.want(IDLE)
                return {"wanted": False}
            return TEACH

    hub = ForgetMidway(modes=[TEACH])
    check = check_for(hub, wall_for(FakeTablet(), tmp_path), FakeDetector(who=["ollie"]), tmp_path, look_seconds=0.01)
    asyncio.run(_run_until(check, lambda: any(r.get("teach", {}).get("done") for r in hub.readings)))
    progress = [r["teach"]["looks"] for r in hub.readings]
    drops = [i for i, (a, b) in enumerate(zip(progress, progress[1:])) if b < a]
    assert len(drops) == 1, f"the count never started over: {progress}"
    # Every print kept is from after the forget.
    assert progress[drops[0] + 1 :] == list(range(1, TEACH_LOOKS + 1))
    assert FaceBook(tmp_path / "faces", LOG).summary()["members"]["ollie"]["prints"] == TEACH_LOOKS


def test_a_mode_that_arrives_while_the_camera_is_being_switched_off_is_not_missed(tmp_path: Path) -> None:
    """The "something changed" flag was cleared after that call, so a mode that came during
    it waited out the whole idle wait (30 s) before anything happened."""

    async def scenario() -> None:
        tablet, hub = SlowOff(), FakeHub(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path, tablet.handle_slowly), FakeDetector(), tmp_path)
        async with Running(check):
            assert await _until(lambda: tablet.camera)
            tablet.slow = True
            hub.want(IDLE)
            assert await _until(lambda: tablet.offs_started == 1)  # the "off" is in the air
            hub.want(WATCH)
            assert await _until(lambda: tablet.switches.count(True) == 2, 2.0), "the mode sat unseen"
            tablet.slow = False

    asyncio.run(scenario())


def test_a_prints_file_of_the_wrong_shape_is_skipped(tmp_path: Path) -> None:
    """JSON that isn't an object stopped the bridge at start."""
    folder = tmp_path / "faces"
    FaceBook(folder, LOG).add("ollie", [look_of("ollie") for _ in range(TEACH_LOOKS)])
    (folder / "lincoln.json").write_text("[1, 2, 3]")
    (folder / "maryann.json").write_text('"prints"')
    (folder / "mitchell.json").write_text('{"prints": 7}')
    book = FaceBook(folder, LOG)
    assert set(book.summary()["members"]) == {"ollie"}
    assert book.match(look_of("ollie")).key == "ollie"


def test_the_tablets_password_never_reaches_a_log_through_httpx(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """httpx writes each request's whole address at info level, and the tablet's holds its
    password. Nothing shows those lines while the root logger is left alone; anything that
    set it up would have. ember_bridge/log.py switches them off."""
    caplog.set_level(logging.INFO)
    tablet = FakeTablet()
    assert asyncio.run(wall_for(tablet, tmp_path).set_switch(CAMERA_SWITCH, True)) and tablet.camera
    assert SECRET not in caplog.text and "HTTP Request" not in caplog.text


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
    from ember_bridge.faces import CV_THREADS, MODELS, YuNetDetector

    detector = YuNetDetector(
        _model("face_detection_yunet_2023mar.onnx", MODEL_SHA256),
        _model("face_recognition_sface_2021dec.onnx", MODELS["recognizer"][1]),
    )
    ok, jpeg = cv2.imencode(".jpg", np.full((288, 352, 3), 128, np.uint8))
    reading = detector.measure(jpeg.tobytes(), 0.1)
    assert ok and reading is not None and reading.faces == [] and reading.prints == []
    assert detector.measure(b"not a picture") is None
    # OpenCV's default (a spinning thread per core) cost 20 times the work it did (2026-12-14).
    assert cv2.getNumThreads() == CV_THREADS


# ---------------------------------------------------------------------- looking only while someone talks to her


def test_a_watch_takes_no_stills_until_someone_talks_to_her(tmp_path: Path) -> None:
    """Every still can crash the kiosk app: three a second all day took the wall down 60 to 80
    times a day (2026-12-25), when the only use for them was naming who is speaking."""
    _taught(tmp_path)

    async def scenario() -> None:
        tablet, hub = FakeTablet(), FakeHub(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(who=["ollie"]), tmp_path, look_seconds=0.02)
        async with Running(check):
            assert await _until(lambda: tablet.camera)
            await asyncio.sleep(0.3)
            assert tablet.stills == 0 and check.at_wall() == set()
            check.glance(0.3)
            assert await _until(lambda: check.at_wall() == {"ollie"}), "nobody looked while someone was talking"
            await asyncio.sleep(0.4)
            looked = tablet.stills
            await asyncio.sleep(0.2)
            assert tablet.stills == looked, "it went on looking after the glance"
            check.glance(0.3)
            assert await _until(lambda: tablet.stills > looked), "a second question got no look"
            hub.want(IDLE)
            assert await _until(lambda: not tablet.camera), "the waiting watch missed Hearth going idle"

    asyncio.run(scenario())


def test_a_steady_watch_looks_all_the_time(tmp_path: Path) -> None:
    _taught(tmp_path)

    async def scenario() -> None:
        tablet, hub = FakeTablet(), FakeHub(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(who=["ollie"]), tmp_path, look_seconds=0.01)
        async with Running(check):
            assert await _until(lambda: tablet.camera)
            hub.want(STEADY)  # the face switch comes back on while it is watching
            assert await _until(lambda: tablet.stills > 5)
            assert hub.presence[0] == ("ollie", False)

    asyncio.run(scenario())


def test_look_now_gets_one_look_and_never_waits_long(tmp_path: Path) -> None:
    """A tap on the wall: the bridge hears of the question once the talking is over."""
    _taught(tmp_path)

    async def scenario() -> None:
        tablet, hub = FakeTablet(), FakeHub(modes=[WATCH])
        check = check_for(hub, wall_for(tablet, tmp_path), FakeDetector(who=["ollie"]), tmp_path, look_seconds=0.05)
        await check.look_now()  # not watching: nothing to wait for
        assert tablet.stills == 0
        async with Running(check):
            assert await _until(lambda: tablet.camera)
            await check.look_now()
            assert check.at_wall() == {"ollie"}
            assert await _until(lambda: time.monotonic() > check._glance_until)
            await asyncio.sleep(0.1)
            looked = tablet.stills
            await check.look_now()  # that look is recent enough
            await asyncio.sleep(0.1)
            assert tablet.stills == looked
            # The tablet stops answering (its app restarting): the answer isn't held up.
            check._looked_at = None
            tablet.camera = False
            began = time.monotonic()
            await check.look_now()
            assert time.monotonic() - began < faces_mod.LOOK_NOW_SECONDS + 0.3

    asyncio.run(scenario())
