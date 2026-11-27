# grok build / CodingEngine 能力迁入状态（二次核查）

> 2026-11-27 二次逐项实测。方法：先 grep 核实 minAgent 是否已有等价，再判断是否真缺口，
> 只对真缺口写实现。每项的测试均实跑。基线 `1540f31a`，本批提交见下。

## 迁移矩阵

| 用户清单项 | 判定 | 落点 / 证据 |
|---|---|---|
| 🔴 LSP 语义导航 | **已迁入**（上批） | `tools/tool_symbols.py::_nav_lsp` + `engines/CodingEngine/graph.py` 的 `source="lsp"/"static"`；14 passed |
| 🔴 依赖感知任务清单 | **已迁入**（上批） | `tools/todo_tool.py` 的 depends_on/blocked_by/ready/拓扑/环检测；21+ passed |
| 🔴 端到端流水线编排 | **已有等价机制，不迁编排器** | `engine.py` 的 analyse→plan→todo→fan_out→权限→edit→test→diff 各组件已分别为原生工具/引擎库；模型用 delegate 扇出 + todo 依赖图 + 工具链组装。编排器外壳本身是模型驱动的（edits 由 CallbackEditProvider 从模型取），无不可替代逻辑 |
| 🟠 细粒度权限规则 + 沙箱 | **弱迁入增强**（本批） | `tools/tool_permissions.py::permissions_preflight`（只读 check 路径/命令规则 + scrub_env 预览，复用 engines 纯函数，**不改 approval 体系**）；8 passed |
| 🟠 结构化 diff 审阅 | **已迁入**（上批） | `structured_diff` hunk 行标签 + agent/external 归属；本批补并排视图 `render=side_by_side`，6 passed |
| 🟠 worktree_* 工具 | **已迁入**（上批） | 5 个工具，10 passed |
| 🟡 有界并行扇出 | **已有等价，无改动** | `delegation.max_concurrent_children` 动态 schema 暴露 + 运行时强制；`child_timeout_seconds` |
| 🟡 确定性压缩 | **已有等价，无改动** | agent `_build_static_fallback_summary` + 上批 `deterministic_compaction` 显式 helper；10 passed |
| 🟡 项目分析/评分式定位 | **弱迁入增强**（本批） | `tools/tool_project_search.py::project_search`（analyse/search 评分式定位，补 `fuzzy_files` 只有 index_files 的缺口）；7 passed |
| 🟡 token 精确估算 | **已迁入**（上批） | 结构感知估算，11x 精度改进；15 passed |
| 🔴 结构化 Plan Mode | **已有等价，无改动** | `/plan` 命令（`hermes_cli/cli_commands_mixin.py:1312` + `agent/plan_prompt.py`），产出 markdown 到 `.hermes/plans/`，含 TDD 步骤；功能等价，grok 版是 TUI 状态机 |
| 🔴 Hashline 锚定编辑 | **真缺口，本批迁入** | `tools/tool_hashline.py::hashline_edit`（FNV-1a 32 位 + LINE:HASH 锚点 + ±15 行漂移恢复 + 歧义/stale 拒绝 + 自底向上应用）；18 passed。minAgent 原 patch 是内容相似度定位（9 策略），无 hash 行身份 |
| 🟠 Claude 兼容阻塞式 hooks | **弱迁入增强**（本批） | 执行器复用 `agent/shell_hooks.py`（已是阻塞式 + fail-closed + exit-code-2 语义）；新增 `tools/tool_hooks.py` 补"发现 Claude/grok 磁盘 hook 文件"缺口；9 passed；`list_hook_specs` 工具只读预览 |
| 🟠 自定义 Agent 定义文件 | **真缺口，本批迁入** | `tools/tool_agent_defs.py`（`.grok/agents`/`.claude/agents` 发现+解析+scope 优先级）；6 passed；`list_agent_defs` 工具 |
| 🟠 行级内联 diff hunk 渲染 | **UI 外壳，不列能力缺口** | minAgent 前端已有 `apps/desktop/src/app/right-sidebar/review/`（file-tree.tsx 行级 diff）；后端 `structured_diff` 已产出 hunk 数据源 |
| 🟠 OS 级沙箱 | **已有等价 + 库已迁，无改动** | `engines/CodingEngine/sandbox.py::SandboxRunner`（命令白名单+目录 confinement+scrub_environment+网络隔离检测）已由 permissions_preflight 暴露预览；`apps/desktop/electron/network-policy.ts` 是桌面侧网络门禁 |
| 🟡 精确 origin egress proxy | **弱迁入增强**（本批，库） | `tools/tool_origin_policy.py::ExactOriginPolicy`（scheme://host:port 精确 origin + deny-over-allow + allow/deny/ask 决策），19 passed。现有 egress 是 host 级（docker_egress/iron_proxy/network-policy），缺精确 origin 模型。作为库供 proxy Decider 消费，不暴露为工具 |
| 🟡 dream + MMR 混合检索 | **弱迁入增强**（本批，库） | `tools/tool_mmr.py::mmr_rerank`（Jaccard + MMR λ 可调，零依赖，移植自 xai-grok-memory）；14 passed。作为检索层库，不暴露为工具 |
| 🟡 外部 agent 配置迁移 | **真缺口，本批迁入** | `tools/tool_migrate_agent_config.py::preview_importable_config`（只读预览 Claude/Codex settings/MCP/permissions/env，secret 脱敏）；9 passed；`preview_agent_config` 工具 |

## 工具注册

本批新增 agent 可见工具（均 coding_native + defer，发现型，不膨胀每次请求）：
- `permissions_preflight`、`project_search`、`list_agent_defs`、`preview_agent_config`、`list_hook_specs`
- `structured_diff`（上批）、worktree_*（上批）

`hashline_edit` 注册在 `file` toolset（与 patch 同类，写工具，随 file 工具集默认可用）。

纯库（**有意不注册为工具**，消费者是代码而非模型）：
- `tool_origin_policy`、`tool_mmr`、`tool_hooks`（含 `register_discovered_hooks`）、`tool_agent_defs`（含 `discover_agents`）

## 验证

- 全批综合回归 **213 passed**（含全部新工具测试 + 上批迁移 + prompt surface）。
- 所有新测试实跑：mmr 14、migrate 9、hashline 18、permissions 8、project_search 7、
  diffview 并排 6、hooks 9、origin_policy 19、agent_defs 6、grok_compat 8。
- 一个 prompt-surface fixture 过期经重渲染解决；一个 catalog 首句截断经改写 description 解决。

## 关于下线内嵌 grok build

能力层面：上表所有可工具化的软件开发能力均已迁入或有等价机制。
剩余为 UI 外壳（Plan Mode TUI、行级 diff 渲染、hooks 磁盘发现）与不可逆的产品变更
（移除 xgrok tile / grok.exe）。详见 `docs/enminagent-offline-checklist.md`。
仍需用户确认 xgrok tile / Plan Mode 交互是否还用，才能执行构建/前端层下线。
