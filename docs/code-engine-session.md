# Code Engine 在 minAgent 会话流程中的接入

**问题：** 会话里开发代码时，模型需要一条「分析 → 计划 → 受控改码 → 构建测试 → 可审阅 diff」的通道，而不是上百次零散的文件写入。

**答案：** 两个工具，一个进程外的 Coding Engine。

```
用户会话
   │
   ▼
minAgent agent loop
   │  tool_call: code_engine / code_engine_query
   ▼
tools/code_engine_tool.py
   │  EngineClient（按需拉起进程，幂等注册）
   ▼
Engine Gateway  :8765  ──HTTP+SSE──▶  Coding Engine :8766
   │                                     ├── project analysis
   │                                     ├── deterministic planner
   │                                     ├── Editor（权限门 + 路径逃逸检查）
   │                                     ├── build & test（argv 白名单）
   │                                     └── diff hunks
   ▼
SQLite: tasks / events / artifacts      Knowledge: experience/task-<id>.md
```

## 两个工具

| 工具 | 副作用 | 用途 |
|---|---|---|
| `code_engine` | 可写（受 `permissions` 限制） | 跑一个开发任务：分析、计划、应用 edits、构建测试、返回 plan/diff/report |
| `code_engine_query` | 只读，不启进程 | 符号导航：`status`、`stats`、`search`、`goto_definition`、`find_references`、`outline` |

两者都在 `coding` toolset 中（`toolsets.py`），代码工作区会自动启用。

## 谁写代码

**模型写，引擎执行。** 引擎不训练也不臆造代码：

- 模型在会话里决定要写什么，通过 `code_engine(edits=[...])` 提交**完整文件内容**；
- 引擎负责不该由模型自由发挥的部分：权限上限、worktree 隔离、路径逃逸拒绝、统一 diff、构建与测试、artifact 归档。

这对应 PAF §7.1 的 C/D/E 由引擎承担，A/B 由引擎的确定性分析与规划承担。没有 `edits` 时引擎只出计划（`actionable=False`），不会伪造 diff。

## 权限上限（PAF §11）

| permissions | 结果 |
|---|---|
| `read_only` / `plan` | 只分析 + 出计划，一个字节都不写 |
| `controlled_edit` | 应用 edits，产出 diff |
| `build_and_test` | 再跑构建与测试 |
| `full_development` | 同上，允许更长的命令预算 |

`require_approval` 在工具里默认 **false**：会话本身已经是一次人工确认，而工具调用无法回答运行中的审批提示。需要硬中断时把 `permissions` 降到 `plan`。

## 真实调用示例

```python
code_engine(
    objective="return the handler version alongside ok",
    project_path="C:/work/demo",
    permissions="build_and_test",
    edits=[{"path": "src/demo/http_api.py",
            "content": "def handle_request(request):\n    return {\"ok\": True, \"version\": 3}\n"}],
)
```

返回：

```json
{
  "success": true,
  "state": "COMPLETED",
  "summary": "applied 1 file change(s) (+1/-1); 1 step(s) passed",
  "diff": {"files": ["src/demo/http_api.py"], "additions": 1, "deletions": 1},
  "test_report": {"ok": true, "passed": 1, "failed": 0, "commands": [...]},
  "artifacts": [
    {"kind": "task_plan"}, {"kind": "code_diff"}, {"kind": "modified_files"},
    {"kind": "build_log"}, {"kind": "test_report"}, {"kind": "final_report"}
  ]
}
```

## 任务路由（按任务性质，不按文件类型）

引擎不需要模型显式调用工具才启动。每个 turn 开始时，`agent/conversation_loop.py::run_conversation` 调用 `routing.dispatch.route_turn(user_message, cwd)`，由 `routing.task_router` 判定任务性质：

```
User Request
     │
     ▼
Hermes Task Understanding
     │
     ▼
Task Router  (routing/task_router.py)
     │
     ├── general ──────────────▶ Hermes          问答 / 解释 / 文档 / 配置 / 闲聊
     │
     ├── simple_coding ────────▶ Hermes          单文件、单符号、typo、单个字段
     │
     └── software_engineering ─▶ Code Engine     跨文件、重构/重命名/迁移、
                                                 新模块或接口、需要构建或测试证明
```

### 职责边界

