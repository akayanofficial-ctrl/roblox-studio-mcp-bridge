param(
    [string]$BindHost = "",
    [int]$Port = 8765,
    [string]$McpPath = ""
)

$ErrorActionPreference = "Stop"

# Auto-detect Tailscale IPv4 if available and no host was passed
if (-not $BindHost) {
    $ts = Get-Command tailscale -ErrorAction SilentlyContinue
    if ($ts) {
        try {
            $ip = (tailscale ip -4 | Select-Object -First 1).Trim()
            if ($ip) {
                $BindHost = $ip
                Write-Host "Detected Tailscale IPv4: $BindHost" -ForegroundColor Cyan
            }
        } catch {}
    }
}

if (-not $BindHost) {
    $BindHost = "127.0.0.1"
    Write-Host "Tailscale IP not found; binding to 127.0.0.1 (local only)." -ForegroundColor Yellow
    Write-Host "Install/connect Tailscale or pass -BindHost <YOUR_PRIVATE_IP> to reach it from your phone." -ForegroundColor Yellow
}

$argsList = @("server.py", "--host", $BindHost, "--port", "$Port")
if ($McpPath) {
    $argsList += @("--mcp-path", $McpPath)
}

function Find-RealPython {
    # 1. Try explicit Python installations first (avoiding Microsoft Store stub)
    $candidates = @()
    foreach ($cmdName in @("python", "python3")) {
        $found = Get-Command $cmdName -All -ErrorAction SilentlyContinue
        foreach ($c in $found) {
            if ($c.Source -and $c.Source -notlike "*\Microsoft\WindowsApps\*") {
                $candidates += $c.Source
            }
        }
    }
    $searchPatterns = @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "$env:ProgramFiles\Python3*\python.exe",
        "C:\Python3*\python.exe",
        "C:\hostedtoolcache\windows\Python\3.*\x64\python.exe"
    )
    foreach ($pattern in $searchPatterns) {
        $hits = Get-Item -Path $pattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending
        foreach ($h in $hits) { $candidates += $h.FullName }
    }
    foreach ($exe in $candidates) {
        if (Test-Path $exe) {
            try {
                $null = & $exe --version 2>&1
                if ($LASTEXITCODE -eq 0) { return @{ Exe = $exe; Prefix = @() } }
            } catch {}
        }
    }
    # 2. Fallback to Python Launcher (py -3)
    if (Get-Command "py" -ErrorAction SilentlyContinue) {
        try {
            $null = & py -3 --version 2>&1
            if ($LASTEXITCODE -eq 0) { return @{ Exe = "py"; Prefix = @("-3") } }
        } catch {}
    }
    return $null
}

$py = Find-RealPython
if (-not $py) {
    Write-Host "ERROR: Real Python 3 not found (only the Microsoft Store stub exists)." -ForegroundColor Red
    Write-Host "Install Python via: winget install --id Python.Python.3.12 -e" -ForegroundColor Yellow
    exit 1
}

Write-Host "Using Python: $($py.Exe) $($py.Prefix -join ' ')" -ForegroundColor Cyan
Write-Host "Starting roblox-studio-mcp-bridge on http://${BindHost}:${Port} ..." -ForegroundColor Green
& $py.Exe @($py.Prefix + $argsList)
