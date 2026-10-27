# Launcher for the thumpN scraping browser (own profile: thumpn_profile, debug port 9227).
# thumpN sits behind Cloudflare, which blocks browsers started by automation tools but lets a
# normally launched Chrome through - so this is started like a normal Chrome, then driven over
# the debug port. Log in to thumpN once in the window it opens. If the browser is already
# running it is NEVER restarted (a restart can lose the login).
$here = $PSScriptRoot
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$profileDir = "$here\thumpn_profile"

$running = $false
try {
    Invoke-WebRequest -Uri "http://localhost:9227/json/version" -UseBasicParsing -TimeoutSec 3 | Out-Null
    $running = $true
} catch {}

if (-not $running) {
    Start-Process -FilePath $chrome -ArgumentList "--remote-debugging-port=9227", "--enable-unsafe-extension-debugging", "--user-data-dir=`"$profileDir`"", "--no-first-run", "--no-default-browser-check", "--restore-last-session", "https://thumpn.com/"
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            Invoke-WebRequest -Uri "http://localhost:9227/json/version" -UseBasicParsing -TimeoutSec 2 | Out-Null
            $running = $true
            break
        } catch {}
    }
}
if ($running) {
    $loader = "$here\load_thumpn_extension.py"
    if (Test-Path $loader) { & "$(Split-Path $here -Parent)\.venv\Scripts\python.exe" $loader }
    Write-Output "thumpN browser ready on port 9227 (log in to thumpN in it if needed)."
}
else { Write-Output "thumpN browser did not start." }
