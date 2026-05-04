#!/usr/bin/env python3
"""
Multi-Agent Coordinator — 核心协调器

在多个 OpenClaw Agent 之间构建共享消息总线：
- 持久化 Ledger（append-only JSONL）
- 收件箱 + Cursor 追踪
- ACK 确认机制
- 任务卡片（Tracked Send）
- 路由规则（@all / @peers / @指定Agent）

使用方式：
    python3 coordinator.py <command> [args...]

命令：
    send        发送消息
    inbox       查看收件箱
    ack         确认已读
    reply       回复消息
    tracked     发送任务卡片
    status      查看组状态
    init        初始化共享目录
    group-create 创建新组
"""

from __future__ import annotations

import json
import os
import sys
import time
import fcntl
import hashlib
import platform
import argparse
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, field, asdict
from uuid import uuid4

# ============================================================================
# 配置
# ============================================================================

DEFAULT_SHARED_HOME = Path.home() / ".qclaw" / "shared"
DEFAULT_GROUP_ID = "default"
PROTOCOL_VERSION = 1
LOCK_TIMEOUT_SECONDS = 5

# ============================================================================
# 工具函数
# ============================================================================

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def generate_event_id() -> str:
    """生成全局唯一事件 ID（类似 ULID 的简洁版）"""
    ts = int(time.time() * 1000_000)
    uid = uuid4().hex[:16]
    return f"{ts:020d}-{uid}"


