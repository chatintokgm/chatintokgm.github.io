"""Pure, side-effect-free safety policy for Tesla LPM automation.

Never imports Tesla or network modules; evaluate() cannot issue commands.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from zoneinfo import ZoneInfo

ISTANBUL = ZoneInfo('Europe/Istanbul')
BUDGET_USD = Decimal('9.50')
# Conservative *reserved* amount, not actual Tesla billing. Accounts for
# incidental session traffic. Billing must still be verified in Tesla Portal.
RESERVE_PER_ATTEMPT_USD = Decimal('0.10')

@dataclass(frozen=True)
class Snapshot:
    state: Optional[str]
    shift_state: Optional[str]
    speed: Optional[float]
    geofence: Optional[str]
    battery_level: Optional[int]
    sentry_mode: Optional[bool]
    is_climate_on: Optional[bool]
    is_preconditioning: Optional[bool]
    is_user_present: Optional[bool]
    climate_keeper_mode: Optional[str]
    doors_open: Optional[bool]
    last_live_at: Optional[datetime]
    stable_since: Optional[datetime]

@dataclass(frozen=True)
class Decision:
    target: Optional[str]
    reason: str


def billing_month_utc(now: datetime) -> str:
    if now.tzinfo is None:
        raise ValueError('timezone-aware time required')
    # Tesla says cycles begin on the first day, timezone unspecified.
    # UTC avoids prematurely resetting before the global calendar month.
    return now.astimezone(timezone.utc).strftime('%Y-%m')


def evaluate(snapshot: Snapshot, *, now: datetime, home_geofence: str,
             reserved_usd: Decimal, last_command: Optional[str] = None,
             min_stable_seconds: int = 120, max_age_seconds: int = 180) -> Decision:
    if now.tzinfo is None:
        return Decision(None, 'Saat dilimi bilinmiyor')
    tr = now.astimezone(ISTANBUL)
    if tr.month in (7, 8):
        return Decision(None, 'Temmuz-Agustos: otomasyon devre disi')
    if not home_geofence.strip():
        return Decision(None, 'Ev geofence tanimlanmamis')
    if reserved_usd < 0 or reserved_usd + RESERVE_PER_ATTEMPT_USD > BUDGET_USD:
        return Decision(None, 'Aylik 9.50 USD yerel guvenlik limiti')
    if snapshot.state not in ('online', 'charging'):
        return Decision(None, 'Arac cevrimici degil / suruste / uyuyor')
    if snapshot.shift_state not in ('', 'P', None):
        return Decision(None, 'Vites parkta degil')
    if snapshot.speed not in (0, None):
        return Decision(None, 'Hiz sifirdan farkli')
    if snapshot.is_user_present is not False:
        return Decision(None, 'Aracta kisi var veya veri bilinmiyor')
    if snapshot.doors_open is not False:
        return Decision(None, 'Kapilar acik veya veri bilinmiyor')
    if snapshot.geofence is None or not snapshot.geofence.strip() or snapshot.battery_level is None:
        return Decision(None, 'Geofence veya batarya bilgisi eksik')
    if not 0 <= snapshot.battery_level <= 100:
        return Decision(None, 'Batarya degeri gecersiz')
    if not snapshot.last_live_at or not snapshot.stable_since:
        return Decision(None, 'Canli veri veya park suresi eksik')
    if snapshot.last_live_at.tzinfo is None or snapshot.stable_since.tzinfo is None:
        return Decision(None, 'Zaman damgasi guvenilir degil')
    age = (now - snapshot.last_live_at).total_seconds()
    stable = (now - snapshot.stable_since).total_seconds()
    if age < 0 or age > max_age_seconds:
        return Decision(None, 'Arac verisi eski veya saatler uyusmuyor')
    if stable < min_stable_seconds or stable < 0:
        return Decision(None, 'Park halinde iki dakika bekleniyor')
    at_home = snapshot.geofence.strip().casefold() == home_geofence.strip().casefold()
    target = 'on' if (at_home or snapshot.battery_level < 25) else 'off'
    if target == 'on':
        if snapshot.sentry_mode is not False:
            return Decision(None, 'Nobetci Modu acik veya bilinmiyor')
        if snapshot.is_climate_on is not False:
            return Decision(None, 'Klima acik veya bilinmiyor')
        if snapshot.is_preconditioning is not False:
            return Decision(None, 'On iklimlendirme acik veya bilinmiyor')
        if snapshot.climate_keeper_mode not in ('off', 'Off', ''):
            return Decision(None, 'Klima koruma modu acik veya bilinmiyor')
    if last_command == target:
        return Decision(None, 'Ayni hedef son kez komutlandi; tekrarlanmayacak')
    reason = ('Evde park' if at_home else f'Ev disi park, batarya %{snapshot.battery_level}')
    return Decision(target, reason)
