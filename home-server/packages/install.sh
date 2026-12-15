#!/bin/bash
# Install (or refresh) the Packages reader on the home server: a systemd user service plus a
# timer that runs `packages run` every five minutes. Undo: ./install.sh remove
#
# Set it up first (README.md): `packages auth`, `packages token` (digest -> Railway), then
# edit ~/.config/hearth-packages/config.json. `packages check` says what is missing.
set -euo pipefail
here="/mnt/d/Dev/hearth/home-server/packages"
units="$HOME/.config/systemd/user"
name="hearth-packages"
if [ "${1:-}" = "remove" ]; then
  systemctl --user disable --now "$name.timer" 2>/dev/null || true
  rm -f "$units/$name.service" "$units/$name.timer"
  systemctl --user daemon-reload
  echo "removed (settings, sign-in and cache are kept: ~/.config/hearth-packages, ~/.local/share/hearth-packages)"; exit 0
fi
if [ ! -x "$here/packages" ]; then
  echo "$here/packages is missing: the main checkout must have the branch with home-server/packages" >&2; exit 2
fi
mkdir -p "$units"
cat > "$units/$name.service" <<UNIT
# Written by $here/install.sh; undo: install.sh remove.
[Unit]
Description=Hearth packages: read shipping emails (read-only) and push the summary to Hearth
RequiresMountsFor=/mnt/d/Dev
After=network-online.target

[Service]
Type=oneshot
Environment=HOME=$HOME
ExecStart=$here/packages run
# One pass is a few seconds; the first (every email in the window read once) under a minute.
TimeoutStartSec=4min
UNIT
cat > "$units/$name.timer" <<UNIT
# Written by $here/install.sh; undo: install.sh remove.
[Unit]
Description=Read shipping emails for Hearth every five minutes

[Timer]
OnCalendar=*:0/5
Persistent=true
AccuracySec=30s
Unit=$name.service

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$name.timer"
systemctl --user is-active "$name.timer"
"$here/packages" check || echo "(the timer runs anyway; each run logs what is missing and pushes nothing until it is set up)"
echo "installed. Logs: journalctl --user -u $name"
