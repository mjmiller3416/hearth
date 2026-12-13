"""When does a recording end, with a TV talking in the room?

Spoken commands ("Penelope, ...", made with the voice worker) are mixed over continuous
speech at several levels. For each mix the real name detector says when the run starts;
then the end-of-turn model is asked every quarter second, and the level rule is replayed
with different floors. Prints tables; keeps the traces in a pickle for tuning.

usage (from ember-bridge/, with the bridge's venv):
    python endpoint_noise.py make    # the command clips, once
    python endpoint_noise.py run
"""
import asyncio, pickle, sys, wave
from pathlib import Path
import numpy as np

WORK = Path("/home/mitchell-local/hearth-wake-training/ear/endpoint")
BG = Path("/home/mitchell-local/hearth-wake-training/ear/data/fa_speech.npy")
COMMANDS = [
    ("Sarah", "Penelope, what time is it?"),
    ("Megan", "Penelope, add milk to the shopping list."),
    ("Riley", "Penelope, turn off the living room lights."),
    ("Kelly", "Penelope, what's on the calendar tomorrow?"),
    ("Grace", "Penelope, set the lights to warm white."),
    ("Narrator", "Penelope, how long do I boil an egg?"),
    ("Hannah", "Penelope, what's the weather this weekend?"),
    ("Jenna", "Penelope, add eggs, butter and bread to the list."),
    ("Katie", "Penelope, who has chores left today?"),
    ("Tessa", "Penelope, I have a problem to report. The clock on the wall is an hour behind."),
    ("Emily", "Penelope, what is the capital of Australia?"),
    ("Claire", "Penelope, remind me what we need from the store and add paper towels."),
]
SNRS = [20, 15, 10, 5, 0]
LEAD, TAIL = 7.0, 10.0
RATE = 16000


def make() -> None:
    from ember_bridge.config import load_config
    from ember_bridge.log import EmberLogger
    from ember_bridge.tts import VoiceClient

    config = load_config()
    clips = {}

    async def speak() -> None:
        for index, (voice, sentence) in enumerate(COMMANDS):
            client = VoiceClient(config.voice_url, config.voice_token_file, voice, EmberLogger("rec", "error"))
            try:
                async with client.stream(sentence) as chunks:
                    pcm = b"".join([c async for c in chunks])
            finally:
                await client.aclose()
            a = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32)
            n = int(a.size * RATE / 24000)
            clips[f"c{index:02d}"] = np.interp(np.linspace(0, a.size - 1, n), np.arange(a.size), a).astype(np.float32)
            print(index, voice, round(n / RATE, 2), "s", flush=True)

    asyncio.run(speak())
    np.savez(WORK / "commands.npz", **clips)


