"""Who is speaking (ember_bridge/voices.py): learning voices, matching them, forgetting them.

The fingerprint model is faked: a "voice" is a tone, and its fingerprint is a fixed random
vector picked by the tone's pitch, plus a little noise. Everything else is the real code: the
WAV checks, the speech measure, the thresholds, the files on disk, and voice turns through a
running bridge against the fake hub.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import io
import json
import stat
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ember_bridge.config import Config
from ember_bridge.log import EmberLogger
from ember_bridge.voices import READY_SENTENCES, VoiceBook, VoiceError
from conftest import BridgeThread, FakeBrain, reply
from fake_hub import FakeHub

def sync(test: Any) -> Any:
    """Run an async test on its own event loop (the suite has no async plugin)."""

    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> Any:
        return asyncio.run(test(*args, **kwargs))

    return run


#: Each person's "voice": the pitch of their tone.
PITCH = {"mitchell": 300, "maryann": 500, "lincoln": 700, "stranger": 900}


def clip(pitch: int, seconds: float = 1.5, *, quiet: float = 0.5, wobble: int = 0) -> bytes:
    """A 16 kHz mono WAV: quiet, a tone of `pitch` Hz for `seconds`, quiet."""
    rate = 16_000
    t = np.arange(int(seconds * rate)) / rate
    tone = 0.3 * np.sin(2 * np.pi * pitch * t) * (1 + 0.01 * wobble)
    gap = np.zeros(int(quiet * rate))
    samples = np.concatenate([gap, tone, gap])
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((samples * 32767).astype("<i2").tobytes())
    return buffer.getvalue()


class FakeFingerprints:
    """A fingerprint that depends only on the dominant pitch, with a little noise per call."""

    def __init__(self) -> None:
        self.calls = 0

    def embed(self, samples: Any) -> Any:
        self.calls += 1
        spectrum = np.abs(np.fft.rfft(samples))
        pitch = int(round(np.argmax(spectrum) * 16_000 / samples.size / 50.0) * 50)
        base = np.random.default_rng(pitch).normal(size=32)
        noisy = base + np.random.default_rng(self.calls).normal(scale=0.15, size=32)
        return (noisy / np.linalg.norm(noisy)).astype(np.float32)


def book_at(folder: Path, fake: FakeFingerprints | None = None, **options: Any) -> VoiceBook:
    fake = fake or FakeFingerprints()
    return VoiceBook(folder, folder / "model.onnx", EmberLogger("voices-test", "error"), fingerprints=lambda: fake, **options)


async def enroll(book: VoiceBook, key: str, count: int = READY_SENTENCES) -> dict[str, Any]:
    progress: dict[str, Any] = {}
    for n in range(count):
        progress = await book.add(key, "sentence", clip(PITCH[key], wobble=n))
    return progress


# ---------------------------------------------------------------------- the book itself


@sync
async def test_without_a_model_the_book_is_off_and_says_so(tmp_path: Path) -> None:
    book = VoiceBook(tmp_path / "voices", tmp_path / "missing.onnx", EmberLogger("voices-test", "error"))
    assert not book.available and "no voice model" in book.unavailable
    assert book.summary() == {"available": False, "ready_at": READY_SENTENCES, "members": {}}
    with pytest.raises(VoiceError, match="isn't set up"):
        await book.add("lincoln", "sentence", clip(700))
    assert await book.identify(clip(700)) is None


@sync
async def test_sentences_make_a_person_ready_and_stay_on_disk_privately(tmp_path: Path) -> None:
    book = book_at(tmp_path / "voices")
    progress = await enroll(book, "lincoln", READY_SENTENCES - 1)
    assert progress == {"sentences": READY_SENTENCES - 1, "wake": 0, "ready": False, "updated": progress["updated"]}
    progress = await book.add("lincoln", "sentence", clip(700, wobble=9))
    assert progress["ready"] and progress["sentences"] == READY_SENTENCES

    folder = tmp_path / "voices"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    clips = sorted((folder / "lincoln").glob("sentence-*.wav"))
    assert len(clips) == READY_SENTENCES
    assert all(stat.S_IMODE(c.stat().st_mode) == 0o600 for c in clips)
    saved = json.loads((folder / "book.json").read_text())
    assert len(saved["members"]["lincoln"]["embeddings"]) == READY_SENTENCES

    # What Hearth is told holds counts only: no fingerprints, no audio.
    summary = json.dumps(book.summary())
    assert "embeddings" not in summary and "lincoln" in summary


@sync
async def test_a_book_of_the_wrong_shape_is_skipped_not_a_crash_at_start(tmp_path: Path) -> None:
    """book.json that was JSON but not a book, or held one person's fingerprints of unequal
    lengths, raised while the bridge was being built: it never started."""
    folder = tmp_path / "voices"
    await enroll(book_at(folder), "lincoln")
    await enroll(book_at(folder), "maryann")
    good = json.loads((folder / "book.json").read_text())
    path = folder / "book.json"

    # The whole file is the wrong thing: nobody is known, and the book still works.
    for wrong in ([1, 2, 3], {"members": ["lincoln"]}, {"members": "everyone"}, "a book"):
        path.write_text(json.dumps(wrong))
        book = book_at(folder)
        assert book.available and book.summary()["members"] == {}

    # One person's entry is the wrong shape: that person is left out, the other is still known.
    ragged = [*good["members"]["lincoln"]["embeddings"][:-1], [0.5, 0.5]]
    for broken in ({"embeddings": ragged}, {"embeddings": 5}, {"embeddings": [["a", "b"]]}, {"embeddings": [], "wake": "many"}):
        path.write_text(json.dumps({**good, "members": {**good["members"], "lincoln": {**good["members"]["lincoln"], **broken}}}))
        book = book_at(folder)
        assert set(book.summary()["members"]) == {"maryann"}
        heard = await book.identify(clip(PITCH["maryann"], wobble=3))
        assert heard is not None and heard.key == "maryann"
        assert await book.identify(clip(PITCH["lincoln"], wobble=3)) is None


@sync
async def test_name_clips_are_kept_and_counted_but_learn_nothing(tmp_path: Path) -> None:
    fake = FakeFingerprints()
    book = book_at(tmp_path / "voices", fake)
    for _ in range(3):
        progress = await book.add("maryann", "wake", clip(500, seconds=0.6))
    assert progress["wake"] == 3 and progress["sentences"] == 0 and not progress["ready"]
    assert fake.calls == 0
    assert len(list((tmp_path / "voices" / "maryann").glob("wake-*.wav"))) == 3


@pytest.mark.parametrize(
    ("key", "purpose", "data", "message"),
    [
        ("lincoln", "sentence", clip(700, seconds=0.4), "Read it again"),
        ("lincoln", "wake", clip(700, seconds=0.1), "Say it again"),
        ("lincoln", "sentence", b"not a wav at all", "couldn't be read"),
        ("Lincoln!", "sentence", clip(700), "don't know who"),
        ("lincoln", "shout", clip(700), "isn't something I can learn"),
    ],
)
@sync
async def test_bad_samples_are_refused_with_a_sentence(tmp_path: Path, key: str, purpose: str, data: bytes, message: str) -> None:
    book = book_at(tmp_path / "voices")
    with pytest.raises(VoiceError, match=message):
        await book.add(key, purpose, data)
    assert book.summary()["members"] == {}


@sync
async def test_a_clear_match_names_the_person_and_strangers_stay_unknown(tmp_path: Path) -> None:
    book = book_at(tmp_path / "voices")
    for key in ("mitchell", "maryann", "lincoln"):
        await enroll(book, key)
    for key in ("mitchell", "maryann", "lincoln"):
        found = await book.identify(clip(PITCH[key], seconds=1.0, wobble=42))
        assert found is not None and found.key == key and found.score > 0.8
    assert await book.identify(clip(PITCH["stranger"])) is None
    # Too short to say anything about.
    assert await book.identify(clip(PITCH["lincoln"], seconds=0.3)) is None
    # Not a WAV: no answer, no exception.
    assert await book.identify(b"garbage") is None


@sync
async def test_two_people_who_sound_alike_give_no_answer(tmp_path: Path) -> None:
    fake = FakeFingerprints()
    book = book_at(tmp_path / "voices", fake)
    await enroll(book, "mitchell")
    # Maryann's sentences recorded with Mitchell's "voice": the two fingerprints coincide.
    for n in range(READY_SENTENCES):
        await book.add("maryann", "sentence", clip(PITCH["mitchell"], wobble=n))
    assert await book.identify(clip(PITCH["mitchell"])) is None


@sync
async def test_forget_removes_everything_and_survives_a_reload(tmp_path: Path) -> None:
    folder = tmp_path / "voices"
    book = book_at(folder)
    await enroll(book, "lincoln")
    await enroll(book, "maryann")
    again = book_at(folder)
    assert set(again.summary()["members"]) == {"lincoln", "maryann"}
    assert (await again.identify(clip(700, wobble=5))).key == "lincoln"  # type: ignore[union-attr]

    await again.forget("lincoln")
    assert not (folder / "lincoln").exists()
    assert set(again.summary()["members"]) == {"maryann"}
    assert await again.identify(clip(700)) is None
    assert set(book_at(folder).summary()["members"]) == {"maryann"}


@sync
async def test_old_clips_make_room_past_the_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ember_bridge.voices.MAX_SENTENCES", READY_SENTENCES + 1)
    book = book_at(tmp_path / "voices")
    progress = await enroll(book, "lincoln", READY_SENTENCES + 4)
    assert progress["sentences"] == READY_SENTENCES + 1
    assert len(list((tmp_path / "voices" / "lincoln").glob("sentence-*.wav"))) == READY_SENTENCES + 1


# ---------------------------------------------------------------------- through the bridge


class WavStt:
    """Speech to text for real WAVs: every recording "says" the same words."""

    def __init__(self, words: str) -> None:
        self.words = words

    async def transcribe(self, data: bytes) -> str:
        return self.words


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def test_a_voice_sample_is_learned_without_claude_and_the_hub_hears_who_is_set_up(
    hub: FakeHub, config: Config, tmp_path: Path
) -> None:
    book = book_at(tmp_path / "bridge-voices")
    brain = FakeBrain()
    with BridgeThread(config, brain=brain, stt=WavStt(""), voices=book):
        first = hub.add_turn(audio_b64=b64(clip(700)), voice={"member": "lincoln", "purpose": "sentence"})
        assert hub.wait_done(first) == [{"type": "done", "spoken": False, "expects_reply": False}]
        bad = hub.add_turn(audio_b64=b64(clip(700, seconds=0.3)), voice={"member": "lincoln", "purpose": "sentence"})
        events = hub.wait_done(bad)
    assert events[-1]["type"] == "error" and "Read it again" in events[-1]["message"]
    assert brain.asked == [] and brain.prepared == []
    # Posted at start (nobody yet), then after the sample was learned.
    assert hub.voice_posts[0]["members"] == {}
    assert hub.voice_posts[-1]["members"]["lincoln"]["sentences"] == 1
    assert hub.violations == []


def test_teaching_a_voice_hushes_the_pucks(hub: FakeHub, config: Config, tmp_path: Path) -> None:
    # The training has people say "Penelope" over and over; every one used to wake the puck
    # and the wall (2026-12-11). The first recording switches the pucks' wake word off.
    import time
    from dataclasses import replace

    from ember_bridge.config import SatelliteConfig
    from fake_puck import FakePuck

    puck = FakePuck()
    with_puck = replace(config, satellites=(SatelliteConfig(name="kitchen", host="192.0.2.10"),), satellite_audio_port=0)
    book = book_at(tmp_path / "bridge-voices")
    with BridgeThread(with_puck, brain=FakeBrain(), stt=WavStt(""), voices=book, satellite_links=puck.link):
        deadline = time.monotonic() + 5
        while not puck.connected.is_set():
            assert time.monotonic() < deadline, "the puck never connected"
            time.sleep(0.02)
        time.sleep(0.1)
        assert puck.listen_calls == []
        turn = hub.add_turn(audio_b64=b64(clip(700)), voice={"member": "lincoln", "purpose": "sentence"})
        assert hub.wait_done(turn)[-1]["type"] == "done"
        assert puck.listen_calls == [()], "no wake word while someone is teaching her"
    assert puck.listen_calls[-1] == ("okay_nabu",), "and it is back when the bridge stops"


def test_forgetting_through_the_bridge(hub: FakeHub, config: Config, tmp_path: Path) -> None:
    book = book_at(tmp_path / "bridge-voices")
    asyncio.run(enroll(book, "lincoln"))
    with BridgeThread(config, brain=FakeBrain(), stt=WavStt(""), voices=book):
        turn = hub.add_turn(text="", voice={"member": "lincoln", "purpose": "forget"})
        assert hub.wait_done(turn)[-1]["type"] == "done"
    assert hub.voice_posts[-1]["members"] == {}
    assert not (tmp_path / "bridge-voices" / "lincoln").exists()


def test_an_unsure_voice_has_the_camera_look_first(hub: FakeHub, config: Config, tmp_path: Path) -> None:
    """A tap on the wall: nobody was looking while they talked, so a look is taken when the
    voice alone can't say, and not when it can (each look can crash the kiosk app)."""
    book = book_at(tmp_path / "bridge-voices")
    for key in ("mitchell", "lincoln"):
        asyncio.run(enroll(book, key))
    brain = FakeBrain(lambda words: reply("High five!"))
    looks: list[str] = []

    def with_camera(bridge: Any) -> None:
        async def look_now() -> None:
            looks.append("look")

        bridge.faces.look_now = look_now
        bridge._at_wall = lambda: {"mitchell"} if looks else set()

    with BridgeThread(config, before=with_camera, brain=brain, stt=WavStt("Penelope, I made my bed"), voices=book):
        hub.wait_done(hub.add_turn(audio_b64=b64(clip(700, wobble=77)), wake=True))
        assert looks == [], "a sure voice needs no camera"
        hub.wait_done(hub.add_turn(audio_b64=b64(clip(900)), wake=True))
    assert brain.turns[0]["speaker"]["key"] == "lincoln"
    assert looks == ["look"]


