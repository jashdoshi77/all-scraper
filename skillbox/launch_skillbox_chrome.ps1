# Launcher for the Skillbox scraping browser (own profile: skillbox_profile, debug port 9224).
# Sign in to Skillbox once in the window it opens. If the browser is already
# running it is NEVER restarted (a restart can lose the sign-in).
$here = $PSScriptRoot
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$profileDir = "$here\skillbox_profile"

$running = $false
try {
    Invoke-WebRequest -Uri "http://localhost:9224/json/version" -UseBasicParsing -TimeoutSec 3 | Out-Null
    $running = $true
} catch {}

if (-not $running) {
    # The sign-in profile used to live one folder up. If it is still there (it could
    # not be moved while its Chrome was open) and Chrome is not running, bring it in.
    $oldProfile = "$(Split-Path $here -Parent)\skillbox_profile"
    if (-not (Test-Path $profileDir) -and (Test-Path $oldProfile)) { Move-Item $oldProfile $profileDir }
    Start-Process -FilePath $chrome -ArgumentList "--remote-debugging-port=9224", "--enable-unsafe-extension-debugging", "--user-data-dir=`"$profileDir`"", "--no-first-run", "--no-default-browser-check", "--restore-last-session", "https://www.skillboxes.com/events-mumbai"
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            Invoke-WebRequest -Uri "http://localhost:9224/json/version" -UseBasicParsing -TimeoutSec 2 | Out-Null
            $running = $true
            break
        } catch {}
    }
}
if ($running) {
    & "$(Split-Path $here -Parent)\.venv\Scripts\python.exe" "$here\load_skillbox_extension.py"
    Write-Output "Skillbox browser ready on port 9224 (sign in to Skillbox in it if needed)."
}
else { Write-Output "Skillbox browser did not start." }
