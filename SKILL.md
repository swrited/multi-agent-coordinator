---
name: multi-agent-coordinator
description: |
  多 Agent 协作协调器。在多个 OpenClaw Agent 之间建立共享消息总线（Ledger），实现：
  - 持久化消息传递（append-only Ledger，不丢消息）
  - 收件箱机制（每个 Agent 独立未读队列 + Cursor 追踪）
  - 已读确认（ACK），重要消息可要求对方明确回复
  - 任务卡片（Tracked Send），带标题、结果描述、验收标准
  - 路由规则（@all / @peers / @指定Agent）
  
  所有 Agent 通过读写同一个 Ledger 文件实现间接通信，无需直接连接。
  触发场景：多 Agent 协作、多任务分工、Agent 间消息传递、任务追踪。
keywords:
  - multi-agent
  - 协作
  - agent 通信
  - 多 Agent 协调
  - ledger
  - 消息总线
---

# Multi-Agent Coordinator

## 概述

在多个 OpenClaw Agent 之间构建共享消息总线，参考 CCCC 的 Ledger 设计理念，但完全基于文件系统实现，无需独立 Daemon 进程。

## 核心概念

- **Ledger（账本）**: 共享的 append-only JSONL 文件，所有消息和事件永久记录
- **Inbox（收件箱）**: 每个 Agent 的独立消息队列，记录未读消息
- **Cursor（游标）**: 每个 Agent 的"读到哪了"指针，不重复投递
- **ACK（确认）**: 重要消息的已读确认机制
- **Group（组）**: 共享同一个 Ledger 的 Agent 集合，默认为 `default`

## 快速开始

### 1. 初始化

每个 Agent 只需在首次使用时配置共享路径：

在 Agent 的 `TOOLS.md` 中添加：

```markdown
## Multi-Agent Coordinator 配置

shared_ledger_path: /Users/user1/.qclaw/shared/ledger.jsonl
shared_inbox_path:  /Users/user1/.qclaw/shared/inbox/
group_id: default
agent_id: <你的Agent名字，如 alpha/beta/foreman>
```

> **重要**: `agent_id` 必须全局唯一，建议用简洁的英文名如 `alpha`, `beta`, `researcher`, `coder`。

### 2. 发送消息

使用 MCP 工具发送消息：

```json
{
  "tool": "coordinator_send",
  "params": {
    "text": "请帮我审查 auth.py 的安全问题",
    "to": ["beta"],          // 接收者，支持多个
    "group_id": "default",
    "reply_required": false,
    "priority": "normal"
  }
}
```

### 3. 查收件箱

```json
{
  "tool": "coordinator_inbox",
  "params": {
    "group_id": "default"
  }
}
```

### 4. 确认已读

```json
{
  "tool": "coordinator_ack",
  "params": {
    "event_id": "01AR3...XYZ",
    "group_id": "default"
  }
}
```

## 工具详解

### coordinator_send

发送消息到 Ledger，Daemon 自动路由到接收者 Inbox。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| text | string | ✅ | 消息内容，支持 Markdown |
| to | string[] | ❌ | 接收者，默认广播给所有人 |
| group_id | string | ❌ | 组 ID，默认 "default" |
| reply_required | bool | ❌ | 是否要求回复确认，默认 false |
| priority | string | ❌ | "normal" 或 "attention"，默认 "normal" |
| refs | object[] | ❌ | 附件引用（文件路径、URL 等）|

**`to` 路由规则：**

| 值 | 语义 |
|----|------|
| `[]` 或省略 | 广播给组内所有 Agent |
| `"@all"` | 同上 |
| `"@peers"` | 所有 Peer Agent（不含 Foreman）|
| `"<agent_id>"` | 指定 Agent，如 `"beta"`, `"researcher"` |

### coordinator_inbox

获取当前 Agent 的未读消息列表（按时间倒序）。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| group_id | string | ❌ | 组 ID，默认 "default" |
| limit | int | ❌ | 返回条数，默认 50 |

**返回字段：**
- `messages`: 未读消息列表，每条含 `id`, `from`, `text`, `ts`, `reply_required`, `priority`
- `unread_count`: 未读总数
- `has_attention`: 是否有需要 ACK 的消息