def test_a_known_voice_decides_who_is_speaking(hub: FakeHub, config: Config, tmp_path: Path) -> None:
    book = book_at(tmp_path / "bridge-voices")
    for key in ("mitchell", "lincoln"):
        asyncio.run(enroll(book, key))
    brain = FakeBrain(lambda words: reply("High five!"))
    with BridgeThread(config, brain=brain, stt=WavStt("Penelope, I made my bed"), voices=book):
        # The screen says Mitchell is looking; the voice is Lincoln's.
        turn = hub.add_turn(
            audio_b64=b64(clip(700, wobble=77)), wake=True, speaker={"key": "mitchell", "name": "Mitchell", "role": "adult"}
        )
        events = hub.wait_done(turn)
        stranger = hub.add_turn(audio_b64=b64(clip(900)), wake=True)
        stranger_events = hub.wait_done(stranger)
    assert {"type": "speaker", "key": "lincoln", "name": "Lincoln"} in events
    assert brain.turns[0]["speaker"] == {"key": "lincoln", "name": "Lincoln", "role": "kid", "by_voice": True}
    # Nobody recognised: no speaker event, and the screen's choice (none here) stands.
    assert not any(e["type"] == "speaker" for e in stranger_events)
    assert brain.turns[1]["speaker"] is None
    assert hub.violations == []


