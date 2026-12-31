#!/bin/bash
# Starts the containers, delivers orders, and stops them while robots work.
# It uses its own project name and volume, and deletes them at the end.
set -euo pipefail
cd "$(dirname "$0")/.."

# With these, it may run next to the real one.
export FLEET_NAME=fleet-smoke-test-fleet DASHBOARD_PORT=18080
compose() { docker compose --project-name fleet-smoke-test "$@"; }
trap 'compose down --volumes > /dev/null 2>&1' EXIT

operator() {
  compose exec -T fleet python -m fleet_sim.operator_cli \
    --db /data/fleet.db "$@"
}

# Count the orders with a status, also while the fleet is stopped.
count() {
  compose run --rm --no-deps -T fleet python -c "
import sqlite3, sys
rows = sqlite3.connect('file:/data/fleet.db?mode=ro', uri=True).execute(
    'SELECT COUNT(*) FROM orders WHERE status = ?', sys.argv[1:])
print(rows.fetchone()[0])" "$1"
}

wait_for_complete() {
  for _ in $(seq 60); do
    [ "$(count COMPLETE)" = "$1" ] && return
    sleep 1
  done
  compose logs
  echo "FAILED: expected $1 COMPLETE orders"; exit 1
}

echo "1. Start two stations and the fleet"
compose up --build --detach --wait

echo "2. Deliver 4 orders"
for id in 1 2 3 4; do
  operator add-order "$id" 5 "$([ $((id % 2)) = 1 ] && echo A || echo B)"
done
wait_for_complete 4
curl --silent --fail --retry 10 --retry-all-errors \
  "http://127.0.0.1:$DASHBOARD_PORT/api/status" |
  grep --quiet '"COMPLETE": 4' ||
  { echo "FAILED: the dashboard shows something else"; exit 1; }

echo "3. Add 20 more, then stop everything while the robots work"
compose exec -T fleet python -c "
from fleet_sim.database import Database
database = Database('/data/fleet.db')
for order_id in range(5, 25):
    database.add_order(order_id, 5, 'A')"
sleep 2
compose down
echo "   COMPLETE $(count COMPLETE), NEW $(count NEW)," \
  "ASSIGNED $(count ASSIGNED)"
[ "$(count ASSIGNED)" = 0 ] || { echo "FAILED: order cut off"; exit 1; }
[ "$(count NEW)" -gt 0 ] || { echo "FAILED: stopped too late"; exit 1; }

echo "4. Start again. The orders must still be there."
compose up --detach --wait
wait_for_complete 24

echo "PASSED"
