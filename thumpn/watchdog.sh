#!/bin/bash
# Kills the thumpN scraper if its log is silent for 15 minutes; run_thumpn.sh then restarts it.
cd "$(dirname "$0")/.." || exit 1
while true; do
  sleep 60
  pgrep -f "[t]humpn/thumpn_fees.py" >/dev/null || { pgrep -f "[t]humpn/run_thumpn.sh" >/dev/null || exit 0; continue; }
  age=$(( $(date +%s) - $(stat -f %m thumpn/thumpn_run.log) ))
  if [ $age -gt 900 ]; then
    echo "$(date +%H:%M:%S) watchdog: log silent ${age}s - killing the stuck scraper" >> thumpn/thumpn_run.log
    pkill -f "[t]humpn/thumpn_fees.py"; sleep 60
  fi
done
