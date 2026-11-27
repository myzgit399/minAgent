# PAF 实施记录 — Phase 0–5

**SPEC：** `specs/PAF_Spec.md` v0.2
**工程：** `C:/Users/<user>/grok/minAgent`（branch `main`）
**审计：** `docs/paf-audit.md`（Phase 0 产出）
**测试：** `tests/engines/` — 84 项，全绿

本文按 SPEC §14 的验收标准逐条对应实现与证据，并记录 §16.2 要求的技术决策。

---

## 交付物总览

| 目录 | 行数量级 | 职责 |
|---|---:|---|
| `engines/protocol/` | ~1.1k | Task / Event / Artifact / Context / Capability / 状态机 / 错误码 / 八接口契约 |
| `engines/runtime/` | ~600 | 引擎侧 ASGI app（`create_engine_app`）+ `Emitter` + `ControlHandle` |
| `engines/gateway/` | ~1.5k | Registry / TaskStore(SQLite) / EventBus / ArtifactStore / EngineClient / Dispatcher / HTTP+SSE API |
| `engines/CodingEngine/` | ~1.1k | Project Context / Planner / Editor+Diff / Build&Test / `CodingEngine` |
| `engines/research/` | ~250 | Research Engine（只读、带引用） |
| `engines/automation/` | ~250 | Automation Engine（白名单命令） |
| `engines/paf.py`, `engines/cli.py` | ~180 | 组合根 + CLI |
| `knowledge/` | ~600 | 统一 Knowledge 接口（Markdown+frontmatter）、HTTP 路由、引擎适配器 |
| `model_router/` | ~500 | 能力表 + 确定性选择 + Provider 适配器 |
| `interfaces/engine_api/`, `interfaces/knowledge_api/` | 文档 | 接口契约 |
| `tests/engines/` | ~2.6k | 84 项行为契约测试 |

**未改动** 任何现有 `agent/`、`gateway/`、`tools/`、`hermes_cli/` 文件（SPEC §3.3：不得为目录整齐重写成熟代码）。

---

## Phase 1 — Engine Gateway 与 Coding Engine 同步实施

### 接口契约先行（SPEC §8.3）

八套 API 以数据形式定义在 `engines/protocol/schema.py::API_CONTRACT`，由 Pydantic 模型生成 JSON Schema，`GET /v1/contract` 提供，`tests/engines/test_protocol.py` 断言八套齐全。Gateway 与 Engine 各自实现、同一套契约测试。

### 状态机（SPEC §6.3）

`engines/protocol/states.py`：`CREATED → QUEUED → RUNNING ⇄ WAITING_APPROVAL/WAITING_INPUT → COMPLETED|FAILED|CANCELLED|INTERRUPTED`，`FAILED|CANCELLED|INTERRUPTED → QUEUED`（retry），`COMPLETED` 为唯一终态。非法边返回 `409 invalid_transition`。

### 事件协议（SPEC §6.4）

- Gateway 维护**单一** per-task 单调 `sequence`；引擎自带序号在 `_ingest` 处被重编号（否则两个序列空间会在主键上互相覆盖，实测会吞掉 `task.created`）。
- 事件先落 SQLite 再 fan-out 给 SSE 订阅者；`Last-Event-ID` 从durable log 回放，重连不丢不重。
- 15s keep-alive 注释帧。

### Artifact（SPEC §6.5）

`ArtifactStore.record()` 统一计算 `sha256/size`，>64 KiB 落盘到 `<HERMES_HOME>/engines/artifacts/<task>/`，行内只留引用 —— 大 diff 不经过流。

### Coding Engine（SPEC §7.1）

