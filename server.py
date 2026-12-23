#!/usr/bin/env python3
"""Remote MCP + HTTP bridge for Roblox Studio's built-in StudioMCP server.

Runs on the Windows cloud PC (alongside Roblox Studio) and exposes a single
thread-safe StudioMCP stdio connection over a private network (e.g. Tailscale)
with Bearer token authentication.

Zero third-party dependencies — Python 3.10+ standard library only.
"""

from __future__ import annotations

import argparse
import base64
import glob
import hmac
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
TOKEN_FILE = Path(".bridge_token")


def find_studio_mcp() -> str | None:
    """Auto-detect the newest Roblox StudioMCP.exe on Windows."""
    env_path = os.environ.get("STUDIO_MCP_PATH")
    if env_path and Path(env_path).is_file():
        return env_path

    roots = [
        os.environ.get("LOCALAPPDATA"),
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
    ]
    matches: list[str] = []
    for root in roots:
        if not root:
            continue
        versions_dir = Path(root) / "Roblox" / "Versions"
        if versions_dir.is_dir():
            for pat in ("*/StudioMCP.exe", "*/*/StudioMCP.exe"):
                matches.extend(glob.glob(str(versions_dir / pat)))
    if matches:
        matches.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return matches[0]
    return None


def load_or_create_token(explicit_token: str | None) -> tuple[str, bool]:
    """Return (token, created_new)."""
    if explicit_token:
        return explicit_token.strip(), False
    env_token = os.environ.get("BRIDGE_TOKEN")
    if env_token:
        return env_token.strip(), False
    if TOKEN_FILE.is_file():
        existing = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if existing:
            return existing, False
    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass
    return token, True


class StudioMCPProcess:
    """Thread-safe owner of a single StudioMCP stdio JSON-RPC 2.0 process."""

    def __init__(self, mcp_path: str | None, timeout: float = 60.0) -> None:
        self.mcp_path = mcp_path
        self.timeout = timeout
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._next_id = 1
        self._initialized = False
        self._last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if not self.mcp_path:
            raise RuntimeError(
                "StudioMCP.exe not found. Pass --mcp-path or set STUDIO_MCP_PATH, "
                "and make sure Roblox Studio is installed on this PC."
            )
        with self._lock:
            self._start_locked()

    def _start_locked(self) -> None:
        self._stop_locked()
        try:
            self._proc = subprocess.Popen(
                [self.mcp_path],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            self._initialized = False
            self._last_error = None
            threading.Thread(target=self._drain_stderr, args=(self._proc,), daemon=True).start()
            self._initialize_locked()
        except Exception as exc:
            self._last_error = str(exc)
            self._stop_locked()
            raise

    def _drain_stderr(self, proc: subprocess.Popen[str]) -> None:
        if not proc.stderr:
            return
        for line in proc.stderr:
            line = line.rstrip()
            if line:
                print(f"[StudioMCP stderr] {line}", file=sys.stderr, flush=True)

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._initialized = False
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _send_raw_locked(self, payload: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin or self._proc.poll() is not None:
            raise RuntimeError("StudioMCP process is not running")
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        self._proc.stdin.write(line)
        self._proc.stdin.flush()

    def _read_response_locked(self, target_id: int) -> dict[str, Any]:
        if not self._proc or not self._proc.stdout:
            raise RuntimeError("StudioMCP stdout is unavailable")
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"StudioMCP exited with code {self._proc.returncode}")
            line = self._proc.stdout.readline()
            if not line:
                if self._proc.poll() is not None:
                    raise RuntimeError(f"StudioMCP exited with code {self._proc.returncode}")
                time.sleep(0.01)
                continue
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                print(f"[StudioMCP non-JSON] {line}", file=sys.stderr, flush=True)
                continue
            if msg.get("id") == target_id:
                return msg
        raise TimeoutError(f"Timed out waiting for StudioMCP response (id={target_id})")

    def _initialize_locked(self) -> None:
        init_id = self._next_id
        self._next_id += 1
        self._send_raw_locked(
            {
                "jsonrpc": "2.0",
                "id": init_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": DEFAULT_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "roblox-studio-mcp-bridge", "version": "1.0.0"},
                },
            }
        )
        resp = self._read_response_locked(init_id)
        if "error" in resp:
            raise RuntimeError(f"StudioMCP initialize failed: {resp['error']}")
        self._send_raw_locked(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        )
        self._initialized = True

    def ensure_ready(self) -> None:
        with self._lock:
            if not self.is_running or not self._initialized:
                self._start_locked()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            if not self.is_running or not self._initialized:
                self._start_locked()
            req_id = self._next_id
            self._next_id += 1
            payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                payload["params"] = params
            self._send_raw_locked(payload)
            return self._read_response_locked(req_id)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        with self._lock:
            if not self.is_running or not self._initialized:
                self._start_locked()
            payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                payload["params"] = params
            self._send_raw_locked(payload)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
        )

    def status(self) -> dict[str, Any]:
        return {
            "mcp_path": self.mcp_path,
            "running": self.is_running,
            "initialized": self._initialized,
            "last_error": self._last_error,
        }


