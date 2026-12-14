"""The puck's sound: when someone stopped talking, the reply's encoding, and the server it is fetched from."""

from __future__ import annotations

import asyncio
import io
import json
import struct
from pathlib import Path
from typing import Any

import pytest

import ember_bridge.satellite_audio as audio_module
from ember_bridge.config import Config, ConfigError, SatelliteConfig, load_config
from ember_bridge.log import EmberLogger
from ember_bridge.satellite_audio import (
    FRAME_BYTES,
    AudioServer,
    Endpointer,
    FlacEncoder,
    WavEncoder,
    make_encoder,
    pcm_to_wav,
)
from ember_bridge.stt import decode_wav
from fake_puck import fetch, quiet, talking

LOG = EmberLogger("ember-test", "error")


def verdicts(endpointer: Endpointer, pcm: bytes, piece: int = 1024) -> list[tuple[float, str]]:
    """Feed the microphone in the firmware's pieces; (seconds heard, what changed) for each change."""
    seen: list[tuple[float, str]] = []
    for start in range(0, len(pcm), piece):
        change = endpointer.feed(pcm[start : start + piece])
        if change:
            seen.append((round(endpointer.seconds, 2), change))
    return seen


# ---------------------------------------------------------------------------- endpointing


def test_talking_then_quiet_is_a_command() -> None:
    seen = verdicts(Endpointer(), quiet(0.5) + talking(1.5) + quiet(2.0))
    assert [change for _at, change in seen] == ["speech", "end"]
    started, ended = seen[0][0], seen[1][0]
    assert 0.5 <= started <= 0.7, "talking is noticed within a few frames"
    assert 2.6 <= ended <= 2.9, "and its end 0.7 seconds after the last word"


def test_a_pause_between_words_does_not_end_the_command() -> None:
    seen = verdicts(Endpointer(), talking(0.6) + quiet(0.4) + talking(0.6) + quiet(1.5))
    assert [change for _at, change in seen] == ["speech", "end"]
    assert seen[1][0] >= 2.2


def test_a_patient_endpointer_says_pause_twice_and_ends_late() -> None:
    # For a puck the home server hears: the run asks the end-of-turn model at each "pause".
    seen = verdicts(Endpointer(patient=True), quiet(0.5) + talking(1.5) + quiet(3.0))
    assert [change for _at, change in seen] == ["speech", "pause", "pause", "end"]
    pauses = [at for at, change in seen if change == "pause"]
    assert 2.4 <= pauses[0] <= 2.6 and 2.9 <= pauses[1] <= 3.1, "half a second and a second after the last word"
    assert 3.5 <= seen[-1][0] <= 3.7, "and the end 1.6 seconds after it, whatever the model said"


def test_a_held_end_waits_longer_for_the_rest_of_the_sentence() -> None:
    # StreamRun holds the end when the words so far stop mid-sentence.
    endpointer = Endpointer(patient=True)
    endpointer.feed(quiet(0.5) + talking(1.5) + quiet(0.5))
    endpointer.hold_end(2.5)
    seen = verdicts(endpointer, quiet(3.0))
    assert seen[-1][1] == "end" and 4.4 <= seen[-1][0] <= 4.6, "2.5 seconds of quiet after the last word, not 1.6"


def test_a_patient_endpointer_starts_over_when_the_talking_does() -> None:
    seen = verdicts(Endpointer(patient=True), talking(1.0) + quiet(0.7) + talking(1.0) + quiet(3.0))
    assert [change for _at, change in seen] == ["speech", "pause", "pause", "pause", "end"]
    assert seen[-1][0] >= 1.0 + 0.7 + 1.0 + 1.55


def test_a_patient_endpointer_ignores_a_short_noise() -> None:
    seen = verdicts(Endpointer(patient=True, no_speech_seconds=4.0), quiet(0.5) + talking(0.1) + quiet(4.0))
    assert [change for _at, change in seen] == ["speech", "empty"], "a clink is not a command, and is not asked about"


def test_sound_much_quieter_than_the_talker_is_the_room() -> None:
    # A TV at a sixth of the talker's level carries on after the question: the stock rule
    # hears it as more talking (it is far above the room's quiet), the patient one does not.
    tv = talking(6.0, level=1500)
    question = quiet(0.5) + talking(1.5, level=9000) + tv
    assert [change for _at, change in verdicts(Endpointer(), question)] == ["speech"]
    seen = verdicts(Endpointer(patient=True), question)
    assert [change for _at, change in seen] == ["speech", "pause", "pause", "end"]
    assert seen[-1][0] <= 0.5 + 1.5 + 1.7


