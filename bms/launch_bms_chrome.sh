#!/bin/bash
# Hidden Chrome for the BMS job: launched in the background (never takes focus, no window shown). Own profile, debug port 9222.
HERE="$(cd "$(dirname "$0")" && pwd)"
PORT=9222
curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1 && { echo "BMS Chrome already running"; exit 0; }
open -g -j -n -a "Google Chrome" --args --remote-debugging-port=$PORT --user-data-dir="$HERE/automation_profile" \
  --disable-renderer-backgrounding --disable-background-timer-throttling --disable-backgrounding-occluded-windows \
  --no-first-run --no-default-browser-check about:blank about:blank >/dev/null 2>&1
for i in $(seq 1 30); do sleep 1; curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1 && { echo "BMS Chrome ready (hidden)"; exit 0; }; done
echo "BMS Chrome did not start"; exit 1
