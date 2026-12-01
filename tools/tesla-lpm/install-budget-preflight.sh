#!/usr/bin/env bash
# Tesla LPM budget v2 staged check - NEVER issues a Fleet API request or command.
set -Eeuo pipefail
umask 077

DIR="$HOME/tesla-lpm/setup"
REV="7d39af7ac68f7b52c8824db22267fafb27ca139a"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
mkdir -p "$DIR"

for f in api_budget.py test_api_budget.py budget_status.py test_budget_status.py \
         live_guard.py test_live_guard.py command_transport.py test_command_transport.py \
         park_event.py test_park_event.py hybrid_safety.py test_hybrid_safety.py \
         event_controller.py test_event_controller.py \
         drive_diagnosis.py test_drive_diagnosis.py; do
  tmp="$DIR/.$f.pending"
  curl -fLsS --retry 2 --max-time 30 "$BASE/$f" -o "$tmp"
  mv -f "$tmp" "$DIR/$f"
done

python3 -m compileall -q "$DIR"
echo "== FULL OFFLINE TEST SUITE (NO TESLA NETWORK ACCESS) =="
python3 -m unittest discover -s "$DIR" -p 'test_*.py'
echo "== USER FORECAST (7 PARKS, 4 TARGET CHANGES, 1 DATA CHECK PER PARK) =="
python3 "$DIR/budget_status.py" --days 30 --parking-per-day 7 --commands-per-day 4

echo "== SINGLE READ-ONLY PARK EVENT PLAN (NO TESLA API) =="
python3 "$DIR/event_controller.py"

echo "== UNFINISHED DRIVE DIAGNOSTIC (NO TESLA API) =="
python3 "$DIR/park_event.py"
echo "== DRIVE DB DIAGNOSIS (NO GPS, VIN, TESLA API) =="
python3 "$DIR/drive_diagnosis.py"

echo 'BUDGET: monthly Tesla credit $10; local app estimated stop $9.50.'
echo "NO WAKE, NO TESLA API REQUEST, NO VEHICLE COMMAND."
echo "Existing tesla-lpm-observer.service remains unchanged."