def test_a_talker_known_from_the_name_sets_the_bar_from_the_first_word() -> None:
    endpointer = Endpointer(patient=True, no_speech_seconds=3.0)
    endpointer.knows_talker(6400.0)
    # Only the TV after the name: nothing loud enough to be the person who said it.
    assert [change for _at, change in verdicts(endpointer, talking(3.5, level=1500))] == ["empty"]


def test_the_talkers_level_can_be_the_bar_without_the_patient_rule() -> None:
    # A puck the server hears asks for it by name: it used to come with `patient`, which is
    # only on when the end-of-turn model loaded, so a failed load quietly took the fence away.
    tv = talking(6.0, level=1500)
    question = quiet(0.5) + talking(1.5, level=9000) + tv
    seen = verdicts(Endpointer(talker_floor=True), question)
    assert [change for _at, change in seen] == ["speech", "end"], "the TV after the question is the room"
    assert seen[-1][0] <= 0.5 + 1.5 + 1.2
    known = Endpointer(talker_floor=True, no_speech_seconds=3.0)
    known.knows_talker(6400.0)
    assert [change for _at, change in verdicts(known, talking(3.5, level=1500))] == ["empty"]
    # Not asked for, the stock rule is as it was, and `patient` still brings it along.
    assert not Endpointer().talker_floor and Endpointer(patient=True).talker_floor


def test_nothing_said_ends_empty_after_the_wait() -> None:
    assert verdicts(Endpointer(), quiet(9.0)) == [(8.0, "empty")]
    assert verdicts(Endpointer(no_speech_seconds=5.0), quiet(9.0)) == [(5.0, "empty")]


def test_a_short_noise_is_not_a_command() -> None:
    # The tail of the wake sound, a cupboard door: loud, but far too short to be words.
    seen = verdicts(Endpointer(), quiet(0.3) + talking(0.1) + quiet(1.5) + talking(1.0) + quiet(1.5))
    assert [change for _at, change in seen] == ["speech", "speech", "end"]
    assert seen[-1][0] >= 3.5, "the end belongs to the real sentence"
    assert [change for _at, change in verdicts(Endpointer(), quiet(0.3) + talking(0.1) + quiet(9.0))] == ["speech", "empty"]


def test_a_command_that_starts_at_once_is_still_heard() -> None:
    # "Okay Nabu what's for dinner" in one breath: the microphone opens mid-word.
    seen = verdicts(Endpointer(), talking(1.0) + quiet(1.5))
    assert [change for _at, change in seen] == ["speech", "end"]


def test_someone_who_never_stops_is_cut_off_at_the_limit() -> None:
    assert verdicts(Endpointer(max_seconds=3.0), talking(5.0)) == [(0.06, "speech"), (3.0, "end")]


class ScriptedSpeech:
    """A speech detector that says "voice" only between two points in the audio (seconds)."""

    def __init__(self, voice_from: float, voice_to: float) -> None:
        self.voice_from, self.voice_to = voice_from, voice_to
        self.heard = 0.0
        self.fed = 0

    def feed(self, pcm: bytes) -> float:
        self.fed += 1
        self.heard += len(pcm) / 2 / 16_000
        return 0.9 if self.voice_from <= self.heard <= self.voice_to else 0.05


def test_with_a_speech_detector_loud_music_is_not_talking() -> None:
    # Music from another speaker is as loud as a voice. Loudness alone never hears an end;
    # with the detector, only the voice in it counts.
    music = talking(1.0) + talking(1.5) + talking(3.0)
    assert [change for _at, change in verdicts(Endpointer(), music)] == ["speech"], "loudness alone: never ends"
    seen = verdicts(Endpointer(speech=ScriptedSpeech(1.0, 2.5)), music)
    assert [change for _at, change in seen] == ["speech", "end"]
    assert 1.0 <= seen[0][0] <= 1.2, "talking starts when the voice does"
    assert 3.1 <= seen[1][0] <= 3.4, "and ends 0.7 seconds after it, with the music still playing"


def test_with_a_speech_detector_music_alone_ends_empty() -> None:
    detector = ScriptedSpeech(99.0, 99.0)
    assert verdicts(Endpointer(speech=detector), talking(9.0)) == [(8.0, "empty")]
    assert detector.fed == 400, "every 20 ms frame is shown to the detector"


def test_a_quiet_voice_is_still_not_talking() -> None:
    # The detector can only take talking away: a voice too faint to be loud doesn't start a command.
    assert verdicts(Endpointer(speech=ScriptedSpeech(0.0, 99.0)), quiet(9.0)) == [(8.0, "empty")]