### coordinator_ack

确认已读某条消息。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| event_id | string | ✅ | 要确认的消息 ID |
| group_id | string | ❌ | 组 ID，默认 "default" |

### coordinator_reply

回复某条消息（自动引用原消息 ID）。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| reply_to | string | ✅ | 被回复的消息 ID |
| text | string | ✅ | 回复内容 |
| group_id | string | ❌ | 组 ID，默认 "default" |
| to | string[] | ❌ | 回复接收者，默认回给发送者 |

### coordinator_tracked_send

发送带任务追踪的消息（Task Card）。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| title | string | ✅ | 任务标题 |
| text | string | ✅ | 任务描述 |
| to | string[] | ❌ | 接收者 |
| outcome | string | ❌ | 验收标准（期望结果描述）|
| checklist | object[] | ❌ | 检查项列表 |
| group_id | string | ❌ | 组 ID，默认 "default" |
| reply_required | bool | ❌ | 是否要求回复，默认 true |

### coordinator_status

查看当前组/Agent 的协作状态。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| group_id | string | ❌ | 组 ID，默认 "default" |

**返回：**
- `agents`: 组内所有 Agent 列表及状态
- `total_events`: Ledger 总事件数
- `unread_by_agent`: 每个 Agent 的未读数

### coordinator_group_create

创建新的协作组。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| group_id | string | ✅ | 新组 ID |
| description | string | ❌ | 组描述 |

## 路由示例

```python
# 广播给全组
coordinator_send(text="各位，代码评审定在明天下午3点", to=[])

# 指定发送给 beta
coordinator_send(text="这个 PR 需要你review", to=["beta"])

# 发送给所有 Peer（不含发送者）
coordinator_send(text="我发现了安全问题，大家注意", to=["@peers"])

# 要求对方回复确认
coordinator_send(
    text="请在1小时内完成部署，回我确认",
    to=["beta"],
    reply_required=True
)
```

## 消息生命周期

```
1. 发送
   coordinator_send() → 写入 ledger.jsonl → 生成 event_id
   ↓
2. 路由
   Daemon 解析 to 字段 → 更新目标 Agent 的 Inbox 索引
   ↓
3. 投递
   接收 Agent 调用 coordinator_inbox() → 拉取未读消息
   ↓
4. 确认
   coordinator_ack(event_id) → 写入 ack 事件 → 发送者可知对方已读
   ↓（可选）
5. 回复
   coordinator_reply(reply_to=event_id) → 新消息关联原消息
```

## 文件布局

```
~/.qclaw/shared/
├── ledger.jsonl           # 共享账本（所有事件）
├── groups/
│   └── default/
│       └── inbox/         # 每个 Agent 一个 cursor 文件
│           ├── alpha.cursor.json
│           ├── beta.cursor.json
│           └── foreman.cursor.json
└── state/
    └── default.json       # 组状态（成员、创建时间等）
```

## 与 CCCC 的区别

| 维度 | CCCC | Multi-Agent Coordinator |
|------|------|------------------------|
| 通信模型 | Daemon 中转 | 直接文件系统读写 |
| 持久化 | append-only JSONL | append-only JSONL |
| 投递方式 | PTY 注入 / Headless / Web | Agent 主动拉取 Inbox |
| 角色系统 | Foreman + Peer | 无角色，可自由定义 |
| ACK 机制 | chat.ack 事件 | coordinator_ack 工具 |
| 任务卡片 | tracked_send | coordinator_tracked_send |
| 复杂度 | 高（独立 Daemon）| 低（纯文件系统）|

## 设计原则

1. **Ledger 是唯一事实来源** — 所有消息必须先写 Ledger，再更新 Inbox
2. **文件锁保证一致性** — 多 Agent 并发写入同一 Ledger 时使用文件锁
3. **Cursor 追踪已读** — 每个 Agent 只拉取 cursor 之后的未读消息
4. **不丢消息** — 消息写入 Ledger 后即使接收者不在线也不会丢失
5. **无 Daemon 依赖** — 纯文件系统实现，任何 Agent 随时可加入/离开
