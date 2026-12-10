$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$parentDir = Split-Path -Parent $repoRoot
$pythonExe = "C:\Users\admin\AppData\Local\Programs\Python\Python314\python.exe"
if (-not (Test-Path $pythonExe)) {
    $pythonExe = "python"
}

$logDir = Join-Path $parentDir "logs"
if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}
$logFile = Join-Path $logDir "gyung_monitor_sync.log"

$patPath = if ($env:GITHUB_PAT_FILE) { $env:GITHUB_PAT_FILE } else { Join-Path $parentDir "github api.txt" }
$saPath = if ($env:GOOGLE_SERVICE_ACCOUNT_FILE) { $env:GOOGLE_SERVICE_ACCOUNT_FILE } else { Join-Path $parentDir "model-almanac-352905-3e5d4cd89f7d.json" }
$envFile = Join-Path $repoRoot ".env"

if (Test-Path $envFile) {
    foreach ($line in (Get-Content -LiteralPath $envFile -Encoding UTF8)) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        $idx = $trimmed.IndexOf("=")
        if ($idx -gt 0) {
            $k = $trimmed.Substring(0, $idx).Trim()
            $v = $trimmed.Substring($idx + 1).Trim().Trim('"').Trim("'")
            [System.Environment]::SetEnvironmentVariable($k, $v, "Process")
        }
    }
}

function Write-Log([string]$msg) {
    $line = "[" + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + "] " + $msg
    Write-Output $line
    Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
}

function Invoke-LoggedCommand([scriptblock]$Cmd, [string]$FailMessage) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Cmd 2>&1 | ForEach-Object { Write-Log "$_" }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) {
        Write-Log "[ERROR] $FailMessage (exit=$code)"
        exit $code
    }
}

Set-Location $repoRoot

Write-Log "[1/4] Syncing latest main..."
Invoke-LoggedCommand { git pull --rebase origin main } "git pull --rebase failed"

Write-Log "[2/4] Running Gyeongdangi landing + Naver + Google Ads monitor (Korean IP)..."
Invoke-LoggedCommand { & $pythonExe scripts/run_monitor.py --only all } "run_monitor.py failed"

if (Test-Path $saPath) {
    Write-Log "[3/4] Syncing Google Sheet (model-almanac)..."
    $env:GOOGLE_SERVICE_ACCOUNT_FILE = $saPath
    Invoke-LoggedCommand { & $pythonExe scripts/sync_gsheet.py } "sync_gsheet.py failed"
} else {
    Write-Log "[3/4] Service account file not found at $saPath, skipping Google Sheet sync."
}

Write-Log "[4/4] Checking Git diffs..."
$prev = $ErrorActionPreference
$ErrorActionPreference = "Continue"
git add snapshots/ reports/ 2>$null
git diff --cached --quiet
$hasChanges = ($LASTEXITCODE -ne 0)
$ErrorActionPreference = $prev

if (-not $hasChanges) {
    Write-Log "No snapshot or report changes to commit."
    exit 0
}

Invoke-LoggedCommand { git commit -m ("chore(monitor): local Korean-IP update (" + (Get-Date -Format "yyyy-MM-dd HH:mm KST") + ")") } "git commit failed"
if (-not (Test-Path $patPath)) {
    Write-Log "[WARN] PAT file not found at $patPath; committed locally only."
    exit 0
}

$pat = (Get-Content -LiteralPath $patPath -Raw).Trim()
$b64 = [System.Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes("x-access-token:$pat"))
try {
    Invoke-LoggedCommand { git -c credential.helper= -c "http.extraheader=AUTHORIZATION: basic $b64" push origin main } "git push failed"
} finally {
    Remove-Variable pat, b64 -ErrorAction SilentlyContinue
}
Write-Log "[DONE] Local Korean-IP sync pushed to origin/main."
