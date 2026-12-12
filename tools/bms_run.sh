#!/bin/bash
# Runs the BMS job with BMS_WORKERS parallel workers (default 1; each reads its own share of the event pages in its own tab) and
# restarts the group if its log is silent for 8 minutes. Stops when every worker ended normally (exit 0) or BMS showed a block
# page (exit 2: no hammering). Progress is saved as it goes, so a restart only repeats a few events.
cd "$(dirname "$0")/.." || exit 1
LOG=${1:-tools/bms_run.log}
N=${BMS_WORKERS:-1}
touch "$LOG"
while true; do
  pids=()
  for k in $(seq 0 $((N-1))); do
    BMS_SHARD=$k/$N BMS_HOURS=${BMS_HOURS:-24} .venv/bin/python daily/bms_daily.py >>"$LOG" 2>&1 &
    pids+=($!)
    sleep 5
  done
  caffeinate -i -m -w ${pids[0]} &
  while true; do
    alive=0; for p in "${pids[@]}"; do kill -0 $p 2>/dev/null && alive=1; done
    [ $alive -eq 0 ] && break
    sleep 30
    age=$(( $(date +%s) - $(stat -f %m "$LOG") ))
    if [ "$age" -gt 480 ]; then
      echo "[watchdog] no progress for ${age}s: restarting the workers" >>"$LOG"
      for p in "${pids[@]}"; do kill $p 2>/dev/null; done; sleep 3; for p in "${pids[@]}"; do kill -9 $p 2>/dev/null; done
      break
    fi
  done
  bad=0; for p in "${pids[@]}"; do wait $p 2>/dev/null; rc=$?; { [ $rc -eq 0 ] || [ $rc -eq 2 ]; } || bad=1; done
  if [ $bad -eq 0 ]; then echo "[watchdog] all workers ended normally" >>"$LOG"; break; fi
  sleep 10
done
