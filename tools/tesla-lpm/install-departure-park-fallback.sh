#!/usr/bin/env bash
# Atomic install of same-drive departure ACK -> park OFF fallback coordination.
# No vehicle command, wake, Fleet GET, paid status request or DB mutation.
# Installs only when both original park and ACTUATE departure services are healthy.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat PAGER=cat PYTHONDONTWRITEBYTECODE=1

if [[ "$#" -ne 1 || ! "$1" =~ ^[a-f0-9]{40}$ ]]; then
  echo "KULLANIM: bash install-departure-park-fallback.sh <40hex-commit>" >&2
  exit 2
fi

REV="$1"
BASE="$HOME/tesla-lpm"
DIR="$BASE/setup"
PY="$BASE/venv/bin/python"
PARK="tesla-lpm-park-watch.service"
DEPARTURE="tesla-lpm-home-departure.service"
URL="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
PREVIOUS="0b149bd6143c8f96d38c2ff82acb1efcb08b113e"
OLD_URL="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$PREVIOUS/tools/tesla-lpm/lpm_departure.py"

for cmd in curl cmp sudo systemctl mktemp grep sha256sum docker; do
  command -v "$cmd" >/dev/null || {
    echo "HATA: gerekli komut yok: $cmd" >&2
    exit 2
  }
done
for file in "$DIR/lpm_departure.py" "$DIR/lpm_lock_mqtt.py" "$DIR/lpm_lock_plan.py" "$DIR/lpm_daemon.py"; do
  [[ -f "$file" ]] || { echo "HATA: gerekli aktif modul eksik: $file" >&2; exit 3; }
done
[[ -x "$PY" ]] || { echo "HATA: Python venv eksik." >&2; exit 3; }
if ! systemctl is-active --quiet "$PARK" || ! systemctl is-active --quiet "$DEPARTURE"; then
  echo "HATA: park ve evden cikis servisleri birlikte aktif degil." >&2
  exit 3
fi
if ! systemctl show "$DEPARTURE" -p ExecStart --value --no-pager | grep -q -- '--mode actuate'; then
  echo "HATA: evden cikis henuz ACTUATE degil." >&2
  exit 3
fi
if ! systemctl show "$PARK" -p ExecStart --value --no-pager | grep -q -- '--mode actuate'; then
  echo "HATA: beklenen park komut modu aktif degil." >&2
  exit 3
fi
if [[ -e "$DIR/lpm_departure_receipt.py" ]]; then
  echo "HATA: receipt dosyasi zaten mevcut; uzerine yazilmadi." >&2
  exit 3
fi
if ! grep -q 'from lpm_lock_mqtt import run as run_mqtt' "$DIR/lpm_daemon.py"; then
  echo "HATA: beklenen gercek park MQTT motoru bulunamadi." >&2
  exit 3
fi

STAGE="$(mktemp -d "$BASE/.departure-fallback-stage.XXXXXXXX")"
BACKUP=""
MUTATED=0
cleanup() { rm -rf "$STAGE"; }
rollback() {
  local code="$1"
  trap - ERR INT TERM
  if [[ "$MUTATED" == 1 && -n "$BACKUP" ]]; then
    echo "HATA: Her iki servisin kodu geri aliniyor." >&2
    sudo systemctl stop "$DEPARTURE" "$PARK" 2>/dev/null || true
    cp -p "$BACKUP/lpm_departure.py" "$DIR/lpm_departure.py" || true
    cp -p "$BACKUP/lpm_lock_mqtt.py" "$DIR/lpm_lock_mqtt.py" || true
    rm -f "$DIR/lpm_departure_receipt.py"
    sudo systemctl start "$PARK" || true
    sudo systemctl start "$DEPARTURE" || true
  fi
  echo "YEDEK: $BACKUP" >&2
  exit "$code"
}
trap cleanup EXIT
trap 'rollback $?' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM

echo "=== ONCEKI SURUM / SURUS KORUMASI ==="
curl -fLsS --retry 2 --max-time 30 "$OLD_URL" -o "$STAGE/expected-departure.py"
cmp -s "$DIR/lpm_departure.py" "$STAGE/expected-departure.py" || {
  echo "HATA: evden cikis kodu beklenen surum degil; yukleme yapilmadi." >&2
  exit 3
}
if grep -q 'ATLANDI_CIKIS' "$DIR/lpm_lock_mqtt.py"; then
  echo "HATA: park fallback zaten degistirilmis." >&2
  exit 3
fi

DEPARTURE_SHA="$(sha256sum "$DIR/lpm_departure.py" | cut -d' ' -f1)"
PARK_SHA="$(sha256sum "$DIR/lpm_lock_mqtt.py" | cut -d' ' -f1)"

echo "=== SADECE PINNED GITHUB KAYNAKLARI ==="
for file in lpm_departure.py lpm_departure_receipt.py \
            patch_park_departure_fallback.py test_park_departure_fallback.py \
            patch_active_lock_sentry.py test_patch_active_lock_sentry.py; do
  curl -fLsS --retry 2 --max-time 30 "$URL/$file" -o "$STAGE/$file"
