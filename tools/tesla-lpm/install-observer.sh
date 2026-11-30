#!/usr/bin/env bash
# Install only a READ-ONLY TeslaMate MQTT observation service.
# No Tesla OAuth token, private key, Fleet API call or vehicle command used.
set -Eeuo pipefail
umask 077

DIR="$HOME/tesla-lpm/setup"
PY="$HOME/tesla-lpm/venv/bin/python"
REV="3cd15ddc373fc14c11ed54fb24a5936d0c29e445"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
mkdir -p "$DIR"

for name in mqtt_probe.py test_mqtt_probe.py observer.py test_observer.py; do
  tmp="$DIR/.$name.pending"
  curl -fLsS --retry 2 --max-time 30 "$BASE/$name" -o "$tmp"
  mv -f "$tmp" "$DIR/$name"
done

if [[ ! -x "$PY" ]]; then
  printf '%s\n' 'HATA: Izole venv bulunamadi; once bootstrap-dry-run.sh calistirilmali.' >&2
  exit 2
fi

"$PY" -m py_compile "$DIR/mqtt_probe.py" "$DIR/test_mqtt_probe.py" "$DIR/observer.py" "$DIR/test_observer.py"
"$PY" -m unittest discover -s "$DIR" -p 'test_*.py'
echo "MQTT CONNACK BEKLEYEN GERCEK BAGLANTI ON TESTI:"
"$PY" "$DIR/observer.py" --report-seconds 10 --until-seconds 3

# Service is strictly observational: can never actuate LPM.
UNIT="/etc/systemd/system/tesla-lpm-observer.service"
sudo tee "$UNIT" >/dev/null <<'EOF'
[Unit]
Description=Tesla LPM MQTT passive observer (NO VEHICLE COMMANDS)
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
Type=simple
User=ubuntu
Group=ubuntu
WorkingDirectory=/home/ubuntu/tesla-lpm/setup
ExecStart=/home/ubuntu/tesla-lpm/venv/bin/python -B -u /home/ubuntu/tesla-lpm/setup/observer.py --report-seconds 30
Restart=on-failure
RestartSec=30
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectKernelTunables=true
ProtectKernelModules=true
LimitNOFILE=1024
Environment=PYTHONDONTWRITEBYTECODE=1

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable tesla-lpm-observer.service
sudo systemctl restart tesla-lpm-observer.service
sleep 2
sudo systemctl --no-pager --full status tesla-lpm-observer.service | head -n 14

echo 'DURUM: YALNIZCA MQTT SALT-OKUNUR GOZLEMCISI CALISIYOR.'
echo 'HICBIR TESLA KOMUTU GONDERILMEZ. GUNLUK: sudo journalctl -u tesla-lpm-observer.service -n 15 --no-pager'
