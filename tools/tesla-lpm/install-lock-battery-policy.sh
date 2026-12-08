#!/usr/bin/env bash
# Restore Away <25% LPM ON, >=25% OFF on the active lock-based LPM planner.
# Applies only to a verified, staged copy. Backs up and restarts existing unit.
# No Tesla Fleet GET, wake, or vehicle command during installation.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat PAGER=cat

if [[ "$#" -ne 1 || ! "$1" =~ ^[a-f0-9]{40}$ ]]; then
  echo "KULLANIM: bash install-lock-battery-policy.sh <40-hex-commit>" >&2
  exit 2
fi
REV="$1"
BASE="$HOME/tesla-lpm"
DIR="$BASE/setup"
PY="$BASE/venv/bin/python"
SERVICE="tesla-lpm-park-watch.service"
SRC="$DIR/lpm_lock_plan.py"
URL="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"

for program in curl docker sudo systemctl mktemp cmp sha256sum; do
  command -v "$program" >/dev/null || {
    echo "HATA: gerekli komut eksik: $program" >&2
    exit 2
  }
done
if [[ ! -x "$PY" || ! -f "$SRC" || ! -f "$DIR/lpm_lock_mqtt.py" ]]; then
  echo "HATA: mevcut lock LPM planner bulunamadi." >&2
  exit 2
fi
if ! systemctl is-active --quiet "$SERVICE"; then
  echo "HATA: aktif park servisi bulunamadi; kod degistirilmedi." >&2
  exit 2
fi
if grep -q 'Guncel pil seviyesi bekleniyor' "$SRC"; then
  echo "ZATEN_KURULU: 25 yuzde pil kurali kodda mevcut; tekrar degistirilmedi."
  exit 0
fi

STAGE="$(mktemp -d "$BASE/.lock-battery-stage.XXXXXXXX")"
BACKUP=""
STOPPED=0
cleanup() { rm -rf "$STAGE"; }
rollback() {
  code="$1"
  trap - ERR INT TERM
  if [[ "$STOPPED" == 1 && -n "$BACKUP" ]]; then
    echo "HATA: Korunmus eski planner geri yukleniyor." >&2
    cp -p "$BACKUP/lpm_lock_plan.py" "$SRC" || true
    sudo systemctl start "$SERVICE" || true
  fi
  echo "Yedek: $BACKUP" >&2
  exit "$code"
}
trap cleanup EXIT
trap 'rollback $?' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM

cp -p "$SRC" "$STAGE/lpm_lock_plan.py"
BEFORE_SHA="$(sha256sum "$SRC" | cut -d' ' -f1)"

echo "=== PINNED PIL GUVENLIK YAMASI VE TESTLER ==="
for file in patch_lock_battery.py test_patch_lock_battery.py; do
  curl -fLsS --retry 2 --max-time 30 "$URL/$file" -o "$STAGE/$file"
done
"$PY" "$STAGE/patch_lock_battery.py" --stage "$STAGE"
"$PY" -B -m py_compile "$STAGE/lpm_lock_plan.py" "$STAGE/test_patch_lock_battery.py"
PYTHONPATH="$STAGE:$DIR" "$PY" -B -m unittest discover \
    -s "$STAGE" -p 'test_patch_lock_battery.py' -v

echo "=== ARAC VERITABANI SALT OKUNUR SEMA KONTROLU ==="
PYTHONPATH="$STAGE:$DIR" "$PY" -B -c \
    'from lpm_lock_plan import read_snapshot; read_snapshot()'

if [[ "$(sha256sum "$SRC" | cut -d' ' -f1)" != "$BEFORE_SHA" ]]; then
  echo "HATA: mevcut planner sinama sirasinda degisti; kurulum reddedildi." >&2
  exit 3
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BASE/backups/lock-battery-before-$STAMP"
mkdir -p "$BACKUP"
cp -p "$SRC" "$BACKUP/lpm_lock_plan.py"
systemctl show "$SERVICE" -p ExecStart --value --no-pager > "$BACKUP/service-execstart.txt"

echo "=== YALNIZCA PARK SERVISINI DURDUR VE PLANNER YUKLE ==="
STOPPED=1
sudo systemctl stop "$SERVICE"
if [[ "$(sha256sum "$SRC" | cut -d' ' -f1)" != "$BEFORE_SHA" ]]; then
  echo "HATA: Kod son anda degisti." >&2
  exit 3
fi
install -m 0644 "$STAGE/lpm_lock_plan.py" "$DIR/.lpm_lock_plan.py.pending"
mv -f "$DIR/.lpm_lock_plan.py.pending" "$SRC"
sudo systemctl start "$SERVICE"
sleep 2
systemctl is-active --quiet "$SERVICE"
STOPPED=0

echo "BASARILI: Home -> ON, Away pil >=25 -> OFF, pil <25 -> ON."
echo "Pil bilinmiyorsa veya eskiyse park komutu ENGELLENIR, Fleet GET yok."
echo "Aktif Sentry/lock/komut butcesi/claim sistemi korunuyor."
echo "Yedek: $BACKUP"
sudo journalctl -u "$SERVICE" -n 8 --no-pager -o cat
