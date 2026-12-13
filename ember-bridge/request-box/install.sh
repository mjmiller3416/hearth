#!/bin/bash
# Install (or refresh) the request box on the home server: its folders and the systemd user
# units that start a job when Penelope writes a request down. Undo: ./install.sh remove
#
#   ./install.sh --from you@example.com --to you@example.com --to partner@example.com
#
# --from is the Gmail address the email is sent from; its app password is read from the file
# named by --password-file (default: the one Maryann's email automation already uses).
# Run without --from/--to to refresh the units and keep the settings file as it is.
set -euo pipefail
here="/mnt/d/Dev/hearth/ember-bridge/request-box"
units="$HOME/.config/systemd/user"
data="$HOME/.local/share/penelope-requests"
conf="$HOME/.config/penelope-requests/config.json"
if [ "${1:-}" = "remove" ]; then
  systemctl --user disable --now penelope-requests.path penelope-requests.timer 2>/dev/null || true
  rm -f "$units/penelope-requests.service" "$units/penelope-requests.path" "$units/penelope-requests.timer"
  systemctl --user daemon-reload
  echo "removed (requests and settings are kept: $data, $conf; also take requests_dir out of the bridge's settings)"; exit 0
fi
from=""; to=(); password_file="$HOME/.config/household-requests/gmail-personal-app-password"
while [ $# -gt 0 ]; do
  case "$1" in
    --from) from="$2"; shift 2 ;;
    --to) to+=("$2"); shift 2 ;;
    --password-file) password_file="$2"; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
mkdir -p "$units" "$data/inbox" "$data/jobs" "$(dirname "$conf")"
chmod 700 "$data" "$(dirname "$conf")"
if [ -n "$from" ] && [ ${#to[@]} -gt 0 ]; then
  /usr/bin/python3 -I - "$conf" "$from" "$password_file" "${to[@]}" <<'PY'
import json, os, sys
path, sender, password_file, *to = sys.argv[1:]
with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
    json.dump({"from": sender, "from_name": "Penelope", "to": to, "password_file": password_file}, out, indent=2)
PY
elif [ ! -f "$conf" ]; then
  echo "no settings yet: run again with --from and --to (see the top of this file)" >&2; exit 2
fi
# The job's Claude Code needs the same PATH as an interactive shell (Windows git.exe, node,
# railway, gh), which a user service doesn't get by itself.
cat > "$units/penelope-requests.service" <<UNIT
# Written by $here/install.sh; undo: install.sh remove.
[Unit]
Description=Penelope's request box: work through what the family asked for (fix, ship, email)
RequiresMountsFor=/mnt/d/Dev

[Service]
Type=oneshot
Environment="PATH=$PATH"
Environment=HOME=$HOME
ExecStart=$here/box run
# Each job is stopped by box.py after 3 h; several may be waiting.
TimeoutStartSec=infinity
UNIT
cat > "$units/penelope-requests.path" <<UNIT
# Written by $here/install.sh; undo: install.sh remove.
[Unit]
Description=Start Penelope's request box when a request is waiting

[Path]
DirectoryNotEmpty=$data/inbox
Unit=penelope-requests.service

[Install]
WantedBy=default.target
UNIT
cat > "$units/penelope-requests.timer" <<UNIT
# Written by $here/install.sh; undo: install.sh remove.
[Unit]
Description=Look in on Penelope's request box hourly (closes old sessions; catches a missed start)

[Timer]
OnBootSec=10min
OnUnitInactiveSec=1h
Unit=penelope-requests.service

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now penelope-requests.path penelope-requests.timer
systemctl --user is-active penelope-requests.path penelope-requests.timer
echo "installed. Now set \"requests_dir\": \"$data/inbox\" in the bridge's settings and restart hearth-ember."
