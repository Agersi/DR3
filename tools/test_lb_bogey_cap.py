"""Regression test for the in-game capped leaderboard's DNF scoring.

The dispatcher's ``_cap_entries_at_stage`` must score a board the way the web
scores a cumulative total (app/scoring.py): a clean finish scores
``time_ms + penalties_ms``, a DNF close-out and an unfinished stage score the
flat ordinal's bogey, and the sort is clean-finishers-first then by total —
so a driver who DNF'd on the final stage can never outrank a real finisher.

Run:  python tools/test_lb_bogey_cap.py   (no app context needed)
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'dr3'))

from dr2server.dispatcher import RpcDispatcher  # noqa: E402

BOGEY = 900000  # matches scoring.BOGEY_SHORT_MS; the test events are all short


def stage(t, rs=0, pen=0, physics=None):
    s = {'time_ms': t, 'penalties_ms': pen, 'race_status': rs}
    if physics is not None:
        s['physics'] = physics
    return s


def entry(username, stages, total):
    return {'username': username, 'total_time_ms': total, 'stages': stages}


def cap(entries, cutoff=2, start=0, bogeys=None, physics=None):
    out = RpcDispatcher._cap_entries_at_stage(
        entries, cutoff, start, bogeys=bogeys, physics=physics)
    return [(e['username'], e['partial_total_ms'], e['partial_dnf']) for e in out]


def main():
    # World Tour Group B shape: 3 stages. A finishes all three; B DNF'd on the
    # final stage with a small partial wreck time (the bug: the old code summed
    # it as a finish and let B outrank A); C started only stage 0; D never
    # attempted anything in range.
    a = entry('A', [stage(100_000), stage(120_000, pen=5_000), stage(90_000)], 315_000)
    b = entry('B', [stage(105_000), stage(118_000), stage(10_000, rs=5)], 233_000)
    c = entry('C', [stage(100_000), stage(0), stage(0)], 100_000)
    d = entry('D', [stage(0), stage(0), stage(0)], 0)

    got = cap([a, b, c, d])
    expected = [
        ('A', 315_000, False),          # clean finisher, real times + penalties
        ('B', 105_000 + 118_000 + BOGEY, True),   # DNF close-out scores the bogey
        ('C', 100_000 + 2 * BOGEY, True),         # unfinished stages score bogeys
    ]
    assert got == expected, f'capped board mismatch:\n got {got}\n want {expected}'

    # Fallback: no bogey list from the web (pre-bogeys deploy) -> constant 15m.
    got = cap([a, b], bogeys=[])
    assert got[0] == ('A', 315_000, False), got
    assert got[1] == ('B', 105_000 + 118_000 + 15 * 60 * 1000, True), got

    # Per-model scope: only a clean finish under that model counts; an out-of-
    # scope run (or a DNF close-out) scores its bogey. Mirrors the web's
    # entries_filtered_by_physics sliced to the capped range.
    e = entry('E', [stage(100_000, physics='orig'), stage(95_000, physics='sim'),
                    stage(80_000, rs=5, physics='sim')], 275_000)
    got = cap([e], bogeys=[BOGEY] * 3, physics='sim')
    assert got == [('E', BOGEY + 95_000 + BOGEY, True)], got

    # 'all' merged board: unscoped — every model's clean finish counts.
    got = cap([e], bogeys=[BOGEY] * 3, physics=None)
    assert got == [('E', 100_000 + 95_000 + BOGEY, True)], got

    # Multi-rally range: a capped board for rally k only totals that rally's
    # stages (start..cutoff), the rest of the championship is ignored. F's
    # array stops at stage 2 (padded only to the furthest submission); the
    # missing ordinals score bogeys like never-driven stages.
    f = entry('F', [stage(100_000), stage(120_000), stage(90_000, rs=5)], 310_000)
    got = cap([f], cutoff=4, start=2, bogeys=[BOGEY] * 5)
    assert got == [('F', 3 * BOGEY, True)], got

    # Short array: G ran only stages 0-1 of a five-stage event (array length
    # 2). A board capped at stage 4 still lists them — attempted any in-range
    # stage is the web's inclusion rule — with bogeys for the rest.
    g = entry('G', [stage(100_000), stage(95_000)], 195_000)
    got = cap([g], cutoff=4, start=0, bogeys=[BOGEY] * 5)
    assert got == [('G', 100_000 + 95_000 + 3 * BOGEY, True)], got

    # _adjusted_total: the uncapped full-event board's web-parity total.
    adj = RpcDispatcher._adjusted_total(b, [BOGEY] * 3)
    assert adj == 105_000 + 118_000 + BOGEY, adj
    adj = RpcDispatcher._adjusted_total(a, [BOGEY] * 3)
    assert adj == 315_000, adj

    print('ALL LB BOGEY CAP TESTS PASSED')


if __name__ == '__main__':
    main()
