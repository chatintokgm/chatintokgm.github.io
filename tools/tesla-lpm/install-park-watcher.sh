#!/usr/bin/env bash
# Install an INDEPENDENT, PASSIVE TeslaMate MQTT->DB park event watcher.
# Never calls Tesla Fleet API, never wakes vehicle, never sends LPM commands.
set -Eeuo pipefail
umask 077

DIR="$HOME/tesla-lpm/setup"
PY="$HOME/tesla-lpm/venv/bin/python"
REV="6c3666a5e7cb7c2562b89890592f62d8cdc36c5b"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"

if [[ ! -x "$PY" ]]; then
  echo 'HATA: Tesla LPM izole Python ortami bulunamadi; kurulum durduruldu.' >&2
  exit 2
fi
for dep in event_controller.py location.py mqtt_probe.py park_event.py hybrid_safety.py; do
  if [[ ! -f "$DIR/$dep" ]]; then
    echo "HATA: $dep yok; once mevcut Tesla LPM preflight kurulmali." >&2
    exit 2
  fi
done
mkdir -p "$DIR"
for name in park_plan.py park_watcher.py test_park_watcher.py; do
  tmp="$DIR/.$name.pending"
  curl -fLsS --retry 2 --max-time 30 "$BASE/$name" -o "$tmp"
  mv -f "$tmp" "$DIR/$name"
done

"$PY" -m compileall -q "$DIR"
echo '== WATCHER + PARK CONTROLLER OFFLINE TESTS: NO TESLA API =='
"$PY" -m unittest discover -s "$DIR" -p 'test_park_watcher.py'
"$PY" -m unittest discover -s "$DIR" -p 'test_event_controller.py'

UNIT="/etc/systemd/system/tesla-lpm-park-watch.service"
sudo tee "$UNIT" >/dev/null <<'EOF'
[Unit]
Description=Tesla LPM passive MQTT park watcher (NO VEHICLE COMMANDS)
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
Type=simple
User=ubuntu
Group=ubuntu
WorkingDirectory=/home/ubuntu/tesla-lpm/setup
ExecStart=/home/ubuntu/tesla-lpm/venv/bin/python -B -u /home/ubuntu/tesla-lpm/setup/park_watcher.py --car-id 1 --settle-seconds 150
Restart=on-failure
RestartSec=30
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectKernelTunables=true
ProtectKernelModules=true
Environment=PYTHONDONTWRITEBYTECODE=1

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now tesla-lpm-park-watch.service
sudo systemctl --no-pager --full status tesla-lpm-park-watch.service | head -n 15 || true

echo 'PARK GOZLEMCISI: sadece yerel MQTT ve TeslaMate DB.'
echo 'TESLA API: HAYIR. WAKE: HAYIR. LPM KOMUTLARI: HAYIR.'
echo 'Mevcut tesla-lpm-observer.service DEGISTIRILMEDI.'
echo 'SONRAKI PARK LOGU: sudo journalctl -u tesla-lpm-park-watch.service -n 20 --no-pager'
