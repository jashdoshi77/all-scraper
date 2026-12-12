#!/bin/bash
# Daily laptop job (the platforms GitHub's servers cannot reach): District now, BMS when its job exists.
# Scrapes -> merges into the master CSV(s) -> commits and pushes to the all-scraper repo. Started by launchd at 11:30.
cd "$(dirname "$0")/.." || exit 1
LOG=tools/mac_daily.log
exec >>"$LOG" 2>&1
echo "=== $(date '+%Y-%m-%d %H:%M:%S') mac daily start ==="
PY=.venv/bin/python
REMOTE=$(git remote | grep -x all-scraper || git remote | head -1)
git pull --rebase --autostash -q "$REMOTE" main || echo "pull failed (continuing with the local copy)"
# keep the Mac awake for the length of the job (does not stop a lid-close sleep; see tools/install_mac_schedule.sh)
caffeinate -i -w $$ &
for i in 1 2 3 4 5 6; do curl -s -m 5 -o /dev/null https://www.google.com && break; sleep 20; done   # wait for wifi after a wake
$PY daily/district_daily.py || echo "district job exited with an error"
# BMS: Monday-Friday only, with a hidden Google Chrome (never takes focus, closed again afterwards)
if pgrep -f "daily/bms_daily.py" >/dev/null; then echo "a BMS run is already in progress: not starting a second one"
elif [ "$(date +%u)" -le 5 ]; then
  bash bms/launch_bms_chrome.sh && { BMS_WORKERS=2 bash tools/bms_run.sh tools/mac_daily.log || echo "bms job exited with an error"; }
  pkill -f "user-data-dir=$PWD/bms/automation_profile" 2>/dev/null
else echo "weekend: BMS skipped"; fi
git add district; [ -f bms/bms_master.csv ] && git add bms/bms_master.csv
if git diff --cached --quiet; then echo "nothing new to commit"; else
  git commit -qm "laptop daily (district/bms): $(date +%F)"
  ok=0; for i in 1 2 3 4 5 6; do git pull --rebase --autostash -q "$REMOTE" main && git push -q "$REMOTE" main && ok=1 && break; sleep 15; done
  [ $ok = 1 ] && echo "pushed" || echo "PUSH FAILED"
fi
echo "=== done $(date '+%H:%M:%S') ==="
