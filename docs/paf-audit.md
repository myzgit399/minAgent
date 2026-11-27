# PAF Phase 0 — minAgent 现有工程审计

**审计对象：** `C:/Users/<user>/grok/minAgent`（branch `main`）
**SPEC：** `specs/PAF_Spec.md` v0.2
**审计方式：** 直接读取仓库现状（行数、入口、真实符号），不依据文档描述推断
**结论摘要：** Agent / Tool / Provider / 编码能力都已存在且规模可观；**Engine Gateway 与 Coding Engine 完全不存在**，是本次唯一需要从零构建的部分。

---

## 1. 现有代码规模（实测）

| 目录 | 行数 | 文件数 | 说明 |
|---|---:|---:|---|
| `hermes_cli/` | 328,809 | 888 | CLI 混入、配置、slash 命令、web server |
| `agent/` | 160,176 | 462 | Agent 运行时、模型适配、辅助模型、记忆 |
| `gateway/` | 142,603 | 405 | **消息网关**（平台适配器、会话事件、流式消费） |
| `tools/` | 141,852 | 408 | 工具后端、注册表、委托（子 Agent） |
| `tui_gateway/` | 51,202 | 128 | JSON-RPC 传输层 |
| `cron/` | 22,017 | 62 | 调度器、kanban 派发 |
| `acp_adapter/` | 6,812 | 22 | 编辑器 ACP 接入 |
| `providers/` | 1,892 | 3 | `ProviderProfile` 注册表 |
| `hermes_platform/` | 2,134 | 15 | 主机事实解析 |
| `grok-engine/crates/codegen/` | — | 90 crates | 内嵌 Grok Build（Rust）：编辑、worktree、gix、diff、codebase-graph |

关键入口（真实存在，已核对行数）：

| 文件 | 行数 | 职责 |
|---|---:|---|
| `run_agent.py` | 1,581 | `AIAgent` 门面 |
| `gateway/run.py` | 5,144 | 消息网关主循环 |
| `hermes_state.py` | 1,748 | `SessionDB` 门面（会话持久化） |
| `tools/registry.py` | 1,264 | 工具注册与发现 |
| `tools/delegate_tool.py` | 1,006 | 子 Agent 委托 |
| `tools/mcp_tool.py` | 705 | MCP 客户端 |
| `hermes_cli/web_server.py` | 1,549 | FastAPI 服务（dashboard） |

---

## 2. 模块 → 代码位置清单

| SPEC 模块 | 实际位置 | 状态 |
|---|---|---|
| Agent Core（Loop / 任务理解 / 规划） | `run_agent.py` + `agent/agent_init*.py` + `agent/agent_runtime_helpers*.py` | 已有 |
| Session / 上下文 | `hermes_state.py` + `hermes_state_*.py` | 已有 |
| Gateway（会话/消息） | `gateway/run.py`、`gateway/stream_*.py`、`gateway/platform_registry.py` | 已有（**非** PAF Engine Gateway） |
| Memory | `agent/memory_manager*.py`、`agent/memory_provider.py`、`tools/memory_tool.py` | 已有 |
| Skills | `skills/`（含 `skills/index-cache`）、`agent/curator*.py` | 已有 |
| Tool System | `tools/registry.py`、`model_tools.py`、`toolsets.py` | 已有 |
| Model Provider | `providers/base.py` + `agent/anthropic_adapter.py`、`agent/auxiliary_client*.py` | 已有 |
| Model 目录 / 倍率 | `hermes_cli/model_catalog_static_config.py`（新增）、`model_multipliers.py` | **已有（本次完成）** |
| Coding（Grok Build 融合） | `grok-engine/crates/codegen/*`（90 crates） | 已有（Rust 侧，未接入统一协议） |
| Planning | 无独立模块；由 Agent Core 的提示词 + 子 Agent 承担 | 部分 |
| Code Editing | `tools/patch`、`tools/write_file`、Grok crates | 已有（无统一 artifact 输出） |
| Subagents | `tools/delegate_tool*.py`、`tools/async_delegation*.py` | 已有 |
| Terminal | `tools/terminal_tool.py`、`tools/environments/` | 已有 |
| Git / Worktree | `grok-engine/crates/codegen/xai-fast-worktree`、`xai-gix-status` | 已有（Rust） |
| Build & Test | `scripts/run_tests.sh`、`scripts/check` | 部分（无结构化报告模型） |
| MCP | `tools/mcp_tool.py` | 已有 |
| UI | `apps/desktop/`（Electron）、`ui-tui/`、`web/` | 已有 |
| **Engine Registry / Task Dispatch / Event Stream / Artifact / Execution Control** | **不存在** | **缺失** |
| **Knowledge Layer（PAF 统一接口）** | **不存在**；记忆与会话耦合 | **缺失** |
| **Model Router（能力选择层）** | **不存在**；模型选择散落在 `model_switch_providers.py` 等 UI 路径 | **缺失** |

---

## 3. 已实现功能清单

- 单个 Agent 核心跨 CLI / TUI / Electron / Web / ACP / 25+ 消息平台的统一会话。
- 工具编排（`model_tools.handle_function_call`）、工具注册表、工具集门控。
- 子 Agent 委托、异步委托、可恢复委托。
- 终端执行（多后端）、文件读写、补丁应用、搜索。
- 模型 Provider 适配（OpenAI 兼容 / Anthropic / 自定义 endpoint）、辅助模型、密钥轮转、限流退避。
- 会话持久化、上下文压缩（`agent/compaction*`）、提示词缓存不变式。
- 插件与 Skills 体系（原生插件、`skill_manage`、curator）。
- 静态模型目录 + 倍率（本次完成，minAgent 与内嵌 grok build 共用同一份 `config.yaml`）。

