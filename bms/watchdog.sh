#!/bin/bash
# Kills the theatre scraper if its log has not changed for 15 minutes (hung browser call, etc.).
# bms/run_theatre.sh then restarts it, and it resumes from saved progress. Pauses after a rate limit log a
# heartbeat every ~2 minutes, so a healthy pause never looks stale.
cd "$(dirname "$0")" || exit 1
while true; do
  sleep 60
  pgrep -f "[b]ms/theatre_fees.py" >/dev/null || { pgrep -f "[b]ms/run_theatre.sh" >/dev/null || exit 0; continue; }
  age=$(( $(date +%s) - $(stat -f %m theatre_run.log) ))
  if [ $age -gt 900 ]; then
    echo "$(date +%H:%M:%S) watchdog: log silent for ${age}s - killing the stuck scraper" >> theatre_run.log
    pkill -f "[b]ms/theatre_fees.py"
    sleep 120
  fi
done
