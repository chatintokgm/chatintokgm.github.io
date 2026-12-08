#!/usr/bin/env bash
# Deploy Sentry observation to the ACTIVE MQTT lock LPM motor.
# Never changes systemd ExecStart mode, tokens, ledger or event cursor.
# No Fleet vehicle_data GET and no vehicle command during installation.
set -Eeuo pipefail
umask 077
export PAGER=cat SYSTEMD_PAGER=cat

if [[ "$#" -ne 1 || ! "$1" =~ ^[a-f0-9]{40}$ ]]; then
  echo "KULLANIM: bash install-active-lock-sentry.sh <40-hex-commit>" >&2
  exit 2
fi
REV="$1"

BASE="$HOME/tesla-lpm"
DIR="$BASE/setup"
PY="$BASE/venv/bin/python"
SERVICE="tesla-lpm-park-watch.service"
URL="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"

if [[ ! -x "$PY" || ! -f "$DIR/lpm_lock_mqtt.py" || ! -f "$DIR/lpm_daemon.py" ]]; then
  echo "HATA: aktif MQTT LPM kurulumu bulunamadi; degisiklik yok." >&2
  exit 2
fi
for cmd in curl systemctl sudo sha256sum grep mktemp; do
  command -v "$cmd" >/dev/null || {
    echo "HATA: gerekli komut eksik: $cmd; degisiklik yok." >&2
    exit 2
  }
done
if ! systemctl is-active --quiet "$SERVICE"; then
  echo "HATA: LPM servisi aktif degil; degisiklik yok." >&2
  exit 2
fi
if ! grep -q 'from lpm_lock_mqtt import run as run_mqtt' "$DIR/lpm_daemon.py"; then
  echo "HATA: daemon aktif MQTT motoruna yonlendirmiyor." >&2
  exit 3
fi
if grep -q 'def sentry_live_on(' "$DIR/lpm_lock_mqtt.py"; then
  echo "ZATEN_KURULU: mevcut motorda Sentry aboneligi mevcut; tekrar kurulmayacak."
  exit 0
fi

STAGE="$(mktemp -d "$BASE/.lock-sentry-stage.XXXXXXXX")"
BACKUP=""
STOPPED=0
roll_back() {
  code="$1"
  trap - ERR INT TERM
  if [[ "$STOPPED" == 1 ]]; then
    echo "HATA: Servis korumali geri yukleme baslatildi." >&2
    if [[ -n "$BACKUP" && -f "$BACKUP/lpm_lock_mqtt.py" ]]; then
      cp -p "$BACKUP/lpm_lock_mqtt.py" "$DIR/lpm_lock_mqtt.py" || true
    fi
    sudo systemctl start "$SERVICE" || true
  fi
  echo "Geri donus yedegi: $BACKUP" >&2
  exit "$code"
}
trap 'rm -rf "$STAGE"' EXIT
trap 'roll_back $?' ERR
trap 'roll_back 130' INT
trap 'roll_back 143' TERM

cp -p "$DIR/lpm_lock_mqtt.py" "$STAGE/lpm_lock_mqtt.py"
ORIGINAL_SHA="$(sha256sum "$DIR/lpm_lock_mqtt.py" | cut -d' ' -f1)"

echo "=== PINNED YAMA / TEST ==="
for file in patch_active_lock_sentry.py test_patch_active_lock_sentry.py; do
  curl -fLsS --retry 2 --max-time 30 "$URL/$file" -o "$STAGE/$file"
done
echo "=== AKTIF MOTOR KOPYASINI GUVENLI YAMALA ==="
"$PY" "$STAGE/patch_active_lock_sentry.py" --stage "$STAGE"

echo "=== YEREL CEVRIMDISI KONTROLLER ==="
"$PY" -B -m py_compile "$STAGE/lpm_lock_mqtt.py" "$STAGE/patch_active_lock_sentry.py" "$STAGE/test_patch_active_lock_sentry.py"
PYTHONPATH="$STAGE:$DIR" "$PY" -B -m unittest discover \
  -s "$STAGE" -p 'test_patch_active_lock_sentry.py' -v

echo "=== AKTIF SUNUCU MODULU IMPORT KONTROLU ==="
PYTHONPATH="$STAGE:$DIR" "$PY" -B -c 'import lpm_lock_mqtt; assert lpm_lock_mqtt.INITIAL_DELAY_SECONDS == 60; assert "sentry_mode" in lpm_lock_mqtt.FIELDS'

if [[ "$(sha256sum "$DIR/lpm_lock_mqtt.py" | cut -d' ' -f1)" != "$ORIGINAL_SHA" ]]; then
  echo "HATA: Aktif kod testler sirasinda degisti; islem durduruldu." >&2
  exit 3
fi
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BASE/backups/lock-sentry-before-$STAMP"
mkdir -p "$BACKUP"
cp -p "$DIR/lpm_lock_mqtt.py" "$BACKUP/lpm_lock_mqtt.py"
systemctl show "$SERVICE" -p ExecStart --value --no-pager > "$BACKUP/ExecStart-before.txt"

echo "=== MEVCUT SERVISI GUVENLE DURDUR / AKTIF MOTORU GUNCELLE ==="
STOPPED=1
sudo systemctl stop "$SERVICE"
if [[ "$(sha256sum "$DIR/lpm_lock_mqtt.py" | cut -d' ' -f1)" != "$ORIGINAL_SHA" ]]; then
  echo "HATA: Mevcut kod surumu durus sirasinda degisti." >&2
  exit 3
fi
install -m 0644 "$STAGE/lpm_lock_mqtt.py" "$DIR/.lpm_lock_mqtt.py.pending"
mv -f "$DIR/.lpm_lock_mqtt.py.pending" "$DIR/lpm_lock_mqtt.py"

echo "=== ORIJINAL SERVIS MODUYLA BASLAT ==="
sudo systemctl start "$SERVICE"
sleep 2
systemctl is-active --quiet "$SERVICE"
STOPPED=0

echo "=== DURUM ==="
systemctl is-active "$SERVICE"
echo "BASARILI: Aktif MQTT lock motoru Sentry aboneligi ile guncellendi."
echo "Kilit sonrasi gozlem: 60 saniye. Tekrarli status API: YOK."
echo "Ev disinda fresh Sentry ON -> OFF komutu ATLANIR."
echo "Evde LPM ON mevcut kurala gore korunur. Kurucu araca komut gondermez."
echo "Away pil kuralina dokunulmadi: mevcut motor Away -> OFF yapar."
echo "YEDEK: $BACKUP"
sudo journalctl -u "$SERVICE" -n 8 --no-pager -o cat