def active_rms(a: np.ndarray) -> float:
    frames = a[: a.size // 320 * 320].reshape(-1, 320)
    levels = np.sqrt((frames**2).mean(axis=1))
    return float(np.sqrt((levels[levels >= np.median(levels)] ** 2).mean()))


def true_end(a: np.ndarray) -> int:
    frames = a[: a.size // 320 * 320].reshape(-1, 320)
    levels = np.sqrt((frames**2).mean(axis=1))
    loud = np.nonzero(levels >= levels.max() * 0.05)[0]
    return int((loud[-1] + 1) * 320)


async def one(ear, judge, speech, mix: np.ndarray, log):
    """Feed a mix as the puck would. Returns (detected at, talker, room, the pcm from the pre-roll on)."""
    from ember_bridge.ear import NameWatch

    heard = []
    watch = NameWatch(ear, lambda score: heard.append((watch._received, score)), log)
    pcm = mix.astype("<i2").tobytes()
    at = None
    for i in range(0, len(pcm), 1024):
        watch.feed(pcm[i : i + 1024])
        await asyncio.sleep(0.008)
        if heard:
            at = heard[0][0]
            break
    if at is None:
        return None
    talker = watch.loudest(1.6)
    before = np.frombuffer(bytes(watch._ring[-int(5.6 * RATE) * 2 : -int(1.8 * RATE) * 2]), dtype="<i2").astype(np.float32)
    room = active_rms(before) if before.size > RATE else 0.0
    return at // 2, heard[0][1], talker, room


def replay(pcm: bytes, start: int, talker: float, floor: float, judge, speech, bars=(0.6, 0.4), limit=15.0):
    """The level rule from `start` (samples) on, with a floor. Returns (seconds after start it ended, why)."""
    from ember_bridge.satellite_audio import Endpointer, PAUSE_LOOK_SECONDS
    from ember_bridge.satellite import PREROLL_SECONDS

    detector = speech() if speech else None
    ep = Endpointer(no_speech_seconds=8.0, end_silence_seconds=1.0, max_seconds=limit, speech=detector, patient=True)
    ep.knows_talker(talker)
    ep.min_loud_rms = max(ep.min_loud_rms, floor)
    pre = pcm[max(0, start * 2 - int(PREROLL_SECONDS * RATE) * 2) : start * 2]
    if detector is not None:
        detector.feed(pre)
    held = bytearray(pre)
    asked = 0
    for i in range(start * 2, len(pcm), 640):
        piece = pcm[i : i + 640]
        held.extend(piece)
        change = ep.feed(piece)
        if change == "pause":
            later = ep.quiet_seconds >= PAUSE_LOOK_SECONDS[-1] - 0.05
            chance = judge._finished(bytes(held))
            asked += 1
            if chance >= bars[1 if later else 0]:
                return ep.seconds, "judged"
        elif change in ("end", "empty"):
            return ep.seconds, "limit" if ep.seconds >= limit - 0.1 else change
    return ep.seconds, "ran out"


def run() -> None:
    sys.path.insert(0, ".")
    from ember_bridge.ear import NameEar, TurnJudge, DEFAULT_EAR_MODEL
    from ember_bridge.log import EmberLogger
    from ember_bridge.satellite_audio import speech_detectors

    log = EmberLogger("probe", "error")
    ear = NameEar(DEFAULT_EAR_MODEL, log); ear.load()
    judge = TurnJudge(log); judge.load()
    speech = speech_detectors(log)
    clips = np.load(WORK / "commands.npz")
    bg_all = np.load(BG, mmap_mode="r")
    rng = np.random.default_rng(7)
    rows = []
    for key in sorted(clips.files):
        clip = clips[key]
        end = true_end(clip)
        level = active_rms(clip)
        for snr in SNRS:
            total = int((LEAD + TAIL) * RATE) + clip.size
            offset = int(rng.integers(0, bg_all.size - total))
            bg = np.asarray(bg_all[offset : offset + total], dtype=np.float32)
            bg_level = active_rms(bg)
            # The person at a fixed, moderate level; the TV scaled under them.
            gain_clip = 3000.0 / level
            gain_bg = (3000.0 / (10 ** (snr / 20))) / max(bg_level, 1.0)
            mix = bg * gain_bg
            lead = int(LEAD * RATE)
            mix[lead : lead + clip.size] += clip * gain_clip
            mix = np.clip(mix, -32768, 32767)
            found = asyncio.run(one(ear, judge, speech, mix, log))
            row = {"clip": key, "snr": snr, "end": (lead + end) / RATE, "len": clip.size / RATE}
            if found is None:
                row["missed"] = True
                rows.append(row)
                print(key, snr, "name missed", flush=True)
                continue
            at, score, talker, room = found
            pcm = mix.astype("<i2").tobytes()
            row.update(at=at / RATE, score=score, talker=talker, room=room)
            # The end-of-turn model, asked every quarter second for 9 s from the start of the run.
            pre_from = max(0, at - int(1.6 * RATE))
            trace = []
            for step in range(1, 37):
                upto = at + int(step * 0.25 * RATE)
                trace.append(judge._finished(pcm[pre_from * 2 : upto * 2]))
            row["trace"] = trace
            for name, floor in (
                ("now", 0.0),
                ("room1.5", min(1.5 * room, 0.6 * talker)),
                ("room2", min(2.0 * room, 0.6 * talker)),
                ("room2.5", min(2.5 * room, 0.7 * talker)),
            ):
                row[name] = replay(pcm, at, talker, floor, judge, speech)
            rows.append(row)
            late = lambda v: f"{row['at'] + v[0] - row['end']:+5.1f}{v[1][0]}"  # noqa: E731
            print(key, f"snr {snr:2d}  score {score:4.2f}  room/talker {room / talker:4.2f}  name+{row['at'] - LEAD:4.2f}s  ends after true end:",
                  "  ".join(f"{n} {late(row[n])}" for n in ("now", "room1.5", "room2", "room2.5")), flush=True)
    pickle.dump(rows, open(WORK / "endpoint_noise.pkl", "wb"))


if __name__ == "__main__":
    make() if sys.argv[1:] == ["make"] else run()
