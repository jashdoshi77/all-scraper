#!/bin/bash
# Opens a platform's own Chrome profile with the debug port its scraper uses.
#   daily/launch_platform_chrome.sh sortmyscene|skillbox|swiggy|offlyn      (visible: use it to log in once)
#   BACKGROUND=1 daily/launch_platform_chrome.sh skillbox                   (hidden, never takes focus)
HERE="$(cd "$(dirname "$0")/.." && pwd)"
case "$1" in
  sortmyscene) PORT=9225; URL="https://www.sortmyscene.com/";;
  skillbox)    PORT=9224; URL="https://www.skillboxes.com/";;
  swiggy)      PORT=9223; URL="https://www.swiggy.com/scenes/music/mahadub-festival-2027/goa/100131405";;
  offlyn)      PORT=9226; URL="https://offlyn.life/";;
  *) echo "usage: $0 sortmyscene|skillbox|swiggy|offlyn"; exit 1;;
esac
if curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1; then echo "$1 Chrome already running on $PORT"; exit 0; fi
FLAGS="-n"; [ "$BACKGROUND" = "1" ] && FLAGS="-g -j -n"
open $FLAGS -a "Google Chrome" --args --remote-debugging-port=$PORT --user-data-dir="$HERE/$1/${1}_profile" \
  --disable-renderer-backgrounding --disable-background-timer-throttling --disable-backgrounding-occluded-windows \
  --no-first-run --no-default-browser-check "$URL" >/dev/null 2>&1
for i in $(seq 1 30); do sleep 1; curl -s "http://localhost:$PORT/json/version" >/dev/null 2>&1 && { echo "$1 Chrome ready on $PORT"; exit 0; }; done
echo "$1 Chrome did not start"; exit 1