def acquire_lock(lock_path: Path, timeout: float = LOCK_TIMEOUT_SECONDS) -> int:
    """获取文件锁，返回文件描述符。调用方用完后必须 close。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    start = time.monotonic()
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() - start >= timeout:
                os.close(fd)
                raise TimeoutError(f"获取锁超时: {lock_path}")
            time.sleep(0.05)


def release_lock(fd: int) -> None:
    """释放文件锁并关闭文件描述符。"""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    except Exception:
        pass


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """读取整个 JSONL 文件返回所有行。"""
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as f:
        lines = [json.loads(l) for l in f if l.strip()]
    return lines


def append_jsonl(path: Path, record: Dict[str, Any]) -> None:
    """追加一行到 JSONL 文件（直接 append，不使用 tmp+rename）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def atomic_write_json(path: Path, data: Any) -> None:
    """原子化写入 JSON 文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.rename(tmp, path)


def read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


# ============================================================================
# 路径管理
# ============================================================================

@dataclass
class Paths:
    shared_home: Path
    group_id: str

    @property
    def ledger_path(self) -> Path:
        return self.shared_home / "ledger.jsonl"

    @property
    def group_dir(self) -> Path:
        return self.shared_home / "groups" / self.group_id

    @property
    def inbox_dir(self) -> Path:
        d = self.group_dir / "inbox"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def lock_path(self) -> Path:
        return self.shared_home / ".ledger.lock"

    @property
    def group_meta_path(self) -> Path:
        return self.group_dir / "meta.json"


def resolve_paths(
    shared_home: Optional[str] = None,
    group_id: Optional[str] = None,
) -> Paths:
    sh = Path(shared_home) if shared_home else DEFAULT_SHARED_HOME
    gid = group_id or DEFAULT_GROUP_ID
    return Paths(shared_home=sh, group_id=gid)


# ============================================================================
# 配置读取（从环境变量 / TOOLS.md 兼容）
# ============================================================================

def get_agent_id() -> str:
    """从环境变量获取当前 Agent 的 ID。"""
    aid = os.environ.get("OPENCLAW_AGENT_ID", "").strip()
    if not aid:
        aid = os.environ.get("AGENT_ID", "").strip()
    if not aid:
        raise ValueError(
            "未设置 agent_id。请设置环境变量 OPENCLAW_AGENT_ID 或 AGENT_ID，"
            "也可以在 TOOLS.md 中配置 shared_agent_id。"
        )
    return aid


def load_config_from_env() -> Dict[str, str]:
    """从环境变量读取协调器配置。"""
    return {
        "shared_home": os.environ.get("COORD_SHARED_HOME", ""),
        "group_id": os.environ.get("COORD_GROUP_ID", ""),
        "agent_id": os.environ.get("OPENCLAW_AGENT_ID", "") or os.environ.get("AGENT_ID", ""),
    }


# ============================================================================
# 核心操作
# ============================================================================

class Coordinator:
    """协调器核心类。"""

    def __init__(self, paths: Paths):
        self.paths = paths

    # --------------------------------------------------------------------------
    # 初始化
    # --------------------------------------------------------------------------

    def init(self) -> Dict[str, Any]:
        """初始化共享目录。"""
        self.paths.inbox_dir.mkdir(parents=True, exist_ok=True)
        if not self.paths.ledger_path.exists():
            self.paths.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            self.paths.ledger_path.touch()

        self._ensure_group_meta()
        return {"status": "ok", "ledger_path": str(self.paths.ledger_path)}

    def _ensure_group_meta(self) -> None:
        """确保组元数据存在。"""
        meta = read_json(self.paths.group_meta_path) or {}
        if "created_at" not in meta:
            meta["created_at"] = utc_now_iso()
        if "version" not in meta:
            meta["version"] = PROTOCOL_VERSION
        atomic_write_json(self.paths.group_meta_path, meta)

    # --------------------------------------------------------------------------
    # 消息发送
    # --------------------------------------------------------------------------

    def send(
        self,
        text: str,
        by: str,
        to: Optional[List[str]] = None,
        reply_required: bool = False,
        priority: str = "normal",
        refs: Optional[List[Dict]] = None,
        reply_to: Optional[str] = None,
        quote_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """发送消息到 Ledger。"""
        if not text and not refs:
            raise ValueError("text 和 refs 不能同时为空")

        to = to or []
        priority = priority if priority in ("normal", "attention") else "normal"

        event_id = generate_event_id()
        event = {
            "v": PROTOCOL_VERSION,
            "id": event_id,
            "ts": utc_now_iso(),
            "kind": "chat.message",
            "group_id": self.paths.group_id,
            "by": by,
            "data": {
                "text": text,
                "format": "markdown",
                "to": to,
                "reply_required": reply_required,
                "priority": priority,
                "reply_to": reply_to,
                "quote_text": quote_text,
                "refs": refs or [],
            },
        }

        lock_fd = acquire_lock(self.paths.lock_path)
        try:
            append_jsonl(self.paths.ledger_path, event)
            self._update_inboxes(event)
        finally:
            release_lock(lock_fd)

        return {
            "status": "sent",
            "event_id": event_id,
            "ts": event["ts"],
            "to": to,
            "reply_required": reply_required,
        }

    def reply(
        self,
        reply_to: str,
        text: str,
        by: str,
        to: Optional[List[str]] = None,
        reply_required: bool = False,
        priority: str = "normal",
        refs: Optional[List[Dict]] = None,
    ) -> Dict[str, Any]:
        """回复指定消息。"""
        return self.send(
            text=text,
            by=by,
            to=to,
            reply_required=reply_required,
            priority=priority,
            refs=refs,
            reply_to=reply_to,
        )

    def tracked_send(
        self,
        title: str,
        text: str,
        by: str,
        to: Optional[List[str]] = None,
        outcome: str = "",
        checklist: Optional[List[Dict]] = None,
        reply_required: bool = True,
        priority: str = "normal",
        refs: Optional[List[Dict]] = None,
    ) -> Dict[str, Any]:
        """发送带任务追踪的消息。"""
        if not title.strip():
            raise ValueError("title 不能为空")

        event_id = generate_event_id()
        event = {
            "v": PROTOCOL_VERSION,
            "id": event_id,
            "ts": utc_now_iso(),
            "kind": "task.create",
            "group_id": self.paths.group_id,
            "by": by,
            "data": {
                "title": title,
                "text": text,
                "to": to or [],
                "outcome": outcome,
                "checklist": checklist or [],
                "reply_required": reply_required,
                "priority": priority,
                "refs": refs or [],
                "status": "open",
            },
        }

        lock_fd = acquire_lock(self.paths.lock_path)
        try:
            append_jsonl(self.paths.ledger_path, event)
            self._update_inboxes(event)
        finally:
            release_lock(lock_fd)

        return {
            "status": "task_created",
            "event_id": event_id,
            "title": title,
            "ts": event["ts"],
            "to": to or [],
        }

    # --------------------------------------------------------------------------
    # Inbox 管理
    # --------------------------------------------------------------------------

    def _cursor_path(self, agent_id: str) -> Path:
        return self.paths.inbox_dir / f"{agent_id}.cursor.json"

    def _load_cursor(self, agent_id: str) -> Dict[str, Any]:
        path = self._cursor_path(agent_id)
        data = read_json(path)
        if data is None:
            return {
                "agent_id": agent_id,
                "last_event_id": None,
                "last_read_ts": None,
                "ack": [],
            }
        return data

    def _save_cursor(self, agent_id: str, cursor: Dict[str, Any]) -> None:
        atomic_write_json(self._cursor_path(agent_id), cursor)

    def _load_all_cursors(self) -> Dict[str, Dict[str, Any]]:
        cursors = {}
        for fp in self.paths.inbox_dir.glob("*.cursor.json"):
            aid = fp.stem.replace(".cursor", "")
            cursors[aid] = read_json(fp) or {}
        return cursors

    def _resolve_recipients(self, to: List[str], by: str) -> List[str]:
        """解析路由标识符，返回实际 Agent ID 列表。"""
        if not to:
            return []

        result = []
        all_cursors = self._load_all_cursors()
        all_agent_ids = list(all_cursors.keys())

        for token in to:
            token_lower = token.lower()

            if token_lower in ("@all", "all"):
                # 广播：返回所有 Agent（排除发送者）
                result.extend([aid for aid in all_agent_ids if aid != by])

            elif token_lower in ("@peers", "peers"):
                # Peer：排除 foreman 角色（如果元数据中有的话）
                result.extend([aid for aid in all_agent_ids if aid != by])

            elif token_lower == "@user":
                # @user 指向用户（这里指主 Agent，通常叫 main）
                if "main" in all_agent_ids:
                    result.append("main")

            else:
                # 显式 Agent ID
                if token not in result:
                    result.append(token)

        return result

    def _update_inboxes(self, event: Dict[str, Any]) -> None:
        """根据消息 to 字段更新目标 Agent 的 Inbox 索引。"""
        data = event.get("data", {})
        to = data.get("to", [])
        by = event.get("by", "")

        if not to or "@all" in [t.lower() for t in to]:
            # 广播：更新所有 Agent 的 cursor（让他们重新计算未读）
            all_cursors = self._load_all_cursors()
            for agent_id in all_cursors:
                cursor = all_cursors[agent_id]
                cursor["dirty"] = True  # 标记需要重新扫描
                self._save_cursor(agent_id, cursor)
        else:
            recipients = self._resolve_recipients(to, by)
            for agent_id in recipients:
                cursor = self._load_cursor(agent_id)
                cursor["dirty"] = True
                self._save_cursor(agent_id, cursor)

    def inbox(
        self,
        agent_id: str,
        limit: int = 50,
        include_read: bool = False,
    ) -> Dict[str, Any]:
        """获取指定 Agent 的未读消息列表。"""
        all_events = self._get_all_events()
        cursor = self._load_cursor(agent_id)
        last_id = cursor.get("last_event_id")
        acks = set(cursor.get("ack", []))

        # 找到 last_id 在列表中的位置
        start_index = 0
        if last_id:
            for i, ev in enumerate(all_events):
                if ev.get("id") == last_id:
                    start_index = i + 1
                    break

        # 收集消息（限制数量）
        messages = []
        unread_count = 0
        has_attention = False
        latest_id = last_id

        for ev in all_events[start_index:]:
            eid = ev.get("id", "")
            by = ev.get("by", "")
            data = ev.get("data", {})
            kind = ev.get("kind", "chat.message")

            # 跳过自己发的
            if by == agent_id:
                continue

            # ACK 过滤
            if eid in acks and not include_read:
                continue

            msg = {
                "id": eid,
                "kind": kind,
                "from": by,
                "text": data.get("text", ""),
                "ts": ev.get("ts", ""),
                "reply_required": data.get("reply_required", False),
                "priority": data.get("priority", "normal"),
                "reply_to": data.get("reply_to"),
                "title": data.get("title"),  # task.create
                "outcome": data.get("outcome"),  # task.create
            }

            messages.append(msg)

            if eid not in acks:
                unread_count += 1
                if data.get("priority") == "attention" or data.get("reply_required"):
                    has_attention = True

            unread_count = len(messages)
            if len(messages) >= limit:
                break

        if messages:
            latest_id = messages[0]["id"]  # 最新一条

        # 更新 cursor
        if latest_id != last_id:
            cursor["last_event_id"] = latest_id
            cursor["last_read_ts"] = utc_now_iso()
            cursor["dirty"] = False
            self._save_cursor(agent_id, cursor)

        return {
            "agent_id": agent_id,
            "messages": messages,
            "unread_count": unread_count,
            "has_attention": has_attention,
            "total_in_ledger": len(all_events),
            "cursor_updated": latest_id != last_id,
        }

    def _get_all_events(self) -> List[Dict[str, Any]]:
        """读取完整 Ledger 并按时间排序。"""
        events = read_jsonl(self.paths.ledger_path)
        return sorted(events, key=lambda e: (e.get("ts", ""), e.get("id", "")))

    # --------------------------------------------------------------------------
    # ACK 确认
    # --------------------------------------------------------------------------

    def ack(self, event_id: str, agent_id: str) -> Dict[str, Any]:
        """确认已读某条消息。"""
        all_events = self._get_all_events()
        event = next((e for e in all_events if e.get("id") == event_id), None)
        if not event:
            raise ValueError(f"未找到事件: {event_id}")

        # 写 ACK 事件
        ack_event_id = generate_event_id()
        ack_event = {
            "v": PROTOCOL_VERSION,
            "id": ack_event_id,
            "ts": utc_now_iso(),
            "kind": "chat.ack",
            "group_id": self.paths.group_id,
            "by": agent_id,
            "data": {
                "event_id": event_id,
                "actor_id": agent_id,
            },
        }

        lock_fd = acquire_lock(self.paths.lock_path)
        try:
            append_jsonl(self.paths.ledger_path, ack_event)
            # 更新 sender 的 ACK 状态（通过 special inbox marker）
            sender = event.get("by", "")
            if sender:
                self._record_ack_for_sender(sender, event_id, agent_id)
        finally:
            release_lock(lock_fd)

        # 更新自己的 cursor
        cursor = self._load_cursor(agent_id)
        if event_id not in cursor.get("ack", []):
            cursor.setdefault("ack", []).append(event_id)
        self._save_cursor(agent_id, cursor)

        return {
            "status": "acked",
            "event_id": event_id,
            "acked_by": agent_id,
            "ack_event_id": ack_event_id,
        }

    def _record_ack_for_sender(self, sender: str, event_id: str, acked_by: str) -> None:
        """通知发送者某条消息已被确认。"""
        marker_path = self.paths.inbox_dir / f".{sender}.acks.tmp"
        marker_path.parent.mkdir(parents=True, exist_ok=True)
        with open(marker_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "event_id": event_id,
                "acked_by": acked_by,
                "ts": utc_now_iso()
            }) + "\n")

    # --------------------------------------------------------------------------
    # 状态查询
    # --------------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        """查看组状态。"""
        all_events = self._get_all_events()
        cursors = self._load_all_cursors()

        agents = {}
        for agent_id, cursor in cursors.items():
            last_read = cursor.get("last_event_id")
            ack_set = set(cursor.get("ack", []))
            unread = 0
            for ev in reversed(all_events):
                eid = ev.get("id", "")
                if ev.get("by") == agent_id:
                    break
                if eid not in ack_set:
                    unread += 1

            agents[agent_id] = {
                "last_read_event": last_read,
                "last_read_ts": cursor.get("last_read_ts"),
                "unread_count": unread,
            }

        # 统计事件类型
        kind_counts: Dict[str, int] = {}
        for ev in all_events:
            k = ev.get("kind", "unknown")
            kind_counts[k] = kind_counts.get(k, 0) + 1

        meta = read_json(self.paths.group_meta_path) or {}

        return {
            "group_id": self.paths.group_id,
            "shared_home": str(self.paths.shared_home),
            "total_events": len(all_events),
            "event_kinds": kind_counts,
            "agents": agents,
            "meta": meta,
        }

    # --------------------------------------------------------------------------
    # 组管理
    # --------------------------------------------------------------------------

    def group_create(self, description: str = "") -> Dict[str, Any]:
        """创建新组（初始化目录）。"""
        meta = {
            "group_id": self.paths.group_id,
            "created_at": utc_now_iso(),
            "version": PROTOCOL_VERSION,
            "description": description,
        }
        atomic_write_json(self.paths.group_meta_path, meta)
        self.paths.inbox_dir.mkdir(parents=True, exist_ok=True)
        if not self.paths.ledger_path.exists():
            self.paths.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            self.paths.ledger_path.touch()
        return {"status": "group_created", "group_id": self.paths.group_id}


# ============================================================================
# CLI 入口
# ============================================================================

USAGE = """\
Multi-Agent Coordinator — CLI

