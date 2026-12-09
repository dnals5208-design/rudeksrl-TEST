$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$parentDir = Split-Path -Parent $repoRoot
$pythonExe = "C:\Users\admin\AppData\Local\Programs\Python\Python314\python.exe"
if (-not (Test-Path $pythonExe)) {
    $pythonExe = "python"
}

$patPath = if ($env:GITHUB_PAT_FILE) { $env:GITHUB_PAT_FILE } else { Join-Path $parentDir "github api.txt" }
$saPath = if ($env:GOOGLE_SERVICE_ACCOUNT_FILE) { $env:GOOGLE_SERVICE_ACCOUNT_FILE } else { Join-Path $parentDir "service_account2020.json" }

Set-Location $repoRoot

Write-Output "[1/4] Syncing latest main..."
git pull --rebase origin main

Write-Output "[2/4] Running Gyeongdangi landing + Google Ads monitor (Korean IP)..."
& $pythonExe scripts/run_monitor.py --only all
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (Test-Path $saPath) {
    Write-Output "[3/4] Syncing Google Sheet..."
    $env:GOOGLE_SERVICE_ACCOUNT_FILE = $saPath
    & $pythonExe scripts/sync_gsheet.py
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Output "[3/4] Service account file not found, skipping Google Sheet sync."
}

Write-Output "[4/4] Checking Git diffs..."
git add snapshots/ reports/
git diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    Write-Output "No snapshot or report changes to commit."
    exit 0
}

git commit -m ("chore(monitor): local Korean-IP update (" + (Get-Date -Format "yyyy-MM-dd HH:mm KST") + ")")
if (-not (Test-Path $patPath)) {
    Write-Warning "PAT file not found at $patPath; committed locally only."
    exit 0
}

$pat = (Get-Content -LiteralPath $patPath -Raw).Trim()
$b64 = [System.Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes("x-access-token:$pat"))
try {
    git -c credential.helper= -c "http.extraheader=AUTHORIZATION: basic $b64" push origin main
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Remove-Variable pat, b64 -ErrorAction SilentlyContinue
}
Write-Output "[DONE] Local Korean-IP sync pushed to origin/main."
