# 结构化 Plan Mode（grok build 原生移植）

> 用户明确要求保留 plan mode 交互并迁入 minAgent。本批把 grok build 的结构化 plan mode
> 从「只有软 prompt」提升为「有状态机 + 硬编辑门 + 审批流」的完整原生实现。

## 为什么之前判为「已有等价」是错的

minAgent 原有 `/plan` 只是注入一段 prompt（`agent/plan_prompt.py`），让模型写一份 markdown 计划，
**没有任何强制**：模型可以在 plan 模式下随意改文件、跑命令，没有模式状态、没有审批、没有退出门。
grok 的 plan mode 是 `xai-grok-shell/src/session/plan_mode.rs` 的 `PlanModeTracker` 状态机 +
`enter_plan_mode`/`exit_plan_mode` 两个工具 + 编辑门禁，属于真实能力缺口。

## 迁移内容（逐项对照 grok 源码）

| grok (Rust) | minAgent (Python) | 位置 |
|---|---|---|
| `PlanModeState{Inactive,Pending,Active,ExitPending}` | `PlanModeState` str enum，同四态 | `agent/plan_mode.py` |
| `PlanModeTracker` 状态机 + 快照 | `PlanModeTracker`（stage_enter / activate_on_first_prompt / activate_mid_turn / withdraw_pending_activation / stage_exit / finish_turn_after_exit / exit_decision） | `agent/plan_mode.py` |
| `from_snapshot`（PENDING→Inactive，EXIT_PENDING→Inactive+exit_reminder） | 同名 classmethod，折叠语义一致 | `agent/plan_mode.py` |
| full/sparse/reentry 交替 reminder | `plan_mode_reminder()`，`reminder_count` 偶数 full / 奇数 sparse / 重入 reentry | `agent/plan_mode.py` |
| `plan_mode_edit_gate`（ACTIVE 时拒绝非计划文件写入） | `is_edit_allowed()`：读工具白名单 + 写工具仅允许 plan 文件（Path.resolve 比较）+ 未知工具 fail-closed | `agent/plan_mode.py` |
| `EnterPlanModeTool` / `ExitPlanModeTool` | `enter_plan_mode` / `exit_plan_mode` 原生工具（toolset=plan，defer） | `tools/tool_plan_mode.py` |
| `PlanModeSnapshot` 持久化到 session 目录 | 每 session 一个 JSON，`<hermes home>/plan_mode/<sid>.json`，线程锁 + 原子 replace，损坏 JSON 当无状态 | `tools/tool_plan_mode.py` |
| 计划文件 seed（不截断已有内容） | `_seed_plan_file()`：父目录 mkdir，仅不存在时写 `# Implementation Plan\n` | `tools/tool_plan_mode.py` |
| exit 审批 fail-closed（未知 outcome 留在 plan mode） | `exit_decision()`：仅 `approved` 退出，`abandoned`/未知 fail-closed | `agent/plan_mode.py` + `tools/tool_plan_mode.py` |
| pager 的 `pre_tool_call` 编辑拦截 | **核心工具路径**：`agent/tool_executor._pre_tool_block` 与 `agent/agent_runtime_helpers._pre_tool_block_message` 在插件 hook 放行后仍会咨询核心 gate（fail-open；plan mode 未激活时每次调用只付一次 `stat`） | `agent/tool_executor.py`、`agent/agent_runtime_helpers.py` |
| 每轮 reminder 注入 | `agent/turn_context._collect_pre_llm_call_context` 在装配用户消息上下文时追加（full/sparse 交替） | `agent/turn_context.py` |
| 可选插件封装（非必需） | `plugins/plan-mode/` 注册 `pre_tool_call` + `pre_llm_call`，供显式启用的用户复用；**核心已是权威执行点** | `plugins/plan-mode/__init__.py` |

> 为什么编辑门不在插件里：bundled hook 插件的 `kind` 是 `standalone`，`gate_manifest` 只在
> `plugins.enabled` 列出时才加载它——新装机器上会「有状态、无强制」。grok 把这套放在 session
> 核心里，minAgent 同样放在工具路径上，插件仅作为可选封装保留。

## 用户接口

- `/plan [task]` — 进入结构化 plan mode（激活 tracker）并注入写计划 prompt。
  编辑门禁生效：除计划文件外所有写工具/terminal/未知工具被拦截，读探索正常。
- `/planmode exit` 或 `/planmode approve` — 审批退出，恢复全部编辑权限（人已点击，即视为批准）。
- `/planmode abandon` — 放弃计划并退出 plan mode（grok 的 abandon 同样清除模式）。
- `/planmode show` — 打印当前计划文件内容。
- `/planmode status`（或裸 `/planmode`）— 打印模式状态与计划文件路径。
- 模型也可自行调用 `enter_plan_mode` / `exit_plan_mode` 工具（defer，按需发现），
  与 grok 里模型自主决定进入 plan mode 的行为一致。**模型不能自批**：`exit_plan_mode`
  默认走人工审批门（`require_approval=true`），拿不到人类答复即 fail-closed 留在 plan mode。

## 关键语义

- **硬门**：ACTIVE 时 `patch` / `write_file` / `hashline_edit` / `terminal` 等
  只允许目标是当前计划文件；`read_file` / `search_files` / `symbol_search` /
  `delegate_task` / `todo_*` 等只读工具全放行；未知工具一律拒绝（fail-closed）。
- **审批**：`exit_plan_mode(outcome="approved")` 才退出；任何未知 outcome 保持 ACTIVE。
- **重启生存**：状态快照落盘，process 重启后恢复；PENDING/EXIT_PENDING 折叠为 INACTIVE
  （与 grok 一致，瞬态不跨重启）。
- **fail-open 插件**：`plugins/plan-mode/` 的两个 hook 捕获所有异常返回 None，
  插件自身故障不会瘫痪 agent；只有显式的编辑拒绝/reminder 才生效。

## 验证

- 单元测试：`tests/agent/test_plan_mode.py` + `tests/tools/test_tool_plan_mode.py` +
  `tests/tools/test_plan_mode_plugin.py` 共 **122 passed**。
- 组合回归（含 tool_search / toolsets / registry / prompt surface）**228 passed**。
- 端到端实测：activate→ACTIVE→reminder 注入→拦截计划文件外编辑→允许计划文件/读→
  `approve` 退出→恢复全部编辑，全部符合预期。
- 插件发现实测：`collect_directory_manifests()` 识别 `plan-mode`；`register(ctx)` 注册
  `pre_tool_call` + `pre_llm_call`；hook 返回 `{"action":"block",...}` 阻断生效。

## 与 xgrok tile 的关系

xgrok tile 是内嵌 grok build 的 UI 载体（跑真 `grok.exe` 的伪终端 tab），它自带的 plan mode
正是本次移植的来源。移植后 minAgent 自身具备等价的结构化 plan mode，
因此下线 xgrok tile / grok.exe 不再丢失 plan mode 交互。
