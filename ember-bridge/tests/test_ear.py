"""Hearing on the home server (ember_bridge/ear.py): the stream watcher, the network's
arithmetic, and the two models when their files are on this machine."""

from __future__ import annotations

import asyncio
import struct
from concurrent.futures import Future
from pathlib import Path

import numpy as np
import pytest

from ember_bridge.ear import (
    DEFAULT_EAR_MODEL,
    HOP_BYTES,
    WINDOW_BYTES,
    EarError,
    NameEar,
    NameWatch,
    TurnJudge,
    _conv_same,
    name_logit,
)
from ember_bridge.log import EmberLogger
from fake_puck import MIC_CHUNK_BYTES, FakeEar, name, quiet, talking

LOG = EmberLogger("ember-test", "error")


async def feed(watch: NameWatch, pcm: bytes, pcm2: bytes | None = None) -> None:
    """Hand the watcher sound in the puck's 32 ms pieces, letting its looks come back."""
    for start in range(0, len(pcm), MIC_CHUNK_BYTES):
        watch.feed(pcm[start : start + MIC_CHUNK_BYTES], pcm2[start : start + MIC_CHUNK_BYTES] if pcm2 else None)
        await asyncio.sleep(0.001)
    await asyncio.sleep(0.05)


def test_a_silent_room_is_not_looked_at() -> None:
    async def scenario() -> tuple[int, list[float]]:
        ear, heard = FakeEar(), []
        watch = NameWatch(ear, heard.append, LOG)
        await feed(watch, quiet(5.0))
        return watch.looks, heard

    assert asyncio.run(scenario()) == (0, [])


def test_the_name_is_heard_once() -> None:
    async def scenario() -> tuple[list[float], int, float]:
        ear, heard = FakeEar(), []
        watch = NameWatch(ear, heard.append, LOG)
        # The same "Penelope" is in the next few windows too: it counts once.
        await feed(watch, quiet(1.0) + name() + quiet(1.5))
        return heard, watch.looks, watch.seconds

    heard, looks, seconds = asyncio.run(scenario())
    assert heard == [9.0] and looks >= 2
    assert abs(seconds - 3.2) < 0.01


def test_talking_without_the_name_is_looked_at_and_passed_over() -> None:
    async def scenario() -> tuple[list[float], int]:
        ear, heard = FakeEar(), []
        watch = NameWatch(ear, heard.append, LOG)
        await feed(watch, quiet(0.5) + talking(3.0) + quiet(0.5))
        return heard, watch.looks

    heard, looks = asyncio.run(scenario())
    assert heard == [] and looks >= 8, "about four looks a second while there is sound"


def test_a_second_name_counts_after_the_first_has_passed() -> None:
    async def scenario() -> list[float]:
        ear, heard = FakeEar(), []
        watch = NameWatch(ear, heard.append, LOG)
        await feed(watch, quiet(1.0) + name() + quiet(3.0) + name() + quiet(1.0))
        return heard

    assert asyncio.run(scenario()) == [9.0, 9.0]


def test_with_two_looks_in_a_row_a_single_look_is_not_the_name() -> None:
    class Scripted(FakeEar):
        """Scores each look from a list, whatever the sound."""

        def __init__(self, scores: list[float]) -> None:
            super().__init__(threshold=3.0)
            self.scores = scores
            self.agree = 2

        def _score(self, windows: list[bytes]) -> list[float]:
            self.looks += 1
            return [self.scores[min(self.looks, len(self.scores)) - 1]]

    async def scenario(scores: list[float]) -> list[float]:
        heard: list[float] = []
        watch = NameWatch(Scripted(scores), heard.append, LOG)
        await feed(watch, talking(3.0))
        return heard

    # One look over the bar between two under it (a clatter): nothing.
    assert asyncio.run(scenario([0.0, 3.5, 0.0, 0.0, 3.6, 0.0, -1.0])) == []
    # Two running: the name, once, at the second look's score.
    assert asyncio.run(scenario([0.0, 3.5, 3.8, 3.9, 3.9, 0.0, -1.0])) == [3.8]
    # With the stock stand-in (one look is enough) the same first look counts.
    one = Scripted([0.0, 3.5, 0.0, -1.0])
    one.agree = 1

    async def single() -> list[float]:
        heard: list[float] = []
        await feed(NameWatch(one, heard.append, LOG), talking(2.0))
        return heard

    assert asyncio.run(single()) == [3.5]


def test_sound_that_arrives_all_at_once_is_still_looked_at_every_quarter_second() -> None:
    # The puck's Wi-Fi holds the microphone back and hands over a second or more at once.
    # Until 2026-12-18 each look that came while the last was running was skipped, so such
    # a burst got one look, and a name in it could never be heard twice in a row.
    class TwoInARow(FakeEar):
        agree = 2

    async def scenario() -> tuple[list[float], int, dict[str, float]]:
        ear, heard = TwoInARow(), []
        watch = NameWatch(ear, heard.append, LOG)
        sound = talking(0.6) + name() + quiet(0.6)  # under two seconds: all of it waits its turn
        for start in range(0, len(sound), MIC_CHUNK_BYTES):  # no pause between pieces
            watch.feed(sound[start : start + MIC_CHUNK_BYTES])
        await asyncio.sleep(0.3)
        return heard, watch.looks, watch.stats()

    heard, looks, stats = asyncio.run(scenario())
    # Every quarter second is looked at (the last falls in the rest after the name).
    assert stats["hops"] >= 6 and looks >= stats["hops"] - 1 and stats["dropped"] == 0
    assert heard == [9.0], "the name, from looks that waited their turn"