def test_the_note_says_when_the_voice_decided(tmp_path: Path) -> None:
    from ember_bridge.prompt import turn_note

    note = turn_note({"speaker": {"key": "lincoln", "name": "Lincoln", "role": "kid", "by_voice": True}, "household": {}})
    assert "Speaking: Lincoln, a kid (key: lincoln), recognised by voice." in note
    plain = turn_note({"speaker": {"key": "lincoln", "name": "Lincoln", "role": "kid"}, "household": {}})
    assert "recognised by voice" not in plain


# ---- the voice and the wall's camera together (2026-12-14) ----

_FAMILY = {
    "members": [
        {"key": "mitchell", "name": "Mitchell", "role": "adult"},
        {"key": "lincoln", "name": "Lincoln", "role": "kid"},
        {"key": "ollie", "name": "Ollie", "role": "kid"},
    ]
}


def test_a_sure_voice_decides_alone() -> None:
    from ember_bridge.turn import decide_speaker
    from ember_bridge.voices import VoiceMatch

    found = decide_speaker(_FAMILY, VoiceMatch("mitchell", 0.7, 0.4), {"mitchell": 0.7}, {"lincoln"})
    assert found == {"key": "mitchell", "name": "Mitchell", "role": "adult", "by_voice": True}


def test_the_camera_confirms_an_unsure_voice() -> None:
    """Lincoln's "who am I?" (12:25:35): voice 0.421, 0.073 ahead; the camera had him at the wall."""
    from ember_bridge.turn import decide_speaker

    scores = {"lincoln": 0.421, "ollie": 0.348, "mitchell": 0.055}
    found = decide_speaker(_FAMILY, None, scores, {"lincoln", "mitchell"})
    assert found == {"key": "lincoln", "name": "Lincoln", "role": "kid", "by_voice": True, "by_face": True}
    # Nobody at the wall: the voice alone isn't enough.
    assert decide_speaker(_FAMILY, None, scores, set()) is None


