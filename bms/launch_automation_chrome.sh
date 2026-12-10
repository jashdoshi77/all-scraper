#!/bin/bash
# Mac launcher: a dedicated Chrome profile (separate from your normal one) with
# remote debugging on port 9222, so the Python scraper can attach over CDP.
# Sign in to BookMyShow once in the window it opens; the login persists in
# bms/automation_profile. If this Chrome is already running it is left alone.
HERE="$(cd "$(dirname "$0")" && pwd)"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PORT=9222

if curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1; then
  echo "BMS Chrome already running on port $PORT."
  exit 0
fi

# HEADLESS=1 bms/launch_automation_chrome.sh  -> no window at all (sign in once WITHOUT it first)
EXTRA=""
[ "$HEADLESS" = "1" ] && EXTRA="--headless=new --window-size=1470,900"

"$CHROME" $EXTRA \
  --disable-renderer-backgrounding \
  --disable-background-timer-throttling \
  --disable-backgrounding-occluded-windows \
  --remote-debugging-port=$PORT \
  --user-data-dir="$HERE/automation_profile" \
  --no-first-run \
  --no-default-browser-check \
  "https://in.bookmyshow.com" >/dev/null 2>&1 &

for i in $(seq 1 30); do
  sleep 1
  if curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1; then
    echo "BMS Chrome ready on port $PORT (sign in to BookMyShow in it if needed)."
    exit 0
  fi
done
echo "BMS Chrome did not start."
exit 1
