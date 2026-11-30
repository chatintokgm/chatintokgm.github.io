"""Read-only parser for existing TeslaMate notification script home coordinates.

Never executes bash. No coordinates are published or printed by its CLI.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
import re
import sys

DEFAULT_SCRIPT = Path.home() / 'teslamate' / 'sicaklik_bildirim.sh'
ASSIGN = re.compile(r'^\s*(?:export\s+)?(HOME_LAT|HOME_LNG|HOME_RADIUS_M)\s*=\s*(.*?)\s*$')
NUM = re.compile(r'^[-+]?(?:\d+(?:\.\d*)?|\.\d+)$')


class LocationConfigurationError(Exception):
    pass


@dataclass(frozen=True)
class Home:
    latitude: float
    longitude: float
    radius_m: float


def _numeric_literal(value: str) -> float:
    value = value.strip()
    if value.startswith(('"', "'")) and len(value) >= 2 and value[-1] == value[0]:
        value = value[1:-1]
    else:
        value = value.split('#', 1)[0].strip()
    if not NUM.fullmatch(value):
        raise LocationConfigurationError('Ev koordinatlarinda sayisal olmayan atama var; otomatik okunmuyor.')
    return float(value)


def read_home(script: Path = DEFAULT_SCRIPT) -> Home:
    if script.is_symlink() or not script.is_file():
        raise LocationConfigurationError('Bildirim betigi bulunamadi veya sembolik baglanti.')
    values: dict[str, float] = {}
    for line in script.read_text(encoding='utf-8').splitlines():
        match = ASSIGN.fullmatch(line)
        if not match:
            continue
        name, raw = match.groups()
        if name in values:
            raise LocationConfigurationError(f'{name} birden fazla tanimli; otomasyon durduruldu.')
        values[name] = _numeric_literal(raw)
    missing = {'HOME_LAT', 'HOME_LNG', 'HOME_RADIUS_M'} - values.keys()
    if missing:
        raise LocationConfigurationError(f'Ev konumu icin {", ".join(sorted(missing))} eksik.')
    lat, lng, radius = (values[key] for key in ('HOME_LAT', 'HOME_LNG', 'HOME_RADIUS_M'))
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise LocationConfigurationError('Koordinat araliklari gecersiz.')
    if not (25 <= radius <= 5000):
        raise LocationConfigurationError('Ev yaricapi beklenen aralikta degil (25-5000m).')
    return Home(lat, lng, radius)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a = sin(radians(lat2 - lat1) / 2)**2 + (
        cos(radians(lat1)) * cos(radians(lat2))
        * sin(radians(lon2 - lon1) / 2)**2
    )
    return 6371000.0 * 2 * asin(min(1.0, sqrt(a)))


def classify_home(home: Home, latitude: float, longitude: float) -> str | None:
    """Return Home, Away, or None near the boundary or for invalid data."""
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    d = distance_m(home.latitude, home.longitude, latitude, longitude)
    margin = min(40.0, home.radius_m * 0.2)
    if d < home.radius_m - margin:
        return 'Home'
    if d > home.radius_m + margin:
        return 'Away'
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description='Check home definition without disclosing coordinates')
    parser.add_argument('--script', type=Path, default=DEFAULT_SCRIPT)
    args = parser.parse_args()
    try:
        home = read_home(args.script)
        if classify_home(home, home.latitude, home.longitude) != 'Home':
            raise LocationConfigurationError('Ev merkezi guvenli sekilde ev olarak tanimlanamiyor.')
    except (LocationConfigurationError, UnicodeError, OSError) as exc:
        print(f'EV KONTROLU BASARISIZ: {exc}', file=sys.stderr)
        return 1
    print('EV KONTROLU BASARILI: HOME_LAT/HOME_LNG/HOME_RADIUS_M sayisal ve gecerli.')
    print('Koordinatlar gizlendi. Eski bildirim betigi CALISTIRILMADI, DEGISTIRILMEDI.')
    print('LPM KOMUTLARI: KAPALI (yalnizca konum tanimi kontrol edildi).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
