#!/usr/bin/env bash
# Safely merge the Sentry optimization into the *actual* Oracle LPM v3 code.
# Semantic/AST preflight replaces brittle git apply hunks. No Tesla API calls.
set -Eeuo pipefail
umask 077
export PAGER=cat SYSTEMD_PAGER=cat

if [[ "$#" -ne 1 ]]; then
  echo "KULLANIM: bash install-sentry-optimization-v2.sh <40-hex-commit>" >&2
  exit 2
fi
REV="$1"
if [[ ! "$REV" =~ ^[a-f0-9]{40}$ ]]; then
  echo "HATA: Surum 40 karakter SHA olmali" >&2
  exit 2
fi
REPO="chatintokgm/chatintokgm.github.io"
BASE_URL="https://raw.githubusercontent.com/$REPO/$REV/tools/tesla-lpm"
ROOT="$HOME/tesla-lpm"
DIR="$ROOT/setup"
PY="$ROOT/venv/bin/python"
SERVICE="tesla-lpm-park-watch.service"

for binary in curl python3 systemctl sudo; do
  command -v "$binary" >/dev/null || {
    echo "HATA: $binary bulunamadi. Canli kod degismedi." >&2
    exit 2
  }
done
if [[ ! -x "$PY" || ! -f "$DIR/live_guard.py" ||
      ! -f "$DIR/event_controller.py" || ! -f "$DIR/lpm_daemon.py" ]]; then
  echo "HATA: Tesla LPM v3 kaynaklari bulunamadi. Canli kod degismedi." >&2
  exit 2
fi
if ! systemctl is-active --quiet "$SERVICE"; then
  echo "HATA: Mevcut LPM servisi aktif degil. Canli kod degismedi." >&2
  exit 2
fi

if grep -q 'def sentry_proves_lpm_off(' "$DIR/event_controller.py" &&
   grep -q 'allow_home_sentry: bool = False' "$DIR/live_guard.py"; then
  echo "ZATEN_KURULU: Sentry ON/OFF optimizasyonu mevcut; hicbir sey degistirilmedi."
  exit 0
fi
if grep -q 'def sentry_proves_lpm_off(' "$DIR/event_controller.py" ||
   grep -q 'allow_home_sentry: bool = False' "$DIR/live_guard.py"; then
  echo "HATA: Kismi veya farkli bir kurulum mevcut; ustune yazilmadi." >&2
  exit 3
fi

STAGE="$(mktemp -d "$ROOT/.sentry-v2-stage.XXXXXXXX")"
BACKUP=""
STOPPED=0

cleanup() {
  rm -rf "$STAGE"
}
rollback() {
  local code="$1"
  trap - ERR
  if [[ "$STOPPED" == "1" && -n "$BACKUP" ]]; then
    echo "HATA: Kurulum kesildi; orijinal dosyalar geri yukleniyor." >&2
    for file in event_controller.py live_guard.py; do
      if [[ -f "$BACKUP/$file" ]]; then
        cp -p "$BACKUP/$file" "$DIR/$file" || true
      fi
    done
    sudo systemctl start "$SERVICE" || true
  fi
  echo "Kurulum tamamlanamadi. Yedek: $BACKUP" >&2
  exit "$code"
}
trap cleanup EXIT
trap 'rollback $?' ERR

mkdir -p "$STAGE/work"
for file in event_controller.py live_guard.py; do
  cp -p "$DIR/$file" "$STAGE/work/$file"
done

echo "=== KAYNAK KOD / TESTLERI AL ==="
for file in \
  sentry_semantic_patch.py test_sentry_semantic_patch.py \
  test_live_guard.py test_sentry_opt.py \
  test_event_controller.py test_lpm_daemon.py; do
  curl -fLsS --retry 2 --max-time 35 \
    "$BASE_URL/$file" -o "$STAGE/work/$file"
done

echo "=== CANLI SISTEM DOSYALARINA DOKUNMADAN SEMANTIK YAMA ==="
"$PY" "$STAGE/work/sentry_semantic_patch.py" --stage "$STAGE/work"

echo "=== BIRIM / GERIYE DONUK UYUMLULUK TESTLERI ==="
PYTHONPATH="$STAGE/work:$DIR" "$PY" -m compileall -q "$STAGE/work"
PYTHONPATH="$STAGE/work:$DIR" "$PY" -m unittest discover \
  -s "$STAGE/work" -p 'test_*.py' -v

# Preserve the currently active systemd mode and executable, including
# actuator approval, budget, state cursor and secrets. No unit edits.
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$ROOT/backups/sentry-v2-before-$STAMP"
mkdir -p "$BACKUP"
for file in event_controller.py live_guard.py; do
  cp -p "$DIR/$file" "$BACKUP/$file"
done
systemctl show "$SERVICE" -p ExecStart --value > "$BACKUP/service-execstart.txt"

# Stop before swapping modules to avoid importing a mixed version mid-event.
echo "=== SERVISI KISA SURELIGINE DURDUR / DOSYALARI YUKLE ==="
STOPPED=1
sudo systemctl stop "$SERVICE"
for file in event_controller.py live_guard.py; do
  install -m 0644 "$STAGE/work/$file" "$DIR/.$file.sentry-v2-pending"
  mv -f "$DIR/.$file.sentry-v2-pending" "$DIR/$file"
done

echo "=== AYNI SERVIS MODUNU YENIDEN BASLAT ==="
sudo systemctl start "$SERVICE"
sleep 2
systemctl is-active --quiet "$SERVICE"
STOPPED=0

echo "BASARILI: Sentry optimizasyonu mevcut yerel LPM koduna eklendi."
echo "Yeni API veri sorgusu: YOK. Komut guvenlik kontrolu: KORUNDU."
echo "Systemd calisma modu ve park cursor: DEGISTIRILMEDI."
echo "YEDEK: $BACKUP"
sudo journalctl -u "$SERVICE" -n 10 --no-pager -o cat
