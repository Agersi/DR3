#!/bin/bash
# Read-only probe of /opt/dr3/web/lo_debug.jsonl: for every EgoNet StageComplete
# close-out (rs!=0 or recov_to_service) print the CompDamage fields LO sent
# (QuickRepairs + component damage) next to stage_time, so DNF fallback time
# deltas can be correlated with in-run penalties (car reset = 8s, on-stage
# repairs; see dr2server/telemetry.py PENALTY_JUMP_S comment). Bounded output.
# Usage: python tools/vps.py --run-script tools/probe_dnf_penalties.sh [MAX]
cd /opt/dr3/web || exit 1
/opt/dr3/.venv/bin/python - "${1:-40}" <<'PYEOF'
import json, sys

PATH = "/opt/dr3/web/lo_debug.jsonl"
MAX = int(sys.argv[1]) if len(sys.argv) > 1 else 40


def iv(v):
    v = getattr(v, "value", v)
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


hits = []
try:
    with open(PATH, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("method") != "RaceNetChallenges.StageComplete":
                continue
            req = rec.get("req") or {}
            if not isinstance(req, dict):
                continue
            keys = {k.lower(): k for k in req}

            def g(*names):
                for nm in names:
                    if nm.lower() in keys:
                        return req[keys[nm.lower()]]
                return None

            rs = iv(g("RaceStatus", "RaceState"))
            recov = g("RecovToService")
            try:
                recov_b = bool(recov) or str(recov).lower() == "true"
            except Exception:
                recov_b = False
            if (rs in (None, 0)) and not recov_b:
                continue
            dmg = req.get("CompDamage")
            d = dmg if isinstance(dmg, dict) else {}
            hits.append({
                "ts": rec.get("ts"),
                "user": rec.get("user"),
                "si": iv(g("StageIndex")),
                "rs": rs,
                "recov": recov_b,
                "stage_time": g("StageTime"),
                "quick_repairs": iv(d.get("QuickRepairs")),
                "bodywork": d.get("Bodywork"),
                "brakes": d.get("Brakes"),
                "engine": d.get("Engine"),
                "wheels_wear": d.get("WheelsWear"),
                "wheels_impact": d.get("WheelsImpact"),
            })
except FileNotFoundError:
    print("NO lo_debug.jsonl at", PATH)
    sys.exit(0)

print("== StageComplete close-outs with CompDamage: last %d of %d =="
      % (min(MAX, len(hits)), len(hits)))
for h in hits[-MAX:]:
    print(f"  {h['ts']} user={h['user']} si={h['si']} rs={h['rs']}"
          f" recov={h['recov']} stage_time={h['stage_time']}"
          f" quick_repairs={h['quick_repairs']}"
          f" bodywork={h['bodywork']} brakes={h['brakes']}"
          f" engine={h['engine']}"
          f" wheels_wear={h['wheels_wear']} wheels_impact={h['wheels_impact']}")
PYEOF
