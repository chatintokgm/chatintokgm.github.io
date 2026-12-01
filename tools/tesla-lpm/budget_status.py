#!/usr/bin/env python3
"""Zero-API Tesla Fleet cost forecast and local budget status.

Never queries Tesla or sends vehicle commands.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from api_budget import Budget, COMMAND_MUSD, LIVE_DATA_MUSD, GUARD_MUSD


def forecast(days: int, parking_per_day: int, commands_per_day: int,
             data_per_park: int = 1) -> dict:
    if not 1 <= days <= 31 or not 0 <= parking_per_day <= 12:
        raise ValueError("Invalid day/parking count")
    if not 0 <= commands_per_day <= parking_per_day:
        raise ValueError("Commands cannot exceed park count")
    if data_per_park not in (0, 1):
        raise ValueError("At most one paid vehicle data check per parking event")
    total_data = days * parking_per_day * data_per_park
    total_commands = days * commands_per_day
    milli = total_data * LIVE_DATA_MUSD + total_commands * COMMAND_MUSD
    return {
        "parking_events": days * parking_per_day,
        "data_requests": total_data,
        "lpm_commands": total_commands,
        "vehicle_wakes": 0,
        "estimated_vehicle_api_usd": round(milli / 1000, 3),
        "local_guard_usd": GUARD_MUSD / 1000,
        "within_local_guard": milli <= GUARD_MUSD,
        "includes_other_tesla_api_usage": False,
    }


def main():
    parser = argparse.ArgumentParser(description="LPM local budget forecast (no API)")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--parking-per-day", type=int, default=7)
    parser.add_argument("--commands-per-day", type=int, default=4)
    parser.add_argument("--data-per-park", type=int, default=1, choices=(0,1))
    args = parser.parse_args()
    try:
        estimate = forecast(args.days, args.parking_per_day,
                            args.commands_per_day, args.data_per_park)
        path = Path.home()/".config"/"tesla-lpm"/"api-budget.sqlite"
        budget = Budget(path)
        try:
            summary = budget.summary(datetime.now(timezone.utc))
        finally:
            budget.close()
        print(json.dumps({"forecast": estimate, "ledger": summary,
                          "note": ("Tesla's $10 monthly discount is not an account billing hard cap; "
                                   "no wake, no background polling, no vehicle command.")},
                         ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print("BUDGET ERROR:", str(exc))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
