#!/bin/bash
# Is everything running? Background services, dashboard, public address, workers' heartbeats, queue, accounts.
cd "$HOME/clipping" || exit 1
LABEL="com.envygta.clipping"
ok() { printf '  \033[32m✓\033[0m %s\n' "$*"; }
bad() { printf '  \033[31m✗\033[0m %s\n' "$*"; }

echo "Background services:"
for s in worker dashboard tunnel awake; do
  pid="$(launchctl list | awk -v l="$LABEL.$s" '$3==l{print $1}')"
  if [ -n "$pid" ] && [ "$pid" != "-" ]; then ok "$s (pid $pid)"; else bad "$s not running: tail -50 var/logs/$s.log"; fi
done

echo "Dashboard:"
curl -fsS -o /dev/null http://127.0.0.1:8000/healthz && ok "local http://127.0.0.1:8000" || bad "local dashboard down"
BASE="$(.venv/bin/python -c 'from clipping.core import settings; print(settings.env("PUBLIC_BASE") or "")' 2>/dev/null)"
if [ -n "$BASE" ] && curl -fsS -o /dev/null "$BASE/healthz"; then ok "public $BASE"; else bad "public address not reachable (${BASE:-none yet})"; fi

echo "Pipeline:"
.venv/bin/python - <<'PY'
from clipping.core import db
with db.connect() as c:
    for w in db.all_(c, "SELECT worker, role, now()-seen_at age FROM worker_heartbeat ORDER BY seen_at DESC LIMIT 4") if db.scalar(c, "SELECT to_regclass('worker_heartbeat')") else []:
        print(f"  heartbeat {w['role']:6s} {int(w['age'].total_seconds())}s ago")
    q = db.all_(c, "SELECT type, status, count(*) n FROM job GROUP BY 1,2 ORDER BY 1,2")
    print("  jobs: " + (", ".join(f"{r['type']}/{r['status']}={r['n']}" for r in q) or "none yet"))
    print(f"  live streams recording: {db.scalar(c, 'SELECT count(*) FROM stream WHERE ended_at IS NULL') or 0}")
    print(f"  clips built: {db.scalar(c, 'SELECT count(*) FROM clip') or 0}   posts live: {db.scalar(c, \"SELECT count(*) FROM post WHERE status='live'\") or 0}")
PY
echo "Accounts:"
.venv/bin/clip connect status 2>/dev/null | sed 's/^/  /'
echo
echo "Logs: tail -f ~/clipping/var/logs/worker.log   (also dashboard.log, tunnel.log)"
