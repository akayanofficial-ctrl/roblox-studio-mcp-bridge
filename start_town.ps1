param(
    [int]$Port = 8766,
    [string]$TownDir = "$env:USERPROFILE\Desktop\town-story-engine"
)

$ErrorActionPreference = "Stop"

# Auto-clone town-story-engine if missing
if (-not (Test-Path $TownDir)) {
    Write-Host "Cloning SandeshYaar/town-story-engine into $TownDir ..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Path (Split-Path -Parent $TownDir) -Force | Out-Null
    git clone https://github.com/SandeshYaar/town-story-engine.git $TownDir
}

# Find real Python (skip Microsoft Store stub)
$pyExe = $null
foreach ($c in (Get-Command python,python3 -All -ErrorAction SilentlyContinue)) {
    if ($c.Source -and $c.Source -notlike "*\Microsoft\WindowsApps\*") {
        $pyExe = $c.Source; break
    }
}
if (-not $pyExe) {
    foreach ($pat in @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "$env:ProgramFiles\Python3*\python.exe",
        "C:\Python3*\python.exe",
        "C:\hostedtoolcache\windows\Python\3.*\x64\python.exe"
    )) {
        $hit = Get-Item -Path $pat -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
        if ($hit) { $pyExe = $hit.FullName; break }
    }
}

if ($pyExe) {
    Write-Host "Using Python: $pyExe" -ForegroundColor Cyan
    & $pyExe town_bridge.py --host 127.0.0.1 --port $Port --town-dir $TownDir
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 town_bridge.py --host 127.0.0.1 --port $Port --town-dir $TownDir
} else {
    Write-Host "ERROR: Real Python 3 not found." -ForegroundColor Red
    exit 1
}