def test_silero_hears_a_tone_as_no_voice() -> None:
    pytest.importorskip("faster_whisper")
    make = audio_module.speech_detectors(LOG)
    assert make is not None, "faster-whisper ships the model"
    detector = make()
    chances = [detector.feed(talking(0.1)) for _ in range(20)]
    assert all(0.0 <= chance <= 1.0 for chance in chances)
    assert max(chances[5:]) < audio_module.SPEECH_START, "a steady tone is not a voice"
    assert verdicts(Endpointer(speech=make()), talking(9.0)) == [(8.0, "empty")]


def test_no_speech_detector_without_faster_whisper(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "faster_whisper.vad", None)
    assert audio_module.speech_detectors(LOG) is None


def test_nothing_is_judged_after_the_verdict_and_odd_pieces_are_fine() -> None:
    endpointer = Endpointer()
    seen = verdicts(endpointer, quiet(0.3) + talking(1.0) + quiet(1.5), piece=FRAME_BYTES + 7)
    assert [change for _at, change in seen] == ["speech", "end"]
    assert endpointer.feed(talking(1.0)) is None and endpointer.verdict == "end"


def test_what_was_heard_is_wrapped_as_a_wav_the_speech_model_reads() -> None:
    samples = decode_wav(pcm_to_wav(talking(0.5) + b"\x01"))  # a stray odd byte is dropped
    assert samples.shape == (8000,)
    assert 0.2 < float(abs(samples).max()) < 0.3


# ---------------------------------------------------------------------------- encoding


def test_the_wav_served_is_a_header_of_unknown_length_then_the_pcm() -> None:
    encoder = WavEncoder()
    header = encoder.start()
    assert len(header) == 44 and header[:4] == b"RIFF" and header[8:16] == b"WAVEfmt "
    # 0xFFFFFFFF in both length fields: the firmware's decoder reads that as "until the stream ends".
    assert struct.unpack("<I", header[4:8])[0] == 0xFFFFFFFF and struct.unpack("<I", header[40:44])[0] == 0xFFFFFFFF
    _size, kind, channels, rate, _byte_rate, _align, bits = struct.unpack("<IHHIIHH", header[16:36])
    assert (kind, channels, rate, bits) == (1, 1, 24000, 16)
    assert encoder.encode(b"\x01\x02") == b"\x01\x02" and encoder.finish() == b""


def test_the_flac_served_is_48_khz_mono_and_holds_all_the_speech() -> None:
    av = pytest.importorskip("av")
    encoder = FlacEncoder()
    speech = talking(1.0, level=6000)  # 16000 samples, taken here as 24 kHz: two thirds of a second
    data = encoder.start()
    assert data[:4] == b"fLaC", "the header leaves before any audio exists"
    for start in range(0, len(speech), 4800):  # in pieces, as the voice worker sends them
        data += encoder.encode(speech[start : start + 4800])
    data += encoder.finish()
    assert encoder.finish() == b"" and encoder.encode(speech) == b"", "nothing more after the end"
    with av.open(io.BytesIO(data), mode="r", format="flac") as decoded:
        stream = decoded.streams.audio[0]
        assert (stream.rate, stream.layout.name) == (48000, "mono")
        samples = sum(frame.samples for frame in decoded.decode(audio=0))
    assert abs(samples - 32000) < 400, "twice the samples: 24 kHz in, 48 kHz out"


def test_flac_falls_back_to_wav_when_the_encoder_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    assert make_encoder("flac", LOG).extension == "flac"
    assert make_encoder("wav", LOG).extension == "wav"
    monkeypatch.setitem(sys.modules, "av", None)
    assert make_encoder("flac", LOG).extension == "wav"


# ---------------------------------------------------------------------------- the server


async def get(server: AudioServer, path: str, method: str = "GET") -> tuple[int, bytes]:
    """One plain request to the server: status and whatever body came back."""
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    writer.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode("ascii"))
    await writer.drain()
    answer = await reader.read()
    writer.close()
    head, _, body = answer.partition(b"\r\n\r\n")
    return int(head.split(b" ", 2)[1]), body