```
minAgent                               Code Engine
─────────────────────────────────      ─────────────────────────────
理解  intent.py                        专业软件工程执行
路由  task_router.py                    分析 / 计划 / 权限门 / diff
协调  dispatch.py                       构建 / 测试 / worktree
兜底  patch / write_file / terminal
```

- **路由属于 minAgent，不属于引擎**。`engines/` 不 import `routing/`，`engines.autostart.maybe_start()` 只负责起进程，不判断该不该起。「能决定自己该不该跑的引擎，也能决定自己从来没责任」。
- **兜底是默认状态**。`general`、`simple_coding`，以及**引擎不可用/启动失败/运行中崩溃**的 `software_engineering`，全部返回 `fallback=True`，由 minAgent 原生 `patch` / `write_file` / `terminal` 完成任务。
- 引擎是**执行路径**，不是闸门。任务完不成才是失败，路由错了不是。

**为什么按任务性质而不是文件类型**：一个 `.py` 里的单行 typo 和一次跨模块重构都是「源码文件」，但只有后者需要计划、可审阅的 diff 和构建测试。按扩展名路由会把前者也塞进重流程，更慢且不更安全。

### 判定顺序

1. **有没有改动动词？** 没有 → `general`。这是「没有要求改代码」，不是「低于编码阈值」——「add a version field to the handler」只得 2.5 分，但它确实是编辑，只是不构成工程。
2. **影响面多大？** 命中任一即 `software_engineering`：

| 信号 | 作用 | 例子 |
|---|---|---|
| 范围放大词 | 改动跨越当前位置 | refactor / rename / migrate / module / interface / 功能 / 特性 / 参数 / 选项 / 重构 / 重命名 / 接口 |
| 验证标记 | 需要证明「还能跑」 | test / build / CI / coverage / 测试 / 构建 / 验证 |
| 缺陷报告 | 用户已经跑过、看到了失败 | 没有显示 / 不生效 / 不工作 / doesn't work |
| ≥2 个目标 | 同时提到多个路径或标识符 | `src/api.py` + `src/db.py` |
| ≥3 个子句 | 请求本身拆成了多个部分 | 让高度翻倍，同时新增 -n，另外点击要在新 tab 打开 |
| 相关文件 ≥3 | 调用方已搜索项目时传入的提示 | 关键词命中多个文件 |

**「缺陷报告」为什么要单独成一条**：用户报 bug 时通常不写祈使句——「输入 /www.baidu.com 并没有显示出网页」里没有「修改」「实现」，但它已经跑过、看到了失败、要求修好。定位这条路径本身就是工作，所以它开启编码带。**门槛是必须同时出现代码名词或源码路径**，否则「今天没有显示太阳」也会被判成工程任务。

否则 → `simple_coding`。

注意：**`general` 和 `simple_coding` 都走 Hermes 原生工具**，唯一区别是标签。所以把「update the README」判成 `simple_coding` 不会造成任何行为差异——它依然直接 `patch`。

### 路由结论如何到达模型

**判断权在主模型，正则只负责预热。** 正则是一个无状态词表函数，它的错误代价必须被限制在「少预热一次进程」，而不是「误路由」——所以真正决定走不走 `code_engine` 的是拿到全部上下文的主模型：

```
主模型（有全部上下文）  →  决定这轮是不是工程、走不走 code_engine   ← 权威
正则 classify()         →  只负责「要不要提前把引擎进程拉起来」      ← 建议，错了无害
```

这也顺带解决了「简短追问」：`依然没有出现` 只有十二个字，没有编辑动词也没有代码名词，任何无状态分类器都判不出来。但它在上下文里是**一次 bug 报告**——接在上一轮改动后面。

所以引入**会话粘滞**：某轮判定为 `software_engineering` 后，整个会话锁定为编码会话，之后每轮注入姿态注记（`routing.dispatch.CODING_SESSION_NOTE`）：

```
This session is a coding session (an earlier turn was software engineering).
Short follow-ups inherit that context — a bare "依然没有出现" / "still broken" / "还是不行"
is a bug report against the change you just made, not a new topic: investigate it as such
before asking what they mean.
Route code changes through `code_engine`; a genuinely single-file, single-symbol fix may
still be edited directly. ...
```

注记从「本轮裁决」变成「会话姿态」，代价是**每轮不再重新分类**，也就不会再出现「从 shell 命令里提取出 7 个假目标」那种事——机器生成的控制帧（后台进程通知、内部通知）既不给裁决注记，也不给姿态注记。

