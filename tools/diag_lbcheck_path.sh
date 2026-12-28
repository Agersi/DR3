#!/bin/bash
# Read-only: reproduce the script's import sequence and show which dr2server
# ends up in sys.modules after create_app(). (lb-bogey live check)
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - <<'EOF'
import sys
sys.path.insert(0, "/tmp/lbcheck")
sys.path.insert(0, "/opt/dr3/web")
print("--- sys.path head:", sys.path[:4])
from app import create_app
app = create_app()
import dr2server.dispatcher as d
print("--- after create_app, dispatcher is:", d.__file__)
print("has bogeys kwarg:", "bogeys" in d.RpcDispatcher._cap_entries_at_stage.__code__.co_varnames)
EOF
