#!/usr/bin/env python3
"""Generates the synthetic speech clips for the "Hey Ember" wake word.

Runs in the Piper venv (venv-piper), on the CPU. Three kinds of clips:

  positive       the wake phrase, from the Piper LibriTTS-R *generator*
                 (en_US-libritts_r-medium.pt, speaker embeddings blended)
  hard_negative  near-miss phrases, same generator, same settings
  heldout        positives AND the primary hard negatives from stock Piper
                 voices (.onnx) that are never used for training; these are
                 only for the offline sanity check
  reference      "hey jarvis" from the same stock voices, to score the stock
                 Hey Jarvis model with the same test as a yardstick

It reuses piper-sample-generator's own synthesis functions. The differences
from its command line are deliberate and small:
  * speaker pairs are drawn at random instead of walking (0,0), (0,1), ...
    so a 20k run covers every speaker on both sides of the blend;
  * every batch holds ONE text, so nothing in a batch is padded;
  * clips land in shard_XX folders so features can be made in parallel;
  * a manifest (TSV: file, phrase, settings) is written next to the clips.

Examples:
  python 03_generate_samples.py positive      --count 22000 --shards 8
  python 03_generate_samples.py hard_negative --primary-count 500 --extra-count 200 --shards 4
  python 03_generate_samples.py heldout
  python 03_generate_samples.py reference
"""

import argparse
import itertools
import json
import os
import random
import sys
import wave
from pathlib import Path

WORK = Path(os.environ.get("WORK", Path.home() / "hearth-wake-training"))
HERE = Path(__file__).resolve().parent
GENERATOR_SRC = WORK / "src" / "piper-sample-generator"
GENERATOR_MODEL = WORK / "data" / "piper_models" / "en_US-libritts_r-medium.pt"
VOICES_DIR = WORK / "data" / "piper_voices"

# piper_train (the VITS code the generator unpickles) lives beside the package,
# not inside it, so the source checkout has to be importable.
sys.path.insert(0, str(GENERATOR_SRC))

# Synthesis settings. Length and noise scales are the generator CLI's own
# defaults plus two in-between speeds; slerp weights spread the blend.
LENGTH_SCALES = (0.75, 0.9, 1.0, 1.1, 1.25, 1.4)
NOISE_SCALES = (0.667, 0.75, 0.85, 0.9, 1.0, 1.4)
NOISE_SCALE_WS = (0.6, 0.8, 1.0)
SLERP_WEIGHTS = (0.2, 0.35, 0.5, 0.65, 0.8)
MAX_SPEAKERS = 800  # the generator's README: later LibriTTS speakers have artifacts


