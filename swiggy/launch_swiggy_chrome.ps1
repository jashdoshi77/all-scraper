# One-step launcher for the Swiggy scraping browser (like launch_automation_chrome.ps1
# for BookMyShow). Uses its own signed-in profile (swiggy_profile), opens it with
# remote debugging on port 9223, and loads the Swiggy Fee Logger extension.
#
# If the browser is already running it is NEVER restarted (a restart can lose the
# sign-in) - it only makes sure the extension is loaded.
$here = $PSScriptRoot
$python = "$(Split-Path $here -Parent)\.venv\Scripts\python.exe"
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$profileDir = "$here\swiggy_profile"

$running = $false
try {
    Invoke-WebRequest -Uri "http://localhost:9223/json/version" -UseBasicParsing -TimeoutSec 3 | Out-Null
    $running = $true
} catch {}

if (-not $running) {
    & $python "$here\prepare_swiggy_profile.py"
    $chromeArgs = "--remote-debugging-port=9223 --enable-unsafe-extension-debugging --user-data-dir=`"$profileDir`" --no-first-run --no-default-browser-check --restore-last-session https://www.swiggy.com/scenes/music/dhvani-bhanushali-live-in-bengaluru/bangalore/100116066"
    Start-Process -FilePath $chrome -ArgumentList $chromeArgs
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            Invoke-WebRequest -Uri "http://localhost:9223/json/version" -UseBasicParsing -TimeoutSec 2 | Out-Null
            $running = $true
            break
        } catch {}
    }
}

if ($running) {
    & $python "$here\load_swiggy_extension.py"
    Write-Output "Swiggy browser ready on port 9223."
} else {
    Write-Output "Swiggy browser did not start."
}
