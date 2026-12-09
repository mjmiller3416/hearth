#!/usr/bin/env bash
# Downloads every public dataset/model the "Hey Ember" recipe needs into
# $WORK/data (default ~/hearth-wake-training/data). Re-runnable: finished
# files are skipped. Nothing is uploaded anywhere.
#
#   bash 01_download_data.sh
#
# Sources (all public, see ../README.md for licences):
#   - Pre-generated negative spectrogram features made for microWakeWord
#     https://huggingface.co/datasets/kahrendt/microwakeword
#   - AudioSet balanced-train archives (background noise), pinned revision
#     because the tar layout is gone from the dataset's main branch
#   - FMA "xs" (background music), MIT room impulse responses (fetched by
#     02_prepare_augmentation_audio.py through the datasets library)
#   - The Piper LibriTTS-R sample generator (904 speakers)
#   - Stock Piper voices and Kokoro-82M, used ONLY for the held-out sanity check
#   - LibriSpeech test-clean, used ONLY to count false accepts
set -euo pipefail

WORK="${WORK:-$HOME/hearth-wake-training}"
DATA="$WORK/data"
mkdir -p "$DATA"/{downloads,negative_datasets,audioset,fma,piper_models,piper_voices,kokoro}

fetch() { # fetch <url> <dest>
  local url="$1" dest="$2"
  if [ -s "$dest" ]; then echo "have $(basename "$dest")"; return 0; fi
  echo "get  $(basename "$dest")"
  wget -q --tries=5 --continue -O "$dest.part" "$url"
  mv "$dest.part" "$dest"
}

# --- negative feature sets (mmap-ninja spectrograms) -------------------------
NEG_ROOT="https://huggingface.co/datasets/kahrendt/microwakeword/resolve/main"
for name in dinner_party dinner_party_eval no_speech speech; do
  if [ -d "$DATA/negative_datasets/$name" ]; then echo "have negative_datasets/$name"; continue; fi
  fetch "$NEG_ROOT/$name.zip" "$DATA/downloads/$name.zip"
  echo "unzip $name.zip"
  python3 -m zipfile -e "$DATA/downloads/$name.zip" "$DATA/negative_datasets.tmp.$name"
  # every archive holds one top-level folder named after the set
  mv "$DATA/negative_datasets.tmp.$name/$name" "$DATA/negative_datasets/$name"
  rm -rf "$DATA/negative_datasets.tmp.$name" "$DATA/downloads/$name.zip"
done

# --- AudioSet (three balanced-train archives, ~1 GB each) --------------------
AUDIOSET_REV="6762f044d1c88619c7f2006486036192128fb07e"
for part in 07 08 09; do
  if [ -e "$DATA/audioset/.done_$part" ]; then echo "have audioset bal_train$part"; continue; fi
  fetch "https://huggingface.co/datasets/agkphysics/AudioSet/resolve/$AUDIOSET_REV/data/bal_train$part.tar" \
        "$DATA/downloads/bal_train$part.tar"
  tar -xf "$DATA/downloads/bal_train$part.tar" -C "$DATA/audioset"
  rm -f "$DATA/downloads/bal_train$part.tar"
  touch "$DATA/audioset/.done_$part"
done

# --- FMA extra-small ---------------------------------------------------------
if [ ! -e "$DATA/fma/.done" ]; then
  fetch "https://huggingface.co/datasets/mchl914/fma_xsmall/resolve/main/fma_xs.zip" "$DATA/downloads/fma_xs.zip"
  python3 -m zipfile -e "$DATA/downloads/fma_xs.zip" "$DATA/fma"
  rm -f "$DATA/downloads/fma_xs.zip"
  touch "$DATA/fma/.done"
else
  echo "have fma"
fi

# --- Piper generator (training voices) ---------------------------------------
fetch "https://github.com/rhasspy/piper-sample-generator/releases/download/v2.0.0/en_US-libritts_r-medium.pt" \
      "$DATA/piper_models/en_US-libritts_r-medium.pt"
cp -n "$WORK/src/piper-sample-generator/models/en_US-libritts_r-medium.pt.json" "$DATA/piper_models/" 2>/dev/null || true

# --- stock Piper voices: never trained on, held out for the sanity check -----
VOICE_ROOT="https://huggingface.co/rhasspy/piper-voices/resolve/main"
while read -r path; do
  [ -z "$path" ] && continue
  base="$(basename "$path")"
  fetch "$VOICE_ROOT/$path.onnx"      "$DATA/piper_voices/$base.onnx"
  fetch "$VOICE_ROOT/$path.onnx.json" "$DATA/piper_voices/$base.onnx.json"
done <<'EOF'
en/en_US/lessac/medium/en_US-lessac-medium
en/en_US/ryan/medium/en_US-ryan-medium
en/en_US/amy/medium/en_US-amy-medium
en/en_US/joe/medium/en_US-joe-medium
en/en_US/kristin/medium/en_US-kristin-medium
en/en_US/hfc_female/medium/en_US-hfc_female-medium
en/en_US/hfc_male/medium/en_US-hfc_male-medium
en/en_US/norman/medium/en_US-norman-medium
en/en_US/bryce/medium/en_US-bryce-medium
en/en_US/john/medium/en_US-john-medium
en/en_US/kusal/medium/en_US-kusal-medium
en/en_US/ljspeech/medium/en_US-ljspeech-medium
en/en_GB/alba/medium/en_GB-alba-medium
en/en_GB/cori/medium/en_GB-cori-medium
en/en_GB/northern_english_male/medium/en_GB-northern_english_male-medium
en/en_GB/jenny_dioco/medium/en_GB-jenny_dioco-medium
EOF

# --- Kokoro-82M (a different speech engine): held out, like the voices above --
KOKORO_ROOT="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
fetch "$KOKORO_ROOT/kokoro-v1.0.onnx" "$DATA/kokoro/kokoro-v1.0.onnx"
fetch "$KOKORO_ROOT/voices-v1.0.bin"  "$DATA/kokoro/voices-v1.0.bin"

# --- LibriSpeech test-clean: 5.4 h of read speech, used ONLY to count false
# accepts (07_evaluate.py). Its speakers are in none of the training data. ----
if [ ! -d "$DATA/librispeech/LibriSpeech/test-clean" ]; then
  mkdir -p "$DATA/librispeech"
  fetch "https://www.openslr.org/resources/12/test-clean.tar.gz" "$DATA/downloads/test-clean.tar.gz"
  tar -xzf "$DATA/downloads/test-clean.tar.gz" -C "$DATA/librispeech"
  rm -f "$DATA/downloads/test-clean.tar.gz"
else
  echo "have librispeech test-clean"
fi

echo "DOWNLOADS_DONE"
du -sh "$DATA"/* | sort -h
