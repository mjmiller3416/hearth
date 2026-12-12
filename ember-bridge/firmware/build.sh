#!/usr/bin/env bash
# Build the puck's firmware and, with --upload <ip>, flash it over Wi-Fi.
#   firmware/build.sh                    # config check and compile
#   firmware/build.sh --upload 192.168.1.3
# Builds in ~/hearth-puck-firmware (WSL's own disk: a build on /mnt/d is slow).
# Secrets: ~/.config/hearth-ember/puck-secrets.yaml (wifi_ssid, wifi_password,
# api_key = the satellite's encryption_key in the bridge config), mode 600.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="$HOME/hearth-puck-firmware"
esphome="$HOME/.local/share/esphome-venv/bin/esphome"
secrets="$HOME/.config/hearth-ember/puck-secrets.yaml"
[ -f "$secrets" ] || { echo "missing $secrets" >&2; exit 1; }
mkdir -p "$work/wake-word"
cp "$here/penelope-voice.yaml" "$work/"
cp "$here/../wake-word/penelope.json" "$here/../wake-word/penelope.tflite" "$work/wake-word/"
install -m 600 "$secrets" "$work/secrets.yaml"
cd "$work"
"$esphome" config penelope-voice.yaml >/dev/null
"$esphome" compile penelope-voice.yaml
if [ "${1:-}" = "--upload" ]; then
  "$esphome" upload penelope-voice.yaml --device "${2:?puck IP}"
fi
