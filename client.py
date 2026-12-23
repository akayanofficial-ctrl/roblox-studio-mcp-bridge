#!/usr/bin/env python3
"""Minimal CLI client for roblox-studio-mcp-bridge.

Zero third-party dependencies — Python 3.10+ standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def request(
    base_url: str,
    path: str,
    token: str | None = None,
    method: str = "GET",
    payload: dict | None = None,
    accept: str = "application/json",
    timeout: float = 60.0,
) -> tuple[int, str, bytes]:
    url = base_url.rstrip("/") + path
    headers = {"Accept": accept}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("Content-Type", ""), err.read()


def main() -> int:
    parser = argparse.ArgumentParser(description="Client for roblox-studio-mcp-bridge")
    parser.add_argument("--url", default=os.environ.get("BRIDGE_URL", "http://127.0.0.1:8765"), help="Bridge base URL")
    parser.add_argument("--token", default=os.environ.get("BRIDGE_TOKEN"), help="Bearer token")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check bridge health")
    sub.add_parser("studios", help="List open Roblox Studio instances")
    sub.add_parser("tools", help="List MCP tools exposed by StudioMCP")

    p_luau = sub.add_parser("luau", help="Execute Luau code in Roblox Studio")
    p_luau.add_argument("code", help="Luau code to execute")
    p_luau.add_argument("--studio-id", default=None)
    p_luau.add_argument("--datamodel", default="Edit")

    p_cap = sub.add_parser("capture", help="Capture viewport JPEG from Roblox Studio")
    p_cap.add_argument("-o", "--out", default="capture.jpg", help="Output JPEG path")
    p_cap.add_argument("--studio-id", default=None)

    args = parser.parse_args()

    if args.cmd == "health":
        status, _, body = request(args.url, "/health")
    elif args.cmd == "studios":
        status, _, body = request(args.url, "/studios", token=args.token)
    elif args.cmd == "tools":
        status, _, body = request(
            args.url,
            "/mcp",
            token=args.token,
            method="POST",
            payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
    elif args.cmd == "luau":
        payload = {"code": args.code, "datamodel_type": args.datamodel}
        if args.studio_id:
            payload["studio_id"] = args.studio_id
        status, _, body = request(args.url, "/luau", token=args.token, method="POST", payload=payload)
    elif args.cmd == "capture":
        payload = {}
        if args.studio_id:
            payload["studio_id"] = args.studio_id
        status, ctype, body = request(
            args.url,
            "/capture?raw=1",
            token=args.token,
            method="POST",
            payload=payload,
            accept="image/jpeg",
        )
        if status == 200 and ctype.startswith("image/"):
            out = Path(args.out)
            out.write_bytes(body)
            print(f"Saved {len(body)} bytes to {out}")
            return 0
    else:
        return 1

    print(body.decode("utf-8", errors="replace"))
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    raise SystemExit(main())