def make_handler(bridge: StudioMCPProcess, auth_token: str, mock_mode: bool):
    class BridgeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}", flush=True)

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str = "application/json; charset=utf-8",
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, body)

        def _check_auth(self) -> bool:
            header = self.headers.get("Authorization", "")
            candidate = ""
            if header.startswith("Bearer "):
                candidate = header[7:].strip()
            else:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if "token" in qs and qs["token"]:
                    candidate = qs["token"][0].strip()
            if candidate and hmac.compare_digest(candidate, auth_token):
                return True
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "Unauthorized. Provide Authorization: Bearer <BRIDGE_TOKEN>."},
            )
            return False

        def _read_json(self) -> Any:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _handle_mcp_rpc(self, msg: dict[str, Any]) -> dict[str, Any] | None:
            method = msg.get("method", "")
            msg_id = msg.get("id")
            params = msg.get("params")

            if mock_mode:
                if msg_id is None:
                    return None
                if method == "initialize":
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "protocolVersion": DEFAULT_PROTOCOL_VERSION,
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "roblox-studio-mcp-bridge-mock", "version": "1.0.0"},
                        },
                    }
                if method == "ping":
                    return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
                if method == "tools/list":
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "tools": [
                                {"name": "list_roblox_studios", "description": "Mock studio list", "inputSchema": {"type": "object", "properties": {}}},
                                {"name": "execute_luau", "description": "Mock Luau execution", "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}, "studio_id": {"type": "string"}}}},
                            ]
                        },
                    }
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"content": [{"type": "text", "text": json.dumps({"mock": True, "method": method, "params": params})}]},
                }

            # Bridge already initialized StudioMCP; reply directly to client initialize/ping.
            if method == "initialize":
                bridge.ensure_ready()
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": DEFAULT_PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "roblox-studio-mcp-bridge", "version": "1.0.0"},
                    },
                }
            if method == "ping" and msg_id is not None:
                return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
            if method == "notifications/initialized" or msg_id is None:
                return None

            upstream = bridge.request(method, params if isinstance(params, dict) else None)
            upstream["id"] = msg_id
            return upstream

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "mock": mock_mode,
                        "studio_mcp": bridge.status(),
                    },
                )
                return

            if not self._check_auth():
                return

            if parsed.path == "/studios":
                try:
                    resp = self._handle_mcp_rpc(
                        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_roblox_studios", "arguments": {}}}
                    )
                    self._send_json(HTTPStatus.OK, resp)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                return

            if parsed.path == "/mcp":
                self._send_json(
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    {"error": "Use POST /mcp with JSON-RPC 2.0 payloads (Streamable HTTP)."},
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown path: {parsed.path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if not self._check_auth():
                return

            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return

            try:
                if parsed.path in ("/mcp", "/rpc"):
                    if isinstance(body, list):
                        replies = [r for item in body if (r := self._handle_mcp_rpc(item)) is not None]
                        if not replies:
                            self.send_response(HTTPStatus.ACCEPTED)
                            self.end_headers()
                            return
                        self._send_json(HTTPStatus.OK, replies)
                        return
                    if not isinstance(body, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Expected JSON-RPC object or array"})
                        return
                    reply = self._handle_mcp_rpc(body)
                    if reply is None:
                        self.send_response(HTTPStatus.ACCEPTED)
                        self.end_headers()
                        return
                    self._send_json(HTTPStatus.OK, reply)
                    return

                if parsed.path == "/luau":
                    code = body.get("code")
                    if not isinstance(code, str) or not code.strip():
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing non-empty 'code' string"})
                        return
                    args: dict[str, Any] = {
                        "code": code,
                        "datamodel_type": body.get("datamodel_type", "Edit"),
                    }
                    if body.get("studio_id"):
                        args["studio_id"] = body["studio_id"]
                    resp = self._handle_mcp_rpc(
                        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "execute_luau", "arguments": args}}
                    )
                    self._send_json(HTTPStatus.OK, resp)
                    return

                if parsed.path == "/capture":
                    args = {
                        "datamodel_type": body.get("datamodel_type", "Edit"),
                        "capture_id": body.get("capture_id") or f"ScreenCapture_{int(time.time() * 1000)}",
                    }
                    for key in ("studio_id", "camera_position", "look_at_position"):
                        if key in body and body[key] is not None:
                            args[key] = body[key]
                    resp = self._handle_mcp_rpc(
                        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "screen_capture", "arguments": args}}
                    )
                    qs = parse_qs(parsed.query)
                    want_raw = (qs.get("raw", ["0"])[0] == "1") or ("image/jpeg" in self.headers.get("Accept", ""))
                    if want_raw and resp and isinstance(resp.get("result"), dict):
                        for item in resp["result"].get("content", []):
                            if item.get("type") == "image" and item.get("data"):
                                img_bytes = base64.b64decode(item["data"])
                                mime = item.get("mimeType", "image/jpeg")
                                self._send_bytes(HTTPStatus.OK, img_bytes, content_type=mime)
                                return
                    self._send_json(HTTPStatus.OK, resp)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown path: {parsed.path}"})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})

    return BridgeHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Remote MCP + HTTP bridge for Roblox StudioMCP")
    parser.add_argument("--host", default=os.environ.get("BRIDGE_HOST", DEFAULT_HOST), help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("BRIDGE_PORT", DEFAULT_PORT)), help="Bind port (default: 8765)")
    parser.add_argument("--mcp-path", default=None, help="Path to StudioMCP.exe (auto-detected on Windows)")
    parser.add_argument("--token", default=None, help="Bearer token (auto-generated and saved to .bridge_token if omitted)")
    parser.add_argument("--timeout", type=float, default=60.0, help="StudioMCP RPC timeout in seconds")
    parser.add_argument("--mock", action="store_true", help="Run without StudioMCP.exe for connectivity testing")
    args = parser.parse_args()

    token, created = load_or_create_token(args.token)
    mcp_path = None if args.mock else (args.mcp_path or find_studio_mcp())
    bridge = StudioMCPProcess(mcp_path=mcp_path, timeout=args.timeout)

    if args.host == "0.0.0.0":
        print(
            "WARNING: Binding to 0.0.0.0 exposes the bridge on all network interfaces. "
            "Prefer your Tailscale IP (e.g. --host 100.x.y.z) instead.",
            file=sys.stderr,
        )

    if not args.mock:
        if mcp_path:
            print(f"Found StudioMCP: {mcp_path}")
            try:
                bridge.start()
                print("StudioMCP started and initialized.")
            except Exception as exc:
                print(f"WARNING: Could not pre-start StudioMCP ({exc}). Will retry on first request.", file=sys.stderr)
        else:
            print(
                "WARNING: StudioMCP.exe not found yet. Install Roblox Studio or pass --mcp-path.",
                file=sys.stderr,
            )
    else:
        print("Running in MOCK mode (no StudioMCP.exe required).")

    handler_cls = make_handler(bridge, token, args.mock)
    server = ThreadingHTTPServer((args.host, args.port), handler_cls)

    def _shutdown(signum: int, _frame: Any) -> None:
        print(f"\nShutting down (signal {signum})...")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    token_note = " (newly saved to .bridge_token)" if created else ""
    print(f"\nBridge listening on: http://{args.host}:{args.port}")
    print(f"MCP endpoint:        http://{args.host}:{args.port}/mcp")
    print(f"Health endpoint:     http://{args.host}:{args.port}/health")
    print(f"Bearer token{token_note}: {token}\n")

    try:
        server.serve_forever()
    finally:
        server.server_close()
        bridge.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