def load_phrases() -> dict:
    """Reads phrases.json that sits beside this script."""
    with open(HERE / "phrases.json", "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_wav(path: Path, samples, sample_rate: int) -> None:
    """Writes mono 16-bit PCM."""
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setframerate(sample_rate)
        wav_file.setsampwidth(2)
        wav_file.setnchannels(1)
        wav_file.writeframes(samples)


def generate_with_generator(jobs, out_dir: Path, shards: int, batch_size: int, seed: int, threads: int) -> None:
    """Synthesises (phrase, count) jobs with the LibriTTS-R generator.

    Args:
        jobs: list of (phrase text, number of clips).
        out_dir: clips go to out_dir/shard_XX/NNNNNN.wav.
        shards: number of shard folders to spread clips over.
        batch_size: clips per forward pass (one phrase per batch).
        seed: RNG seed for speakers and settings.
        threads: torch CPU threads.
    """
    import numpy as np
    import torch

    from piper_sample_generator.__main__ import (
        audio_float_to_int16,
        generate_audio,
        get_phonemes,
    )

    torch.set_num_threads(threads)
    rng = random.Random(seed)
    torch.manual_seed(seed)

    model = torch.load(GENERATOR_MODEL, weights_only=False)
    model.eval()
    with open(f"{GENERATOR_MODEL}.json", "r", encoding="utf-8") as handle:
        config = json.load(handle)
    voice = config["espeak"]["voice"]
    sample_rate = config["audio"]["sample_rate"]
    num_speakers = min(config["num_speakers"], MAX_SPEAKERS)

    for shard in range(shards):
        (out_dir / f"shard_{shard:02d}").mkdir(parents=True, exist_ok=True)

    # One batch = one phrase. Interleave phrases so every shard gets a mix.
    batches = []
    for phrase, count in jobs:
        for start in range(0, count, batch_size):
            batches.append((phrase, min(batch_size, count - start)))
    rng.shuffle(batches)

    total = sum(size for _, size in batches)
    done = 0
    manifest = open(out_dir / f"manifest_seed{seed}.tsv", "w", encoding="utf-8")
    manifest.write("file\tphrase\tlength_scale\tnoise_scale\tnoise_scale_w\tslerp\n")

    with torch.no_grad():
        for batch_index, (phrase, size) in enumerate(batches):
            length_scale = rng.choice(LENGTH_SCALES)
            noise_scale = rng.choice(NOISE_SCALES)
            noise_scale_w = rng.choice(NOISE_SCALE_WS)
            slerp_weight = rng.choice(SLERP_WEIGHTS)
            speaker_1 = torch.LongTensor([rng.randrange(num_speakers) for _ in range(size)])
            speaker_2 = torch.LongTensor([rng.randrange(num_speakers) for _ in range(size)])
            phoneme_ids = get_phonemes(voice, config, phrase)
            audio, phoneme_samples = generate_audio(
                model,
                speaker_1,
                speaker_2,
                [list(phoneme_ids) for _ in range(size)],
                slerp_weight,
                noise_scale,
                noise_scale_w,
                length_scale,
                None,
            )
            # Same trimming as the generator: silence after the last phoneme.
            for i in range(audio.shape[0]):
                last = int(phoneme_samples[i].flatten().sum().item())
                audio[i, 0, last + 1 :] = 0
            audio_int16 = audio_float_to_int16(audio.cpu().numpy())
            for i in range(audio_int16.shape[0]):
                clip = np.trim_zeros(audio_int16[i].flatten())
                if clip.shape[0] < sample_rate // 10:
                    continue  # a degenerate (near-empty) clip: skip it
                shard = (done + i) % shards
                name = f"shard_{shard:02d}/s{seed}_{done + i:06d}.wav"
                write_wav(out_dir / name, clip.tobytes(), sample_rate)
                manifest.write(f"{name}\t{phrase}\t{length_scale}\t{noise_scale}\t{noise_scale_w}\t{slerp_weight}\n")
            done += size
            if batch_index % 20 == 0:
                print(f"{done}/{total} clips", flush=True)
    manifest.close()
    print(f"GENERATION_DONE {done} clips in {out_dir}", flush=True)


def generate_heldout(out_dir: Path, per_setting: int, positive_texts, negative_texts) -> None:
    """Synthesises a held-out set with stock Piper voices.

    Every voice says every positive text and every negative text at several
    speeds. Layout: out_dir/positive/*.wav, out_dir/hard_negative/*.wav plus
    manifest.tsv.
    """
    from piper import PiperVoice, SynthesisConfig

    voices = sorted(VOICES_DIR.glob("*.onnx"))
    if not voices:
        raise SystemExit(f"no .onnx voices in {VOICES_DIR}")

    (out_dir / "positive").mkdir(parents=True, exist_ok=True)
    (out_dir / "hard_negative").mkdir(parents=True, exist_ok=True)
    manifest = open(out_dir / "manifest.tsv", "w", encoding="utf-8")
    manifest.write("file\tvoice\tphrase\tlength_scale\tnoise_scale\n")

    settings = list(itertools.product((0.85, 1.0, 1.15, 1.3), (0.667, 0.9)))[: per_setting]
    count = 0
    for voice_path in voices:
        voice = PiperVoice.load(voice_path, use_cuda=False)
        voice_name = voice_path.stem
        groups = (
            ("positive", positive_texts),
            ("hard_negative", negative_texts),
        )
        for group, texts in groups:
            for text_index, text in enumerate(texts):
                for setting_index, (length_scale, noise_scale) in enumerate(settings):
                    name = f"{group}/{voice_name}__p{text_index:02d}__s{setting_index}.wav"
                    with wave.open(str(out_dir / name), "wb") as wav_file:
                        voice.synthesize_wav(
                            text,
                            wav_file=wav_file,
                            syn_config=SynthesisConfig(
                                speaker_id=0 if voice.config.num_speakers > 1 else None,
                                length_scale=length_scale,
                                noise_scale=noise_scale,
                                noise_w_scale=0.8,
                            ),
                        )
                    manifest.write(f"{name}\t{voice_name}\t{text}\t{length_scale}\t{noise_scale}\n")
                    count += 1
        print(f"{voice_name}: {count} clips so far", flush=True)
    manifest.close()
    print(f"GENERATION_DONE {count} held-out clips in {out_dir}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kind", choices=("positive", "hard_negative", "heldout", "reference"))
    parser.add_argument("--out", type=Path, default=None, help="output folder (default: $WORK/samples/<kind>)")
    parser.add_argument("--count", type=int, default=22000, help="positive clips in total")
    parser.add_argument("--primary-count", type=int, default=500, help="clips per primary hard negative")
    parser.add_argument("--extra-count", type=int, default=200, help="clips per extra hard negative")
    parser.add_argument("--shards", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--per-setting", type=int, default=8, help="heldout: speed/noise settings per phrase per voice")
    args = parser.parse_args()

    out_dir = args.out or (WORK / "samples" / args.kind)
    phrases = load_phrases()

    if args.kind == "positive":
        texts = phrases["positive"]
        per_text = args.count // len(texts)
        jobs = [(text, per_text) for text in texts]
        generate_with_generator(jobs, out_dir, args.shards, args.batch_size, args.seed, args.threads)
    elif args.kind == "hard_negative":
        jobs = [(text, args.primary_count) for text in phrases["hard_negative_primary"]]
        jobs += [(text, args.extra_count) for text in phrases["hard_negative_extra"]]
        generate_with_generator(jobs, out_dir, args.shards, args.batch_size, args.seed, args.threads)
    elif args.kind == "heldout":
        generate_heldout(out_dir, args.per_setting, phrases["positive"], phrases["hard_negative_primary"])
    else:
        generate_heldout(
            args.out or (WORK / "samples" / "heldout_reference"), args.per_setting, phrases["reference_positive"], []
        )


if __name__ == "__main__":
    main()
