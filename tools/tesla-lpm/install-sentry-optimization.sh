#!/usr/bin/env bash
# Sentry-aware LPM v3 update. Does not change the live/observe mode.
# Does not call Fleet API or the vehicle; safety logic, ledger and cursor remain.
set -Eeuo pipefail
umask 077
export PAGER=cat SYSTEMD_PAGER=cat

REPO="chatintokgm/chatintokgm.github.io"
OLD_REV="1f61df7e4cb52ce0d9e27502b319329018cc082a"
REV="${1:-}"
if [[ ! "$REV" =~ ^[0-9a-f]{40}$ ]]; then
  echo "KULLANIM: bash install-sentry-optimization.sh <40-character-Git-commit-SHA>" >&2
  exit 2
fi
OLD="https://raw.githubusercontent.com/$REPO/$OLD_REV/tools/tesla-lpm"
NEW="https://raw.githubusercontent.com/$REPO/$REV/tools/tesla-lpm"
BASE="$HOME/tesla-lpm"
DIR="$BASE/setup"
PY="$BASE/venv/bin/python"
SERVICE="tesla-lpm-park-watch.service"

if [[ ! -x "$PY" || ! -f "$DIR/lpm_daemon.py" ||
      ! -f "$DIR/event_controller.py" || ! -f "$DIR/live_guard.py" ]]; then
  echo "HATA: Mevcut Tesla LPM v3 bulunamadi. Hicbir sey degistirilmedi." >&2
  exit 2
fi
for cmd in curl git python3 systemctl; do
  command -v "$cmd" >/dev/null || { echo "HATA: $cmd eksik" >&2; exit 2; }
done
systemctl is-active --quiet "$SERVICE" || {
  echo "HATA: Mevcut LPM servisi aktif degil. Kurulum yapilmadi." >&2
  exit 2
}
if grep -q "def sentry_proves_lpm_off" "$DIR/event_controller.py" &&
   grep -q "allow_home_sentry: bool" "$DIR/live_guard.py"; then
  echo "ZATEN_KURULU: Sentry optimizasyonu dosyalarda mevcut; yeniden baslatilmadi."
  exit 0
fi

STAGE="$(mktemp -d "$BASE/.sentry-stage.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/old" "$STAGE/new" "$STAGE/work"
for file in event_controller.py live_guard.py; do
  curl -fLsS --retry 2 --max-time 30 "$OLD/$file" -o "$STAGE/old/$file"
  curl -fLsS --retry 2 --max-time 30 "$NEW/$file" -o "$STAGE/new/$file"
  cp -p "$DIR/$file" "$STAGE/work/$file"
done
for file in test_live_guard.py test_sentry_opt.py test_event_controller.py test_lpm_daemon.py; do
  curl -fLsS --retry 2 --max-time 30 "$NEW/$file" -o "$STAGE/work/$file"
done

# Create minimal Git-style patches from pinned baseline to the proposed
# branch and apply them to the ACTUAL server sources. This preserves any
# intervening local changes elsewhere, e.g. the location fix. If the edited
# functions have diverged, git apply fails without changing the live files.
python3 - "$STAGE" <<'PY'
from pathlib import Path
from difflib import unified_diff
import sys
stage = Path(sys.argv[1])
with (stage / "sentry.patch").open("w", encoding="utf-8") as out:
    for name in ("event_controller.py", "live_guard.py"):
        old = (stage / "old" / name).read_text(encoding="utf-8").splitlines(keepends=True)
        new = (stage / "new" / name).read_text(encoding="utf-8").splitlines(keepends=True)
        diff = list(unified_diff(old, new, fromfile="a/" + name,
                                 tofile="b/" + name, n=3))
        if not diff:
            raise SystemExit("HATA: " + name + " icin degisiklik bulunamadi")
        out.writelines(diff)
PY

echo "=== YEREL KODA YAMA UYUMLULUGU ==="
if ! (cd "$STAGE/work" && git apply --check "$STAGE/sentry.patch"); then
  echo "HATA: Yerel surum farkli. Canli kod korunarak cikildi; raporlayin." >&2
  exit 3
fi
(cd "$STAGE/work" && git apply "$STAGE/sentry.patch")
echo "=== CEVRIMDISI TESTLER ==="
PYTHONPATH="$STAGE/work:$DIR" "$PY" -m compileall -q "$STAGE/work"
PYTHONPATH="$STAGE/work:$DIR" "$PY" -m unittest discover \
  -s "$STAGE/work" -p 'test_*.py' -v

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BASE/backups/sentry-before-$STAMP"
mkdir -p "$BACKUP"
for file in event_controller.py live_guard.py; do
  cp -p "$DIR/$file" "$BACKUP/$file"
done
systemctl show "$SERVICE" -p ExecStart --value > "$BACKUP/service-execstart.txt"
for file in event_controller.py live_guard.py; do
  install -m 0644 "$STAGE/work/$file" "$DIR/.$file.pending"
  mv -f "$DIR/.$file.pending" "$DIR/$file"
done
install -m 0644 "$STAGE/work/test_sentry_opt.py" "$DIR/test_sentry_opt.py"
install -m 0644 "$STAGE/work/test_live_guard.py" "$DIR/test_live_guard.py"

echo "=== MEVCUT SERVIS MODUNU KORUYARAK YENIDEN BASLAT ==="
if ! sudo systemctl restart "$SERVICE" || ! (sleep 2; systemctl is-active --quiet "$SERVICE"); then
  for file in event_controller.py live_guard.py; do
    cp -p "$BACKUP/$file" "$DIR/$file"
  done
  sudo systemctl restart "$SERVICE" || true
  echo "HATA: Baslatma basarisiz, motor dosyalari geri alindi. Yedek: $BACKUP" >&2
  exit 1
fi

echo "BASARILI: Sentry Home ON istisnasi ve gereksiz Away OFF komut filtrelemesi kuruldu."
echo "Ek Tesla Fleet sorgusu: YOK. Park beklemesi: mevcut 150 saniye."
echo "Mod: DEGISTIRILMEDI; uygulamanin canli komutlari burada test edilmedi."
echo "YEDEK: $BACKUP"
sudo journalctl -u "$SERVICE" -n 7 --no-pager -o cat
