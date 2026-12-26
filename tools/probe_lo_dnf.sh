#!/bin/bash
# Read-only probe of /opt/dr3/web/lo_debug.jsonl for DNF traffic: EgoNet
# StageComplete close-outs (rs!=0 / recov_to_service) and DataMining StageEnded
# non-finish snapshots, printing the exact fields LO sent incl. any
# percent_of_stage_completed / partial-splits carrier. Bounded output.
# Usage: python tools/vps.py --run-script tools/probe_lo_dnf.sh [MAX]
cd /opt/dr3/web || exit 1
/opt/dr3/.venv/bin/python - "${1:-40}" <<'PYEOF'
import json, sys

PATH = "/opt/dr3/web/lo_debug.jsonl"
MAX = int(sys.argv[1]) if len(sys.argv) > 1 else 40


def trunc(v, n=500):
    s = v if isinstance(v, str) else json.dumps(v, default=str)
    return s[:n] + ("...[%d chars]" % len(s) if len(s) > n else "")


def iv(v):
    v = getattr(v, "value", v)
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def stagecomplete_of(req):
    keys = {k.lower(): k for k in req}
    def g(*names):
        for nm in names:
            if nm.lower() in keys:
                return req[keys[nm.lower()]]
        return None
    recov = g("RecovToService")
    try:
        recov_b = bool(recov) or str(recov).lower() == "true"
    except Exception:
        recov_b = False
    return {
        "challenge_id": iv(g("ChallengeId", "ChallengeID")),
        "event_index": iv(g("EventIndex")),
        "stage_index": iv(g("StageIndex")),
        "race_status": iv(g("RaceStatus", "RaceState")),
        "recov_to_service": recov_b,
        "stage_time": g("StageTime"),
        "meters_driven": g("MetersDriven", "Meters"),
        "has_percent_key": any("percent" in k.lower() for k in req),
    }


def stageended_of(req):
    stats = req.get("Statistics") if isinstance(req, dict) else None
    data = stats.get("Data") if isinstance(stats, dict) else None
    if not isinstance(data, dict) or str(data.get("event", "")) != "StageEnded":
        return None
    keys = data.get("keys") or []
    vals = data.get("values") or []
    d = dict(zip(keys, vals))
    keep = ("challenge_id", "event_index", "stage_index", "challenge_type",
            "player_finished", "player_end_status", "race_position",
            "stage_time_seconds")
    out = {k: d.get(k) for k in keep if k in d}
    extra = [k for k in keys if ("percent" in str(k).lower()
                                 or "partial" in str(k).lower())]
    if extra:
        out["_extra_keys"] = {k: d.get(k) for k in extra}
    return out


sc_hits, se_hits, pct_anywhere = [], [], 0
try:
    with open(PATH, encoding="utf-8", errors="replace") as f:
        for line in f:
            if "percent_of_stage_completed" in line:
                pct_anywhere += 1
            try:
                rec = json.loads(line)
            except Exception:
                continue
            method = rec.get("method", "")
            req = rec.get("req") or {}
            if method == "RaceNetChallenges.StageComplete" and isinstance(req, dict):
                sc = stagecomplete_of(req)
                if (sc["race_status"] not in (None, 0)) or sc["recov_to_service"]:
                    sc_hits.append((rec.get("ts"), rec.get("user"), sc))
            elif method == "DataMining.DataEvent" and isinstance(req, dict):
                se = stageended_of(req)
                if se and (se.get("player_end_status") not in (None, 0)
                           or se.get("player_finished") is False):
                    se_hits.append((rec.get("ts"), rec.get("user"), se))
except FileNotFoundError:
    print("NO lo_debug.jsonl at", PATH)
    sys.exit(0)

print("== percent_of_stage_completed present in ANY /lo/ line: %d ==" % pct_anywhere)
print("\n== EgoNet StageComplete close-outs (rs!=0 or recov): last %d of %d =="
      % (min(MAX, len(sc_hits)), len(sc_hits)))
for ts, user, sc in sc_hits[-MAX:]:
    print(f"  {ts} user={user} {sc}")

print("\n== DataMining StageEnded non-finish snapshots: last %d of %d =="
      % (min(MAX, len(se_hits)), len(se_hits)))
for ts, user, se in se_hits[-MAX:]:
    print(f"  {ts} user={user} {trunc(se)}")
PYEOF
