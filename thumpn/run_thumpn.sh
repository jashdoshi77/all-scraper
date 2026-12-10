#!/bin/bash
# Runs the thumpN fee scraper unattended on the Mac, in the background, without ever showing a window:
#  - the scraping Chrome is started hidden (open -g -j) and its single tab is reused, so focus never moves
#  - caffeinate keeps the Mac awake; an exit code 75 (hang) or any crash restarts it, progress is saved per event
#  - a normal exit is only accepted when no event is still open (else restart, max 8 rounds without progress)
# Start:  nohup thumpn/run_thumpn.sh > /dev/null 2>&1 &         Log: thumpn/thumpn_run.log
cd "$(dirname "$0")/.." || exit 1
LOG=thumpn/thumpn_run.log
thumpn/launch_thumpn_chrome.sh >/dev/null 2>&1
thumpn/watchdog.sh &
quick=0; stalled=0; last_open=999999
for run in $(seq 1 500); do
  start=$(date +%s)
  caffeinate -dimsu .venv/bin/python -u thumpn/thumpn_fees.py "$@" >> $LOG 2>&1
  code=$?; elapsed=$(( $(date +%s) - start ))
  if [ $code -eq 0 ]; then
    open=$(.venv/bin/python thumpn/open_events.py 2>/dev/null || echo 0)
    if [ "${open:-0}" -le 0 ]; then echo "Scraper finished and nothing is left open (exit 0)." | tee -a $LOG; exit 0; fi
    if [ "$open" -ge "$last_open" ]; then stalled=$((stalled+1)); else stalled=0; fi
    last_open=$open
    [ $stalled -ge 8 ] && { echo "$open event(s) still open, no progress for 8 rounds - stopping." | tee -a $LOG; exit 0; }
    echo "--- exited normally but $open event(s) still open; restarting in 60s ---" >> $LOG; sleep 60; continue
  fi
  [ $elapsed -lt 120 ] && quick=$((quick+1)) || quick=0
  [ $quick -ge 3 ] && { echo "Failing immediately 3 times in a row (exit $code) - check $LOG (signed in?)." | tee -a $LOG; exit $code; }
  echo "--- scraper exited with $code; restarting in 30s (restart #$run) ---" >> $LOG; sleep 30
  thumpn/launch_thumpn_chrome.sh >/dev/null 2>&1
done
