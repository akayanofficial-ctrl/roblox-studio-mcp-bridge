#!/usr/bin/env python3
"""Safe, allowlisted HTTP bridge for running town-story-engine on a Windows PC
from AntiGem on your phone (over a private network or Cloudflare Quick Tunnel).

- Zero third-party dependencies (Python 3.10+ stdlib only).
- Strictly binds to 127.0.0.1 by default.
- Requires Bearer token on every endpoint except /health.
- NO arbitrary shell execution: only allowlisted town-story-engine commands
  and safe file uploads/downloads strictly inside the project directory.
"""

from __future__ import annotations

import argparse
import base64
import glob
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766
TOKEN_FILE = Path(".bridge_token")
SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
ALLOWED_SUBCMDS = {"demo", "new", "voice", "check", "preview", "final"}


def find_real_python() -> str:
    """Return a real Python 3 executable (skipping WindowsApps Store stub)."""
    candidates = [sys.executable]
    if os.name == "nt":
        for pat in (
            r"%LOCALAPPDATA%\Programs\Python\Python3*\python.exe",
            r"%ProgramFiles%\Python3*\python.exe",
            r"C:\Python3*\python.exe",
            r"C:\hostedtoolcache\windows\Python\3.*\x64\python.exe",
        ):
            candidates.extend(sorted(glob.glob(os.path.expandvars(pat)), reverse=True))
    for exe in candidates:
        if exe and "WindowsApps" not in exe and Path(exe).is_file():
            return exe
    return sys.executable


def find_blender() -> str | None:
    found = shutil.which("blender")
    if found:
        return found
    if os.name == "nt":
        hits = sorted(glob.glob(r"C:\Program Files\Blender Foundation\Blender*\blender.exe"), reverse=True)
        if hits:
            return hits[0]
    return None


def load_or_create_token(explicit: str | None) -> tuple[str, bool]:
    if explicit:
        return explicit.strip(), False
    env_tok = os.environ.get("BRIDGE_TOKEN")
    if env_tok:
        return env_tok.strip(), False
    if TOKEN_FILE.is_file():
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t, False
    t = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(t + "\n", encoding="utf-8")
    return t, True


