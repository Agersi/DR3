#!/bin/sh
# Verify the deployed web tree carries the expected physics value set
# (run after a redeploy: python tools/vps.py --run-script tools/check_deployed_physics.sh).
echo "== lo_api PHYSICS_VALUES"
grep -n "PHYSICS_VALUES = " /opt/dr3/web/app/lo_api.py
echo "== game_api _PHYSICS_VALUES"
grep -n "_PHYSICS_VALUES = " /opt/dr3/web/app/game_api.py
echo "== leaderboard labels"
grep -n "PHYSICS_LABELS = " /opt/dr3/web/app/leaderboard.py
echo "== builder checkbox branch"
grep -n "value == 'sim'" /opt/dr3/web/templates/championship_new.html
