# Launches a dedicated Chrome profile (separate from your normal browsing
# profile) with remote debugging enabled, so our Python script can attach to
# it via CDP. This profile persists across runs: log into BookMyShow once,
# and the extension + your login stay saved here.

$chromePath = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$profileDir = "$PSScriptRoot\automation_profile"
$extensionDir = "$PSScriptRoot\extension"

& $chromePath `
  --remote-debugging-port=9222 `
  --user-data-dir="$profileDir" `
  --load-extension="$extensionDir" `
  --no-first-run `
  --no-default-browser-check `
  "https://in.bookmyshow.com"