它走 `agent._code_engine_route_note` → `turn_context.consume_code_engine_route_note` 这条**一次性 turn 注记**通道，挂在用户消息的 `api_content` 侧车上：

- 系统提示词前缀**字节稳定**，prompt cache 不失效；
- 用户看到的聊天记录**不含**这段（侧车只在 API 请求里替换）；
- `_pop_turn_note` 读完即清，下一轮**不会重放**上一轮的路由。

### 实测

```
general                what is the weather in tokyo
general                write a doc file explaining the architecture
general                不同的浏览器显示效果不一样          ← 形状像缺陷，缺代码名词
simple_coding          add a version field to the HTTP handler
simple_coding          fix the typo in config.yaml
software_engineering   rename handle_request to handle
software_engineering   fix the failing unit test in src/api.py
software_engineering   请实现一个新的接口并补充单元测试
software_engineering   重构整个模块
software_engineering   检查代码，输入 /www.baidu.com 并没有在会话中显示出网页的内容
```

`classify()` 返回 `TaskRoute`，带 `category` / `uses_code_engine` / `targets` / `scope_signals` / `verification_signals` / `defect_signals` / `reason`，路由决定是可解释、可单测的。

### 保障

- **不阻塞 turn** —— 启停跑在守护线程。
- **单飞** —— 一串消息只拉起一次。
- **冷却 / 退避** —— 成功 600s 内不重试，失败 60s 后重试。
- **失败软** —— 任何异常只记日志，绝不让 turn 失败。
- **可关闭** —— `config.yaml` 的 `engines.autostart: false`，或 `HERMES_CODE_ENGINE_AUTOSTART=0`。

硬件上，`general` / `simple_coding` 完全不起进程，零开销。

## 编辑形态：定点替换（与 Grok Build 对齐）

引擎最初只接受整份文件 `content`，这让「800 行文件改一行」变成「重写 800 行」：更贵、更易漏行，也比 minAgent 原生的 `patch` 更不安全。现在两种形态并存：

| 形态 | 写法 | 何时用 |
|---|---|---|
| **片段拼接**（首选） | `{"path", "old_string", "new_string", "replace_all"?}` | 改已有文件里的某处 |
| 整文件 | `{"path", "content"}` | 新建文件 |
| 删除 | `{"path", "delete": true}` | 删除文件 |

定位复用 minAgent 的 `tools/fuzzy_match.py`（9 种策略链，纯标准库），所以：

- 缩进/空白漂移仍能命中；
- `old_string` 命中 **0 处或多处** → `EditConflict`，任务 `FAILED`，文件一个字节都不动；
- `replace_all=True` 才做全局替换；
- `old_string` 与 `new_string` 相同 → 拒绝（no-op 是调用方的错误，不是静默成功）；
- 片段编辑只用于已存在的文件，新建必须给 `content`。

实测（363 行文件，改一行）：

```
state     : COMPLETED
file lines: 363
line 2    :     return a + b
diff      : {'files': ['src/big.py'], 'additions': 1, 'deletions': 1}
```

**与 Grok Build 的关系**：它的编辑工具就是 `search_replace(old_string, new_string, replace_all)`，同样要求 `old_string` 唯一匹配。这里不是另造一套，而是把 B 方案的编辑精度补到和 A 方案一致 —— 否则等 A 下线时，B 会用更弱的编辑能力接管。

## 文件定位：按证据打分

`DeterministicPlanner` 的 `files_to_change` 来自 `project.search`。它最初是「关键词第一次命中就收」，结果 objective 写成「fix the broken add() implementation and prove the tests pass」时，它指向 `tests/test_calc.py` —— 证明修复的文件，而不是有 bug 的文件。

现在改为打分：

| 证据 | 权重 | 说明 |
|---|---:|---|
| 目标点名了符号（`add(` / `def add` / `class Parser`） | +4 | 文件里定义或调用了它 |
| 关键词出现在**文件名**里 | +3 | 强证据 |
| 关键词只出现在**目录**里 | +1 | 弱证据 |
| 关键词出现在正文 | +1 | 兜底 |
| 是测试文件，但目标只是「让测试通过」 | −6 | 纯验证意图，不该改测试 |