def test_a_detector_that_falls_far_behind_drops_the_newest_looks() -> None:
    class Stuck(FakeEar):
        def submit(self, windows: list[bytes]) -> Future:
            self.looks += 1
            return Future()  # never answers

    async def scenario() -> dict[str, float]:
        watch = NameWatch(Stuck(), lambda score: None, LOG)
        await feed(watch, talking(4.0))
        return watch.stats()

    stats = asyncio.run(scenario())
    assert stats["looks"] == 8 and stats["dropped"] == stats["hops"] - 8


def test_resting_and_switching_off_hear_nothing() -> None:
    async def scenario() -> tuple[list[float], list[float]]:
        ear, rested, off = FakeEar(), [], []
        watch = NameWatch(ear, rested.append, LOG)
        await feed(watch, quiet(1.0))
        watch.rest(3.0)
        await feed(watch, name() + quiet(1.0))
        other = NameWatch(ear, off.append, LOG)
        other.enabled = False
        await feed(other, quiet(1.0) + name() + quiet(1.0))
        return rested, off

    assert asyncio.run(scenario()) == ([], [])


def test_the_second_channel_decides_only_when_the_detector_says_so() -> None:
    class TwoChannelEar(FakeEar):
        def __init__(self, both_channels: bool) -> None:
            super().__init__()
            self.both_channels = both_channels
            self.seen = 0

        def _score(self, windows: list[bytes]) -> list[float]:
            self.seen = max(self.seen, len(windows))
            return super()._score(windows)

    async def scenario(both_channels: bool) -> tuple[list[float], int]:
        ear, heard = TwoChannelEar(both_channels), []
        watch = NameWatch(ear, heard.append, LOG)
        # The name is only in the second channel (the one without noise suppression).
        sound = quiet(2.5) + talking(0.7) + quiet(1.0)
        other = quiet(2.5) + name() + quiet(1.0)
        await feed(watch, sound, other)
        return heard, ear.seen

    # As shipped the raw channel is not looked at: it set her off for a TV and for the room's
    # talk far more often than it caught a name the processed channel had missed.
    assert asyncio.run(scenario(False)) == ([], 1)
    # `ear_both_channels`: the better of the two scores counts.
    assert asyncio.run(scenario(True)) == ([9.0], 2)


def test_the_last_seconds_are_kept_for_the_recording() -> None:
    async def scenario() -> tuple[int, float, float]:
        watch = NameWatch(FakeEar(), lambda score: None, LOG)
        await feed(watch, quiet(8.0) + talking(1.0))
        return len(watch.recent(1.6)), watch.loudest(1.0), watch.loudest(0.2)

    kept, loud, last = asyncio.run(scenario())
    assert kept == int(1.6 * 16000) * 2
    assert 5500 < loud < 7500 and 5500 < last < 7500, "a 9000-peak tone is about 6400 RMS"


def test_how_loud_the_name_was_can_be_asked_a_moment_later() -> None:
    # A weak name's words are checked before its run begins; by then the last second of the
    # microphone is whatever came after the name.
    async def scenario() -> tuple[float, float, float]:
        watch = NameWatch(FakeEar(), lambda score: None, LOG)
        await feed(watch, quiet(3.0) + talking(1.0) + quiet(1.5))
        return watch.loudest(1.0), watch.loudest(1.0, skip_seconds=1.5), watch.loudest(1.0, skip_seconds=60.0)

    now, then, long_ago = asyncio.run(scenario())
    assert now < 100 and 5500 < then < 7500, "the talking, not the quiet since"
    assert long_ago == 0.0, "further back than is kept: not known"


def test_the_watcher_sums_up_what_it_saw_in_numbers() -> None:
    async def scenario() -> tuple[dict[str, float], dict[str, float]]:
        watch = NameWatch(FakeEar(), lambda score: None, LOG)
        await feed(watch, quiet(1.0) + talking(1.0) + quiet(0.5))
        return watch.stats(), watch.stats()

    first, second = asyncio.run(scenario())
    assert first["looks"] >= 3 and first["best"] == -9.0
    assert first["quietest"] < 20 and 5500 < first["loudest"] < 7500
    assert first["hops"] >= 9 and first["dropped"] == 0 and first["gap_ms"] < 500 and first["stalls"] == 0
    assert second == {"looks": 0, "best": 0.0, "quietest": 0.0, "loudest": 0.0, "hops": 0, "dropped": 0, "gap_ms": 0, "lag_ms": 0, "stalls": 0, "stalled_s": 0.0}, (
        "each call starts a new count"
    )


