#!/usr/bin/env bash
# Set up a separate OBSERVE-ONLY TeslaMate MQTT Home-departure detector.
# The existing lpm-park-watch.service, command gate, ledger and event cursor
# are not modified. Never sends a Tesla command during installation.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat PAGER=cat

if [[ "$#" -ne 1 || ! "$1" =~ ^[a-f0-9]{40}$ ]]; then
  echo "KULLANIM: bash install-home-departure.sh <40-hex-commit>" >&2
  exit 2
fi
REV="$1"
BASE="$HOME/tesla-lpm"
DIR="$BASE/setup"
PY="$BASE/venv/bin/python"
USER_NAME="$(id -un)"
SERVICE="tesla-lpm-home-departure.service"
UNIT="/etc/systemd/system/$SERVICE"
URL="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"

for program in curl docker sudo systemctl mktemp cmp; do
  command -v "$program" >/dev/null || {
    echo "HATA: gerekli komut eksik: $program" >&2
    exit 2
  }
done
if [[ ! -x "$PY" || ! -f "$DIR/lpm_lock_transport.py" ||
      ! -f "$DIR/lpm_mqtt_wire.py" || ! -f "$DIR/location.py" ||
      ! -f "$DIR/lpm_lock_mqtt.py" ]]; then
  echo "HATA: mevcut Oracle MQTT / LPM kurulumu tam degil." >&2
  exit 2
fi
if ! systemctl is-active --quiet tesla-lpm-park-watch.service; then
  echo "HATA: mevcut park korumasi aktif degil; kurulum reddedildi." >&2
  exit 2
fi

STAGE="$(mktemp -d "$BASE/.departure-stage.XXXXXXXX")"
MUTATED=0
BACKUP=""
cleanup() { rm -rf "$STAGE"; }
rollback() {
  code="$1"
  trap - ERR INT TERM
  if [[ "$MUTATED" == 1 ]]; then
    sudo systemctl stop "$SERVICE" 2>/dev/null || true
    sudo rm -f "$UNIT" || true
    sudo systemctl daemon-reload || true
    rm -f "$DIR/lpm_departure.py"
    if [[ -n "$BACKUP" && -f "$BACKUP/lpm_departure.py" ]]; then
      cp -p "$BACKUP/lpm_departure.py" "$DIR/lpm_departure.py" || true
    fi
  fi
  echo "HATA: kurulum tamamlanamadi. Yedek: $BACKUP" >&2
  exit "$code"
}
trap cleanup EXIT
trap 'rollback $?' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM

echo "=== PINNED KAYNAK VE BIRIM TESTLERI ==="
for file in lpm_departure.py test_lpm_departure.py; do
  curl -fLsS --retry 2 --max-time 30 "$URL/$file" -o "$STAGE/$file"
done
"$PY" -B -m py_compile "$STAGE/lpm_departure.py" "$STAGE/test_lpm_departure.py"
PYTHONPATH="$STAGE:$DIR" "$PY" -B -m unittest discover \
  -s "$STAGE" -p 'test_lpm_departure.py' -v

echo "=== ORACLE MODUL / EV NOKTASI KONTROLU ==="
PYTHONPATH="$STAGE:$DIR" "$PY" -B -c \
  'import lpm_departure as x; from location import read_home; assert x.OUTSIDE_MIN_M == 250 and "battery_level" not in x.SQL; read_home()'

echo "=== TESLAMATE DB SEMA / SALT OKUNUR KONTROL ==="
PYTHONPATH="$STAGE:$DIR" "$PY" -B -c \
  'import lpm_departure; lpm_departure.read_proof()'
echo "Veritabani sorgusu ve sema uyumlu."

echo "=== MEVCUT SERVIS YAPILANDIRMASINI KORU ==="
if sudo test -e "$UNIT"; then
  echo "HATA: bu isimde systemd birimi zaten var; uzerine yazilmadi." >&2
  exit 3
fi
if [[ -f "$DIR/lpm_departure.py" ]]; then
  echo "HATA: lpm_departure.py zaten var; uzerine yazilmadi." >&2
  exit 3
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BASE/backups/departure-before-$STAMP"
mkdir -p "$BACKUP"
systemctl show tesla-lpm-park-watch.service -p ExecStart --value --no-pager > "$BACKUP/park-watch-command.txt"

cat > "$STAGE/$SERVICE" <<EOF
[Unit]
Description=Tesla LPM Home Departure OBSERVE (no vehicle commands)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=$PY -B -u $DIR/lpm_departure.py --car-id 1 --mode observe
Restart=on-failure
RestartSec=8
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$BASE $HOME/.config/tesla-lpm
MemoryMax=160M
Environment=PYTHONDONTWRITEBYTECODE=1

[Install]
WantedBy=multi-user.target
EOF

echo "=== AYRI GOZLEM SERVISINI OLUSTUR ==="
MUTATED=1
install -m 0644 "$STAGE/lpm_departure.py" "$DIR/lpm_departure.py"
sudo install -m 0644 "$STAGE/$SERVICE" "$UNIT"
sudo systemctl daemon-reload
sudo systemctl enable --now "$SERVICE"
sleep 2
systemctl is-active --quiet "$SERVICE"
systemctl is-active --quiet tesla-lpm-park-watch.service
MUTATED=0

echo "BASARILI: evden ayrilma izleyicisi KURU_TEST modunda calisiyor."
echo "Araca komut: GONDERILMEZ. Fleet GET: YOK. Aktif park servisi: KORUNDU."
echo "Gecis kosulu: Evde baslayan surus + 250m disari (pil esigi YOK)."
echo "Yedek dizini: $BACKUP"
sudo journalctl -u "$SERVICE" -n 8 --no-pager -o cat
