#!/usr/bin/env python3
"""Read-only TeslaMate DB recency check; never reads raw GPS, VIN, or secrets."""
import json
import subprocess
import sys

SQL = """
SELECT
  COALESCE((SELECT state::text FROM states WHERE car_id = 1
            ORDER BY start_date DESC LIMIT 1), 'unknown'),
  COALESCE((SELECT ROUND(EXTRACT(EPOCH FROM (NOW() - start_date)) / 60)::text
            FROM states WHERE car_id = 1 ORDER BY start_date DESC LIMIT 1), 'unknown'),
  COALESCE((SELECT ROUND(EXTRACT(EPOCH FROM (NOW() - date)) / 60)::text
            FROM positions WHERE car_id = 1 ORDER BY date DESC LIMIT 1), 'unknown');
"""

ALLOWED_STATES = {'online', 'offline', 'asleep', 'driving', 'charging',
                  'updating', 'unknown'}

def safe_minutes(value):
    try:
        result = int(value)
    except (ValueError, TypeError):
        return None
    return result if 0 <= result <= 10_000_000 else None


def decode(stdout):
    lines = stdout.strip().splitlines()
    if len(lines) != 1 or len(lines[0].split('|')) != 3:
        raise ValueError('Veritabani yaniti beklenen bicimde degil')
    state, state_m, pos_m = lines[0].split('|')
    state = state if state in ALLOWED_STATES else 'unknown'
    return {
        'db_son_arac_durumu': state,
        'db_durum_degisimi_dakika': safe_minutes(state_m),
        'db_son_pozisyon_dakika': safe_minutes(pos_m),
        'uyari': ('Son konum kaydi park halinde eski olabilir; '
                  'gercek zamanli arac verisi sayilmaz.'),
        'tesla_komutu': 'GONDERILMEDI',
    }


def main():
    try:
        p = subprocess.run([
            'docker', 'exec', 'teslamate-database-1',
            'psql', '-X', '-v', 'ON_ERROR_STOP=1',
            '-U', 'teslamate', '-d', 'teslamate',
            '-At', '-F', '|', '-c', SQL,
        ], text=True, capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        print('HATA: TeslaMate veritabanina ulasilamadi', file=sys.stderr)
        return 1
    if p.returncode:
        print('HATA: TeslaMate salt-okunur sorgu basarisiz (gizli ayrintilar gosterilmedi)',
              file=sys.stderr)
        return 1
    try:
        print(json.dumps(decode(p.stdout), ensure_ascii=False, indent=2))
    except ValueError as exc:
        print('HATA: ' + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
