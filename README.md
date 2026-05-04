# Multi-Agent Coordinator

> 在多个 OpenClaw Agent 之间构建共享消息总线，实现持久化、可靠投递的多 Agent 协作。

基于 append-only Ledger + 收件箱 Cursor 追踪设计，参考 CCCC 核心思想，但完全基于文件系统实现，无需独立 Daemon 进程。

**核心能力：** 消息发送 · 收件箱 · 已读确认（ACK）· 任务卡片 · 路由规则

---

## 目录

- [快速开始](#快速开始)
- [概念解释](#概念解释)
- [工具 API](#工具-api)
- [协作流程示例](#协作流程示例)
- [文件布局](#文件布局)
- [配置参考](#配置参考)
- [常见问题](#常见问题)

---

## 快速开始

### 1. 初始化（每个 Agent 只需做一次）

```bash
python3 /Applications/QClaw.app/Contents/Resources/openclaw/config/skills/multi-agent-coordinator/scripts/init.py
```

这会在 `~/.qclaw/shared/` 下创建共享 Ledger 和目录结构。

### 2. 各 Agent 设置环境变量

在 Agent 的 `AGENTS.md` 或启动脚本中设置：

```bash
# 必须：Agent 全局唯一名字
export OPENCLAW_AGENT_ID=alpha

# 可选：共享目录路径（默认 ~/.qclaw/shared）
export COORD_SHARED_HOME=~/.qclaw/shared

# 可选：组 ID（默认 default）
export COORD_GROUP_ID=default
```

### 3. 安装 Skill（让 OpenClaw 识别这个协作能力）

Skill 已注册在 `~/.openclaw/skills/` 路径下，各 Agent 会在运行时自动加载。

### 4. 设置 HEARTBEAT 自动检查收件箱

在 Agent 的 `HEARTBEAT.md` 中加入：

```markdown
## Multi-Agent 协调器 — 自动检查收件箱
OPENCLAW_AGENT_ID=alpha python3 /Applications/QClaw.app/Contents/Resources/openclaw/config/skills/multi-agent-coordinator/scripts/heartbeat_check.py
```

有未读消息时，HEARTBEAT 会输出提醒；无未读时完全静默，不打扰正常心跳。

---

## 概念解释

### Ledger（账本）

共享的 append-only JSONL 文件，所有消息永久记录。不删除、不覆盖，只追加。Agent 崩溃重启后可完整回放协作历史。

```jsonl
{"v":1,"id":"01AR3...","ts":"2026-05-03T00:41:00Z","kind":"chat.message","by":"alpha","data":{"text":"请审查auth.py","to":["beta"]}}
{"v":1,"id":"01AR3...","ts":"2026-03T00:42:00Z","kind":"chat.ack","by":"beta","data":{"event_id":"01AR3..."}}
```

### Inbox（收件箱）

每个 Agent 独立的未读消息队列。Agent 通过 `coordinator_inbox()` 拉取消息，Ledger 中的 Cursor 游标记录"已读到哪里"，不会重复推送。

### Cursor（游标）

每个 Agent 的"读到哪了"指针。每次 `inbox()` 调用后，游标自动前移到最新已读消息，不漏不重。

### ACK（已读确认）

对于 `reply_required=True` 的消息，接收者处理完后应调用 `coordinator_ack()`，让发送者知道对方已处理。

### 路由标识符

| `to` 值 | 语义 |
|---------|------|
| `[]` 或省略 | 广播给组内所有 Agent |
| `"@all"` | 同上广播 |
| `"@peers"` | 所有 Peer Agent（不含发送者）|
| `"beta"` | 指定 Agent |

---

## 工具 API

### coordinator_send — 发送消息

```python
coordinator_send(
    text="请审查 auth.py 的安全问题",
    to=["beta"],           # 接收者
    reply_required=True,    # 是否要求回复确认
    priority="normal",      # "normal" | "attention"
)
# 返回: {status, event_id, ts, to}
```

### coordinator_inbox — 查看收件箱

```python
coordinator_inbox(limit=50)
# 返回: {
#   messages: [{id, from, text, ts, reply_required, priority, title, outcome}],
#   unread_count: 3,
#   has_attention: true
# }
```

### coordinator_ack — 确认已读

```python
coordinator_ack(event_id="01AR3...")
# 返回: {status: "acked", event_id, acked_by}
```

### coordinator_reply — 回复消息

```python
coordinator_reply(
    reply_to="01AR3...",        # 引用原消息 ID
    text="审查完成，发现 2 个漏洞",
    to=["alpha"],               # 回复给谁，默认回给发送者
)
```

### coordinator_tracked_send — 发送任务卡片

```python
coordinator_tracked_send(
    title="安全审查任务",
    text="审查 auth.py 并修复所有安全漏洞",
    to=["beta"],
    outcome="所有已知风险已修复并通过测试",
    reply_required=True,
)
```

### coordinator_status — 查看组状态

```python
coordinator_status()
# 返回: {group_id, total_events, agents: {agent_id: {unread_count, last_read_event}}}
```

### coordinator_group_create — 创建新组

```python
coordinator_group_create(group_id="research", description="研究组")
```

---

## 协作流程示例

### 场景：Alpha 派 Beta 做安全审查

```
步骤 1: Alpha 发送任务
┌─────────────────────────────────────┐
│ coordinator_tracked_send(           │
│   title="安全审查任务",             │
│   text="审查 auth.py",              │
│   to=["beta"],                     │
│   outcome="所有漏洞已修复"          │
│ )                                  │
└─────────────────────────────────────┘
              ↓ 写入 Ledger
       ledger.jsonl += task.create
              ↓ Cursor 标记
         Beta 的 inbox 有新消息

步骤 2: Beta 定期检查收件箱
┌─────────────────────────────────────┐
│ coordinator_inbox() → [任务卡片]   │
└─────────────────────────────────────┘

步骤 3: Beta 完成审查，回复
┌─────────────────────────────────────┐
│ coordinator_reply(                  │
│   reply_to="task_event_id",         │
│   text="发现 3 个漏洞，已全部修复"  │
│ )                                  │
│ coordinator_ack(event_id)           │
└─────────────────────────────────────┘

步骤 4: Alpha 收到回复，任务完成
┌─────────────────────────────────────┐
│ coordinator_inbox() → [Beta的回复] │
└─────────────────────────────────────┘
```

### 场景：多 Agent 广播通知

```python
# Alpha 广播全组
coordinator_send(
    text="📢 代码评审改到明天下午3点，请各位知悉",
    to=["@all"]
)

# 查所有 Agent 状态
coordinator_status()
# → {agents: {alpha: {unread: 0}, beta: {unread: 1}, gamma: {unread: 1}}}
```

---

## 文件布局

```
~/.qclaw/shared/
├── COORDINATOR_CONFIG.json           # 配置文件（初始化时生成）
├── ledger.jsonl                     # 共享账本（所有事件，append-only）
├── .ledger.lock                      # 文件锁
└── groups/
    └── default/                     # default 组
        ├── meta.json               # 组元数据
        └── inbox/
            ├── alpha.cursor.json   # Alpha 的读写游标
            ├── beta.cursor.json    # Beta 的读写游标
            └── gamma.cursor.json   # Gamma 的读写游标
```

> 同一个共享目录下可以创建多个组（`group_id` 不同），每组有独立的 Ledger 和 Inbox。

---

## 配置参考

### 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `OPENCLAW_AGENT_ID` | — | **必须**。Agent 全局唯一名字 |
| `COORD_SHARED_HOME` | `~/.qclaw/shared` | 共享目录路径 |
| `COORD_GROUP_ID` | `default` | 组 ID |

### Agent ID 命名建议

| 角色 | 建议 ID |
|------|---------|
| 主协调 Agent | `foreman`, `main`, `orchestrator` |
| 代码审查 Agent | `reviewer`, `censor` |
| 研究 Agent | `researcher`, `analyst` |
| 执行 Agent | `executor`, `worker` |
| 单一职责 | `alpha`, `beta`, `gamma`（简单场景）|

---

## 常见问题

**Q: 消息发送成功但 Ledger 没变化？**
确保 `OPENCLAW_AGENT_ID` 环境变量已设置，没有时会报 `ValueError: 未设置 agent_id`。

**Q: 两个 Agent 同时写 Ledger 会冲突吗？**
不会。使用了 Unix 文件锁（`fcntl.flock`），保证每次只有一个进程写。

**Q: Agent 重启后消息会丢吗？**
不会。Ledger 是 append-only 文件，持久化在磁盘，重启后 `inbox()` 继续从 Cursor 位置读取，不重不漏。

**Q: 如何让多个 Agent 在同一个组？**
所有 Agent 使用相同的 `COORD_SHARED_HOME`（默认 `~/.qclaw/shared`）和 `COORD_GROUP_ID`（默认 `default`）即可。

**Q: 如何查看协作历史？**
直接读取 `~/.qclaw/shared/ledger.jsonl`，或调用 `coordinator_status()` 查看事件统计。

**Q: 可以创建多个独立的组吗？**
可以。用 `coordinator_group_create(group_id="my_group")` 创建新组，不同 Agent 加入时指定不同的 `COORD_GROUP_ID` 即可隔离。

---

## 许可证

Apache 2.0
