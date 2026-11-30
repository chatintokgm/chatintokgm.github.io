#!/usr/bin/env bash
# Read-only TeslaMate DB safety diagnostics; does NOT start/restart services.
set -Eeuo pipefail
umask 077

DIR="$HOME/tesla-lpm/setup"
REV="648c632a339220d16be5eb7d8ded43ec5a90dc45"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
mkdir -p "$DIR"

for file in hybrid_safety.py test_hybrid_safety.py; do
  tmp="$DIR/.$file.pending"
  curl --fail --location --silent --show-error --retry 2 --max-time 30 \
      "$BASE/$file" --output "$tmp"
  mv -f "$tmp" "$DIR/$file"
done

python3 -m py_compile "$DIR/hybrid_safety.py" "$DIR/test_hybrid_safety.py"
PYTHONPATH="$DIR" python3 -m unittest discover -s "$DIR" -p 'test_hybrid_safety.py'

echo '=== TESLAMATE DB PARK KANITI (KOMUT YOK) ==='
PYTHONPATH="$DIR" python3 "$DIR/hybrid_safety.py" --car-id 1