def test_the_server_answers_ping_and_nothing_it_was_not_asked_to_serve() -> None:
    async def scenario() -> None:
        server = AudioServer("127.0.0.1", 0, "http://192.168.1.55:8455/", "wav", LOG)
        await server.start()
        try:
            assert server.port != 0 and server.public_url == "http://192.168.1.55:8455"
            assert await get(server, "/ping") == (200, b"ember\n")
            assert await get(server, "/ping", "HEAD") == (200, b"")
            assert (await get(server, "/"))[0] == 404
            assert (await get(server, "/ember/not-a-token.wav"))[0] == 404
            assert (await get(server, "/ping", "POST"))[0] == 405
            stream = server.open()
            assert stream.url.startswith("http://192.168.1.55:8455/ember/") and stream.url.endswith(".wav")
            assert (await get(server, "/ember/" + stream.token + ".wav", "HEAD"))[0] == 200
            assert not stream.fetched.is_set(), "a HEAD does not use the address up"
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_a_reply_is_served_once_as_it_is_made_then_forgotten() -> None:
    async def scenario() -> None:
        server = AudioServer("127.0.0.1", 0, "", "wav", LOG)
        await server.start()
        try:
            stream = server.open()
            # A second of audio each: enough in hand that no silence is added while this test reads.
            first, second = b"\x10\x00" * 24000, b"\x20\x00" * 24000
            stream.feed(first + b"\x20")  # an odd byte waits for its other half
            reading = asyncio.create_task(fetch(stream.url))
            await asyncio.wait_for(stream.fetched.wait(), 2)
            assert (await get(server, "/ember/" + stream.token + ".wav"))[0] == 409, "one fetch per reply"
            stream.feed(b"\x00" + second[2:])
            stream.finish()
            got = await asyncio.wait_for(reading, 5)
            assert got.complete and got.content_type == "audio/wav"
            assert bytes(got.body[44:]) == first + second
            assert stream.done.is_set() and not stream.hung_up
            server.close(stream)
            assert (await get(server, "/ember/" + stream.token + ".wav"))[0] == 404
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_a_reply_that_runs_dry_is_padded_with_silence_until_the_next_sentence() -> None:
    async def scenario() -> tuple[bytes, float]:
        server = AudioServer("127.0.0.1", 0, "", "wav", LOG)
        await server.start()
        try:
            stream = server.open()
            sentence = b"\x10\x00" * 2400  # 0.1 seconds
            stream.feed(sentence)
            reading = asyncio.create_task(fetch(stream.url))
            await asyncio.sleep(0.6)  # Claude is using a tool; the puck would have run out
            stream.feed(sentence)
            stream.finish()
            got = await asyncio.wait_for(reading, 5)
            assert got.complete
            return bytes(got.body[44:]), stream.padded
        finally:
            await server.stop()

    body, padded = asyncio.run(scenario())
    sentence = b"\x10\x00" * 2400
    assert body.startswith(sentence) and body.endswith(sentence)
    gap = body[len(sentence) : -len(sentence)]
    assert gap and set(gap) == {0}, "silence, and only silence, between the two"
    assert 0.3 <= padded <= 1.0 and len(gap) == round(padded * 48000)


def test_a_dropped_reply_ends_without_its_closing_chunk() -> None:
    async def scenario() -> Any:
        server = AudioServer("127.0.0.1", 0, "", "wav", LOG)
        await server.start()
        try:
            stream = server.open()
            stream.feed(b"\x10\x00" * 2400)
            reading = asyncio.create_task(fetch(stream.url))
            await asyncio.wait_for(stream.fetched.wait(), 2)
            await asyncio.sleep(0.1)
            stream.abort()
            got = await asyncio.wait_for(reading, 5)
            assert stream.done.is_set() and not stream.hung_up
            return got
        finally:
            await server.stop()

    got = asyncio.run(scenario())
    assert got.status == 200 and not got.complete, "the puck sees the line drop, not a finished file"


def test_a_puck_that_hangs_up_is_noticed() -> None:
    async def scenario() -> None:
        server = AudioServer("127.0.0.1", 0, "", "wav", LOG)
        await server.start()
        try:
            stream = server.open()
            stream.feed(b"\x10\x00" * 24000)
            await fetch(stream.url, hang_up_after=1000)
            await asyncio.wait_for(stream.done.wait(), 3)
            assert stream.hung_up and stream.aborted
            # A reply dropped before anyone fetched it has nothing to wait for.
            unfetched = server.open()
            unfetched.abort()
            assert unfetched.done.is_set()
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_replies_nobody_fetched_are_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        server = AudioServer("127.0.0.1", 0, "", "wav", LOG)
        await server.start()
        try:
            stale = server.open()
            monkeypatch.setattr(audio_module, "UNFETCHED_SECONDS", 0.0)
            fresh = server.open()  # opening one sweeps the others
            assert stale.aborted and stale.token not in server._streams and fresh.token in server._streams
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_a_taken_port_is_an_error_the_caller_can_retry() -> None:
    async def scenario() -> None:
        first = AudioServer("127.0.0.1", 0, "", "wav", LOG)
        await first.start()
        try:
            second = AudioServer("127.0.0.1", first.port, "", "wav", LOG)
            with pytest.raises(OSError):
                await second.start()
            assert not second.running
        finally:
            await first.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------- settings


