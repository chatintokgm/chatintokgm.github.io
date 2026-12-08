#!/usr/bin/env python3
"""Apply narrow Sentry guards to the *installed* LPM v3 code in a staging folder.

No Fleet/vehicle calls. Refuses unknown or partially-patched layouts.
All changes target staged files only; an installer owns deployment and rollback.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import re
import textwrap


class PatchRejected(ValueError):
    """Local source differs from the safe, recognized LPM v3 shape."""


def _function(src: str, name: str) -> ast.FunctionDef:
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        raise PatchRejected(f"{name}: local Python is invalid") from exc
    matches = [node for node in tree.body
               if isinstance(node, ast.FunctionDef) and node.name == name]
    if len(matches) != 1:
        raise PatchRejected(f"{name}: expected function missing or duplicated")
    return matches[0]


def _call(node: ast.AST, name: str) -> bool:
    return (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == name)


def _one(nodes: list, label: str):
    if len(nodes) != 1:
        raise PatchRejected(f"{label}: expected exactly once; found {len(nodes)}")
    return nodes[0]


def patch_live_guard(src: str) -> str:
    fn = _function(src, "evaluate_live")
    if any(arg.arg == "allow_home_sentry" for arg in fn.args.kwonlyargs):
        raise PatchRejected("live_guard already patched or partially patched")

    kw_names = {arg.arg for arg in fn.args.kwonlyargs}
    if not {"now", "db_online", "no_active_drive", "trusted_place"} <= kw_names:
        raise PatchRejected("live_guard safety signature not recognized")

    target_branches = [node for node in ast.walk(fn)
                       if isinstance(node, ast.If)
                       and ast.unparse(node.test) == "target == 'on'"]
    branch = _one(target_branches, "live_guard ON branch")
    guards = [node for node in ast.walk(branch)
              if isinstance(node, ast.If)
              and ast.unparse(node.test) == "vehicle.get('sentry_mode') is not False"]
    guard = _one(guards, "live_guard original sentry gate")
    if not any(isinstance(node, ast.Return)
               and _call(node.value, "block") for node in guard.body):
        raise PatchRejected("live_guard sentry gate does not block")
    if len(guard.body) != 1:
        raise PatchRejected("live_guard sentry gate contains unknown safety logic")

    sig_re = re.compile(r"(?m)^def evaluate_live\([\s\S]*?\)\s*->\s*LiveDecision:")
    matches = list(sig_re.finditer(src))
    if len(matches) != 1:
        raise PatchRejected("live_guard signature could not be located exactly")
    header = matches[0].group(0)
    closing = header.rfind(")")
    if closing < 0:
        raise PatchRejected("live_guard malformed function signature")
    new_header = (header[:closing].rstrip() +
                  ",\n                  allow_home_sentry: bool = False" +
                  header[closing:])
    src = src[:matches[0].start()] + new_header + src[matches[0].end():]

    guard_re = re.compile(
        r'(?m)^(?P<i>[ \t]*)if vehicle\.get\((["\x27])sentry_mode\2\)'
        r' is not False:[ \t]*$'
    )
    matches = list(guard_re.finditer(src))
    if len(matches) != 1:
        raise PatchRejected("live_guard sentry source differs from recognized gate")
    match = matches[0]
    i = match.group("i")
    new_gate = "\n".join([
        i + 'if vehicle.get("sentry_mode") is not False and not (',
        i + '    allow_home_sentry is True and place == "Home"',
        i + '    and trusted_place == "Home"',
        i + '    and vehicle.get("sentry_mode") is True',
        i + '):',
    ])
    src = src[:match.start()] + new_gate + src[match.end():]
    ast.parse(src)
    return src


HELPER = textwrap.dedent('''\
def sentry_proves_lpm_off(*, place: str | None, decision, payload: dict,
                          now: datetime) -> bool:
    """Fresh Sentry ON is one-way evidence of LPM OFF. No extra API request."""
    if place != "Away" or decision.target != "off" or now.tzinfo is None:
        return False
    if not isinstance(payload, dict):
        return False
    response = payload.get("response")
    if not isinstance(response, dict):
        return False
    vehicle = response.get("vehicle_state")
    if not isinstance(vehicle, dict) or vehicle.get("sentry_mode") is not True:
        return False
    stamp = vehicle.get("timestamp")
    if type(stamp) not in (int, float):
        return False
    age = now.timestamp() - float(stamp) / 1000
    return 0 <= age <= 60


''')


SKIP = textwrap.dedent('''\
# Following the existing, independent TeslaMate location/drive recheck:
# no additional Fleet request and no command budget reserved on a skip.
if sentry_proves_lpm_off(place=plan.place, decision=live,
                         payload=payload, now=checked_at):
    return {
        "durum": "ATLANDI_SENTR",
        "neden": "Canli Nobetci Modu acik; gereksiz LPM OFF komutu atlandi",
        "konum": plan.place,
        "hedef": "off",
        "lpm_komutu_gonderildi": False,
        "komut_sonucu_fiziksel_dogrulandi": False,
    }
''')


def patch_event_controller(src: str) -> str:
    fn = _function(src, "execute_once")
    if "def sentry_proves_lpm_off(" in src or "allow_home_sentry=" in src:
        raise PatchRejected("event_controller already patched or partially patched")

    calls = [node for node in ast.walk(fn)
             if _call(node, "evaluate_live")]
    live_call = _one(calls, "event_controller live safety check")
    keywords = {kw.arg for kw in live_call.keywords}
    if not {"now", "db_online", "no_active_drive", "trusted_place"} <= keywords:
        raise PatchRejected("event_controller required live safety keywords missing")
    trusted = [kw.value for kw in live_call.keywords if kw.arg == "trusted_place"]
    if ast.unparse(_one(trusted, "trusted park place")) != "plan.place":
        raise PatchRejected("event_controller trusted_place is not the verified park place")
    safety_calls = ["get_json", "plan_park", "send_once"]
    for name in safety_calls:
        if not any(_call(node, name) for node in ast.walk(fn)):
            raise PatchRejected(f"event_controller critical safety call missing: {name}")
    if not any(_call(node, "reserve") for node in ast.walk(fn)):
        # Budget.reserve() is an attribute, not a Name. Check it separately.
        if not any(isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute)
                   and node.func.attr == "reserve"
                   for node in ast.walk(fn)):
            raise PatchRejected("event_controller budget reservation missing")

    sends = [node for node in ast.walk(fn)
             if isinstance(node, ast.Assign)
             and _call(node.value, "send_once")
             and len(node.targets) == 1
             and isinstance(node.targets[0], ast.Name)
             and node.targets[0].id == "outcome"]
    send = _one(sends, "event_controller one-shot send_once")
    checks = [node for node in ast.walk(fn)
              if isinstance(node, ast.If)
              and ast.unparse(node.test) ==
              "recheck.event_id != plan.event_id or recheck.place != plan.place"
              and node.lineno < send.lineno]
    recheck = _one(checks, "event_controller independent drive/location recheck")
    if not any(isinstance(n, ast.Return) for n in recheck.body):
        raise PatchRejected("event_controller recheck no longer blocks")
    if recheck.end_lineno >= send.lineno:
        raise PatchRejected("event_controller send_once occurs before verification")

    # Surgical replacement of the original call only, retaining any existing
    # location fix, changes to Fleet endpoints and other local code untouched.
    old_call = ast.get_source_segment(src, live_call)
    if not old_call or src.count(old_call) != 1:
        raise PatchRejected("event_controller safety call span is ambiguous")
    live_call.keywords.append(ast.keyword(
        arg="allow_home_sentry",
        value=ast.parse("plan.place == 'Home'", mode="eval").body))
    src = src.replace(old_call, ast.unparse(live_call), 1)

    # Reparse after modifying the live call: line offsets may have changed.
    fn = _function(src, "execute_once")
    send = _one([node for node in ast.walk(fn)
                 if isinstance(node, ast.Assign)
                 and _call(node.value, "send_once")],
                "event_controller send position")
    lines = src.splitlines(keepends=True)
    if send.lineno <= 1 or send.lineno > len(lines):
        raise PatchRejected("event_controller send position invalid")
    indent = lines[send.lineno - 1][:send.col_offset]
    if not indent.isspace():
        raise PatchRejected("event_controller expected nested send block")
    payload = "".join(indent + line + "\n" for line in SKIP.splitlines())
    lines.insert(send.lineno - 1, payload)
    src = "".join(lines)
    marker = re.compile(r"(?m)^def execute_once\(")
    if len(list(marker.finditer(src))) != 1:
        raise PatchRejected("event_controller execute_once insertion point changed")
    src = marker.sub(HELPER + "def execute_once(", src, count=1)
    ast.parse(src)
    return src


def patch_stage(directory: Path) -> None:
    paths = [directory / "live_guard.py", directory / "event_controller.py"]
    before = [p.read_text(encoding="utf-8") for p in paths]
    patched = [patch_live_guard(before[0]), patch_event_controller(before[1])]
    # Verify BOTH outputs before writing EITHER staged file.
    for content in patched:
        compile(content, "<staged-lpm-sentry>", "exec")
    for path, content in zip(paths, patched):
        path.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fail-closed LPM local-code patcher")
    parser.add_argument("--stage", type=Path, required=True)
    opts = parser.parse_args()
    try:
        patch_stage(opts.stage)
        print("UYUMLU: staged LPM code patched. Live vehicle untouched.")
        return 0
    except (PatchRejected, OSError, SyntaxError) as exc:
        print("YAMA REDDEDILDI: " + str(exc))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