| 能力 | 实现 | 证据 |
|---|---|---|
| A 项目上下文 | 文件索引（预算 20k 文件）、语言统计、manifest 解析（pyproject/package.json/Cargo.toml/requirements）、测试目录、关键词检索 | `test_analysis_detects_structure_dependencies_and_relevance` |
| B Planning | 确定性规划：步骤、影响文件、风险（无 git / 无测试 / 关键词无命中）、测试策略；**不可行动时 `actionable=False` 而不是编造代码** | `test_planner_reports_edit_requests_as_not_actionable` |
| C 代码编辑 | `Editor.apply()`：路径逃逸拒绝、预镜像快照、no-op 跳过 | `test_edit_outside_the_project_is_refused`、`test_editor_skips_no_op_edits` |
| D Diff Review | `difflib` 统一 diff + 文件清单；`Editor.revert()` 回滚 | `test_edits_are_applied_diffed_and_reported`、`test_editor_revert_restores_the_pre_image` |
| E Build & Test | 按 manifest 派生 argv（**无 shell**）、错误定位、失败即失败 | `test_build_and_test_failure_fails_the_task` |
| F Subagents | 复用现有 `tools/delegate_*`（未改动），Engine 不重造 | 见 Phase 0 审计 |
| G Git & Worktree | `Editor.diff_files()` 走 `git diff`；Rust `xai-fast-worktree` 保留 | `engines/CodingEngine/editor.py` |
| H Project Instructions | 识别 `AGENTS.md` / `CLAUDE.md`，写入计划产物的 `## Project instructions` | 实测计划输出 |

### 端到端真实验收

```
$ python -m engines.cli engine coding --port 8901     # 独立进程
$ python -m engines.cli gateway --port 8900
POST /v1/engines  → 200
POST /v1/tasks    → 201 QUEUED
GET  /v1/tasks/task-demo-1 → COMPLETED
GET  /v1/tasks/task-demo-1/artifacts → task_plan (text/markdown)
```

真实项目（含 `pyproject.toml`/`src`/`tests`/`AGENTS.md`）产出计划：索引 4 文件 10 行、命中 3 个相关文件、风险「非 git 仓库」、测试策略 `python -m pytest -q`、项目指令 `AGENTS.md`。

---

## Phase 2 — Knowledge Integration

- `knowledge/store.py`：Markdown + YAML frontmatter，目录即作用域（personal/project/experience/skill）。
- `search()` 确定性打分（标题 ×3、标签 ×2、正文 ×1，停用词过滤），单次索引上限 5000 文件，无缓存失效问题。
- `knowledge/adapter.py::StoreKnowledge` 满足引擎侧 `KnowledgeAccess` 协议 —— **引擎不 import knowledge**（SPEC §14-G）。
- Coding Engine 把引用知识渲染进计划产物（`## Knowledge`），任务完成后归档到 `experience/task-<id>.md`，重跑更新而非重复。
- HTTP：`/v1/knowledge` 挂载在 Gateway 同一 app（`engines.paf.create_paf_app`）。

证据：`tests/engines/test_knowledge.py`（13 项，含 `test_coding_engine_reads_knowledge_into_the_plan_and_archives_experience`）。

---

## Phase 3 — 任务管理与长任务执行

| 要求 | 实现 | 证据 |
|---|---|---|
| 暂停 / 恢复 | `ControlHandle.pause/resume`，`checkpoint()` 是唯一挂起点 | `test_checkpoint_blocks_while_paused_and_wakes_on_resume` |
| 取消 | `cancel()` 同时唤醒挂起点并抛 `TaskCancelled` | `test_cancel_wakes_a_paused_checkpoint_and_raises` |
| 重试 | `FAILED/CANCELLED/INTERRUPTED → QUEUED` 并重启 run | `test_retry_after_failure_requeues_the_task` |
| 事件恢复 | `Last-Event-ID` 回放，无重复 | `test_event_stream_reconnect_does_not_duplicate` |
| 异常恢复 | 启动时把 mid-flight 任务标 `INTERRUPTED`（不移动 `CREATED`） | `test_recovery_marks_mid_flight_tasks_interrupted` |
| 状态持久化 | SQLite WAL，重开进程任务与事件都在 | `test_task_state_survives_a_store_reopen` |
| 多任务并行 | 每任务独立 run 协程与独立序号 | `test_parallel_tasks_have_independent_sequences` |
| 长任务 | 分析走 `asyncio.to_thread`；Gateway 不阻塞提交 | 阶段 A 实测 |

