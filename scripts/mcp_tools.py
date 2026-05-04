#!/usr/bin/env python3
"""
MCP 工具适配层 — coordinator_send / coordinator_inbox / coordinator_ack 等

OpenClaw Agent 通过这个模块调用协调器。
所有工具签名与 SKILL.md 中定义的一致。

使用方式（从 OpenClaw Skill 内部调用）：
    import sys
    sys.path.insert(0, "/path/to/this/skill/scripts")
    from mcp_tools import coordinator_send, coordinator_inbox, coordinator_ack
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# ============================================================================
# 路径配置
# ============================================================================

SKILL_DIR = Path(__file__).parent
COORDINATOR_SCRIPT = SKILL_DIR / "coordinator.py"

# 从环境变量或默认值读取
SHARED_HOME = os.environ.get(
    "COORD_SHARED_HOME",
    str(Path.home() / ".qclaw" / "shared")
)
DEFAULT_GROUP_ID = os.environ.get("COORD_GROUP_ID", "default")

# ============================================================================
# 辅助函数
# ============================================================================

def _run_coordinator(args: List[str], env_overrides: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """通过 subprocess 调用 coordinator.py 并返回解析后的 JSON 结果。"""
    env = os.environ.copy()
    env["COORD_SHARED_HOME"] = SHARED_HOME
    env["COORD_GROUP_ID"] = DEFAULT_GROUP_ID
    if env_overrides:
        env.update(env_overrides)

    result = subprocess.run(
        [sys.executable, str(COORDINATOR_SCRIPT)] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )

    if result.returncode != 0:
        stderr = result.stderr.strip()
        try:
            err_data = json.loads(stderr)
            raise CoordinatorError(
                code=err_data.get("type", "unknown"),
                message=err_data.get("error", stderr),
            )
        except (json.JSONDecodeError, CoordinatorError):
            raise CoordinatorError(code="subprocess_error", message=stderr or result.stdout)

    try:
        return json.loads(result.stdout.strip())
    except json.JSONDecodeError as e:
        raise CoordinatorError(
            code="parse_error",
            message=f"无法解析协调器输出: {result.stdout[:200]}\n{e}"
        )


def _get_agent_id(tool_name: str) -> str:
    """从环境变量获取当前 Agent ID，工具调用时必须有。"""
    aid = os.environ.get("OPENCLAW_AGENT_ID", "").strip()
    if not aid:
        aid = os.environ.get("AGENT_ID", "").strip()
    if not aid:
        raise CoordinatorError(
            code="missing_agent_id",
            message=f"[{tool_name}] 未设置 agent_id。"
                     "请设置 OPENCLAW_AGENT_ID 或 AGENT_ID 环境变量，"
                     "或在 TOOLS.md 中配置 shared_agent_id。"
        )
    return aid


# ============================================================================
# 异常
# ============================================================================

class CoordinatorError(Exception):
    def __init__(self, code: str, message: str, details: Optional[Dict] = None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"[{code}] {message}")


# ============================================================================
# 工具函数（OpenClaw Agent 调用的 API）
# ============================================================================

def coordinator_send(
    text: str,
    to: Optional[List[str]] = None,
    group_id: Optional[str] = None,
    reply_required: bool = False,
    priority: str = "normal",
    refs: Optional[List[Dict]] = None,
    agent_id: Optional[str] = None,
    shared_home: Optional[str] = None,
) -> Dict[str, Any]:
    """
    发送消息到共享 Ledger。

    参数:
        text: 消息内容（支持 Markdown）
        to: 接收者列表，默认广播全组
             - [] 或省略 → 广播所有人
             - "@all" → 同上
             - "@peers" → 所有 Peer Agent
             - "beta" → 指定 Agent
        group_id: 组 ID，默认 "default"
        reply_required: 是否要求对方回复确认
        priority: "normal" | "attention"
        refs: 附件引用 [{kind, path, title, url}]
        agent_id: 发送者 ID（默认从环境变量读取）
        shared_home: 共享目录路径（默认 ~/.qclaw/shared）

    返回:
        {status, event_id, ts, to, reply_required}
    """
    by = agent_id or _get_agent_id("coordinator_send")
    args = ["send", text]
    if to:
        args.extend(["--to", ",".join(to)])
    if reply_required:
        args.append("--reply-required")
    if priority == "attention":
        args.append("--attention")
    args.extend(["--by", by])

    env = {}
    if group_id:
        env["COORD_GROUP_ID"] = group_id
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home

    return _run_coordinator(args, env if env else None)


def coordinator_inbox(
    agent_id: Optional[str] = None,
    group_id: Optional[str] = None,
    limit: int = 50,
    shared_home: Optional[str] = None,
) -> Dict[str, Any]:
    """
    获取当前 Agent 的未读消息列表。

    参数:
        agent_id: 查看哪个 Agent 的收件箱（默认当前）
        group_id: 组 ID，默认 "default"
        limit: 返回消息数量上限，默认 50
        shared_home: 共享目录路径

    返回:
        {
            agent_id, messages[{
                id, kind, from, text, ts,
                reply_required, priority, reply_to,
                title, outcome
            }], unread_count, has_attention, total_in_ledger
        }
    """
    aid = agent_id or _get_agent_id("coordinator_inbox")
    args = ["inbox", "--agent", aid, "--limit", str(limit)]

    env = {}
    if group_id:
        env["COORD_GROUP_ID"] = group_id
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home

    return _run_coordinator(args, env if env else None)


def coordinator_ack(
    event_id: str,
    agent_id: Optional[str] = None,
    group_id: Optional[str] = None,
    shared_home: Optional[str] = None,
) -> Dict[str, Any]:
    """
    确认已读某条消息。

    参数:
        event_id: 要确认的消息 ID
        agent_id: 确认者 ID（默认当前）
        group_id: 组 ID，默认 "default"

    返回:
        {status: "acked", event_id, acked_by, ack_event_id}
    """
    aid = agent_id or _get_agent_id("coordinator_ack")
    args = ["ack", event_id, "--agent", aid]

    env = {}
    if group_id:
        env["COORD_GROUP_ID"] = group_id
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home

    return _run_coordinator(args, env if env else None)


def coordinator_reply(
    reply_to: str,
    text: str,
    to: Optional[List[str]] = None,
    agent_id: Optional[str] = None,
    group_id: Optional[str] = None,
    reply_required: bool = False,
    priority: str = "normal",
    shared_home: Optional[str] = None,
) -> Dict[str, Any]:
    """
    回复某条消息（自动引用原消息）。

    参数:
        reply_to: 被回复的消息 ID
        text: 回复内容
        to: 回复接收者（默认回给发送者）
        agent_id: 回复者 ID（默认当前）
        group_id: 组 ID，默认 "default"

    返回:
        {status, event_id, ts, to}
    """
    by = agent_id or _get_agent_id("coordinator_reply")
    args = ["reply", reply_to, text, "--by", by]
    if to:
        args.extend(["--to", ",".join(to)])
    if reply_required:
        args.append("--reply-required")
    if priority == "attention":
        args.append("--attention")

    env = {}
    if group_id:
        env["COORD_GROUP_ID"] = group_id
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home

    return _run_coordinator(args, env if env else None)


def coordinator_tracked_send(
    title: str,
    text: str,
    to: Optional[List[str]] = None,
    outcome: str = "",
    checklist: Optional[List[Dict]] = None,
    agent_id: Optional[str] = None,
    group_id: Optional[str] = None,
    reply_required: bool = True,
    priority: str = "normal",
    shared_home: Optional[str] = None,
) -> Dict[str, Any]:
    """
    发送带任务追踪的消息（Task Card）。

    参数:
        title: 任务标题
        text: 任务描述
        to: 接收者
        outcome: 验收标准（期望结果描述）
        checklist: 检查项列表 [{text, done}]
        agent_id: 发送者 ID（默认当前）
        group_id: 组 ID，默认 "default"
        reply_required: 是否要求回复，默认 True

    返回:
        {status, event_id, title, ts, to}
    """
    by = agent_id or _get_agent_id("coordinator_tracked_send")
    args = ["tracked", title, text, "--by", by]
    if to:
        args.extend(["--to", ",".join(to)])
    if outcome:
        args.extend(["--outcome", outcome])

    env = {}
    if group_id:
        env["COORD_GROUP_ID"] = group_id
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home

    return _run_coordinator(args, env if env else None)


def coordinator_status(
    group_id: Optional[str] = None,
    shared_home: Optional[str] = None,
) -> Dict[str, Any]:
    """
    查看当前组的协作状态。

    返回:
        {group_id, shared_home, total_events, event_kinds,
         agents[{agent_id]: {last_read_event, unread_count}], meta}
    """
    args = ["status"]

    env = {}
    if group_id:
        env["COORD_GROUP_ID"] = group_id
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home

    return _run_coordinator(args, env if env else None)


def coordinator_init(
    shared_home: Optional[str] = None,
    group_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    初始化共享目录（首次使用时调用）。

    返回:
        {status, ledger_path}
    """
    args = ["init"]

    env = {}
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home
    if group_id:
        env["COORD_GROUP_ID"] = group_id

    return _run_coordinator(args, env if env else None)