def safe_resolve_inside(base: Path, rel: str) -> Path:
    base_r = base.resolve()
    target = (base_r / rel).resolve()
    if target != base_r and base_r not in target.parents:
        raise ValueError("Path escapes allowed directory")
    return target


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def start(self, cmd: list[str], cwd: Path) -> str:
        jid = uuid.uuid4().hex[:10]
        rec: dict[str, Any] = {
            "id": jid,
            "cmd": cmd,
            "status": "running",
            "returncode": None,
            "started_at": time.time(),
            "finished_at": None,
            "log": "",
        }
        with self._lock:
            self._jobs[jid] = rec

        def _worker() -> None:
            try:
                env = os.environ.copy()
                blender = find_blender()
                if blender:
                    bdir = str(Path(blender).parent)
                    env["PATH"] = bdir + os.pathsep + env.get("PATH", "")
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(cwd),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                )
                assert proc.stdout is not None
                lines: list[str] = []
                for line in proc.stdout:
                    lines.append(line)
                    if len(lines) > 400:
                        lines = lines[-300:]
                    with self._lock:
                        rec["log"] = "".join(lines)
                rc = proc.wait()
                with self._lock:
                    rec["returncode"] = rc
                    rec["status"] = "done" if rc == 0 else "failed"
                    rec["finished_at"] = time.time()
            except Exception as exc:
                with self._lock:
                    rec["log"] += f"\nERROR: {exc}\n"
                    rec["status"] = "failed"
                    rec["returncode"] = -1
                    rec["finished_at"] = time.time()

        threading.Thread(target=_worker, daemon=True).start()
        return jid

    def get(self, jid: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._jobs.get(jid)
            return dict(rec) if rec else None


def make_handler(town_dir: Path, python_exe: str, auth_token: str, jobs: JobManager):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}", flush=True)

        def _send_json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _auth_ok(self) -> bool:
            hdr = self.headers.get("Authorization", "")
            cand = hdr[7:].strip() if hdr.startswith("Bearer ") else ""
            if cand and hmac.compare_digest(cand, auth_token):
                return True
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
            return False

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "town_dir": str(town_dir),
                        "town_exists": town_dir.is_dir(),
                        "has_make_video": (town_dir / "make_video.py").is_file(),
                        "python": python_exe,
                        "blender": find_blender(),
                        "ffmpeg": shutil.which("ffmpeg"),
                    },
                )
                return

            if not self._auth_ok():
                return

            if parsed.path.startswith("/job/"):
                jid = parsed.path[len("/job/"):].strip()
                rec = jobs.get(jid)
                if not rec:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                    return
                self._send_json(HTTPStatus.OK, rec)
                return

            if parsed.path.startswith("/download/"):
                rel = parsed.path[len("/download/"):].lstrip("/")
                try:
                    target = safe_resolve_inside(town_dir / "bounce" / "clips", rel)
                except ValueError:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid path"})
                    return
                if not target.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"File not found: {rel}"})
                    return
                data = target.read_bytes()
                ctype = "application/octet-stream"
                if target.suffix.lower() == ".mp4":
                    ctype = "video/mp4"
                elif target.suffix.lower() in (".jpg", ".jpeg"):
                    ctype = "image/jpeg"
                elif target.suffix.lower() == ".png":
                    ctype = "image/png"
                elif target.suffix.lower() in (".json", ".txt"):
                    ctype = "text/plain; charset=utf-8"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            if parsed.path == "/clips":
                clips_dir = town_dir / "bounce" / "clips"
                items = []
                if clips_dir.is_dir():
                    for p in sorted(clips_dir.iterdir()):
                        if p.is_dir():
                            files = [f.name for f in sorted(p.iterdir()) if f.is_file()]
                            items.append({"name": p.name, "files": files})
                self._send_json(HTTPStatus.OK, {"clips": items})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown path: {parsed.path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if not self._auth_ok():
                return
            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return

            if parsed.path == "/upload":
                rel = str(body.get("path", "")).lstrip("/\\")
                b64 = body.get("data_b64")
                if not rel or not isinstance(b64, str):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Provide 'path' and 'data_b64'"})
                    return
                try:
                    target = safe_resolve_inside(town_dir / "bounce" / "clips", rel)
                    data = base64.b64decode(b64)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    self._send_json(HTTPStatus.OK, {"ok": True, "path": rel, "bytes": len(data)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if parsed.path == "/run":
                action = str(body.get("action", "")).strip()
                if action == "setup_check":
                    cmd = [python_exe, "setup_check.py"]
                    if body.get("fix"):
                        cmd.append("--fix")
                elif action in ALLOWED_SUBCMDS:
                    cmd = [python_exe, "make_video.py", action]
                    if action != "demo":
                        name = str(body.get("name", "")).strip()
                        if not SAFE_NAME_RE.match(name):
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid clip name (use a-z, 0-9, _, -)"})
                            return
                        cmd.append(name)
                    if action == "new" and body.get("text"):
                        cmd.extend(["--text", str(body["text"])])
                    if action == "voice" and body.get("target"):
                        cmd.extend(["--target", str(int(body["target"]))])
                else:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": f"Action '{action}' is not allowlisted. Allowed: setup_check, {sorted(ALLOWED_SUBCMDS)}"},
                    )
                    return

                jid = jobs.start(cmd, town_dir)
                self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "job_id": jid, "cmd": cmd})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown path: {parsed.path}"})

    return Handler


def main() -> int:
    default_town = str(Path.home() / "Desktop" / "town-story-engine")
    parser = argparse.ArgumentParser(description="Safe allowlisted HTTP bridge for town-story-engine")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--town-dir", default=os.environ.get("TOWN_ENGINE_DIR", default_town))
    parser.add_argument("--token", default=None)
    args = parser.parse_args()

    town_dir = Path(args.town_dir).expanduser().resolve()
    python_exe = find_real_python()
    token, created = load_or_create_token(args.token)
    jobs = JobManager()

    print(f"Town Story Engine dir: {town_dir} (exists={town_dir.is_dir()})")
    print(f"Python:  {python_exe}")
    print(f"Blender: {find_blender()}")
    print(f"ffmpeg:  {shutil.which('ffmpeg')}")
    print(f"Bridge:  http://{args.host}:{args.port}")
    print(f"Token{' (new)' if created else ''}: {token}\n")

    server = ThreadingHTTPServer((args.host, args.port), make_handler(town_dir, python_exe, token, jobs))
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
