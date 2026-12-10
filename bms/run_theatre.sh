#!/bin/bash
# Runs the theatre + comedy scraper so that it survives a Mac going to sleep and any crash, and only stops when
# everything has been done:
#  - caffeinate keeps the Mac (and display) awake while it runs
#  - an error exit (crash, lost Chrome connection, watchdog kill) restarts it after a minute; progress is saved
#  - a NORMAL exit is only accepted when no event is still open; otherwise it is restarted (up to 8 rounds in a
#    row with no progress, so it cannot loop forever)
#  - stops after 3 quick failures in a row (e.g. you are not signed in)
# Usage:  bms/run_theatre.sh            (from anywhere)
cd "$(dirname "$0")/.." || exit 1
export BMS_SEAT_GAP="${BMS_SEAT_GAP:-240}"          # one seat-map event every 4 minutes keeps BookMyShow from limiting us
bms/launch_automation_chrome.sh >/dev/null 2>&1     # no-op if the automation Chrome is already running
quick=0; stalled=0; last_open=999999
for run in $(seq 1 500); do
  start=$(date +%s)
  caffeinate -dimsu .venv/bin/python -u bms/theatre_fees.py "$@" >> bms/theatre_run.log 2>&1
  code=$?
  elapsed=$(( $(date +%s) - start ))
  if [ $code -eq 0 ]; then
    open=$(.venv/bin/python bms/open_events.py 2>/dev/null || echo 0)
    if [ "${open:-0}" -le 0 ]; then echo "Scraper finished and nothing is left open (exit 0)." | tee -a bms/theatre_run.log; exit 0; fi
    if [ "$open" -ge "$last_open" ]; then stalled=$((stalled+1)); else stalled=0; fi
    last_open=$open
    [ $stalled -ge 8 ] && { echo "$open event(s) still open but no progress for 8 rounds - stopping." | tee -a bms/theatre_run.log; exit 0; }
    echo "--- scraper exited normally but $open event(s) are still open; restarting in 120s ---" >> bms/theatre_run.log
    sleep 120; continue
  fi
  if [ $elapsed -lt 120 ]; then quick=$((quick+1)); else quick=0; fi
  [ $quick -ge 3 ] && { echo "Failing immediately 3 times in a row (exit $code) - check bms/theatre_run.log (signed in?)." | tee -a bms/theatre_run.log; exit $code; }
  echo "--- scraper exited with $code; restarting in 60s (restart #$run) ---" >> bms/theatre_run.log
  sleep 60
  bms/launch_automation_chrome.sh >/dev/null 2>&1
done