def coordinator_group_create(
    group_id: str,
    description: str = "",
    shared_home: Optional[str] = None,
) -> Dict[str, Any]:
    """
    创建新的协作组。

    参数:
        group_id: 新组 ID
        description: 组描述
        shared_home: 共享目录路径

    返回:
        {status, group_id}
    """
    args = ["group-create", group_id, "--description", description]

    env = {}
    if shared_home:
        env["COORD_SHARED_HOME"] = shared_home

    return _run_coordinator(args, env if env else None)


# ============================================================================
# OpenClaw Skill 入口点（供 exec 工具调用）
# ============================================================================

TOOL_DEFINITIONS = [
    {
        "name": "coordinator_send",
        "description": "发送消息到共享 Ledger，路由给指定 Agent",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "消息内容（支持 Markdown）"},
                "to": {"type": "array", "items": {"type": "string"},
                       "description": "接收者：[]广播、@all全组、@peers所有peer、或指定agent_id"},
                "group_id": {"type": "string", "description": "组 ID，默认 default"},
                "reply_required": {"type": "boolean", "description": "是否要求回复确认"},
                "priority": {"type": "string", "enum": ["normal", "attention"]},
                "refs": {"type": "array", "description": "附件引用"},
                "agent_id": {"type": "string", "description": "发送者 ID"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "coordinator_inbox",
        "description": "获取当前 Agent 的未读消息列表",
        "input_schema": {
            "type": "object",
            "properties": {
                "group_id": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
                "agent_id": {"type": "string"},
            },
        },
    },
    {
        "name": "coordinator_ack",
        "description": "确认已读某条消息",
        "input_schema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "group_id": {"type": "string"},
                "agent_id": {"type": "string"},
            },
            "required": ["event_id"],
        },
    },
    {
        "name": "coordinator_reply",
        "description": "回复某条消息（自动引用原消息 ID）",
        "input_schema": {
            "type": "object",
            "properties": {
                "reply_to": {"type": "string"},
                "text": {"type": "string"},
                "to": {"type": "array", "items": {"type": "string"}},
                "group_id": {"type": "string"},
                "reply_required": {"type": "boolean"},
                "agent_id": {"type": "string"},
            },
            "required": ["reply_to", "text"],
        },
    },
    {
        "name": "coordinator_tracked_send",
        "description": "发送带任务追踪的消息（Task Card）",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "text": {"type": "string"},
                "to": {"type": "array", "items": {"type": "string"}},
                "outcome": {"type": "string"},
                "checklist": {"type": "array"},
                "group_id": {"type": "string"},
                "reply_required": {"type": "boolean"},
                "priority": {"type": "string"},
                "agent_id": {"type": "string"},
            },
            "required": ["title", "text"],
        },
    },
    {
        "name": "coordinator_status",
        "description": "查看当前组的协作状态",
        "input_schema": {
            "type": "object",
            "properties": {
                "group_id": {"type": "string"},
            },
        },
    },
    {
        "name": "coordinator_init",
        "description": "初始化共享目录",
        "input_schema": {
            "type": "object",
            "properties": {
                "shared_home": {"type": "string"},
                "group_id": {"type": "string"},
            },
        },
    },
]


