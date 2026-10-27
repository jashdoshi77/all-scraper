# Launcher for the SortMyScene scraping browser (own profile: sortmyscene_profile, debug port 9225).
# Sign in to SortMyScene once in the window it opens. If the browser is already
# running it is NEVER restarted (a restart can lose the sign-in).
$here = $PSScriptRoot
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$profileDir = "$here\sortmyscene_profile"

$running = $false
try {
    Invoke-WebRequest -Uri "http://localhost:9225/json/version" -UseBasicParsing -TimeoutSec 3 | Out-Null
    $running = $true
} catch {}

if (-not $running) {
    Start-Process -FilePath $chrome -ArgumentList "--remote-debugging-port=9225", "--enable-unsafe-extension-debugging", "--user-data-dir=`"$profileDir`"", "--no-first-run", "--no-default-browser-check", "--restore-last-session", "https://www.sortmyscene.com/"
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            Invoke-WebRequest -Uri "http://localhost:9225/json/version" -UseBasicParsing -TimeoutSec 2 | Out-Null
            $running = $true
            break
        } catch {}
    }
}
if ($running) {
    $loader = "$here\load_sortmyscene_extension.py"
    if (Test-Path $loader) { & "$(Split-Path $here -Parent)\.venv\Scripts\python.exe" $loader }
    Write-Output "SortMyScene browser ready on port 9225 (sign in to SortMyScene in it if needed)."
}
else { Write-Output "SortMyScene browser did not start." }
