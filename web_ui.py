#!/usr/bin/env python3
"""
Multi-Agent Coordinator — Web UI 服务器

提供可视化界面：
- 📋 消息流（Ledger 实时视图）
- 📨 Agent 收件箱状态
- 📊 组状态面板
- ✉️  发送消息

运行：
    python3 web_ui.py [--port 8849] [--shared-home ~/.qclaw/shared]

然后打开 http://127.0.0.1:<port>
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import fcntl
import mimetypes
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

# 追加本 skill scripts 路径
sys.path.insert(0, str(Path(__file__).parent / "scripts"))
from coordinator import (
    Coordinator, resolve_paths, read_jsonl, utc_now_iso,
    generate_event_id, acquire_lock, release_lock, append_jsonl
)

# ============================================================================
# 配置
# ============================================================================

DEFAULT_PORT = 8849
DEFAULT_SHARED_HOME = str(Path.home() / ".qclaw" / "shared")
DEFAULT_GROUP_ID = "default"

STATIC_DIR = Path(__file__).parent / "web_ui"
INDEX_HTML = STATIC_DIR / "index.html"

# ============================================================================
# 工具函数
# ============================================================================

def cors_headers() -> Dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }


def json_response(data: Any, status: int = 200) -> tuple:
    body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    headers = {"Content-Type": "application/json", **cors_headers()}
    return status, headers, body


def read_ledger(shared_home: Path, group_id: str) -> List[Dict[str, Any]]:
    ledger_path = shared_home / "ledger.jsonl"
    if not ledger_path.exists():
        return []
    try:
        return read_jsonl(ledger_path)
    except Exception:
        return []


def get_group_status(shared_home: Path, group_id: str) -> Dict[str, Any]:
    ledger_path = shared_home / "ledger.jsonl"
    inbox_dir = shared_home / "groups" / group_id / "inbox"
    meta_path = shared_home / "groups" / group_id / "meta.json"

    events = []
    if ledger_path.exists():
        try:
            events = read_jsonl(ledger_path)
        except Exception:
            pass

    agents = {}
    if inbox_dir.exists():
        for fp in inbox_dir.glob("*.cursor.json"):
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                aid = fp.stem.replace(".cursor", "")
                agents[aid] = {
                    "last_read": data.get("last_event_id"),
                    "last_ts": data.get("last_read_ts"),
                    "ack_count": len(data.get("ack", [])),
                }
            except Exception:
                pass

    meta = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    kind_counts: Dict[str, int] = {}
    for ev in events:
        k = ev.get("kind", "unknown")
        kind_counts[k] = kind_counts.get(k, 0) + 1

    return {
        "group_id": group_id,
        "shared_home": str(shared_home),
        "total_events": len(events),
        "event_kinds": kind_counts,
        "agents": agents,
        "meta": meta,
    }


# ============================================================================
# API 处理器（JSON over HTTP）
# ============================================================================

API_LOCK = threading.Lock()
_shared_home: Optional[Path] = None
_group_id: Optional[str] = None


def _coord() -> Coordinator:
    return Coordinator(resolve_paths(
        shared_home=str(_shared_home) if _shared_home else None,
        group_id=_group_id,
    ))


def handle_api(path: str, method: str, body: Optional[str]) -> tuple:
    global _shared_home, _group_id

    parsed = urlparse(path)
    qs = parse_qs(parsed.query)
    qs_get = {k: v[0] if v else "" for k, v in qs.items()}
    group_id = qs_get.get("group_id", _group_id or DEFAULT_GROUP_ID)

    p = Path(qs_get.get("shared_home", str(_shared_home or Path(DEFAULT_SHARED_HOME)))
              ) if qs_get.get("shared_home") else (_shared_home or Path(DEFAULT_SHARED_HOME))

    parts = parsed.path.strip("/").split("/")
    # /api/ledger  /api/status  /api/send  /api/inbox  /api/ack  /api/reply  /api/tracked

    try:
        data = json.loads(body) if body else {}
    except Exception:
        return json_response({"error": "invalid JSON"}, status=400)

    if len(parts) < 2 or parts[0] != "api":
        return json_response({"error": "not found"}, status=404)

    op = parts[1]

    # ---- GET api/ledger ----
    if method == "GET" and op == "ledger":
        events = read_ledger(p, group_id)
        return json_response({"events": events[-100:]})  # 最近100条

    # ---- GET api/status ----
    if method == "GET" and op == "status":
        return json_response(get_group_status(p, group_id))

    # ---- GET api/inbox ----
    if method == "GET" and op == "inbox":
        agent_id = data.get("agent_id") or qs_get.get("agent_id")
        if not agent_id:
            return json_response({"error": "agent_id required"}, status=400)
        coord = Coordinator(resolve_paths(shared_home=str(p), group_id=group_id))
        result = coord.inbox(agent_id=agent_id, limit=50)
        return json_response(result)

    # ---- POST api/send ----
    if method == "POST" and op == "send":
        coord = Coordinator(resolve_paths(shared_home=str(p), group_id=group_id))
        result = coord.send(
            text=data.get("text", ""),
            by=data.get("by", "user"),
            to=data.get("to") or [],
            reply_required=data.get("reply_required", False),
            priority=data.get("priority", "normal"),
        )
        return json_response(result)

    # ---- POST api/reply ----
    if method == "POST" and op == "reply":
        coord = Coordinator(resolve_paths(shared_home=str(p), group_id=group_id))
        result = coord.reply(
            reply_to=data.get("reply_to", ""),
            text=data.get("text", ""),
            by=data.get("by", "user"),
            to=data.get("to"),
        )
        return json_response(result)

    # ---- POST api/tracked ----
    if method == "POST" and op == "tracked":
        coord = Coordinator(resolve_paths(shared_home=str(p), group_id=group_id))
        result = coord.tracked_send(
            title=data.get("title", ""),
            text=data.get("text", ""),
            by=data.get("by", "user"),
            to=data.get("to") or [],
            outcome=data.get("outcome", ""),
        )
        return json_response(result)

    # ---- POST api/ack ----
    if method == "POST" and op == "ack":
        coord = Coordinator(resolve_paths(shared_home=str(p), group_id=group_id))
        result = coord.ack(
            event_id=data.get("event_id", ""),
            agent_id=data.get("agent_id", "user"),
        )
        return json_response(result)

    # ---- POST api/init ----
    if method == "POST" and op == "init":
        coord = Coordinator(resolve_paths(shared_home=str(p), group_id=group_id))
        result = coord.init()
        return json_response(result)

    return json_response({"error": f"unknown op: {op}"}, status=404)


# ============================================================================
# HTTP Handler
# ============================================================================

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, headers: Dict[str, str], body: bytes) -> None:
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self._send(204, {**cors_headers(), "Content-Length": "0"}, b"")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        # API
        if path.startswith("/api/"):
            status, headers, body = handle_api(path, "GET", None)
            self._send(status, headers, body)
            return

        # 静态文件
        if path in ("", "/") and INDEX_HTML.exists():
            body = INDEX_HTML.read_bytes()
            self._send(200, {"Content-Type": "text/html; charset=utf-8"}, body)
            return

        # 其他静态资源
        static_file = STATIC_DIR / path.lstrip("/")
        if static_file.is_file():
            mt, _ = mimetypes.guess_type(str(static_file))
            body = static_file.read_bytes()
            self._send(200, {"Content-Type": mt or "application/octet-stream"}, body)
            return

        # SPA fallback: index.html
        if INDEX_HTML.exists():
            body = INDEX_HTML.read_bytes()
            self._send(200, {"Content-Type": "text/html; charset=utf-8"}, body)
            return

        self._send(404, {"Content-Type": "text/plain"}, b"Not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        if path.startswith("/api/"):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
            status, headers, resp_body = handle_api(path, "POST", body)
            self._send(status, headers, resp_body)
            return

        self._send(404, {"Content-Type": "text/plain"}, b"Not found")

    def log_message(self, fmt: str, *args) -> None:
        pass  # 静默日志


# ============================================================================
# 入口
# ============================================================================

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Multi-Agent Coordinator Web UI")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--shared-home", default=DEFAULT_SHARED_HOME)
    parser.add_argument("--group-id", default=DEFAULT_GROUP_ID)
    args = parser.parse_args()

    global _shared_home, _group_id
    _shared_home = Path(args.shared_home)
    _group_id = args.group_id

    # 确保目录存在
    _shared_home.mkdir(parents=True, exist_ok=True)

    # 初始化 Ledger
    coord = Coordinator(resolve_paths(
        shared_home=str(_shared_home), group_id=_group_id
    ))
    coord.init()

    host = "127.0.0.1"
    server = HTTPServer((host, args.port), Handler)
    print(f"✅ Multi-Agent Coordinator Web UI")
    print(f"   访问地址: http://{host}:{args.port}")
    print(f"   共享目录: {_shared_home}")
    print(f"   组 ID:    {_group_id}")
    print(f"   按 Ctrl+C 停止")
    print()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        server.shutdown()


if __name__ == "__main__":
    main()
