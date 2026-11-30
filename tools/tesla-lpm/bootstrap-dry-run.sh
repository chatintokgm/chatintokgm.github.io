#!/usr/bin/env bash
# Tesla LPM read-only diagnostic installer. No vehicle API requests or commands.
set -Eeuo pipefail
umask 077
DIR="$HOME/tesla-lpm/setup"
VENV="$HOME/tesla-lpm/venv"
REPO="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io"
# Freeze all modules to one known commit so GitHub cache cannot mix versions.
REV="f4f5918fc9473ad249d9f08335ab7dc1fab55f43"

mkdir -p "$DIR"
for file in rules.py location.py mqtt_probe.py budget.py dry_run.py \
            test_rules.py test_location.py test_mqtt_probe.py \
            test_budget.py test_dry_run.py; do
    tmp="$DIR/.$file.download"
    curl --fail --location --silent --show-error --retry 2 --max-time 30 \
        "$REPO/$REV/tools/tesla-lpm/$file" --output "$tmp"
    mv -f "$tmp" "$DIR/$file"
done
python3 -m venv "$VENV"
"$VENV/bin/python" -m pip install --disable-pip-version-check --quiet "paho-mqtt==2.1.0"
"$VENV/bin/python" -m compileall -q "$DIR"
"$VENV/bin/python" -m unittest discover -s "$DIR" -p 'test_*.py'
echo "SALT OKUNUR MQTT GOZLEM TESTI BASLIYOR (20 saniye)"
"$VENV/bin/python" "$DIR/dry_run.py" --seconds 20
