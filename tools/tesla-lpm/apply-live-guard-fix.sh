#!/usr/bin/env bash
# Safe, pinned live-block freshness patch for an already-installed Tesla LPM v3.
# Existing mode, authorization, car cursor and all secrets remain unchanged.
# Does not contact Tesla or send commands; only reads public GitHub raw files.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat
export PAGER=cat

DIR="$HOME/tesla-lpm/setup"
PY="$HOME/tesla-lpm/venv/bin/python"
UNIT="tesla-lpm-park-watch.service"
REV="0cc4b496c7ec1584d7064690b4a671f181e69df2"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
STAGE="$(mktemp -d "$HOME/tesla-lpm/.live-guard-stage.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

if [[ ! -x "$PY" || ! -f "$DIR/live_guard.py" || ! -f "$DIR/lpm_daemon.py" ]]; then
  echo 'HATA: Tesla LPM v3 mevcut degil; dosyalar degistirilmedi.' >&2
  exit 2
fi
for file in live_guard.py test_live_guard.py; do
  curl -fLsS --retry 2 --max-time 30 "$BASE/$file" -o "$STAGE/$file"
done

echo '=== CANLI GUVENLIK TESTLERI (TESLA API YOK) ==='
PYTHONPATH="$STAGE:$DIR" "$PY" -m py_compile "$STAGE/live_guard.py" "$STAGE/test_live_guard.py"
PYTHONPATH="$STAGE:$DIR" "$PY" -m unittest discover -s "$STAGE" -p test_live_guard.py

BACKUP="$DIR/live_guard.py.before-$(date -u +%Y%m%dT%H%M%SZ)"
cp -p "$DIR/live_guard.py" "$BACKUP"
install -m 0644 "$STAGE/live_guard.py" "$DIR/.live_guard.py.pending"
mv -f "$DIR/.live_guard.py.pending" "$DIR/live_guard.py"
install -m 0644 "$STAGE/test_live_guard.py" "$DIR/test_live_guard.py"

echo '=== MEVCUT SERVIS MODUNU KORUYARAK YENIDEN BASLAT ==='
if ! sudo systemctl restart "$UNIT" || ! systemctl is-active --quiet "$UNIT"; then
  cp -p "$BACKUP" "$DIR/live_guard.py"
  sudo systemctl restart "$UNIT" || true
  echo 'HATA: yeni guard calismadi; kod geri alindi.' >&2
  exit 1
fi

echo '=== SERVIS ==='
systemctl is-active "$UNIT"
sudo journalctl -u "$UNIT" -n 8 --no-pager -o cat
echo "YEDEK: $BACKUP"
echo 'TAMAMLANDI: 150s park beklemesiyle uyumlu 180s canli blok araligi.'
echo 'Eksik/eskimis bloklar artik AYRI loglanacak. Gonderilmis komut yok.'
echo 'Mevcut drive cursor ve LIVE/OBSERVE modu degismedi.'
