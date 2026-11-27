# 内嵌 grok build / CodingEngine 下线清单

> 目标：按用户要求「一旦（缺口能力）嵌入，将下线内嵌 grok build 和 codingengine」。
> 本文件记录下线的前提条件、已核实的内嵌产物来源与影响面，供能力迁移完成后按步执行。
> 状态：**未执行**。原因见文末「为何现在还不能下线」。

## 1. 内嵌产物从哪里进包

已核实发布包 `C:/Users/<user>/grok/Tools/minAgentExe/resources/` 中确实包含：

| 产物 | 大小 | 构建来源 |
|---|---|---|
| `grok/grok.exe` | 179 MB | `apps/desktop/electron-builder.config.cjs:149-151`，条件 `native/grok/grok.exe` 存在 |
| `xgrok/xai_grok_ffi.dll` | 119 MB | `apps/desktop/electron-builder.config.cjs:141-142`，来自 `native/xgrok/xai_grok_ffi.dll` |

移除方式：删除/条件化 electron-builder 配置中的这两个 `extraResources` 条目。

## 2. 前端 xgrok 集成（用户可见 UI）

内嵌 grok build 不只是二进制，还有一整套前端 tile/terminal/IPC 集成：

- `apps/desktop/src/app/xgrok/grok-terminal.tsx`
- `apps/desktop/src/app/xgrok/xgrok-tile.tsx`
- `apps/desktop/src/app/xgrok/format.ts`
- `apps/desktop/src/store/xgrok-tiles.ts`
- `apps/desktop/electron/xgrok-ipc.ts`
- `apps/desktop/electron/xgrok-pty-ipc.ts`
- `apps/desktop/electron/xgrok-model-ipc.ts`
- `apps/desktop/electron/main.ts` / `preload.ts` 中的 xgrok 注册
- `apps/desktop/src/global.d.ts`、`src/styles.css`、`src/lib/browser-desktop-bridge.ts` 中的相关声明/样式

移除这些会改变用户可见的 UI（xgrok tile / terminal），属于独立且不可逆的一步，须单独确认后执行。

## 3. 能力迁移状态（下线的前置条件）

已迁入 minAgent 原生工具（见提交历史）：

- P0/P1 第一批 `ba8e4991`：依赖感知 todo（depends_on/blocked_by/ready/拓扑序/环检测/持久化）、LSP 语义导航、worktree_* 5 个工具、结构化 diff 归属（本批第三批完成后更新）。
- 更早批次：symbol_search / goto_definition / find_references / outline / fuzzy_files / git_status / run_checks。
- 已确认存在等价、无需迁移（gap 分析曾误报为缺口）：
  - 有界扇出：`tools/delegate_tool_config.py` 的 `delegation.max_concurrent_children`（动态 schema 暴露给模型 + 运行时强制）、`child_timeout_seconds`。
  - deadline 兜底：`tools/registry.py` 的 `deadline_floor` / `get_deadline_floor`。
  - approval 四档/命令审查：`tools/approval.py` + `approval_detection.py` + `shell_hooks` / `verify_hooks`，比 grok 的四档预设更完整。
  - hooks：minAgent 有 `shell_hooks` / `verify_hooks` / `plugin_stream_hooks` 等原生钩子体系。

## 4. P2 体验层：判定为「产品外壳」而非能力缺口

按 `enMinAgent.md` §9，以下 grok build 特性用 minAgent 的等价原生机制覆盖，**不列入软件开发能力缺口**：

- **Plan Mode**：grok 是 TUI 状态机（Shift-Tab 切换、编辑门禁、`acp_session/plan_mode.rs`、`enter_plan_mode`/`exit_plan_mode` tool）。属大模型客户端交互外壳，不是 agent 能力。
- **hashline 锚定编辑**：`grok_build_hashline` crate。minAgent 用 `patch` 工具 + 上下文锚定等价覆盖。
- **hooks**：grok 用 `~/.grok/hooks/*.json`（PreToolUse/PostToolUse），minAgent 用原生 hooks + approval 静态审查，扩展模型不同但能力等价。
- **自定义 Agent 定义**：`xai-grok-agent` / `.grok/agents/*.md`，minAgent 用 skills + AGENTS.md 等价覆盖。

这些特性若用户实际依赖 grok 版本，下线会丢失对应交互体验——这是需要用户拍板的产品决策，不是技术缺口。

## 5. 为何现在还不能下线

1. P2 体验层是否有等价替代尚未由用户确认（见第 4 节）。
2. 前端 xgrok tile/terminal 是用户可见 UI，移除是不可逆的产品变更。
3. 能力迁移仍在进行（diffview / compaction / token 精度第三批）。

## 6. 建议执行顺序

1. 完成剩余能力迁移并提交（`ba8e4991` 之后的批次）。
2. 用户确认 P2 体验层可弃用 / 已有等价。
3. 备份构建配置与 xgrok 前端文件。
4. 从 `electron-builder.config.cjs` 移除 grok.exe / xai_grok_ffi.dll 条目。
5. 清理 xgrok 前端 tile/terminal/IPC 引用与样式。
6. 重新构建、发布、验证（发布包内不再含 `resources/grok` 与 `resources/xgrok`）。
