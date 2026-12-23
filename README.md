# roblox-studio-mcp-bridge

A zero-dependency Python 3.10+ bridge that exposes **Roblox Studio's built-in `StudioMCP.exe`** over a **private network (Tailscale)** so you can control Roblox Studio on your Windows cloud PC from your phone / AntiGem.

- **Single StudioMCP owner:** safely shares one `StudioMCP.exe` stdio JSON-RPC 2.0 connection across HTTP clients.
- **MCP Streamable HTTP (`/mcp`)** + simple REST helpers (`/health`, `/studios`, `/luau`, `/capture`).
- **Bearer token auth** required on every endpoint except `/health`.
- **No pip installs required** (Python standard library only).

## 1. One-Time Automatic Setup (Windows Cloud PC)

1. Open **Roblox Studio** on the cloud PC:
   - Save your Baseplate/place file under a clear name.
   - Set **`StarterPlayer > AvatarJointUpgrade = Disabled`**.
   - Keep **Roblox Studio visible** (do not minimize it when capturing screenshots/frames).
2. Install **Tailscale** on both your **cloud PC** and your **phone**, and sign in to the same Tailscale account.
3. Run the one-time setup script inside this repo (installs Python/ffmpeg/Git if missing, installs/updates the `roblox-in-this-town` skill, creates your persistent Bearer token, adds a **Private-profile** firewall rule, and registers auto-start on logon):

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

To start it immediately without logging out (or manually anytime):

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

`start.ps1` auto-detects your Tailscale IPv4 (`100.x.y.z`), auto-detects the newest `%LOCALAPPDATA%\Roblox\Versions\*\StudioMCP.exe`, reuses `.bridge_token`, and prints:

```text
MCP endpoint:    http://100.x.y.z:8765/mcp
Health endpoint: http://100.x.y.z:8765/health
Bearer token:    <your-token>
```

## 2. Connect from Phone / AntiGem

In AntiGem, open **App Settings → MCP** and add a remote HTTP MCP server:
- **URL:** `http://100.x.y.z:8765/mcp`
- **Header:** `Authorization: Bearer <your-token>`

### Quick CLI Test (from Termux or any machine on Tailscale)

```bash
python3 client.py --url http://100.x.y.z:8765 health
python3 client.py --url http://100.x.y.z:8765 --token "<your-token>" studios
python3 client.py --url http://100.x.y.z:8765 --token "<your-token>" luau "return 1 + 1"
python3 client.py --url http://100.x.y.z:8765 --token "<your-token>" capture -o frame.jpg
```

## 3. Endpoints

| Method & Path | Auth | Description |
|---|---|---|
| `GET /health` | None | Bridge + `StudioMCP` process status |
| `POST /mcp` | Bearer | MCP Streamable HTTP JSON-RPC 2.0 proxy |
| `POST /rpc` | Bearer | Raw JSON-RPC 2.0 passthrough |
| `GET /studios` | Bearer | Calls `list_roblox_studios` |
| `POST /luau` | Bearer | Executes Luau (`{"code": "...", "studio_id": "...", "datamodel_type": "Edit"}`) |
| `POST /capture` | Bearer | Calls `screen_capture` (`?raw=1` returns raw JPEG bytes) |

## Security Notes

- **Never** bind to `0.0.0.0` with public port forwarding. Always use **Tailscale** or a private VPN.
- Keep `.bridge_token` private (it is in `.gitignore`).
- Pass `--token` or `BRIDGE_TOKEN` env var if you want to rotate/manage the token yourself.

## Local Smoke Test (no Roblox Studio needed)

```bash
python3 server.py --host 127.0.0.1 --port 8765 --token test-token --mock
python3 client.py --url http://127.0.0.1:8765 --token test-token tools
```
