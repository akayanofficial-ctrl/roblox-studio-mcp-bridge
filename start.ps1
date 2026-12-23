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

Write-Host "Starting roblox-studio-mcp-bridge on http://${BindHost}:${Port} ..." -ForegroundColor Green
python @argsList