## 4. 已有接口清单（PAF 可直接复用的接缝）

| 接口 | 位置 | 复用方式 |
|---|---|---|
| 工具调用 | `model_tools.handle_function_call()` | Coding Engine 以「工具」方式执行编辑/命令 |
| 子 Agent | `tools/delegate_tool.py` | Explore / Planner / Reviewer / Tester 子 Agent |
| 会话存储 | `hermes_state.SessionDB` | Gateway 任务与事件的持久化范式参考 |
| 模型目录 | `hermes_cli.model_catalog_static_config` | Model Router 的能力表数据源 |
| Provider 适配 | `providers/base.py::ProviderProfile` | Model Router 的调用层 |
| 静态配置 | `config.yaml` | 新增 `engines:` / `model_router:` 段 |

## 5. 依赖关系（现有）

```text
run_agent.py (AIAgent)
   ├── agent/*            (模型适配、压缩、记忆)
   ├── model_tools.py ──► tools/registry.py ──► tools/* 后端
   ├── hermes_state.py    (SessionDB)
   └── hermes_cli/*       (config, skills, slash)

gateway/run.py (消息网关)
   ├── gateway/platforms/* (25+ 适配器)
   ├── gateway/stream_*    (流式消费)
   └── hermes_state.py

apps/desktop (Electron) ──IPC──► hermes_cli/web_server.py (FastAPI)
                              └──► gateway 守护进程
```

**关键观察：** `gateway/` 与 PAF 的 Engine Gateway 同名但职责不同。PAF 的 Engine Gateway 必须是**独立进程 + 独立协议**，否则 §14-G 的「Engine 可独立启停 / 可替换」无法验证。因此不复用 `gateway/`，新开 `engines/`。

---

## 6. PAF 目标架构映射（保留 / 扩展 / 适配 / 重构 / 新增）

| 目标组件 | 处置 | 理由 |
|---|---|---|
| Agent Core | **保留** | 满足 §4，只新增「向 Gateway 提交任务」的一个出口 |
| Session / Memory | **保留** | 记忆继续由 `agent/memory_*` 承担 |
| 消息 Gateway | **保留** | 与 Engine Gateway 不同层次，互不替代 |
| Tool System | **保留** | Coding Engine 通过工具执行 |
| Provider 适配 | **扩展** | 增加「按能力选择」的封装（Model Router） |
| 静态模型目录 | **扩展** | 增加 `capabilities` 字段供 Router 使用 |
| Grok Build crates | **适配** | 由 Coding Engine 以子进程/工具方式调用，不重写 |
| **Engine Gateway** | **新增** | Registry / Dispatcher / Context / Event / Artifact / Control |
| **Coding Engine** | **新增** | 在现有工具与 Grok 能力之上组织 Plan→Edit→Test→Diff |
| **Knowledge Layer** | **新增** | `knowledge/`，统一 search/read/create/update/reference/list |
| **Model Router** | **新增** | `model_router/`，能力声明 + 选择 + 适配 |
| Research / Automation Engine | **新增** | 验证 Gateway 通用性 |

**不做：** 不移动 `agent/`、`gateway/`、`tools/` 的任何现有文件；不为目录整齐而重写成熟代码。

## 7. 需要新增的模块清单（按 Phase）

| Phase | 新增 | 说明 |
|---|---|---|
| 0 | `docs/paf-audit.md` | 本文件 |
| 1 | `engines/protocol/` | Task / Event / Artifact / Context / Capability / 状态机 / 错误码 / JSON Schema |
| 1 | `engines/gateway/` | registry、store（SQLite）、events（回放）、artifacts、dispatcher、context、FastAPI app |
| 1 | `engines/CodingEngine/` | project context、planner、editor、diff、build&test、workspace |
| 1 | `interfaces/engine_api/` | 8 个 API 的契约文档 + 契约测试 |
| 2 | `knowledge/` | 统一 Knowledge 接口 + Markdown/JSON 存储 |
| 3 | `engines/gateway/lifecycle.py` | 暂停/恢复/取消/重试、事件重放、心跳 |
| 4 | `model_router/` | 能力表 + 选择策略 + Provider 适配 |
| 5 | `engines/research/`、`engines/automation/` | 同协议的最小可用实现 |

## 8. 已知约束（影响实施）

- **Python 3.11.9** 为可运行解释器；不得使用 PEP 695 语法（`type X = ...`、`class C[T]`）。
- 仓库规范：单文件 ≤ 2000 行、函数 CC ≤ 20、嵌套 ≤ 6、导入置顶、目录化时 `__init__.py` 只做门面。
- `fastapi 0.117.1` / `starlette 0.48.0` / `httpx 0.25.2` / `anyio` 已可用；`pytest-asyncio` **未安装**，异步测试用 `anyio` 的 pytest 插件。
- 本机对外网络受限（部分供应商探测超时），因此 **Engine 的模型调用必须可注入**，测试用确定性假实现，不改动生产代码路径。
- `~/.hermes` 硬编码被 HX001 禁止；新代码统一走 `hermes_constants.get_hermes_home()`。