关键点：`add` 作为关键词是停用词，但写成 `add(` 就是**调用语法**，此时它正是要找的符号 —— 两套词表分开。

实测：

```
fix the broken add() implementation and prove the tests pass  -> ['src/calc.py']
add a unit test for mul                                      -> ['tests/test_calc.py', 'src/calc.py']
refactor the calc module                                      -> ['src/calc.py']
```

## 文件路径模糊搜索

`code_engine_query` 新增 `action="fuzzy_files"`，把移植过来的 `fuzzy.py`（Grok Build 的 `xai-fuzzy-file-search`）接上，之前它是零调用点的死代码：

```
codeeng  -> ['tools/code_engine_tool.py', 'tests/tools/test_code_engine_tool.py', ...]
```

返回带 `positions` 命中偏移，供 UI 高亮。这条路径不建符号图、不起任务，所以「我刚才想打开哪个文件」是零成本的。

另外把 `engines/runtime/__init__.py` 的 FastAPI 导入改成惰性（PEP 562）：进程内应用编辑只需要 `control`，不该因为它拖进整个 HTTP 栈。

## 任务级 todo 与有界并行

Grok Build 的 `todo` 与 subagent 扇出，B 路线此前没有对等物（minAgent 的 `todo_list` 是会话级，引擎零并发）。现已补齐，详见 [`paf-ab-parity.md`](paf-ab-parity.md)。

### `todos.py` —— 任务级清单

* **依赖**：`depends_on` 走拓扑排序，成环拒绝而不是静默死锁。
* **就绪**：`ready()` 回答「现在能开哪些」，是并行调度的输入。
* **持久化**：每任务一个 JSON（`<HERMES_HOME>/engines/todos/`），原子写，崩溃后恢复。
* **渲染**：`render()` 输出与 `tools/todo_tool.py` 一致的 `[ ]` / `[>]` / `[x]` / `[~]` 标记。

引擎在规划后自动建表并写进 plan artifact；`code_engine_query action="todos" task_id=...` 可读回。

### `parallel.py` —— 有界扇出

* **有界**：`max_concurrency`（默认 4），40 条命令不会 fork 40 个进程。
* **隔离**：一个分支失败不取消兄弟，失败作为 `TaskOutcome` 返回。
* **超时**：按任务计时。
* **可取消**：取消调用方会取消所有子任务。

接到 `testing.run_checks`：build 串行门控，之后 `test` / `lint` / `types` / `vet` 并发。

实测：

```
parallel checks: [('test', 'python'), ('lint', 'ruff')]
state        : COMPLETED
todos        : 4 steps | 25 %
diff         : {'files': ['src/a.py'], 'additions': 1, 'deletions': 1}
test report  : 1 passed
```

## compaction 接入与跨语言索引

### compaction 接入

`engines/CodingEngine/compaction.py` 原先只有渲染器，没有调用方 —— 引擎收到 `EngineContext.history` 却**完全不用**。现在接上了：

```
context.history (20 轮)
        │
        ▼  _context_digest()   keep_last=8（可配 history_keep_last）
┌───────────────────────────────────┐
│ ## Compacted transcript           │
│ _12 earlier turns omitted._       │
│ **user** turn 0: ...              │
│ **assistant** - `patch` ...       │
└───────────────────────────────────┘
        │
        ▼
plan artifact 的「Prior context」段 + result.data.context_digest
```

实测（20 轮历史，`history_keep_last=2`）：

```
state   : COMPLETED
omitted : 18
digest  : ## Compacted transcript
file L2 :     return a + b
```

要点：从**最旧**开始丢弃（最近的决定仍然有效），并显式记录省略数量 —— 模型不会以为自己看到了完整历史。

### 跨语言索引

`graph.py` 原先对非 Python 源码是**逐行正则**，两个后果：注释和字符串里的 `def`/`class` 被当成真定义；`scope` 是个粘性变量，类闭合后所有函数仍归属它。

现在拆出 `languages.py`，手写实现 tree-sitter 提供的两件事：

