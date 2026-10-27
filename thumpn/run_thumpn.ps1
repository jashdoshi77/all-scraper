# Runs the thumpN fee scraper and restarts it if it hangs (exit code 75) or crashes.
# Progress is saved per event, so every restart resumes where it left off.
# Never touches the browser itself.
$here = $PSScriptRoot
$python = "$(Split-Path $here -Parent)\.venv\Scripts\python.exe"
$env:PYTHONIOENCODING = 'utf-8'
Set-Location $here
for ($run = 1; $run -le 60; $run++) {
    & $python -u "$here\thumpn_fees.py" @args
    $code = $LASTEXITCODE
    # 0 = finished (or stopped on purpose: signed out / browser closed), 2 = no browser: do not restart.
    # 75 = hang, anything else = an unexpected crash: restart, progress is saved per event.
    if ($code -eq 0 -or $code -eq 2) { break }
    Write-Output "--- restart #$run (exit code $code) ---"
    Start-Sleep -Seconds 5
}
Write-Output "Scraper finished (exit code $code)."