def test_a_look_that_fails_does_not_end_the_listening() -> None:
    class BrokenOnce(FakeEar):
        def submit(self, windows: list[bytes]) -> Future:
            if self.looks == 0:
                self.looks += 1
                failed: Future = Future()
                failed.set_exception(RuntimeError("boom"))
                return failed
            return super().submit(windows)

    async def scenario() -> list[float]:
        heard: list[float] = []
        watch = NameWatch(BrokenOnce(), heard.append, LOG)
        await feed(watch, talking(0.5) + quiet(1.0) + name() + quiet(1.0))
        return heard

    assert asyncio.run(scenario()) == [9.0]


def test_the_convolution_is_the_one_the_network_was_trained_with() -> None:
    rng = np.random.default_rng(1)
    x = rng.normal(size=(20, 3)).astype(np.float32)
    w = rng.normal(size=(5, 3, 4)).astype(np.float32)
    b = rng.normal(size=4).astype(np.float32)
    for dilation in (1, 2, 4):
        got = _conv_same(np, x, w, b, dilation)
        half = 2 * dilation
        padded = np.concatenate([np.zeros((half, 3), np.float32), x, np.zeros((half, 3), np.float32)])
        want = np.stack([sum(padded[t + k * dilation] @ w[k] for k in range(5)) + b for t in range(20)])
        assert got.shape == (20, 4) and np.allclose(got, want, atol=1e-4)


def test_the_network_runs_on_plain_arrays() -> None:
    rng = np.random.default_rng(2)
    d = 16
    w = {
        "mean": np.zeros(d, np.float32), "std": np.ones(d, np.float32),
        "proj_w": rng.normal(size=(d, 8)).astype(np.float32), "proj_b": np.zeros(8, np.float32),
        "c1_w": rng.normal(size=(5, 8, 8)).astype(np.float32), "c1_b": np.zeros(8, np.float32),
        "c2_w": rng.normal(size=(5, 8, 8)).astype(np.float32), "c2_b": np.zeros(8, np.float32),
        "c3_w": rng.normal(size=(3, 8, 6)).astype(np.float32), "c3_b": np.zeros(6, np.float32),
        "d1_w": rng.normal(size=(6, 4)).astype(np.float32), "d1_b": np.zeros(4, np.float32),
        "d2_w": rng.normal(size=(4, 1)).astype(np.float32), "d2_b": np.array([0.5], np.float32),
    }  # fmt: skip
    score = name_logit(np, w, rng.normal(size=(50, d)).astype(np.float16))
    assert isinstance(score, float) and np.isfinite(score)
    # All-zero features light nothing up: only the last layer's bias is left.
    assert name_logit(np, w, np.zeros((50, d), np.float16)) == pytest.approx(0.5)


def test_a_missing_model_file_says_so(tmp_path: Path) -> None:
    ear = NameEar(tmp_path / "nothing.npz", LOG)
    with pytest.raises(EarError, match="no model file"):
        ear.load()
    assert not ear.ready


def _whisper_cached(name: str) -> bool:
    return any(Path("~/.cache/huggingface/hub").expanduser().glob(f"models--Systran--faster-whisper-{name}/snapshots/*/model.bin"))


@pytest.mark.skipif(not Path(DEFAULT_EAR_MODEL).is_file() or not _whisper_cached("base.en"), reason="the detector's files aren't on this machine")
def test_the_real_detector_loads_and_is_not_set_off_by_silence_or_a_tone() -> None:
    ear = NameEar(DEFAULT_EAR_MODEL, LOG)
    ear.load()
    assert ear.ready and 0.5 <= ear.threshold <= 8 and 1 <= ear.agree <= 4
    silence = bytes(WINDOW_BYTES)
    tone = (talking(2.0))[:WINDOW_BYTES]
    scores = ear.submit([silence, tone]).result(timeout=30)
    assert len(scores) == 2 and all(score < ear.threshold for score in scores)
    # A stream younger than one window is padded with quiet rather than refused.
    assert ear.submit([bytes(HOP_BYTES)]).result(timeout=30)[0] < ear.threshold
    ear.close()


def test_the_end_of_turn_model_answers_with_a_chance() -> None:
    pytest.importorskip("onnxruntime")
    judge = TurnJudge(LOG)
    try:
        judge.load()
    except EarError:
        pytest.skip("the end-of-turn model isn't on this machine")

    async def scenario() -> tuple[float | None, float | None]:
        return await judge.finished(talking(2.0) + quiet(0.5)), await judge.finished(b"")

    chance, empty = asyncio.run(scenario())
    assert chance is not None and 0.0 <= chance <= 1.0
    assert empty is not None and 0.0 <= empty <= 1.0
    judge.close()


def test_an_end_of_turn_model_that_is_not_loaded_says_nothing() -> None:
    judge = TurnJudge(LOG, path="/nonexistent/model.onnx")

    async def scenario() -> float | None:
        return await judge.finished(talking(1.0))

    assert asyncio.run(scenario()) is None
