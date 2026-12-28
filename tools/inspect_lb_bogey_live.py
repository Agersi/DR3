"""Live old-vs-new capped-board comparison for a championship event (VPS).

Runs ON THE VPS against the live `dr3` DB. The deployed web app provides the
data (app code is unchanged by the bogey fix); the NEW dispatcher comes from
/tmp/lbcheck, which must hold an extracted copy of the local dr2server/
package (see the upload + extract commands in AGENTS.md notes / deploy
history). Read-only.

Setup:  tar -czf build/new_dr2server.tgz --exclude '*__pycache__*' -C dr3 dr2server
        python tools/vps.py --upload build/new_dr2server.tgz /tmp/lbcheck_new_dr2server.tgz
        python tools/vps.py "rm -rf /tmp/lbcheck && mkdir -p /tmp/lbcheck && tar -xzf /tmp/lbcheck_new_dr2server.tgz -C /tmp/lbcheck"
        python tools/vps.py --upload tools/inspect_lb_bogey_live.py /tmp/inspect_lb_bogey_live.py

Usage:  /opt/dr3/.venv/bin/python /tmp/inspect_lb_bogey_live.py <event_id> [rally_index ...]

Prints every DNF close-out row in the event, then — per rally range — the OLD
capped board (d95713d semantics: drop any entry with a missing/zero-time stage
in range, sum raw time_ms + penalties_ms) next to the NEW one (bogey scoring,
DNF kept, clean-finishers-first), flagging rank changes. Rally indices are
1-based player-facing numbers.
"""
import os
import sys

EID = sys.argv[1] if len(sys.argv) > 1 else None
RALLIES = [int(a) for a in sys.argv[2:]] or None

sys.path.insert(0, "/tmp/lbcheck")   # NEW dr2server (uploaded tarball)
sys.path.insert(0, "/opt/dr3/web")    # deployed web app (scoring/events unchanged)
os.chdir("/opt/dr3/web")

# Import the NEW dispatcher BEFORE create_app(): the factory's lazy lo_api
# imports pull dr2server into sys.modules, and /opt/dr3 (the deployed copy) is
# on the path via a .pth — whichever import lands first wins.
from dr2server.dispatcher import RpcDispatcher  # noqa: E402

from app import create_app  # noqa: E402

app = create_app()
with app.app_context():
    from app.events import entries_for_event, get_event  # noqa: E402
    from app.scoring import championship_view, flat_stage_bogeys_ms  # noqa: E402

    event = get_event(EID)
    if event is None:
        sys.exit(f"event {EID} not found")
    entries = entries_for_event(EID)
    bogeys = flat_stage_bogeys_ms(event)
    view = championship_view(event)

    def old_cap(entries_, cutoff, start=0):
        # Verbatim d95713d semantics.
        kept = []
        start = max(0, start)
        for e in entries_:
            stages = e.get("stages") or []
            if len(stages) <= cutoff:
                continue
            partial = 0
            ok = True
            for i in range(start, cutoff + 1):
                s = stages[i]
                if not s:
                    ok = False
                    break
                t = int(s.get("time_ms", 0) or 0)
                if t <= 0:
                    ok = False
                    break
                partial += t + int(s.get("penalties_ms", 0) or 0)
            if not ok:
                continue
            capped = dict(e)
            capped["partial_total_ms"] = partial
            kept.append(capped)
        kept.sort(key=lambda x: x["partial_total_ms"])
        return kept

    def fmt(rank_total):
        if rank_total is None:
            return "   -  (excluded)"
        return f"{rank_total[0]:>3} {rank_total[1] / 1000:9.1f}s"

    print(f"== {EID}: {len(entries)} entries, {len(bogeys)} flat stages ==")
    dnf_rows = 0
    for e in entries:
        for i, s in enumerate(e.get("stages") or []):
            if not isinstance(s, dict):
                continue
            rs = int(s.get("race_status", 0) or 0)
            t = int(s.get("time_ms", 0) or 0)
            if rs != 0 and t > 0:
                dnf_rows += 1
                print(f"DNF row: {e['username']} stage #{i + 1} (flat {i}) "
                      f"time={t}ms rs={rs}")
    if not dnf_rows:
        print("(no DNF close-out rows in this event)")

    start = 0
    for k, rally in enumerate(view):
        n = len(rally["stages"])
        if RALLIES is not None and (k + 1) not in RALLIES:
            start += n
            continue
        cutoff = start + n - 1
        old = old_cap(entries, cutoff, start)
        new = RpcDispatcher._cap_entries_at_stage(
            entries, cutoff, start, bogeys=bogeys)
        print(f"\n== rally {k + 1} ({rally['location']}): flat stages "
              f"{start + 1}..{cutoff + 1}, board capped at the final stage ==")
        old_by = {e["username"]: (i + 1, e["partial_total_ms"])
                  for i, e in enumerate(old)}
        new_by = {e["username"]: (i + 1, e["partial_total_ms"])
                  for i, e in enumerate(new)}
        names = sorted(set(old_by) | set(new_by),
                       key=lambda u: (new_by.get(u, (9999, 0))[0], u))
        if not names:
            print("  (empty board — nobody attempted any stage yet)")
        for u in names:
            o, nw = old_by.get(u), new_by.get(u)
            flag = ""
            if o and nw and o[0] != nw[0]:
                flag = "   <== rank changed"
            elif o and not nw:
                flag = "   <== dropped (DNF'd on the final stage)"
            elif nw and not o:
                flag = "   <== added (kept with bogey total)"
            print(f"  {u:<24} old {fmt(o):<18} new {fmt(nw)}{flag}")
        start += n
