#!/usr/bin/env bash
# Explicit manual Tesla LPM v3 activation/disabling.
# NEVER invoked by the observe-mode installer.
set -Eeuo pipefail
umask 077
export SYSTEMD_PAGER=cat
export PAGER=cat

SERVICE="tesla-lpm-park-watch.service"
DIR="$HOME/tesla-lpm/setup"
PY="$HOME/tesla-lpm/venv/bin/python"
OVERRIDE_DIR="/etc/systemd/system/$SERVICE.d"
GATE="$HOME/.config/tesla-lpm/execute-enabled"
COMMAND_IMAGE="tesla/vehicle-command:latest"

usage() {
    echo 'Usage: bash manage-v3.sh status|enable|disable'
    exit 2
}
[[ $# == 1 ]] || usage

case "$1" in
  status)
    echo '=== MOD ==='
    systemctl show --no-pager "$SERVICE" -p ExecStart --value | cut -c 1-300
    systemctl is-active "$SERVICE"
    "$PY" "$DIR/v3_preflight.py" --car-id 1
    ;;
  disable)
    # Remove authorization first, then ensure argv is observe-only.
    rm -f "$GATE"
    sudo rm -f "$OVERRIDE_DIR/30-v3-actuate.conf"
    sudo systemctl daemon-reload
    sudo systemctl restart "$SERVICE"
    echo 'KOMUT DEVRE DISI: v3 OBSERVE modu.'
    ;;
  enable)
    [[ -x "$PY" && -f "$DIR/lpm_daemon.py" ]] || {
      echo 'HATA: v3 once kurulmalidir.' >&2; exit 2;
    }
    [[ "$(systemctl is-active "$SERVICE")" == active ]] || {
      echo 'HATA: v3 servisi aktif degil.' >&2; exit 2;
    }
    # Verify all local prerequisites without calling Tesla.
    "$PY" "$DIR/v3_preflight.py" --car-id 1 --require-ready
    if ! docker run --rm --pull=never --read-only --network=none          --entrypoint=tesla-control "$COMMAND_IMAGE" help low-power-mode >/dev/null; then
      echo 'HATA: Tesla CLI imaji low-power-mode komutunu desteklemiyor.' >&2
      exit 2
    fi
    echo
    echo 'DIKKAT: Gercek TESLA FLEET API cagrilari ucretli olabilir.'
    echo 'Yerel 9.50 USD korumasi Tesla hesabinin FATURA UST SINIRI DEGILDIR.'
    echo 'Uygulamaya ayrica limit tanimlanmasi Tesla Developer panelinden yapilir.'
    echo 'LPM acilmasi arac ozelliklerini etkileyebilir.'
    printf 'Acik onay icin ASAGIDAKINI aynen yaz: EVET TESLA API UCRETI VE LPM KOMUTU\n> '
    IFS= read -r confirmation
    if [[ "$confirmation" != 'EVET TESLA API UCRETI VE LPM KOMUTU' ]]; then
      echo 'IPTAL: gercek komutlar kapali.'
      exit 1
    fi
    mkdir -p "$(dirname "$GATE")"
    [[ ! -L "$GATE" ]] || { echo 'HATA: izin dosyasi sembolik baglanti'; exit 2; }
    printf 'I_ACCEPT_POTENTIAL_TESLA_BILLING_AND_LPM_ACTUATION\n' > "$GATE"
    chmod 600 "$GATE"
    sudo mkdir -p "$OVERRIDE_DIR"
    sudo tee "$OVERRIDE_DIR/30-v3-actuate.conf" >/dev/null <<'UNIT'
[Service]
ExecStart=
ExecStart=/home/ubuntu/tesla-lpm/venv/bin/python -B -u /home/ubuntu/tesla-lpm/setup/lpm_daemon.py --car-id 1 --mode actuate --poll-seconds 30 --settle-seconds 150
UNIT
    sudo systemctl daemon-reload
    if ! sudo systemctl restart "$SERVICE"; then
      rm -f "$GATE"
      sudo rm -f "$OVERRIDE_DIR/30-v3-actuate.conf"
      sudo systemctl daemon-reload
      sudo systemctl restart "$SERVICE" || true
      echo 'HATA: Aktiflestirme basarisiz; gozlem moduna geri donuldu.' >&2
      exit 1
    fi
    echo 'GERCEK KOMUT MODU ACIK: Sadece sonraki guvenli park olaylarinda.'
    echo 'Kapatmak icin: bash ~/tesla-lpm/manage-v3.sh disable'
    ;;
  *)
    usage
    ;;
esac