用法:
    coordinator.py init                          初始化共享目录
    coordinator.py send <text> [--to AGENT] [--by AGENT] [--reply-required]
    coordinator.py inbox [--agent AGENT] [--limit N]
    coordinator.py ack <event_id> --agent AGENT
    coordinator.py reply <event_id> <text> --by AGENT [--to AGENT]
    coordinator.py tracked <title> <text> --by AGENT [--to AGENT] [--outcome TEXT]
    coordinator.py status
    coordinator.py group-create <group_id> [--description TEXT]

环境变量:
    COORD_SHARED_HOME    共享目录路径（默认 ~/.qclaw/shared）
    COORD_GROUP_ID       组 ID（默认 default）
    OPENCLAW_AGENT_ID    当前 Agent ID（必需）
    AGENT_ID             同上（备选）
"""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coordinator.py",
        description="Multi-Agent Coordinator CLI",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize shared directory")

    # group-create
    p_gc = sub.add_parser("group-create", help="Create a new group")
    p_gc.add_argument("group_id", nargs="?", default="default")
    p_gc.add_argument("--description", default="")

    # status
    sub.add_parser("status", help="Show group status")

    # send
    p_send = sub.add_parser("send", help="Send a message")
    p_send.add_argument("text", help="Message text")
    p_send.add_argument("--to", default="")
    p_send.add_argument("--by", default="")
    p_send.add_argument("--reply-required", action="store_true")
    p_send.add_argument("--attention", action="store_true")

    # inbox
    p_in = sub.add_parser("inbox", help="Get inbox")
    p_in.add_argument("--agent", default="")
    p_in.add_argument("--limit", type=int, default=50)

    # ack
    p_ack = sub.add_parser("ack", help="Acknowledge a message")
    p_ack.add_argument("event_id", help="Event ID to acknowledge")
    p_ack.add_argument("--agent", default="")

    # reply
    p_rep = sub.add_parser("reply", help="Reply to a message")
    p_rep.add_argument("event_id", help="Event ID to reply to")
    p_rep.add_argument("text", help="Reply text")
    p_rep.add_argument("--by", default="")
    p_rep.add_argument("--to", default="")

    # tracked
    p_track = sub.add_parser("tracked", help="Send a tracked task")
    p_track.add_argument("title", help="Task title")
    p_track.add_argument("text", help="Task description")
    p_track.add_argument("--by", default="")
    p_track.add_argument("--to", default="")
    p_track.add_argument("--outcome", default="")

    return parser


def main(argv: List[str]) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv[1:])

    config = load_config_from_env()
    shared_home = config.get("shared_home") or None
    group_id = config.get("group_id") or None

    paths = resolve_paths(shared_home=shared_home, group_id=group_id)
    coord = Coordinator(paths)

    def get_by() -> str:
        return args.by or config.get("agent_id") or get_agent_id()

    def parse_to(raw: str) -> List[str]:
        if not raw:
            return []
        return [t.strip() for t in raw.split(",") if t.strip()]

    def json_out(data: Dict[str, Any]) -> None:
        print(json.dumps(data, ensure_ascii=False, indent=2))

    try:
        cmd = args.cmd

        if cmd == "init":
            json_out(coord.init())
            return 0

        if cmd == "group-create":
            paths = resolve_paths(shared_home=shared_home, group_id=args.group_id)
            coord = Coordinator(paths)
            json_out(coord.group_create(args.description))
            return 0

        if cmd == "status":
            json_out(coord.status())
            return 0

        if cmd == "send":
            json_out(coord.send(
                text=args.text,
                by=get_by(),
                to=parse_to(args.to),
                reply_required=args.reply_required,
                priority="attention" if args.attention else "normal",
            ))
            return 0

        if cmd == "inbox":
            agent_id = args.agent or config.get("agent_id") or get_agent_id()
            json_out(coord.inbox(agent_id=agent_id, limit=args.limit))
            return 0

        if cmd == "ack":
            agent_id = args.agent or config.get("agent_id") or get_agent_id()
            json_out(coord.ack(event_id=args.event_id, agent_id=agent_id))
            return 0

        if cmd == "reply":
            json_out(coord.reply(
                reply_to=args.event_id,
                text=args.text,
                by=get_by(),
                to=parse_to(args.to),
            ))
            return 0

        if cmd == "tracked":
            json_out(coord.tracked_send(
                title=args.title,
                text=args.text,
                by=get_by(),
                to=parse_to(args.to),
                outcome=args.outcome,
            ))
            return 0

        parser.print_help()
        return 1

    except Exception as e:
        print(json.dumps({"error": str(e), "type": type(e).__name__}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