done
cp -p "$DIR/lpm_lock_mqtt.py" "$STAGE/lpm_lock_mqtt.py"
"$PY" -B "$STAGE/patch_park_departure_fallback.py" --stage "$STAGE"
"$PY" -B -m py_compile "$STAGE/lpm_departure.py" \
  "$STAGE/lpm_departure_receipt.py" "$STAGE/lpm_lock_mqtt.py"

echo "=== OFFLINE REGRESYON TESTLERI ==="
PYTHONPATH="$STAGE:$DIR" "$PY" -B -m unittest discover \
    -s "$STAGE" -p 'test_park_departure_fallback.py' -v

echo "=== CANLI SERVISLERE DOKUNMADAN MODUL ENTEGRASYON TESTI ==="
PYTHONPATH="$STAGE:$DIR" "$PY" -B - <<'PY'
from lpm_departure import OUTSIDE_MIN_M, SQL
from lpm_departure_receipt import departure_ack_for_drive, record_departure_ack
from location import read_home
assert OUTSIDE_MIN_M == 250
assert "d.end_date IS NULL" in SQL
read_home()
assert not departure_ack_for_drive(2**31-1, __import__("datetime").datetime.now(__import__("datetime").timezone.utc))
print("GECERLI: bilesenler birlikte import edildi; park fallback varsayilan aktif")
PY

if [[ "$(sha256sum "$DIR/lpm_departure.py" | cut -d' ' -f1)" != "$DEPARTURE_SHA" ||
      "$(sha256sum "$DIR/lpm_lock_mqtt.py" | cut -d' ' -f1)" != "$PARK_SHA" ]]; then
  echo "HATA: kaynaklar test sirasinda degisti." >&2
  exit 3
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BASE/backups/park-fallback-before-$STAMP"
mkdir -p "$BACKUP"
cp -p "$DIR/lpm_departure.py" "$BACKUP/lpm_departure.py"
cp -p "$DIR/lpm_lock_mqtt.py" "$BACKUP/lpm_lock_mqtt.py"
systemctl show "$PARK" -p ExecStart --value --no-pager > "$BACKUP/park-execstart.txt"
systemctl show "$DEPARTURE" -p ExecStart --value --no-pager > "$BACKUP/departure-execstart.txt"

echo "=== PARK VE CIKIS SERVISLERINI KISA SURELIGINE GUNCELLE ==="
MUTATED=1
sudo systemctl stop "$DEPARTURE" "$PARK"
if [[ "$(sha256sum "$DIR/lpm_departure.py" | cut -d' ' -f1)" != "$DEPARTURE_SHA" ||
      "$(sha256sum "$DIR/lpm_lock_mqtt.py" | cut -d' ' -f1)" != "$PARK_SHA" ]]; then
  echo "HATA: servis durdurma sonrasinda kaynaklar degisti." >&2
  exit 3
fi
install -m 0644 "$STAGE/lpm_departure.py" "$DIR/.lpm_departure.py.pending"
install -m 0644 "$STAGE/lpm_lock_mqtt.py" "$DIR/.lpm_lock_mqtt.py.pending"
install -m 0644 "$STAGE/lpm_departure_receipt.py" "$DIR/.lpm_departure_receipt.py.pending"
mv -f "$DIR/.lpm_departure.py.pending" "$DIR/lpm_departure.py"
mv -f "$DIR/.lpm_lock_mqtt.py.pending" "$DIR/lpm_lock_mqtt.py"
mv -f "$DIR/.lpm_departure_receipt.py.pending" "$DIR/lpm_departure_receipt.py"
sudo systemctl start "$PARK"
sudo systemctl start "$DEPARTURE"
sleep 2
systemctl is-active --quiet "$PARK"
systemctl is-active --quiet "$DEPARTURE"
systemctl show "$PARK" -p ExecStart --value --no-pager | grep -q -- '--mode actuate'
systemctl show "$DEPARTURE" -p ExecStart --value --no-pager | grep -q -- '--mode actuate'
MUTATED=0

echo "BASARILI: park ON korunur; Away pil <25 ON korunur."
echo "Evden cikis OFF kabul edilmisse ayni surus icin Away park OFF atlanir."
echo "OFF komutu basarisizsa, yoksa veya receipt supheliyse PARK OFF devrede."
echo "Sentry ve 9.50 USD butce kapisi degismedi; Fleet GET / wake yok."
echo "Komutlar kapatilmadi, yalnizca gereksiz tekrar engellendi."
echo "Kurulum sirasinda Fleet komutu cagrilmadi."
echo "YEDEK: $BACKUP"
sudo journalctl -u "$PARK" -n 5 --no-pager -o cat
sudo journalctl -u "$DEPARTURE" -n 5 --no-pager -o cat