def write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_satellites_are_read_from_the_settings(tmp_path: Path) -> None:
    config = load_config(
        write(
            tmp_path,
            {
                "satellites": [
                    {"name": " kitchen ", "host": "192.168.1.60", "encryption_key": "abc=", "room": "kitchen speaker"},
                    {"name": "den", "host": "192.168.1.61", "port": 6054, "speaker": "Lincoln", "wake_word": "hey_jarvis", "speak_on": "wall", "something_else": 1},
                ],
                "satellite_audio_url": "http://192.168.1.55:8455/",
                "satellite_audio_format": "wav",
            },
        )
    )
    kitchen, den = config.satellites
    assert kitchen == SatelliteConfig(name="kitchen", host="192.168.1.60", port=6053, encryption_key="abc=", room="kitchen speaker")
    assert (den.port, den.speaker, den.label(), kitchen.label()) == (6054, "Lincoln", "den", "kitchen speaker")
    assert (den.wake_word, kitchen.wake_word) == ("hey_jarvis", "")
    assert (den.speak_on, kitchen.speak_on) == ("wall", "")
    assert (den.hearing, kitchen.hearing) == ("", "")
    assert config.satellite_audio_url == "http://192.168.1.55:8455"
    assert (config.satellite_audio_bind, config.satellite_audio_port, config.satellite_audio_format) == ("127.0.0.1", 8455, "wav")


def test_hearing_on_the_server_is_read_from_the_settings(tmp_path: Path) -> None:
    config = load_config(
        write(
            tmp_path,
            {
                "satellites": [{"name": "living", "host": "192.168.1.3", "hearing": "server", "speak_on": "wall"}, {"name": "den", "host": "192.168.1.4", "hearing": "puck"}],
                "follow_up_seconds": 4,
                "ear_threshold": 3.5,
                "ear_threads": 3,
            },
        )
    )  # fmt: skip
    assert [puck.hearing for puck in config.satellites] == ["server", "puck"]
    assert (config.follow_up_seconds, config.ear_threshold, config.ear_threads, config.ear_model) == (4.0, 3.5, 3, "")
    assert (Config().follow_up_seconds, Config().ear_threshold, Config().ear_threads) == (6.0, 0.0, 2)


def test_no_satellites_is_the_default_and_a_key_never_shows_in_a_repr(tmp_path: Path) -> None:
    assert Config().satellites == () and load_config(tmp_path / "missing.json").satellites == ()
    assert load_config(write(tmp_path, {"satellites": []})).satellites == ()
    shown = repr(SatelliteConfig(name="kitchen", host="192.168.1.60", encryption_key="c2VjcmV0"))
    assert "c2VjcmV0" not in shown and "encryption_key" not in shown


@pytest.mark.parametrize(
    "bad",
    [
        {"satellites": "kitchen"},
        {"satellites": ["kitchen"]},
        {"satellites": [{"name": "kitchen"}]},
        {"satellites": [{"host": "192.168.1.60"}]},
        {"satellites": [{"name": "kitchen", "host": 5}]},
        {"satellites": [{"name": "kitchen", "host": "192.168.1.60", "port": "6053"}]},
        {"satellites": [{"name": "kitchen", "host": "192.168.1.60", "port": 0}]},
        {"satellites": [{"name": "kitchen", "host": "192.168.1.60", "wake_word": ["hey_jarvis"]}]},
        {"satellites": [{"name": "kitchen", "host": "192.168.1.60", "speak_on": "kitchen tv"}]},
        {"satellites": [{"name": "kitchen", "host": "192.168.1.60", "hearing": "cloud"}]},
        {"follow_up_seconds": 45},
        {"follow_up_seconds": "6"},
        {"ear_threads": 0},
        {"ear_looks": 9},
        {"satellites": [{"name": "kitchen", "host": "a"}, {"name": "Kitchen", "host": "b"}]},
        {"satellite_audio_url": "192.168.1.55:8455"},
        {"satellite_audio_format": "mp3"},
        {"satellite_audio_port": 70000},
    ],
)
def test_settings_that_make_no_sense_are_refused(tmp_path: Path, bad: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, bad))
