#!/usr/bin/env python3
"""Safely restore Away battery threshold to deployed local lock-park planner.

Source-only, staged-copy patch: no vehicle call, no database write, and no
change to current lock authorization, Sentry, transport or service configuration.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import sys


class PatchRejected(ValueError):
    pass


def once(source: str, old: str, new: str, label: str) -> str:
    if source.count(old) != 1:
        raise PatchRejected(f"{label}: unrecognized local source layout")
    return source.replace(old, new, 1)


def patch(source: str) -> str:
    tree = ast.parse(source)
    fnames = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    cnames = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
    if not {"parse_snapshot", "read_snapshot", "decide"} <= fnames:
        raise PatchRejected("LPM lock planner function layout changed")
    if not {"Snapshot", "Decision"} <= cnames:
        raise PatchRejected("LPM snapshot schema changed")
    for marker in ("MAX_POSITION_AGE_S = 420", "LPM_HOME_RADIUS_M = 150.0",
                   "snapshot.active_drive", "Temmuz-Agustos otomasyon kapali",
                   "'on' if place=='Home' else 'off'"):
        if marker not in source:
            raise PatchRejected(f"Safety marker changed: {marker}")

    if ("battery_age_s" in source or "Guncel pil seviyesi" in source):
        raise PatchRejected("Battery guard already modified or partly installed")

    source = once(
        source,
        "        st.state AS vehicle_state\n",
        "        st.state AS vehicle_state,\n"
        "        bat.battery_level::int AS battery_level,\n"
        "        EXTRACT(EPOCH FROM (now()-bat.date))::float AS battery_age_s\n",
        "SQL battery columns",
    )
    source = once(
        source,
        " ) st ON true\n) AS t;\"\"\"",
        " ) st ON true\n"
        " LEFT JOIN LATERAL (\n"
        "    SELECT battery_level, date FROM positions\n"
        "    WHERE car_id=1 AND battery_level IS NOT NULL\n"
        "      AND ideal_battery_range_km IS NOT NULL\n"
        "    ORDER BY date DESC LIMIT 1\n"
        " ) bat ON true\n"
        ") AS t;\"\"\"",
        "SQL independent non-stream battery",
    )
    source = once(
        source,
        "    vehicle_state: str\n",
        "    vehicle_state: str\n"
        "    battery_level: int | None = None\n"
        "    battery_age_s: float | None = None\n",
        "Snapshot backward compatible fields",
    )
    source = once(
        source,
        "        state=obj['vehicle_state']\n",
        "        state=obj['vehicle_state']\n"
        "        battery=obj.get('battery_level')\n"
        "        battery_age=obj.get('battery_age_s')\n",
        "TeslaMate battery raw data",
    )
    source = once(
        source,
        "        if not isinstance(state,str):\n"
        "            raise ValueError('Missing vehicle state')\n"
        "        return Snapshot(d,float(age),active,float(lat),float(lon),float(pos_age),state)\n",
        "        if not isinstance(state,str):\n"
        "            raise ValueError('Missing vehicle state')\n"
        "        if battery is not None and (type(battery) is not int or not 0 <= battery <= 100):\n"
        "            raise ValueError('Invalid battery percent')\n"
        "        if battery_age is not None and (\n"
        "                type(battery_age) not in (int,float)\n"
        "                or not math.isfinite(battery_age)):\n"
        "            raise ValueError('Invalid battery sample age')\n"
        "        return Snapshot(d,float(age),active,float(lat),float(lon),float(pos_age),state,\n"
        "                        battery,float(battery_age) if battery_age is not None else None)\n",
        "TeslaMate battery parser",
    )
    source = once(
        source,
        "    place='Home' if meters <= LPM_HOME_RADIUS_M else 'Away'\n"
        "    return Decision('READY',place,'on' if place=='Home' else 'off',\n"
        "                    'Kilitleme ve TeslaMate park konumu dogrulandi',snapshot.drive_id)\n",
        "    place='Home' if meters <= LPM_HOME_RADIUS_M else 'Away'\n"
        "    if place=='Away':\n"
        "        # Never turn LPM OFF on an unknown/old battery sample.\n"
        "        battery=snapshot.battery_level\n"
        "        battery_age=snapshot.battery_age_s\n"
        "        if (type(battery) is not int or not 0 <= battery <= 100\n"
        "                or type(battery_age) not in (int,float)\n"
        "                or not math.isfinite(battery_age)\n"
        "                or not 0 <= battery_age <= MAX_POSITION_AGE_S):\n"
        "            return Decision('PENDING','Away',None,\n"
        "                            'Guncel pil seviyesi bekleniyor',snapshot.drive_id)\n"
        "    target='on' if place=='Home' or snapshot.battery_level < 25 else 'off'\n"
        "    return Decision('READY',place,target,\n"
        "                    'Kilitleme, TeslaMate park konumu ve pil dogrulandi',snapshot.drive_id)\n",
        "Home/Away/25% policy",
    )
    compile(source, "<lpm_lock_plan-stage>", "exec")
    return source


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, type=Path)
    args = ap.parse_args()
    file = args.stage / "lpm_lock_plan.py"
    try:
        original = file.read_text(encoding="utf-8")
        patched = patch(original)
        file.write_text(patched, encoding="utf-8")
        print("UYUMLU: Home ON, Away >=25 OFF, Away <25 ON (staged).")
        return 0
    except (PatchRejected, OSError, SyntaxError) as e:
        print("YAMA REDDEDILDI: " + str(e), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