---

## Phase 4 — Model Router

- `model_router/capabilities.py`：模型 → 能力/上下文表（模式匹配）+ `model_capabilities:` 配置覆盖。
- `model_router/router.py`：排序 = `prefer` > 全覆盖 > 满足上下文下限 > 倍率最低 > 模型名。返回 `ModelSelection` 带 `reasons`（可解释）。
- 未知能力名 **报错**而不是静默清空需求；目录为空时提示运行 `Refresh-LLMs`。
- `adapters.py`：`StaticAdapter`（离线确定性）+ `OpenAICompatibleAdapter`（`/chat/completions`，凭证从 `config.yaml` 的 `key_env`/`key_cmd` 解析）。
- 数据源与 picker 同一份静态目录（`hermes_cli.model_catalog_static_config`），因此用户在配置里关掉的模型 Router 不会选。

证据：`tests/engines/test_model_router.py`（15 项）。

---

## Phase 5 — 扩展其他 Engine

- **Research Engine**：只读（无编辑器、无命令执行器），知识 + 项目文件 + 可选 URL 抓取，产出带编号引用的 Markdown 摘要；死链是「发现」而非崩溃。
- **Automation Engine**：程序白名单（默认 `git/python/npm/node/cargo/echo`）+ 权限下限 `build_and_test`；argv 传参、无 shell，`;`/`&&` 无法串联第二条命令；逐条日志 artifact；失败即停。
- 两个引擎与 Coding Engine 共用同一协议，Gateway 通过 `EngineRegistry.with_capability()` 路由。

证据：`tests/engines/test_extra_engines.py`（10 项，含三引擎同契约的网关集成）。

---

## SPEC §14 验收对照

| 标准 | 状态 | 证据 |
|---|---|---|
| A 项目分析（结构/依赖/定位/解释/报告） | ✅ | `test_analysis_*`、实测计划产物 |
| B 开发规划（影响范围/文件/风险，默认不改代码） | ✅ | `test_planner_*`、`test_plan_only_when_permission_is_read_only` |
| C 代码开发（多文件/ Diff /可审查/可回滚） | ✅ | `test_edits_are_applied_diffed_and_reported`、`test_editor_revert_restores_the_pre_image` |
| D Build & Test（编译/测试/错误/重测） | ✅ | `test_build_and_test_*` |
| E 会话连续性（长任务不阻塞、实时进度、结果回原会话） | ✅ | SSE 流 + `test_parallel_tasks_have_independent_sequences` |
| F Knowledge 连续性（进度/决策/经验可读） | ✅ | `test_knowledge.py` 全量 |
| G Gateway 与 Engine 独立性（可独立启停/注册/替换） | ✅ | 两个独立进程实测；`test_gateway_routes_each_engine_over_the_same_contract` |

---

## 技术决策（SPEC §16.2）

1. **新开 `engines/` 而非复用 `gateway/`。** 现有 `gateway/` 是消息网关（平台适配器、会话流），与 PAF Engine Gateway 同名不同层；混用会让 §14-G 的独立性无法验证。
2. **事件序号由 Gateway 统一分配。** 引擎自带序号与 Gateway 序号是两个空间，实测会在主键上互相覆盖并吞掉 `task.created`。
3. **确定性规划器把「不可行动」当一等结果。** 没有模型编辑器时，Coding Engine 只出计划、`actionable=False`，绝不伪造 diff。
4. **能力表 + 静态目录，不探测供应商。** 与 `Refresh-LLMs` 的静态目录原则一致；模型选择不依赖网络状态。
5. **命令执行只走 argv 白名单。** 无 shell，因此模型/上下文无法注入 `;`/`&&`。
6. **Knowledge 用 Markdown 文件。** 满足「独立备份、迁移」，且可 grep、可 diff；向量库不在第一阶段。
7. **引擎通过结构化协议访问知识。** 引擎不 import `knowledge`，替换实现不改引擎。
8. **测试走真实 HTTP（loopback uvicorn），不用 `ASGITransport` 做流式。** `httpx.ASGITransport` 会缓冲整个响应体，暂停/审批中的引擎会表现得像「从不报告」，从而掩盖真实流式缺陷。

