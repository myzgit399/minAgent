# A/B 能力对照：B 路线能否取代 Grok Build 内嵌

**A** = `grok-engine` 通过 `xai-grok-ffi`（cdylib + koffi）嵌入 Electron 主进程，跑真实 Grok Build agent 引擎。
**B** = minAgent 原生 agent loop + `engines/CodingEngine`（Python）。

结论先行：**B 已能取代 A 的全部编程执行能力，但不能取代 A 的终端 UI 与 FFI 宿主角色** —— 后者不是能力差距，是产品形态差异（minAgent 是 Electron 桌面，不需要 PTY 终端渲染）。

---

## 1. 能力矩阵

| Grok Build crate | 能力 | B 的对等物 | 状态 |
|---|---|---|---|
| `xai-grok-agent` | agent 循环 | `agent/conversation_loop.py` | ✅ 原生 |
| `xai-codebase-graph` | 符号索引 / 定义 / 引用 | `engines/CodingEngine/graph.py` + `languages.py` | ✅ 13 语言，注释/字符串遮蔽 + 作用域回弹 |
| `xai-grok-tools/lsp` | LSP 导航 | `engines/CodingEngine/lsp_nav.py` | ✅ 复用 minAgent 的 LSP 传输 |
| `xai-grok-tools/search_replace` | old/new 定点编辑 | `editor.py` 片段形态 + `tools/fuzzy_match.py` | ✅ 9 策略链，歧义拒绝 |
| `xai-grok-permission-rules` | 权限规则引擎 | `engines/CodingEngine/permissions.py` | ✅ 规则模型 + 四档预设 |
| `xai-grok-sandbox` | 命令沙箱 | `engines/CodingEngine/sandbox.py` | ✅ 白名单 / 目录封闭 / 环境擦除 / 输出上限 |
| `xai-fast-worktree` | 隔离 worktree | `engines/CodingEngine/worktree.py` | ✅ 创建 + 锁 + GC + 用量 |
| `xai-gix-status` | 仓库状态 | `engines/CodingEngine/gitstatus.py` | ✅ porcelain v2 |
| `xai-grok-pager-diff` | diff 渲染 | `engines/CodingEngine/diffview.py` | ✅ 行号 + 并排 + hunk 归属 |
| `xai-hunk-tracker` | hunk 归属 | `diffview.attribute()` | ✅ agent / external |
| `xai-compaction-transcript` | 压缩段渲染 | `engines/CodingEngine/compaction.py` | ✅ 接入 `context.history` |
| `xai-fsnotify` | 文件事件流 | `graph.py` 指纹增量 | ✅ 用 stat 代替 daemon |
| **`todo` 工具** | **任务清单** | **`engines/CodingEngine/todos.py`** | ✅ **本轮新增** |
| **`task` / `send_subagent_message`** | **子任务并行** | **`engines/CodingEngine/parallel.py`** | ✅ **本轮新增** |
| `xai-grok-mcp` | MCP 客户端 | `plugins/`、`optional-mcps/` | ✅ 原生 |
| `xai-grok-memory` | 记忆 | `agent/memory_manager.py` | ✅ 原生 |
| `xai-grok-tools`（bash/grep/read/write） | 基础工具 | `tools/` | ✅ 原生 |
| `xai-grok-pager*` / `ratatui` | 终端 UI | — | ❌ 不需要（Electron） |
| `ptyctl` | PTY 控制 | — | ❌ 不需要（无 PTY 宿主） |
| `xai-grok-ffi` | C ABI 桥 | — | ❌ 不需要（无宿主进程嵌入） |

---

## 2. 本轮新增：todo 与并行

### `todos.py` — 任务级清单

minAgent 的 `todo_list` 是**会话级**的：列表存在对话里，跨 turn、切 worktree 或引擎重启就没了。大规模重构需要一份活过这三者的清单。

- **依赖**：`depends_on` 走真实拓扑排序，成环直接拒绝（而不是静默死锁）。
- **就绪**：`ready()` 回答「现在能开哪些」，这是并行调度的输入。
- **持久化**：每任务一个 JSON，原子写，崩溃后恢复而不是重新规划。

实测（4 步计划）：

```
todos : {'total': 4, 'done': 1, 'percent': 25,
         'counts': {'pending': 2, 'in_progress': 1, 'completed': 1, ...},
         'ready': ['t3-6e279a', 't4-d241e8']}
```

### `parallel.py` — 有界扇出

引擎原先**零并发**，每一步严格串行。现在：

- **有界**：`max_concurrency` 上限，40 条测试命令不会 fork 40 个进程。
- **隔离**：一个分支失败不取消兄弟，失败作为 `TaskOutcome` 返回 —— 部分结果好过没有结果。
- **超时**：按任务计时，一条挂住的命令不能拖住整轮。
- **可取消**：取消调用方会取消所有子任务，不会留下写 worktree 的孤儿。

同时接到 `testing.run_checks`：build 仍串行门控（构建坏了测试无意义），之后的 `test` / `lint` / `types` / `vet` 并发跑。

---

## 3. B 不能（也不应）取代 A 的部分

| 项 | 为什么 |
|---|---|
| `xai-grok-pager*` + `ratatui` | 终端渲染器。minAgent 的 UI 是 Electron，重实现一遍没有消费者 |
| `ptyctl` | PTY 控制。B 没有 PTY 宿主进程 |
| `xai-grok-ffi` | C ABI 桥。它是**嵌入 A 的手段**，A 下线后随之消失 |
| `xai-grok-bundle` / `xai-grok-update` | 分发与自更新。minAgent 有自己的安装器 |

---

## 4. 仍存在的差距（诚实清单）