def test_the_one_face_at_the_wall_names_the_speaker_unless_the_voice_disagrees() -> None:
    from ember_bridge.turn import decide_speaker

    # Too short to score: the one person there.
    assert decide_speaker(_FAMILY, None, {}, {"ollie"}) == {
        "key": "ollie", "name": "Ollie", "role": "kid", "by_voice": False, "by_face": True,
    }  # fmt: skip
    # The voice puts them close behind its weak best guess: still them.
    assert decide_speaker(_FAMILY, None, {"lincoln": 0.30, "ollie": 0.25}, {"ollie"})["key"] == "ollie"
    # The voice clearly says someone else (Ollie talking while Mitchell stands at the wall).
    assert decide_speaker(_FAMILY, None, {"ollie": 0.549, "mitchell": 0.30}, {"mitchell"}) is None
    # Two at the wall and a voice that agrees with neither well enough: nobody.
    assert decide_speaker(_FAMILY, None, {"ollie": 0.25, "lincoln": 0.24}, {"ollie", "lincoln"}) is None


def test_the_note_says_when_the_camera_helped() -> None:
    from ember_bridge.prompt import turn_note

    both = turn_note({"speaker": {"key": "lincoln", "name": "Lincoln", "role": "kid", "by_voice": True, "by_face": True}, "household": {}})
    assert "recognised by voice and by the wall's camera." in both
    face = turn_note({"speaker": {"key": "lincoln", "name": "Lincoln", "role": "kid", "by_voice": False, "by_face": True}, "household": {}})
    assert "recognised by the wall's camera." in face


def test_ollies_who_am_i_clears_the_voice_cutoff(tmp_path: Path) -> None:
    """0.549 with a 0.17 lead was just under the old 0.55."""
    book = VoiceBook(tmp_path, tmp_path / "none.onnx", EmberLogger("t"), fingerprints=lambda: None)
    assert book.threshold <= 0.549 and book.margin <= 0.17
    # The running bridge takes both from its config, whose default stayed at 0.55 until
    # 2026-12-31: Mitchell's 0.528 with a 0.30 lead was "unsure", so what he asked for waited.
    config = Config()
    assert (config.speaker_threshold, config.speaker_margin) == (book.threshold, book.margin)
