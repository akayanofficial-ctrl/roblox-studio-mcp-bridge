param(
    [int]$Port = 8765,
    [switch]$SkipAutoStart,
    [switch]$SkipSkill
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=== Roblox Studio MCP Bridge — One-Time Setup ===" -ForegroundColor Cyan

function Ensure-WingetPackage {
    param([string]$CommandName, [string]$PackageId, [string]$Label)
    if (Get-Command $CommandName -ErrorAction SilentlyContinue) {
        Write-Host "[OK] $Label already installed" -ForegroundColor Green
        return
    }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host "[WARN] $Label missing and winget not available. Install manually: $PackageId" -ForegroundColor Yellow
        return
    }
    Write-Host "[INSTALL] $Label ($PackageId)..." -ForegroundColor Cyan
    winget install --id $PackageId --accept-source-agreements --accept-package-agreements -e
}

# 1. Prerequisites
Ensure-WingetPackage -CommandName "python" -PackageId "Python.Python.3.12" -Label "Python 3.12"
Ensure-WingetPackage -CommandName "ffmpeg" -PackageId "Gyan.FFmpeg" -Label "ffmpeg"
Ensure-WingetPackage -CommandName "git"    -PackageId "Git.Git" -Label "Git"

# 2. Check Roblox Studio & StudioMCP.exe
$studioRoot = Join-Path $env:LOCALAPPDATA "Roblox\Versions"
$mcpExe = $null
if (Test-Path $studioRoot) {
    $mcpExe = Get-ChildItem -Path $studioRoot -Recurse -Filter "StudioMCP.exe" -ErrorAction SilentlyContinue |
              Sort-Object LastWriteTime -Descending |
              Select-Object -First 1
}
if ($mcpExe) {
    Write-Host "[OK] Found StudioMCP.exe: $($mcpExe.FullName)" -ForegroundColor Green
} else {
    Write-Host "[WARN] StudioMCP.exe not found in $studioRoot." -ForegroundColor Yellow
    Write-Host "       Install Roblox Studio and sign in once before starting the bridge." -ForegroundColor Yellow
}

# 3. Install or update the roblox-in-this-town skill
if (-not $SkipSkill -and (Get-Command git -ErrorAction SilentlyContinue)) {
    $skillsRoot = Join-Path $env:USERPROFILE ".gemini\config\skills"
    $skillDir = Join-Path $skillsRoot "roblox-in-this-town"
    New-Item -ItemType Directory -Path $skillsRoot -Force | Out-Null
    if (Test-Path (Join-Path $skillDir ".git")) {
        Write-Host "[UPDATE] Pulling latest roblox-in-this-town skill..." -ForegroundColor Cyan
        git -C $skillDir pull --ff-only
    } elseif (-not (Test-Path $skillDir)) {
        Write-Host "[INSTALL] Cloning roblox-in-this-town skill..." -ForegroundColor Cyan
        git clone https://github.com/29Sandesh/roblox-in-this-town.git $skillDir
    }
}

# 4. Firewall rule (Private profile only — never Public)
$ruleName = "Roblox MCP Bridge (Private)"
if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
    try {
        New-NetFirewallRule -DisplayName $ruleName `
            -Direction Inbound -Protocol TCP -LocalPort $Port `
            -Action Allow -Profile Private | Out-Null
        Write-Host "[OK] Added Private-profile firewall rule for TCP $Port" -ForegroundColor Green
    } catch {
        Write-Host "[WARN] Run PowerShell as Administrator if you need the firewall rule for TCP $Port." -ForegroundColor Yellow
    }
} else {
    Write-Host "[OK] Firewall rule already exists" -ForegroundColor Green
}

# 5. Ensure persistent Bearer token exists
$tokenPath = Join-Path $RepoDir ".bridge_token"
if (-not (Test-Path $tokenPath)) {
    $bytes = New-Object byte[] 24
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $token = [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_").TrimEnd("=")
    Set-Content -Path $tokenPath -Value $token -Encoding ascii
    Write-Host "[OK] Generated Bearer token in .bridge_token" -ForegroundColor Green
} else {
    $token = (Get-Content -Path $tokenPath -Raw).Trim()
    Write-Host "[OK] Reusing existing Bearer token in .bridge_token" -ForegroundColor Green
}

# 6. Auto-start on logon via Task Scheduler
if (-not $SkipAutoStart) {
    $taskName = "RobloxStudioMCPBridge"
    $startScript = Join-Path $RepoDir "start.ps1"
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$startScript`" -Port $Port" `
        -WorkingDirectory $RepoDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    try {
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
        Write-Host "[OK] Registered auto-start task '$taskName' (runs at logon)" -ForegroundColor Green
    } catch {
        Write-Host "[WARN] Could not register Scheduled Task: $_" -ForegroundColor Yellow
    }
}

# 7. Print connection info for AntiGem
$tsHost = "127.0.0.1"
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    try {
        $ip = (tailscale ip -4 | Select-Object -First 1).Trim()
        if ($ip) { $tsHost = $ip }
    } catch {}
}

Write-Host ""
Write-Host "=== Ready ===" -ForegroundColor Green
Write-Host "MCP URL : http://${tsHost}:${Port}/mcp"
Write-Host "Token   : $token"
Write-Host ""
Write-Host "Reminder: In Roblox Studio, set StarterPlayer > AvatarJointUpgrade = Disabled"
Write-Host "          and keep the Studio window visible while rendering frames."
Write-Host ""
Write-Host "Start now: powershell -ExecutionPolicy Bypass -File `"$RepoDir\start.ps1`" -Port $Port"
