#!/usr/bin/env bash
# Explicit opt-in activation for tomorrow's fresh Home-departure live OFF test.
# No vehicle command, token refresh, DB write or wake during activation.
# Only the SEPARATE departure unit is changed; park watcher is untouched.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat PAGER=cat

if [[ "$#" -ne 1 || "$1" != "--enable-actuate" ]]; then
  echo "KULLANIM: bash arm-home-departure.sh --enable-actuate" >&2
  echo "Bu islem yeni evden cikis servisinin gelecekte gercek LPM OFF komutu gondermesine izin verir." >&2
  exit 2
fi

HOME_BASE="$HOME/tesla-lpm"
MODULE="$HOME_BASE/setup/lpm_departure.py"
PY="$HOME_BASE/venv/bin/python"
UNIT_NAME="tesla-lpm-home-departure.service"
UNIT="/etc/systemd/system/$UNIT_NAME"
PARK="tesla-lpm-park-watch.service"
KNOWN_GOOD_COMMIT="0b149bd6143c8f96d38c2ff82acb1efcb08b113e"
URL="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$KNOWN_GOOD_COMMIT/tools/tesla-lpm/lpm_departure.py"

for cmd in curl cmp sudo systemctl mktemp python3 docker; do
  command -v "$cmd" >/dev/null || { echo "HATA: komut eksik: $cmd" >&2; exit 2; }
done
if [[ ! -x "$PY" || ! -f "$MODULE" ]]; then
  echo "HATA: evden cikis modulu yuklu degil." >&2
  exit 3
fi
if ! systemctl is-active --quiet "$PARK" || ! systemctl is-active --quiet "$UNIT_NAME"; then
  echo "HATA: park ve evden cikis servisleri birlikte aktif degil." >&2
  exit 3
fi
if [[ "$(systemctl show "$UNIT_NAME" -p FragmentPath --value --no-pager)" != "$UNIT" ]]; then
  echo "HATA: farkli bir systemd birimi calisiyor." >&2
  exit 3
fi
if [[ -n "$(systemctl show "$UNIT_NAME" -p DropInPaths --value --no-pager)" ]]; then
  echo "HATA: beklenmeyen systemd override mevcut." >&2
  exit 3
fi

WORK="$(mktemp -d "$HOME_BASE/.departure-activation.XXXXXXXX")"
BACKUP=""
MUTATED=0
cleanup() { rm -rf "$WORK"; }
rollback() {
  local code="$1"
  trap - ERR INT TERM
  if [[ "$MUTATED" == 1 && -f "$BACKUP" ]]; then
    echo "HATA: onceki gozlem moduna geri donuluyor." >&2
    sudo install -m 0644 "$BACKUP" "$UNIT" || true
    sudo systemctl daemon-reload || true
    sudo systemctl restart "$UNIT_NAME" || true
  fi
  echo "Islem tamamlanamadi. Yedek: $BACKUP" >&2
  exit "$code"
}
trap cleanup EXIT
trap 'rollback $?' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM

echo "=== KURULU KODU SABITLENMIS GITHUB SURUMUYLE KARSILASTIR ==="
curl -fLsS --retry 2 --max-time 35 "$URL" -o "$WORK/lpm_departure.py"
if ! cmp -s "$WORK/lpm_departure.py" "$MODULE"; then
  echo "HATA: yerel evden cikis kodu test edilen surumden farkli; islem yapilmadi." >&2
  exit 3
fi
"$PY" -B -m py_compile "$MODULE"

echo "=== ON KOSULLAR / API BUTCE KAPISI (AG YOK) ==="
PYTHONPATH="$HOME_BASE/setup" "$PY" -B - <<'PY'
import os
import stat
from command_transport import GATE, PRIVATE_KEY, gate_enabled, IMAGE
from lpm_departure import OUTSIDE_MIN_M, SQL, qualified_departure
assert OUTSIDE_MIN_M == 250, "wrong departure geofence"
assert "d.end_date IS NULL" in SQL, "active drive required"
assert "battery_level" not in SQL, "departure must not depend on SoC"
assert gate_enabled(GATE), "paid LPM command gate is OFF"
assert PRIVATE_KEY.is_file() and not PRIVATE_KEY.is_symlink(), "private key missing"
st = PRIVATE_KEY.stat()
assert st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o600, "key permissions unsafe"
print("ON KOSULLAR OK: original park gate and 0600 key verified; no vehicle request")
PY
docker image inspect tesla/vehicle-command:latest >/dev/null

echo "=== SERVISIN GERCEKTEN GOZLEM MODUNDA OLDUGUNU DOGRULA ==="
sudo cat "$UNIT" > "$WORK/original-unit"
"$PY" -B - "$WORK/original-unit" "$WORK/actuate-unit" "$PY" "$HOME_BASE" <<'PY'
from pathlib import Path
import sys
source, destination, python, root = sys.argv[1:]
content = Path(source).read_text(encoding="utf-8")
old = f"ExecStart={python} -B -u {root}/setup/lpm_departure.py --car-id 1 --mode observe"
new = f"ExecStart={python} -B -u {root}/setup/lpm_departure.py --car-id 1 --mode actuate"
if content.count(old) != 1 or "--mode actuate" in content:
    raise ValueError("expected observe-only ExecStart not found exactly once")
if content.count("Description=Tesla LPM Home Departure OBSERVE") != 1:
    raise ValueError("expected observe-only description not found")
content = content.replace(old, new, 1)
content = content.replace("Description=Tesla LPM Home Departure OBSERVE (no vehicle commands)",
                          "Description=Tesla LPM Home Departure ACTUATE (one-shot budgeted OFF)", 1)
Path(destination).write_text(content, encoding="utf-8")
PY

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$HOME_BASE/backups/home-departure-observe-before-$STAMP.service"
mkdir -p "$HOME_BASE/backups"
sudo cp "$UNIT" "$BACKUP"
sudo chown "$(id -un)":"$(id -gn)" "$BACKUP"
chmod 0600 "$BACKUP"

echo "=== AYRI EVDEN CIKIS SERVISINI ETKINLESTIR ==="
MUTATED=1
sudo install -m 0644 "$WORK/actuate-unit" "$UNIT"
sudo systemctl daemon-reload
sudo systemctl restart "$UNIT_NAME"
sleep 2

systemctl is-active --quiet "$UNIT_NAME"
systemctl is-active --quiet "$PARK"
SYSTEMD_PAGER=cat systemctl show "$UNIT_NAME" -p ExecStart --value --no-pager \
  | grep -q -- '--mode actuate'
MUTATED=0

echo "BASARILI: yeni evden cikis servisi GERCEK KOMUT MODUNDA."
echo "Hedef: Evden 250m disari cikis, pil kosulu YOK; her suruste en fazla bir deneme."
echo "Kurulum sirasinda araca komut GONDERILMEDI."
echo "Sentry/surus/konum ve butce korumalari mevcut. Park servisi DEGISTIRILMEDI."
echo "Yedek: $BACKUP"
sudo journalctl -u "$UNIT_NAME" -n 8 --no-pager -o cat
