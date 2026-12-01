#!/usr/bin/env bash
# Full Tesla LPM v3 observe-mode deployment.
# Fetches a pinned GitHub revision, tests in isolation, backs up existing code,
# then switches ONLY the existing park watcher to v3. No Tesla API/vehicle calls.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat
export PAGER=cat

BASE_DIR="$HOME/tesla-lpm"
DIR="$BASE_DIR/setup"
PY="$BASE_DIR/venv/bin/python"
SERVICE="tesla-lpm-park-watch.service"
REV="078902c424727c08477efa1e5458fd5a8f1fd742"
BASE="https://raw.githubusercontent.com/chatintokgm/chatintokgm.github.io/$REV/tools/tesla-lpm"
STAGE="$(mktemp -d "$BASE_DIR/.v3-stage.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

if [[ ! -x "$PY" || ! -f "$DIR/setup.py" ]]; then
    echo 'HATA: Mevcut Tesla LPM Python venv ve setup.py bulunmuyor.' >&2
    exit 2
fi
if ! systemctl cat "$SERVICE" >/dev/null 2>&1; then
    echo 'HATA: Var olan park watcher servisi bulunmuyor; baska servis degistirilmeyecek.' >&2
    exit 2
fi

MODULES=(
    api_budget.py command_transport.py drive_watch.py event_controller.py
    hybrid_safety.py live_guard.py location.py mqtt_probe.py park_event.py
    park_plan.py park_watcher.py setup.py lpm_daemon.py v3_preflight.py
)
TESTS=(
    test_api_budget.py test_command_transport.py test_drive_watch.py
    test_event_controller.py test_live_guard.py test_park_watcher.py
    test_lpm_daemon.py test_v3_preflight.py
)

echo '=== PİNLENMİŞ KODU İNDİR ==='
for f in "${MODULES[@]}" "${TESTS[@]}" manage-v3.sh; do
    curl -fLsS --retry 2 --max-time 30 "$BASE/$f" -o "$STAGE/$f"
done
bash -n "$STAGE/manage-v3.sh"

echo '=== YALNIZCA YEREL TESTLER ==='
"$PY" -m compileall -q "$STAGE"
PYTHONPATH="$STAGE" "$PY" -m unittest discover -s "$STAGE" -p 'test_*.py'

echo '=== TESLAMATE VERITABANINI SADECE OKU ==='
PYTHONPATH="$STAGE" "$PY" "$STAGE/drive_watch.py" --check-db --car-id 1

echo '=== YAPILANDIRMA KONTROLU (TESLA API YOK) ==='
PYTHONPATH="$STAGE" "$PY" "$STAGE/v3_preflight.py" --car-id 1

# Deploy only after all offline checks complete. Existing private credentials
# remain under ~/.config/tesla-lpm, which is never replaced.
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BASE_DIR/backups/v3-before-$STAMP"
mkdir -p "$BACKUP" "$DIR"
for f in "${MODULES[@]}"; do
    if [[ -f "$DIR/$f" ]]; then
        cp -p "$DIR/$f" "$BACKUP/$f"
    fi
done
printf '%s\n' "$REV" > "$BACKUP/source-revision.txt"
for f in "${MODULES[@]}"; do
    install -m 0644 "$STAGE/$f" "$DIR/.$f.v3"
    mv -f "$DIR/.$f.v3" "$DIR/$f"
done
for f in "${TESTS[@]}"; do
    install -m 0644 "$STAGE/$f" "$DIR/.$f.v3"
    mv -f "$DIR/.$f.v3" "$DIR/$f"
done
install -m 0700 "$STAGE/manage-v3.sh" "$BASE_DIR/manage-v3.sh"

echo '=== RESMI TESLA CLI KURULUMU (ARACA BAGLANMAZ) ==='
if ! docker image inspect 'tesla/vehicle-command:latest' >/dev/null 2>&1; then
    if ! docker pull 'tesla/vehicle-command:latest'; then
        echo 'UYARI: Resmi Tesla CLI Docker goruntusu indirilemedi. Gozlem modu devam eder.' >&2
    fi
fi
if docker image inspect 'tesla/vehicle-command:latest' >/dev/null 2>&1; then
    if docker run --rm --pull=never --network=none --read-only \
      --entrypoint tesla-control 'tesla/vehicle-command:latest' help low-power-mode >/dev/null 2>&1; then
        echo 'TESLA CLI: ARM64 yerel goruntu low-power-mode komutunu destekliyor.'
    else
        echo 'UYARI: Tesla CLI gorsel/komut uyumu onaylanamadi; gercek komut modu ENGELLENECEK.' >&2
    fi
fi

# 20-v3.conf supersedes the prior 10-drive-completion.conf.
# It is observe-only and cannot invoke event_controller.execute_once.
OVERRIDE_DIR="/etc/systemd/system/$SERVICE.d"
sudo mkdir -p "$OVERRIDE_DIR"
sudo tee "$OVERRIDE_DIR/20-v3.conf" >/dev/null <<'UNIT'
[Service]
ExecStart=
ExecStart=/home/ubuntu/tesla-lpm/venv/bin/python -B -u /home/ubuntu/tesla-lpm/setup/lpm_daemon.py --car-id 1 --mode observe --poll-seconds 30 --settle-seconds 150
UNIT

# Remove a stale prior v3 actuation override, if any, to force a new consent.
sudo rm -f "$OVERRIDE_DIR/30-v3-actuate.conf"
# A preexisting private command gate would allow manual execute_once.
# Keep it untouched rather than mutate user-owned credentials; service
# remains observe-only via explicit argv regardless.
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE" >/dev/null
sudo systemctl restart "$SERVICE"
sleep 2
if ! systemctl is-active --quiet "$SERVICE"; then
    echo 'HATA: v3 servisi baslatilamadi; yedek klasoru: ' "$BACKUP" >&2
    exit 1
fi

echo '=== V3 SERVIS ==='
systemctl is-active "$SERVICE"
sudo journalctl -u "$SERVICE" -n 12 --no-pager -o cat
echo "=== Yedek: $BACKUP"
echo 'BASARILI: v3 observe modu; Fleet API yok; wake yok; komut gonderimi yok.'
echo 'Gercek komutlar icin ayri, manuel, katmanli onay zorunludur.'