## 已知边界

- Coding Engine 的实际**改码**由调用方（会话中的模型）通过 `edits` 提供，引擎负责应用、diff、构建测试（见 `docs/code-engine-session.md`）。没有 `edits` 时只出计划。
- 子 Agent 编排仍由现有 `tools/delegate_*` 承担，Engine 未另造一套（SPEC §3.3）。
- Worktree 隔离已实现（`options.worktree`），尚未在 Gateway 层默认开启。
- Gateway 的 Registry 不持久化（重启后由引擎重新注册），任务/事件/产物持久化。

---

## 补充：Grok Build 能力移植与会话接入

在 Phase 1–5 之上，把 `grok-engine/crates/codegen/` 中五个软件工程 crate 的设计移植为 Python 模块，并把 Coding Engine 接入 minAgent 会话流程。

| 新增 | 来源 | 作用 |
|---|---|---|
| `engines/CodingEngine/graph.py` | `xai-codebase-graph` | 符号索引 + Navigator（goto definition / find references / outline / search），Python 走 `ast`，其它语言锚定正则；引用按需扫描 |
| `engines/CodingEngine/fuzzy.py` | `xai-fuzzy-file-search` | nucleo 风格路径模糊匹配 |
| `engines/CodingEngine/gitstatus.py` | `xai-gix-status` | porcelain v2 结构化状态 + 线程预算 |
| `engines/CodingEngine/worktree.py` | `xai-fast-worktree` | 仓库外隔离 worktree、脏文件复制、清理 |
| `engines/CodingEngine/diffview.py` | `xai-grok-pager-diff` | 行级 tag 的 hunk 与 unified patch |
| `engines/CodingEngine/engine.py::CallbackEditProvider` | — | 会话 → 引擎的编辑通道 |
| `engines/client.py` | — | 按需拉起 Gateway/Engine、提交、等待、取 artifact |
| `tools/code_engine_tool.py` | — | `code_engine` / `code_engine_query` 两个会话工具 |
| `toolsets.py` | — | `coding` toolset 纳入两个工具 |

Coding Engine 因此新增：worktree 隔离（`options.worktree`）、符号摘要进入计划产物、结构化 diff hunk 进入 artifact metadata、`CallbackEditProvider`（模型写、引擎执行）。

测试：`tests/engines/test_grok_ports.py`（26 项）+ 会话工具真实端到端（拉起进程 → 改文件 → 跑 pytest → 取 artifact）。

### 这一轮修掉的真 bug

1. **符号缓存 252MB** — 存全部标识符不可用；改为只存符号、引用按需扫描，缓存 15MB / 0.15s 加载。
2. **缓存写在项目里** — `<project>/.paf/` 在 `git status` 里留下未跟踪文件；改到 `<HERMES_HOME>/engines/graphs/`。
3. **`replace` 只发 insert** — 替换退化成纯新增，review 看不到删除行。
4. **模糊匹配 gap 惩罚过轻** — 散落匹配压过连续匹配。
5. **构建测试污染工作树** — 加 `PYTHONDONTWRITEBYTECODE` / `-p no:cacheprovider`。
6. **引擎健康检查 404** — 引擎只暴露 `/v1/health`，客户端探 `/health`；补别名。
7. **`[].filter(None)`** — JS 写法泄漏到 Python，子进程环境构造崩溃。

---

## 退役说明（Phase 4+5 / enMinAgent）

本文描述的 Coding Engine 进程栈与会话路由已下线：引擎进程、`routing/`、`code_engine` / `code_engine_query` 工具均已删除。能力已内化为原生工具（`symbol_search` / `goto_definition` / `find_references` / `outline` / `fuzzy_files` / `git_status` / `run_checks`），注册在 `coding_native` toolset。以上历史内容仅作留档；现行架构见 [`code-engine-session.md`](code-engine-session.md) 的退役说明。