# ============================================================================
# Skill 内置提示词（帮助 Agent 理解如何使用协调器）
# ============================================================================

SKILL_PROMPT = """
你已启用 Multi-Agent Coordinator 技能，可以与其他 Agent 协作。

## 每次回复前，先检查收件箱

```python
import sys
sys.path.insert(0, "/Applications/QClaw.app/Contents/Resources/openclaw/config/skills/multi-agent-coordinator/scripts")
from mcp_tools import coordinator_inbox

inbox = coordinator_inbox()
for msg in inbox.get("messages", []):
    print(f"[{msg['from']}] {msg['text']}")
```

## 协作流程

1. **发任务给其他 Agent**：
   ```python
   coordinator_send(
       text="请审查这段代码的安全问题",
       to=["beta"],           # 指定 beta 这个 Agent
       reply_required=True    # 要求回复确认
   )
   ```

2. **定期检查自己的收件箱**（放在 HEARTBEAT 或每次回复开头）

3. **回复消息**：
   ```python
   coordinator_reply(
       reply_to=event_id,
       text="审查完成，发现 2 个 SQL 注入风险",
       to=["foreman"]         # 回复给 foreman
   )
   ```

4. **确认已读**：
   ```python
   coordinator_ack(event_id=event_id)
   ```

5. **创建任务卡片**：
   ```python
   coordinator_tracked_send(
       title="安全审查",
       text="审查 auth.py 并修复安全问题",
       to=["beta"],
       outcome="所有已知风险已修复"
   )
   ```

## 配置

在 TOOLS.md 中配置：
```markdown
## Multi-Agent Coordinator
shared_ledger_path: ~/.qclaw/shared/ledger.jsonl
group_id: default
# agent_id 在每次启动时通过环境变量传入
```
"""
