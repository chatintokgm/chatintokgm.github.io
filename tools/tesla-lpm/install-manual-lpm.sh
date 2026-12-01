#!/usr/bin/env bash
# One-shot Home LPM proof installer. No vehicle requests during installation.
# Tests 1) manual command, 2) live Fleet safety guard, 3) existing transport
# before touching local files. Does not restart or change any service.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat
export PAGER=cat

ROOT="$HOME/tesla-lpm"
DIR="$ROOT/setup"
PY="$ROOT/venv/bin/python"
REV="42eb0a55643b8767f03f85ea03efc451e39933ec"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
STAGE="$(mktemp -d "$ROOT/.manual-stage.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

if [[ ! -x "$PY" || ! -f "$DIR/event_controller.py" || ! -f "$DIR/command_transport.py" ]]; then
  echo 'HATA: V3 kurulumu eksik; manuel deneme dosyalari yuklenmedi.' >&2
  exit 2
fi
echo '=== PINLENMIS DOSYALAR ==='
for name in manual_lpm.py test_manual_lpm.py live_guard.py test_live_guard.py; do
  curl -fLsS --retry 2 --max-time 30 "$BASE/$name" -o "$STAGE/$name"
done

echo '=== YEREL EMNIYET TESTLERI: TESLA API/KOMUT YOK ==='
PYTHONPATH="$STAGE:$DIR" "$PY" -m py_compile "$STAGE/manual_lpm.py" "$STAGE/live_guard.py"
PYTHONPATH="$STAGE:$DIR" "$PY" -m unittest discover -s "$STAGE" -p test_manual_lpm.py
PYTHONPATH="$STAGE:$DIR" "$PY" -m unittest discover -s "$STAGE" -p test_live_guard.py
"$PY" -m unittest discover -s "$DIR" -p test_command_transport.py

BACKUP="$ROOT/backups/manual-lpm-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP"
for name in manual_lpm.py live_guard.py test_manual_lpm.py test_live_guard.py; do
  if [[ -f "$DIR/$name" ]]; then cp -p "$DIR/$name" "$BACKUP/$name"; fi
  install -m 0644 "$STAGE/$name" "$DIR/.$name.pending"
  mv -f "$DIR/.$name.pending" "$DIR/$name"
done

echo '=== MANUEL HOME KANITI (UCRETSIZ, ARACA KOMUT GONDERMEZ) ==='
"$PY" -B "$DIR/manual_lpm.py"

echo "GUVENLI MANUEL DENEME HAZIR. Yedek: $BACKUP"
echo 'Sonraki tek gercek deneme komutu:'
echo "$PY -B -u $DIR/manual_lpm.py --execute"
echo 'Arac canli verisi guvenli degilse LPM komutu ENGELLENECEK.'
