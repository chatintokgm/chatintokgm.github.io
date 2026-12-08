#!/usr/bin/env bash
# Restore OBSERVE mode for Home departure with no vehicle command.
# Leaves existing park automation untouched.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat PAGER=cat

UNIT="tesla-lpm-home-departure.service"
PATH_TO_UNIT="/etc/systemd/system/$UNIT"
PARK="tesla-lpm-park-watch.service"
BASE="$HOME/tesla-lpm"
PY="$BASE/venv/bin/python"

if [[ ! -x "$PY" || "$(systemctl show "$UNIT" -p FragmentPath --value --no-pager)" != "$PATH_TO_UNIT" ]]; then
  echo "HATA: beklenen evden cikis servisi bulunamadi." >&2
  exit 2
fi
if [[ -n "$(systemctl show "$UNIT" -p DropInPaths --value --no-pager)" ]]; then
  echo "HATA: beklenmeyen override." >&2
  exit 3
fi
STAGE="$(mktemp -d "$BASE/.departure-disarm.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
sudo cat "$PATH_TO_UNIT" > "$STAGE/original"
"$PY" -B - "$STAGE/original" "$STAGE/observe" "$PY" "$BASE" <<'PY'
from pathlib import Path
import sys
original, destination, python, root = sys.argv[1:]
content = Path(original).read_text(encoding="utf-8")
old = f"ExecStart={python} -B -u {root}/setup/lpm_departure.py --car-id 1 --mode actuate"
new = f"ExecStart={python} -B -u {root}/setup/lpm_departure.py --car-id 1 --mode observe"
if content.count(old) != 1:
    raise ValueError("unit is not in expected actuate mode")
if content.count("Description=Tesla LPM Home Departure ACTUATE") != 1:
    raise ValueError("unexpected unit description")
content = content.replace(old, new, 1).replace(
    "Description=Tesla LPM Home Departure ACTUATE (one-shot budgeted OFF)",
    "Description=Tesla LPM Home Departure OBSERVE (no vehicle commands)", 1)
Path(destination).write_text(content, encoding="utf-8")
PY

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BASE/backups/home-departure-actuate-before-$STAMP.service"
mkdir -p "$BASE/backups"
sudo cat "$PATH_TO_UNIT" > "$BACKUP"
chmod 0600 "$BACKUP"

# If unit replacement fails, restore current state.
restore() {
  local code="$1"
  trap - ERR
  sudo install -m 0644 "$BACKUP" "$PATH_TO_UNIT" || true
  sudo systemctl daemon-reload || true
  sudo systemctl restart "$UNIT" || true
  exit "$code"
}
trap 'restore $?' ERR
sudo install -m 0644 "$STAGE/observe" "$PATH_TO_UNIT"
sudo systemctl daemon-reload
sudo systemctl restart "$UNIT"
sleep 2
systemctl is-active --quiet "$UNIT"
systemctl is-active --quiet "$PARK"
systemctl show "$UNIT" -p ExecStart --value --no-pager | grep -q -- '--mode observe'
trap - ERR
echo "BASARILI: Evden cikis gercek OFF komut modu KAPATILDI; gozlem devam."
echo "Park ON/OFF otomasyonu degismedi. Yedek: $BACKUP"
