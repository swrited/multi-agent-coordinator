#!/usr/bin/env python3
"""
HEARTBEAT 检查脚本 — 定时检查收件箱，有未读消息时输出提醒。

在 HEARTBEAT.md 中引用：
  ```bash
  OPENCLAW_AGENT_ID=<your_agent_id> python3 <skill_dir>/scripts/heartbeat_check.py
  ```

输出示例（有待读消息时）：
  📨 [alpha] 3 条未读消息:
     - [from: beta] "已完成审查..."
     - [from: gamma] "测试消息"
  ⚠️ 需要回复确认: 1 条

输出示例（无未读时）：无输出（静默）
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from coordinator import Coordinator, resolve_paths, load_config_from_env


def main() -> int:
    config = load_config_from_env()
    agent_id = config.get("agent_id") or os.environ.get("OPENCLAW_AGENT_ID", "").strip()

    if not agent_id:
        print("⚙️ [coordinator] 未设置 agent_id，跳过检查")
        return 0

    paths = resolve_paths(
        shared_home=config.get("shared_home") or None,
        group_id=config.get("group_id") or None,
    )
    coord = Coordinator(paths)

    try:
        result = coord.inbox(agent_id=agent_id, limit=10)
    except Exception:
        return 0  # 出错静默跳过

    messages = result.get("messages", [])
    unread_count = result.get("unread_count", 0)
    has_attention = result.get("has_attention", False)

    if not messages:
        return 0  # 无未读，静默

    # 有消息 → 输出提醒
    lines = [f"📨 [{agent_id}] {unread_count} 条未读消息:"]

    for msg in messages[:5]:
        from_ = msg.get("from", "?")
        text = msg.get("text", "")
        kind = msg.get("kind", "chat.message")
        reply_req = msg.get("reply_required", False)
        title = msg.get("title")

        # 截断文本
        display = title or text
        if len(display) > 60:
            display = display[:57] + "..."

        prefix = "📋" if kind == "task.create" else "💬"
        reply_tag = " 🔔" if reply_req else ""
        lines.append(f"   {prefix} [from: {from_}] \"{display}\"{reply_tag}")

    if has_attention:
        lines.append("⚠️  有消息需要回复确认，请及时处理")

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
