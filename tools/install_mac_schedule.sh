#!/bin/bash
# Installs the 11:30 daily laptop job (launchd). launchd runs a job it missed while the Mac slept as soon as the Mac wakes.
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PL=~/Library/LaunchAgents/com.alldaily.laptop.plist
cat > "$PL" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.alldaily.laptop</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$HERE/tools/mac_daily.sh</string></array>
<key>StartCalendarInterval</key><dict><key>Hour</key><integer>11</integer><key>Minute</key><integer>30</integer></dict>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
</dict></plist>
P
launchctl unload "$PL" 2>/dev/null; launchctl load "$PL" && echo "installed: runs daily at 11:30 (Mac local time)"
echo
echo "To make it run with the lid CLOSED (needs your password, run once in Terminal):"
echo "  sudo pmset -a disablesleep 1           # Mac stays awake with the lid shut (keep it plugged in; undo: sudo pmset -a disablesleep 0)"
echo "  sudo pmset repeat wakeorpoweron MTWRFSU 11:25:00   # also wakes it at 11:25 if it was asleep"
