"""The real room, step 1: sort the record of real use into "her name was said" and "it wasn't".

Every run the name detector started is in the record (`ember_bridge/usage.py`) with its
recording: the 2 seconds that scored, for a weak detection the words check refused ("not her
name"), or everything from 1.6 s before the name was heard, for a run. Each is transcribed
again here (the start alone, and the whole), and labelled:

  pos  her name is in the words (at the start of the clip, or early in the whole of it)
  neg  it isn't, and she did not answer
  amb  not used: she answered although the name isn't written (most likely a real name that
       speech to text dropped), the words check found the name and this transcription
       doesn't, or a real name followed within 30 s (someone who wasn't heard says it again)

Usage (the bridge's venv; needs the graphics card): room_clips.py <usage_dir> <room_dir>
Writes <room_dir>/clips.json. Read the labels before training on them: `room_clips.py --show <room_dir>`.
"""
import collections, datetime, json, re, sys, wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ember_bridge.wake import WAKE_MISHEARINGS, WAKE_WORD, has_name

SR = 16000
#: Her name anywhere in the first seconds, however the model spelled it.
ANY = re.compile(r"\b(?:" + "|".join([WAKE_WORD.lower(), *WAKE_MISHEARINGS]) + r")\b", re.I)
HINT = "Penelope, Maryann, Mitchell, Lincoln, Ollie."


def show(room: Path) -> None:
    rows = json.load(open(room / "clips.json"))
    for label in ("pos", "amb", "neg"):
        print("---", label)
        for r in rows:
            if r["label"] == label:
                print(r["day"][5:], r["at"], f"{r['score']:.2f}", r["outcome"][:14].ljust(14), f"{r['seconds']:4.1f}s", r["why"][:24].ljust(24), repr(r["start"][:40]), "|", repr(r["full"][:60]))
    print(collections.Counter((r["day"], r["label"]) for r in rows))


if sys.argv[1] == "--show":
    show(Path(sys.argv[2])); sys.exit(0)

usage, room = Path(sys.argv[1]).expanduser(), Path(sys.argv[2])
room.mkdir(parents=True, exist_ok=True)
from ember_bridge.stt import load_gpu_libraries

load_gpu_libraries()
from faster_whisper import WhisperModel

stt = WhisperModel("large-v3-turbo", device="cuda", compute_type="float16")


def load(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (SR, 1, 2), path
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")


def words(samples: np.ndarray) -> str:
    if len(samples) < SR // 10:
        return ""
    segments, _ = stt.transcribe(samples.astype(np.float32) / 32768.0, language="en", beam_size=5, condition_on_previous_text=False,
                                 without_timestamps=True, vad_filter=True, initial_prompt=HINT)
    return " ".join(s.text.strip() for s in segments).strip()


rows = []
for day in sorted(p for p in usage.iterdir() if p.is_dir() and (p / "log.jsonl").is_file()):
    entries = [json.loads(line) for line in open(day / "log.jsonl")]
    turns = {e["id"]: e for e in entries if e.get("kind") == "turn"}
    for e in entries:
        if e.get("kind") != "run" or e.get("cause") != "name":
            continue
        turn = turns.get(e.get("turn") or "") or {}
        clip = e.get("audio") or turn.get("audio")      # a run a screen answered left its recording to the turn
        if not clip or not (day / clip).is_file():
            continue
        a = load(day / clip)
        weak = e.get("outcome") == "not her name"
        start = words(a[: int(2.8 * SR)])
        rows.append(dict(
            day=day.name, at=e["at"][11:19], id=e["id"], score=e.get("name_score", 0.0), outcome=e.get("outcome", ""),
            turn=turn.get("outcome", ""), niw=e.get("name_in_words"), clip=str(day / clip), seconds=round(len(a) / SR, 2), weak=weak,
            start=start, full=start if weak else words(a[: 12 * SR]), logged=turn.get("transcript") or e.get("name_words") or "",
        ))
    print(day.name, len(rows), flush=True)

for r in rows:
    if ANY.search(r["start"]) or has_name(r["full"]) or has_name(r["logged"]):
        r["label"], r["why"] = "pos", "name in words"
    elif r["niw"] is True:
        r["label"], r["why"] = "amb", "the words check wrote the name, this didn't"
    elif r["turn"] in ("answered", "did it") or (r["outcome"] == "stopped" and r["turn"]):
        r["label"], r["why"] = "amb", "answered without the name written"
    else:
        r["label"], r["why"] = "neg", "no name in words"
when = lambda r: datetime.datetime.fromisoformat(r["day"] + "T" + r["at"]).timestamp()
for i, r in enumerate(rows):
    if r["label"] == "neg" and any(later["label"] == "pos" and 0 <= when(later) - when(r) <= 30 for later in rows[i + 1 : i + 4]):
        r["label"], r["why"] = "amb", "a real name followed within 30 s"
json.dump(rows, open(room / "clips.json", "w"), indent=1)
print(collections.Counter((r["day"], r["label"]) for r in rows))
