"""Pure, read-only TeslaMate park plan shared by CLI and MQTT watcher.

No Fleet API, OAuth, command transport, budget or background operations.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from hybrid_safety import Evidence as DbEvidence
from location import Home, classify_home
from park_event import Evidence as ParkEvidence, assess


@dataclass(frozen=True)
class ParkPlan:
    event_id: str | None
    place: str | None
    reason: str


def plan_park(park: ParkEvidence, pos: DbEvidence,
              home: Home, *, now: datetime, car_id: int = 1) -> ParkPlan:
    if now.tzinfo is None:
        return ParkPlan(None, None, 'Saat dilimi eksik')
    if now.astimezone(ZoneInfo('Europe/Istanbul')).month in (7, 8):
        return ParkPlan(None, None, 'Temmuz-Agustos otomasyonu kapali')
    report = assess(park)
    if report['park_olayi'] == 'DOGRULANMADI':
        return ParkPlan(None, None, report['neden'])
    if park.state_age_s is None or park.state_age_s < 120:
        return ParkPlan(None, None, 'Arac durum istikrari 2 dakikadan az')
    if pos.state != 'online' or pos.active_drive is not False:
        return ParkPlan(None, None, 'Anlik DB online veya park kaniti yok')
    if (pos.drive_id is not None and park.latest_position_drive_id is not None
            and pos.drive_id != park.latest_position_drive_id):
        return ParkPlan(None, None, 'Iki veritabani okumasi arasinda park kaydi degisti')
    if pos.position_age_s is None or pos.position_age_s > 1200:
        return ParkPlan(None, None, 'Guncel park konumu bulunamadi')
    if pos.speed != 0:
        return ParkPlan(None, None, 'Son hiz sifir degil veya bilinmiyor')
    if pos.latitude is None or pos.longitude is None:
        return ParkPlan(None, None, 'DB konum eksik')
    place = classify_home(home, pos.latitude, pos.longitude)
    if place not in ('Home', 'Away'):
        return ParkPlan(None, None, 'Ev konum siniri belirsiz')
    if park.last_drive_id is None:
        return ParkPlan(None, None, 'Surus ID eksik')
    return ParkPlan(f'teslamate-car-{car_id}-drive-{park.last_drive_id}',
                    place,
                    'Son tamamlanan surus dogrulandi; Fleet canli guvenligi ayri kontrol edilmeli')