1. **注释与字符串遮蔽** —— 按语言族处理 `//`、`#`、`--`、`/* */` 和 `"`、`'`、`` ` ``，**保持每个字符偏移和换行不变**（匹配位置直接映射回行列）。未闭合的字符串在行尾结束 —— 一个多余的引号不能吞掉整个文件。
2. **括号/缩进作用域** —— `{` / `}` 深度栈，Ruby 走缩进栈；类闭合时作用域正确回弹。

支持语言：TypeScript、JavaScript、Go、Rust、Java、C#、Kotlin、Swift、Scala、PHP、C、C++、Ruby（Python 走 `ast`）。

实测：

```
a.ts  L2  class       Parser
a.ts  L3  method      Parser.parse        ← 方法归属类
a.ts  L9  function    helper
b.go  L3  struct      Server
b.go  L7  method      Start
c.rs  L2  struct      Config
c.rs  L4  impl        Config
c.rs  L5  function    Config.new          ← impl 块内
c.rs  L8  function    run                 ← impl 已闭合，作用域回弹
d.rb  L1  class       Order
d.rb  L2  function    Order.total
d.rb  L7  function    standalone
```

注释里的 `class Fake`、`function nope`、`fn fake` 全部未进索引。

**边界**：这不是完整的 AST —— 没有类型、没有泛型解析、没有宏。Grok 的 tree-sitter 也没有（它是编译器语法树，但需要每种语言一个 grammmar 二进制）。这里做的是索引需要的部分：声明和它的嵌套。

### 关于 prompt surface 快照

`tests/fixtures/prompt_surface/` **服务的是人机交互**，不是代码生成。内容是 agent 的系统提示词本身（cli / desktop / telegram / discord / cron 五个 surface × 模型家族），`cli-code.claude.txt` 是其中 coding 姿态的那一份。渲染器 `scripts/ci/prompt_surface.py` 本来就是 Python，不需要改写。

修掉了三个 Windows 不兼容（渲染器原本只在 Linux CI 上跑）：

1. 子进程没继承 `USERPROFILE` → `Path.home()` 抛错；
2. 缺 `SYSTEMROOT` / `SYSTEMDRIVE` / `WINDIR` 等 → 解释器起不来；
3. `_pin_environment()` 把 `sys.platform` 改成 `"linux"` 后，psutil 才被导入 → 加载 `_pslinux` → `import resource` 失败。改为**先预加载 psutil 再改平台**。

剩余阻塞：`dlopen(None) not supported on Windows` —— 来自 OpenAI 客户端初始化里的 POSIX-only 路径，第三方库问题。渲染器仍需在 Linux/WSL 或 `source ./activate` 环境跑一次。

## 从 Grok Build 补齐的能力（第二轮）

第一轮只移植了 5 个辅助 crate 的**核心算法**（6%~53% 的行数覆盖）。第二轮把缺口补齐，并优先复用 minAgent 已经更强的实现。

### 一、补全已移植模块

| 模块 | 原来 | 现在 | 对应 crate |
|---|---|---|---|
| `graph.py` | 纯静态索引，每次全量重建 | **按 mtime+size 指纹增量重建**；未变文件复用符号，删除文件自动消失；`from_cache` 只在指纹完全一致时为真 | `xai-fsnotify`（用 stat 代替 daemon） |
| `graph.py` + `lsp_nav.py` | 无 LSP | **LSP 导航**：`textDocument/definition` / `references` / `documentSymbol`；静态索引给位置、语言服务器给解析（跨 import / re-export） | `xai-codebase-graph` + `xai-grok-tools/lsp` |
| `worktree.py` | 只有创建/复制 | **跨平台文件锁**（`flock` / `msvcrt.locking`）、**GC**（按最新 mtime 判活，`--dry-run` 可预览）、**磁盘用量**（文件数/字节数） | `xai-fast-worktree` |
| `diffview.py` | 只有文本 tag | **hunk 归属**（`agent` / `external` / `unknown`）、**行号视图** `render_gutter`、**并排视图** `render_side_by_side` | `xai-grok-pager-diff` + `xai-hunk-tracker` |

### 二、新移植的能力

| 模块 | 行数 | 对应 crate | 作用 |
|---|---:|---|---|
| `permissions.py` | ~380 | `xai-grok-permission-rules` | 规则引擎：`(tool, pattern, action)`，`*` 不跨目录、`**` 跨目录；最具体规则胜出，同具体度 `deny > ask > allow`；四档预设 |
| `sandbox.py` | ~250 | `xai-grok-sandbox` | 命令白名单、目录封闭、环境变量擦除（丢弃一切含 KEY/TOKEN/SECRET/PASSWORD 的变量）、输出上限、超时杀进程 |
| `compaction.py` | ~150 | `xai-compaction-transcript` | 把旧轮次渲染成自包含 markdown，从最旧开始丢弃并记录省略数 |

### 三、复用 minAgent 更强的部分（不移植）

| 能力 | 为什么用 minAgent 的 |
|---|---|
| LSP 传输与服务器管理 | `agent/lsp/` 已有完整的 server 发现、生命周期、配置、信任门控。引擎只补了三个导航请求，没有重造一套 |
| 模糊匹配 | `tools/fuzzy_match.py` 的 9 种策略链（纯标准库），引擎直接调用 |
| 审批（approval） | `tools/approval*.py` 40+ 个文件，引擎通过 `PermissionPolicy` 的 `ask` 动作接入 |

### 四、能力对照

```
permissions.py   deny  rm -rf /            ✓   deny  vendor/**
                 deny  git push origin main ✓   deny  **/node_modules/**
                 allow read *              ✓   ask   edit * (controlled_edit)

sandbox.py       DEEPSEEK_API_KEY 不继承   ✓   输出 500 字符 → 截断
                 cwd 逃出项目 → 拒绝       ✓   timeout 0.3s → exit 124

graph           改一个文件 → 只重解析它    ✓   删文件 → 从索引消失
                cache 命中判定准确          ✓

lsp_nav         definition 0-based→1-based ✓   服务器挂掉 → 回落静态索引

worktree        并发创建被锁序列化          ✓   GC 保留活跃任务

diffview        agent/external 归属        ✓   行号 + 并排两种视图
```

### 五、诚实的边界

- **网络隔离**：`SandboxRunner` 只在 `bwrap`/`nono` 真实存在时才报告 `network_isolated=True`，否则明确为 `False`。谎称隔离比没有隔离更糟。
- **跨语言索引**：`graph.py` 仍走 Python `ast` + 正则，不是真正的多语言 parser。LSP 补上了解析精度，但依赖部署环境有语言服务器。
- **`worktree` 的并发**：锁是仓库级的（一个 `.lock`），不是细粒度 per-worktree。

## 从 Grok Build 借来的能力

`grok-engine/crates/codegen/` 里五个 crate 的设计被移植为 Python 模块（Rust 依赖无法直接进 Python 进程，所以移植的是算法与协议，不是 FFI）：

| 模块 | 来源 crate | 移植了什么 |
|---|---|---|
| `engines/CodingEngine/graph.py` | `xai-codebase-graph` | 符号索引 + Navigator（goto definition / find references / outline），Python 用 `ast`，其它语言锚定正则；引用改为按需扫描（原实现存全部标识符，4.6k 文件产出 252MB 缓存） |
| `engines/CodingEngine/fuzzy.py` | `xai-fuzzy-file-search` | nucleo 风格打分：子序列匹配、边界/驼峰/连续加成、gap 惩罚 |
| `engines/CodingEngine/gitstatus.py` | `xai-gix-status` | porcelain v2 结构化状态、线程预算上限（`GROK_GIX_STATUS_THREADS`，硬上限 8） |
| `engines/CodingEngine/worktree.py` | `xai-fast-worktree` | `worktree add --no-checkout` + checkout 两段式、脏文件复制、worktree 在仓库外 |
| `engines/CodingEngine/diffview.py` | `xai-grok-pager-diff` | 行级 tag 的 hunk（上下文 3 行）、unified patch 渲染 |

## 进程与端口

- 默认 `127.0.0.1:8765`（gateway）/ `8766`（coding engine）。
- 覆盖：`config.yaml`

  ```yaml
  engines:
    enabled: true
    gateway: { port: 8777 }
    coding:  { port: 8778 }
  ```

- 首次调用会拉起两个 detached 进程，日志写在 `<HERMES_HOME>/logs/paf-*.log`；已运行则复用。
- 符号索引缓存在 `<HERMES_HOME>/engines/graphs/<sha1>.json`，**不写进项目目录**（早期版本写在 `<project>/.paf/`，会在 `git status` 里留下未跟踪文件）。

## 测试

```bash
python -m pytest tests/engines -q
```

覆盖：契约与状态机、网关端到端（真实 loopback HTTP + SSE）、Coding Engine 各阶段、知识层、长任务生命周期、Model Router、Research/Automation 引擎、五个移植模块、以及会话工具路径。