| 项 | 说明 |
|---|---|
| **网络隔离** | `SandboxRunner` 只在 `bwrap`/`nono` 真实存在时报告 `network_isolated=True`，否则明确 `False` |
| **跨语言解析深度** | 手写扫描器，不是 tree-sitter：没有类型、泛型解析、宏 |
| **worktree 并发粒度** | 仓库级单锁，不是 per-worktree |
| **子 agent 语义** | `parallel.py` 是**进程内扇出**（命令/扫描），不是 LLM 子 agent。需要 LLM 子任务时走 minAgent 的 `delegate_task` |

---

## 6. 第三轮：tree-sitter、worktree 锁、子 agent 归属

### 6.1 跨语言解析：已完整移植（tree-sitter）

`xai-codebase-graph` 的 `Cargo.toml` 声明：

```toml
description = "High-performance code graph generation using tree-sitter queries"
tree-sitter = { workspace = true }
tree-sitter-rust = "0.24.0"
tree-sitter-typescript = "0.23.2"
tree-sitter-python = "0.25.0"
tree-sitter-go = "0.25.0"
tree-sitter-javascript = "0.25.0"
```

所以「完全移植」= 接真正的 AST。`engines/CodingEngine/treesitter.py` 已实现，**可选依赖**（缺语法包时回落到 `languages.py` 手写扫描器，永不崩索引）。

tree-sitter 相对扫描器的实测收益：

| | 扫描器 | tree-sitter |
|---|---|---|
| Go 接收器方法行号 | `L5`（错，跳到下一行） | `L5`（对） |
| Rust `impl Config { fn new }` | `function` | `method`，scope `Config` |
| 注释里的 `class Fake` | 靠遮蔽 | 根本不是节点 |
| 装饰器 / 泛型 / 属性 | 丢失 | 属于节点，签名完整 |

支持：Python（`ast`，更快）、JavaScript、TypeScript（含 tsx）、Go、Rust。Ruby / PHP / C / C++ / Kotlin / Swift / Scala 仍走扫描器（无语法包）。

### 6.2 worktree 锁：有意义，已保留

锁保护的是「**同一仓库的并发 worktree 变更**」：

* `git worktree add` 不是跨进程事务的 —— 两个进程交错写 `.git/worktrees/<name>/` 会留下半成品，或报 "already exists"。
* `gc()` 会**删除目录** —— 没有锁，它可能删掉另一个任务正在写的 worktree。

并发是真实存在的：多个桌面窗口、gateway + CLI、cron 与交互会话同时操作同一仓库。

代价约 60 行 + 8 个测试，已实现（`WorktreeManager.locked()` / `_lock_file`，POSIX `flock` / Windows `msvcrt.locking`）。**保留，无需进一步工作。**

### 6.3 子 agent：`delegate_task` 更好，但不是替代关系

两者解决不同问题：

| | `delegate_task`（minAgent） | `parallel.py`（引擎） |
|---|---|---|
| 本质 | **LLM 子 agent**：独立上下文、独立工具调用、返回摘要 | **进程内扇出**：无线程模型的命令/扫描 |
| 成本 | 每个分支一次模型调用 | 免费 |
| 适合 | 独立模块的移植、调研、跨文件推理 | `pytest` + `ruff` 并跑、批量文件扫描 |
| 上下文 | 独立窗口，可容纳大量代码 | 共享父上下文 |

**结论：`delegate_task` 更好，但只在推理型任务上更好。** 用 LLM 子 agent 跑 `ruff` 是浪费一次模型调用；用进程内扇出做「移植模块 A + 模块 B」则拿不到独立上下文。

已按这个分工接线：

```python
engine = CodingEngine(
    edit_provider=CallbackEditProvider(),
    runner=SandboxRunner(root, policy=policy),   # 工具型 → 并行
    agents=DelegateTaskDispatcher(delegate_task), # 推理型 → 子 agent
)
```

`subagents.fan_out()` 把 `TodoList.ready()` 的就绪步骤分派给 `delegate_task`，成功后自动标记完成，失败标记 blocked。**默认关闭**（`options["fan_out"]=True` 开启），因为每个分支都是一次模型调用。

实测：

```
state    : COMPLETED
subagents: {'ok': True, 'started': ['t3-...', 't4-...'], 'skipped': [], ...}
calls    : 2
```

### 6.4 更新后的差距清单

| 项 | 状态 |
|---|---|
| 网络隔离 | 依赖 `bwrap`/`nono`，缺失时明确报 `False` |
| 跨语言解析 | ✅ **已完整**（tree-sitter，5 语言；其余回落到扫描器） |
| worktree 锁 | ✅ 已实现且必要 |
| 子 agent | ✅ 已接线（`DelegateTaskDispatcher`），默认关闭 |

## 5. 结论

- **编程执行链路**：B 已完整覆盖 A，且编辑精度、权限模型、沙箱、diff 归属与 A 对齐。
- **并行与任务追踪**：本轮补齐，A 的 `todo` 与 subagent fan-out 在 B 有对等物。
- **可下线范围**：A 的 agent 执行路径可以下线；`xai-grok-ffi` 作为嵌入手段随之下线，不需要替代。
- **不可下线**：若未来要保留终端形态，`pager`/`ptyctl` 才有意义 —— 那是产品决策，不是能力缺口。

---

## 退役说明（Phase 4+5 / enMinAgent）

本文的 A/B 能力对照与「引擎覆盖 Grok Build」结论已成历史：Code Engine 进程层与 `routing/` 已删除，相关能力以内化原生工具（`coding_native` toolset）提供。保留本文仅作设计留档，不再代表现行架构。