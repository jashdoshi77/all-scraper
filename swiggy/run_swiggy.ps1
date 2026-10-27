# Runs the Swiggy fee scraper and restarts it if it hangs (exit code 75).
# Progress is saved per event, so every restart resumes where it left off.
# Never touches the browser itself.
$here = $PSScriptRoot
$python = "$(Split-Path $here -Parent)\.venv\Scripts\python.exe"
$env:PYTHONIOENCODING = 'utf-8'
Set-Location $here
for ($run = 1; $run -le 60; $run++) {
    & $python -u "$here\swiggy_scenes_fees.py" --no-extension-load @args
    $code = $LASTEXITCODE
    if ($code -ne 75) { break }
    Write-Output "--- restart #$run after a hang ---"
    Start-Sleep -Seconds 5
}
Write-Output "Scraper finished (exit code $code)."
