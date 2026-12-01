#!/usr/bin/env bash
# v2 local DB completion watcher upgrade; no Tesla API and no vehicle commands.
# Only the tesla-lpm-park-watch.service ExecStart is replaced via a drop-in.
set -Eeuo pipefail
umask 077

DIR="$HOME/tesla-lpm/setup"
PY="$HOME/tesla-lpm/venv/bin/python"
REV="2aa66da4d1d8cf218633c58c89445ec834148197"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
SERVICE="tesla-lpm-park-watch.service"

if [[ ! -x "$PY" || ! -f "$DIR/park_watcher.py" || ! -f "$DIR/park_plan.py" ]]; then
    echo 'HATA: Mevcut Tesla LPM v1 dosyalari veya sanal ortam eksik. Kurulum durduruldu.' >&2
    exit 2
fi
if ! systemctl cat "$SERVICE" >/dev/null 2>&1; then
    echo 'HATA: Pasif park servisi kurulmamış. Mevcut servis değiştirilmedi.' >&2
    exit 2
fi

for file in drive_watch.py test_drive_watch.py; do
    tmp="$DIR/.$file.pending"
    curl -fLsS --retry 2 --max-time 30 "$BASE/$file" -o "$tmp"
    mv -f "$tmp" "$DIR/$file"
done

echo '=== YEREL OFFLINE TESTLER ==='
"$PY" -m py_compile "$DIR/drive_watch.py" "$DIR/test_drive_watch.py"
"$PY" -m unittest discover -s "$DIR" -p 'test_drive_watch.py'
"$PY" -m unittest discover -s "$DIR" -p 'test_park_watcher.py'
"$PY" -m unittest discover -s "$DIR" -p 'test_event_controller.py'

echo '=== YALNIZCA YEREL POSTGRESQL SELECT DENEMESI ==='
"$PY" "$DIR/drive_watch.py" --check-db --car-id 1

# Preserve the original unit file. A single systemd drop-in safely overrides ExecStart.
OVERRIDE_DIR="/etc/systemd/system/$SERVICE.d"
sudo mkdir -p "$OVERRIDE_DIR"
sudo tee "$OVERRIDE_DIR/10-drive-completion.conf" >/dev/null <<'UNIT'
[Service]
ExecStart=
ExecStart=/home/ubuntu/tesla-lpm/venv/bin/python -B -u /home/ubuntu/tesla-lpm/setup/drive_watch.py --car-id 1 --poll-seconds 30 --settle-seconds 150
UNIT

sudo systemctl daemon-reload
sudo systemctl restart "$SERVICE"
if ! systemctl is-active --quiet "$SERVICE"; then
    echo 'HATA: Park izleyicisi baslatilamadi; systemd loglarini kontrol edin.' >&2
    exit 1
fi

echo '=== SON DURUM ==='
systemctl is-enabled "$SERVICE"
systemctl is-active "$SERVICE"
sudo journalctl -u "$SERVICE" -n 12 --no-pager -o cat

echo 'PARK KAYNAGI: TeslaMate tamamlanan surusler, yerel 30 saniyelik SELECT.'
echo 'TESLA API: HAYIR | WAKE: HAYIR | LPM KOMUTU: HAYIR.'
echo 'Eski observer ve diger TeslaMate servisleri degistirilmedi.'
