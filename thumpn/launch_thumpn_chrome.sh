#!/bin/bash
# Mac launcher for the thumpN scraping Chrome: own profile (thumpn/thumpn_profile), debug port 9227.
# First time:   FOREGROUND=1 thumpn/launch_thumpn_chrome.sh  (visible, to log in). Normal use: hidden in the background.
# If this Chrome is already running it is left alone (a restart could lose the login).
HERE="$(cd "$(dirname "$0")" && pwd)"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PORT=9227
if curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1; then
  echo "thumpN Chrome already running on port $PORT."; exit 0
fi
# Cloudflare blocks --headless, so this is a normal Chrome, but started HIDDEN and IN THE BACKGROUND
# (open -g -j): it never takes focus or shows a window. FOREGROUND=1 shows it (for logging in).
FLAGS="-g -j"
[ "$FOREGROUND" = "1" ] && FLAGS=""
open $FLAGS -n -a "Google Chrome" --args \
  --disable-renderer-backgrounding --disable-background-timer-throttling --disable-backgrounding-occluded-windows \
  --remote-debugging-port=$PORT --user-data-dir="$HERE/thumpn_profile" \
  --no-first-run --no-default-browser-check "https://thumpn.com/" >/dev/null 2>&1
for i in $(seq 1 30); do
  sleep 1
  if curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1; then
    echo "thumpN Chrome ready on port $PORT."; exit 0
  fi
done
echo "thumpN Chrome did not start."; exit 1
