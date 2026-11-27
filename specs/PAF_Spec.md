# PAF — Personal Agent Framework
# 基于 minAgent 的持续演进与 Engine 架构实施规范

**SPEC Version：0.2**  
**项目代号：PAF**  
**当前工程基础：minAgent**  
**开发方式：在现有 minAgent 基础上持续演进**  
**首个专业执行引擎：Coding Engine**  
**核心开发任务：Engine Gateway 与 Coding Engine 同步实施**

---

# 1. 项目定位

## 1.1 项目目标

PAF（Personal Agent Framework）是一个以个人长期工作、知识积累和专业任务执行为中心的智能体框架。

项目以现有 minAgent 为代码基础。

minAgent 已经融合 Hermes Agent 与 Grok Build 的相关基础代码，具备继续演进为 PAF 的条件。

本项目不重新建立 Agent 基础框架，而是在现有代码基础上逐步完善：

1. 统一 Agent 管理与任务调度。
2. 建立独立、统一的 Knowledge Layer。
3. 建立标准化 Engine Gateway。
4. 将专业执行能力模块化为独立 Engine。
5. 建立独立 Model Router。
6. 实现不同 Engine、Model 和 Knowledge 之间的解耦。
7. 形成可以长期维护、扩展和替换的个人 Agent Framework。

## 1.2 核心原则

- **现有代码优先**：优先使用 minAgent 已有实现，不重复开发。
- **渐进式演进**：不进行没有必要的大规模重构。
- **统一 Agent**：用户只面对一个统一的 Agent 会话入口。
- **统一 Knowledge**：知识、记忆和项目经验属于 PAF，而不是某个 Engine。
- **Engine 模块化**：专业执行能力可以独立开发、升级和替换。
- **Model 独立**：Engine 不绑定某个模型。
- **标准化接口**：Agent、Knowledge、Engine、Model 之间通过明确接口交互。
- **实际任务验证**：以真实开发任务验证架构，不以接口设计完成作为项目成功标准。

---

# 2. 总体架构

PAF 采用四层架构和一个连接机制。

```text
                       User
                         |
                         v
                +----------------+
                |  Agent Layer   |
                |                |
                | Agent Loop     |
                | Session        |
                | Task Manager   |
                | Orchestrator   |
                +----------------+
                         |
             +-----------+-----------+
             |                       |
             v                       v
    +----------------+      +----------------+
    | Knowledge Layer|      | Model Router   |
    |                |      |                |
    | Memory         |      | Model Registry |
    | Project        |      | Model Selection|
    | Experience     |      | Provider       |
    | Skills         |      | API Adapter    |
    +----------------+      +----------------+
             |                       |
             +-----------+-----------+
                         |
                         v
                +----------------+
                | Engine Gateway |
                |                |
                | Registry       |
                | Dispatcher     |
                | Context        |
                | Event Stream   |
                | Artifact       |
                | Execution Ctrl |
                +----------------+
                         |
             +-----------+-----------+
             |           |           |
             v           v           v
        +---------+ +---------+ +---------+
        | Coding  | |Research | |Automation|
        | Engine  | | Engine  | | Engine   |
        +---------+ +---------+ +---------+
             |
             v
      Software Development
      Plan / Edit / Build / Test
      Git / Worktree / Review
```

其中：

- Agent Layer 负责理解用户需求、规划任务和管理会话。
- Knowledge Layer 负责长期知识和项目上下文。
- Model Router 负责模型选择和模型服务适配。
- Engine Gateway 负责专业执行引擎的统一接入和管理。
- Engine 负责具体专业任务。

Engine Gateway 是 Agent 与专业执行能力之间的标准连接层，不应只是一个简单的 HTTP 转发接口。

---

# 3. minAgent 现有工程的继承原则

## 3.1 工程基础

直接以现有 minAgent 仓库作为开发主线。

不新建一个独立 PAF 仓库作为替代工程。

不重新 Fork Hermes。

不重新整合一遍 Hermes 与 Grok Build。

现有 minAgent 已有的功能和代码，应当作为第一优先级的复用对象。

PAF 是 minAgent 后续演进的架构目标和产品定位。

## 3.2 现有代码盘点

开发开始后，首先对 minAgent 进行代码结构和功能盘点。

重点识别：

| 模块 | 需要检查的内容 |
|---|---|
| Agent Core | Agent Loop、任务理解、任务规划 |
| Session | 会话管理、上下文管理 |
| Gateway | 现有 Gateway 的职责和实现 |
| Memory | 记忆管理和存储方式 |
| Skills | 技能注册、调用和管理 |
| Tool System | 工具注册、调用和权限 |
| Model Provider | 模型适配和调用 |
| Coding | Grok Build 融合进来的代码能力 |
| Planning | 软件工程任务规划 |
| Code Editing | 文件读取、编辑和补丁 |
| Subagents | 子 Agent 管理 |
| Terminal | 命令执行 |
| Git | Git 状态、分支和工作区 |
| Build & Test | 编译、测试和错误分析 |
| MCP | MCP 服务和工具接入 |
| UI | 现有用户交互界面 |

形成：

- minAgent 现有架构图。
- 模块和代码位置清单。
- 已实现功能清单。
- 已有接口清单。
- 模块依赖关系图。
- 待完善功能清单。

## 3.3 代码处理原则

对每个模块进行分类：

1. 保留：现有实现已经满足要求。
2. 扩展：现有实现基本可用，只需增加能力。
3. 适配：需要调整接口以符合 PAF 统一架构。
4. 重构：现有实现存在明确的架构问题。
5. 新增：目前没有对应实现。

不得为了符合理论上的目录结构而大规模移动或重写代码。

不得在没有检查现有实现之前，直接假设某个功能尚未实现。

---

# 4. Agent Layer

Agent Layer 是 PAF 的统一用户入口和任务管理中心。

以 minAgent 现有 Hermes 相关实现为基础。

主要职责：

- 用户会话。
- 意图识别。
- 任务规划。
- 任务分解。
- Engine 选择。
- Model 选择请求。
- Knowledge 访问。
- Engine 任务提交。
- 执行状态跟踪。
- 结果汇总。
- 用户确认与授权。

Agent Layer 不应该直接承担所有专业执行工作。

例如，用户要求：

“检查 KataGo 项目的 HTTP 接口实现，并完善相关测试。”

Agent Layer 应当：

1. 理解任务。
2. 获取项目知识。
3. 判断需要 Coding Engine。
4. 将任务提交给 Engine Gateway。
5. 接收执行计划。
6. 根据需要向用户请求确认。
7. 跟踪 Coding Engine 执行。
8. 接收最终结果。
9. 更新项目知识。

Agent Layer 不应直接替代 Coding Engine 完成所有文件操作和软件工程流程。

---

# 5. Knowledge Layer

Knowledge Layer 是 PAF 的长期知识资产层。

其生命周期独立于 Agent、Engine 和 Model。

## 5.1 知识分类

### Personal Knowledge

个人工作习惯、偏好、长期目标和常用规则。

### Project Knowledge

每个项目的：

- 项目说明。
- 技术架构。
- SPEC。
- 开发计划。
- 技术决策。
- 已完成工作。
- 当前进度。
- 已知问题。
- 未来任务。

### Experience Knowledge

历史任务中积累的：

- 问题及解决方案。
- 技术经验。
- 错误案例。
- 工作流程。
- 可复用经验。

### Skills

可复用的操作技能和执行流程。

Skills 可以被不同 Engine 使用，但不应归属于某个特定 Engine。

## 5.2 统一接口

建议提供：

```text
Knowledge.search()
Knowledge.read()
Knowledge.create()
Knowledge.update()
Knowledge.reference()
Knowledge.list()
```

具体数据结构以现有 minAgent 实现为基础确定。

## 5.3 基本要求

- Engine 可以读取必要的 Knowledge。
- Engine 可以提交任务产生的新知识。
- Knowledge 不与 Engine 内部 Session 绑定。
- 不同 Engine 可以共享项目知识。
- 项目知识应当能够独立备份、迁移和管理。

第一阶段不强制使用向量数据库。

优先考虑现有存储方式，必要时采用 Markdown、JSON、SQLite 等方案。

---

# 6. Engine Gateway

Engine Gateway 是本次开发的核心模块之一。

它负责将不同专业 Engine 统一接入 Agent Layer。

本模块与 Coding Engine 同步开发。

## 6.1 核心职责

### Engine Registry

管理 Engine 的注册、发现和状态。

每个 Engine 应提供基本信息：

```json
{
  "engine_id": "coding",
  "name": "Coding Engine",
  "version": "0.1.0",
  "status": "available",
  "capabilities": [
    "project_analysis",
    "planning",
    "code_editing",
    "build",
    "test",
    "git"
  ]
}
```

### Task Dispatch

负责：

- 创建任务。
- 任务分发。
- 参数传递。
- Context 传递。
- 执行状态管理。

### Context Exchange

负责向 Engine 提供：

- 用户任务。
- 项目信息。
- 必要的历史上下文。
- Knowledge 引用。
- 模型能力要求。
- 执行权限。

避免将整个 Agent Session 无差别传递给 Engine。

### Execution Control

支持：

- Start
- Query
- Pause
- Resume
- Cancel
- Retry

### Event Streaming

负责接收和转发 Engine 的执行事件。

### Artifact Management

统一管理 Engine 生成的文件、补丁、报告、日志和其他结果。

### Error Handling

处理：

- Engine 不可用。
- 任务超时。
- 执行中断。
- 通信失败。
- Engine 内部异常。
- 用户取消任务。

## 6.2 通信协议

第一阶段采用：

**HTTP + SSE**

HTTP 负责：

- 注册。
- 任务提交。
- 状态查询。
- 控制操作。
- 结果获取。

SSE 负责：

- 任务进度。
- 实时事件。
- 状态变化。
- 日志摘要。
- 用户授权请求。

后续可根据需要支持 WebSocket 或 gRPC。

第一阶段不要求多种通信协议同时实现。

## 6.3 任务状态

建议统一使用：

```text
CREATED
   |
   v
QUEUED
   |
   v
RUNNING
   |
   +------> WAITING_APPROVAL
   |               |
   |               v
   |             RUNNING
   |
   +------> WAITING_INPUT
   |
   +------> COMPLETED
   |
   +------> FAILED
   |
   +------> CANCELLED
   |
   +------> INTERRUPTED
```

必须支持长任务。

任务运行期间，用户可以继续与 Agent 对话，而不需要等待 Engine 完成。

## 6.4 事件协议

建议支持：

```text
task.created
task.queued
task.started
task.progress
task.plan.created
task.approval.required
task.approved
task.waiting_input
task.completed
task.failed
task.cancelled
task.interrupted

artifact.created
artifact.updated

engine.heartbeat
engine.error
```

每个事件至少包含：

```json
{
  "event_id": "event-001",
  "task_id": "task-001",
  "engine_id": "coding",
  "event_type": "task.progress",
  "timestamp": "2026-11-26T10:00:00Z",
  "status": "RUNNING",
  "data": {}
}
```

要求：

- 支持事件顺序管理。
- 支持断线后恢复。
- 支持重复事件识别。
- 支持任务状态与事件状态一致性检查。

## 6.5 Artifact 管理

统一管理：

- Task Plan。
- Code Diff。
- 修改文件清单。
- Build Log。
- Test Report。
- Error Report。
- Review Report。
- 最终执行报告。

大文件通过引用传递，不要求全部经过 Gateway 传输。

---

# 7. Coding Engine

Coding Engine 是第一个专业 Engine。

以 minAgent 已经融合的 Grok Build 软件工程代码为基础继续完善。

不重新开发一套独立 Coding Agent。

不保留与 PAF 平行的独立会话体系。

Coding Engine 主要承担专业的软件工程执行任务。

## 7.1 核心能力

### A. Project Context

- 项目目录分析。
- 文件搜索。
- 代码搜索。
- 依赖分析。
- 项目结构识别。
- 项目说明读取。
- 代码上下文组织。

### B. Planning

能够完成：

1. 理解开发需求。
2. 分析现有项目。
3. 检查相关代码。
4. 识别依赖关系。
5. 确定修改范围。
6. 形成实施计划。
7. 识别风险。
8. 提供预计修改文件清单。

默认先分析和规划，不直接修改正式项目文件。

### C. Code Editing

支持：

- 单文件修改。
- 多文件修改。
- 代码重构。
- 补丁生成和应用。
- 冲突检测。
- 修改结果检查。

### D. Diff Review

支持：

- 文件修改清单。
- 修改前后对比。
- 文件级 Diff。
- 变更接受。
- 变更拒绝。
- 回滚。

### E. Build & Test

支持：

- 编译。
- 单元测试。
- 集成测试。
- 静态检查。
- 错误定位。
- 错误分析。
- 修复建议。
- 修复后重新测试。

### F. Subagents

根据任务需要组织子 Agent。

初步角色：

| Subagent | 主要职责 |
|---|---|
| Explore | 代码探索和项目分析 |
| Planner | 技术方案和任务规划 |
| Developer | 代码开发 |
| Reviewer | 代码审查 |
| Tester | 测试和验证 |

不要求所有任务都启动全部 Subagent。

### G. Git & Worktree

支持：

- Git 状态检查。
- 分支管理。
- Diff。
- Commit 信息。
- Worktree 隔离。
- 分支合并。
- 冲突检测。

默认不自动 Push 到远程仓库。

### H. Project Instructions

兼容项目内部说明文件，例如 AGENTS.md。

项目局部指令与 PAF 全局 Knowledge 应当能够协同工作。

---

# 8. Engine Gateway 与 Coding Engine 同步开发方案

这是本次 SPEC 的重要调整。

两者不再采用先完成 Gateway、再开始 Coding Engine 的串行方式。

采用**共同定义接口、并行实现、同步集成、实际任务验证**的开发方式。

## 8.1 为什么必须同步

Engine Gateway 的接口不能脱离真实 Engine 需求设计。

Coding Engine 也不能在没有明确接入标准的情况下独立发展。

如果先完成 Gateway，可能出现：

- 接口过度抽象。
- Context 传递方式不适合软件工程任务。
- 任务状态无法表达实际开发流程。
- Artifact 机制无法支持 Diff 和测试报告。
- 执行控制无法适应长时间编译和测试。

如果先完成 Coding Engine，则可能出现：

- 独立 Session。
- 独立任务管理。
- 独立事件机制。
- 独立结果存储。
- 最后难以融合进 Agent Layer。

因此两者应当围绕同一套接口规范共同开发。

## 8.2 双轨开发

### Track A：Engine Gateway

负责：

- Engine API。
- Registry。
- Task Dispatcher。
- Context Exchange。
- Event Stream。
- Artifact Management。
- Execution Control。
- Error Handling。

### Track B：Coding Engine

负责：

- Project Context。
- Planning。
- Code Editing。
- Diff。
- Build & Test。
- Subagents。
- Git & Worktree。

两条开发线使用同一套接口契约。

## 8.3 共同接口设计

在正式编码前，先确定最小接口规范。

至少包括：

```text
Engine Registration API

Task Submission API

Task Status API

Task Control API

Event Stream API

Artifact API

Context API

Result API
```

同时明确：

- Task 数据结构。
- Context 数据结构。
- Event 数据结构。
- Artifact 数据结构。
- 错误码。
- 权限信息。
- Engine Capability 描述。

接口采用契约优先的方式定义。

Gateway 和 Coding Engine 可以各自实现，但必须通过相同的接口测试。

## 8.4 第一轮同步开发目标

第一轮不追求完整功能。

要求尽快完成一个端到端真实任务：

```text
用户提出开发任务
        |
        v
Agent Layer
        |
        v
Engine Gateway
        |
        v
Coding Engine
        |
        v
分析现有项目
        |
        v
生成开发计划
        |
        v
返回 Agent
        |
        v
用户确认
        |
        v
Coding Engine 修改代码
        |
        v
Build & Test
        |
        v
生成 Diff 和测试报告
        |
        v
Gateway 返回结果
        |
        v
Agent 汇总给用户
```

这条完整链路应当成为第一阶段最重要的验收目标。

## 8.5 同步开发的阶段划分

| 阶段 | Engine Gateway | Coding Engine | 共同目标 |
|---|---|---|---|
| A | API 契约 | Engine 任务接口 | 接口一致 |
| B | Registry、Task | Engine 注册、任务接收 | 成功分发 |
| C | Context、Event | 项目分析、Plan | 返回真实计划 |
| D | Approval、Control | 代码修改 | 完成受控执行 |
| E | Artifact、Result | Diff、Build、Test | 返回完整结果 |
| F | 恢复、错误处理 | 任务恢复、异常处理 | 长任务稳定运行 |

每个阶段都应当进行联合测试。

---

# 9. Model Router

Model Router 独立于 Engine。

负责：

- Provider 注册。
- Model 注册。
- 模型能力描述。
- 模型选择。
- API 适配。
- 上下文长度管理。
- 工具调用适配。
- 错误处理。
- 使用统计。

Engine 不直接绑定具体模型。

例如 Coding Engine 可以提出：

```json
{
  "required_capabilities": [
    "coding",
    "reasoning",
    "long_context",
    "tool_calling"
  ]
}
```

由 Model Router 根据模型能力、可用性和用户设置选择具体模型。

第一阶段优先复用 minAgent 已有模型适配能力。

不重复建设模型 Provider。

---

# 10. Agent、Engine 和 Knowledge 的工作关系

以实际开发任务为例：

用户：

“检查 KataGo 项目的 HTTP 接口实现，分析目前存在的问题，并完善接口测试。”

执行流程：

1. Agent 接收任务。
2. Agent 获取 KataGo Project Knowledge。
3. Agent 选择 Coding Engine。
4. Agent 通过 Gateway 提交任务。
5. Coding Engine 读取项目。
6. Coding Engine 分析代码和依赖。
7. Coding Engine 形成 Plan。
8. Gateway 将 Plan 返回 Agent。
9. Agent 向用户展示计划。
10. 用户授权修改。
11. Coding Engine 执行修改。
12. Coding Engine 运行测试。
13. Gateway 收集 Diff 和 Test Report。
14. Agent 汇总结果。
15. Knowledge Layer 更新项目进度和技术决策。

整个过程中：

- 用户只使用一个 Agent 会话。
- Coding Engine 不需要独立用户界面。
- Gateway 负责任务通信。
- Knowledge 负责长期信息。
- Model Router 负责模型选择。

---

# 11. 权限与安全

Coding Engine 的文件操作和命令执行必须有明确权限边界。

建议权限级别：

| 级别 | 权限 |
|---|---|
| Read Only | 读取和分析 |
| Plan | 生成计划 |
| Controlled Edit | 授权后修改代码 |
| Build & Test | 编译和测试 |
| Full Development | 在明确授权范围内完整开发 |

以下操作需要明确授权：

- 修改正式项目文件。
- 删除文件。
- 执行有外部副作用的命令。
- 修改远程仓库。
- Push。
- 发布软件。
- 修改系统级配置。

对于 Worktree，可以优先使用独立工作区进行开发，降低对正式项目的影响。

权限机制应由 PAF 统一管理，而不是每个 Engine 自行定义一套互不兼容的授权规则。

---

# 12. 工程结构

以下为逻辑结构参考，不要求立即按照此结构重排 minAgent。

```text
minAgent/
│
├── agent/
│   ├── core/
│   ├── session/
│   ├── orchestrator/
│   └── task_manager/
│
├── knowledge/
│   ├── personal/
│   ├── projects/
│   ├── experience/
│   └── skills/
│
├── gateway/
│   ├── protocol/
│   ├── registry/
│   ├── dispatcher/
│   ├── context/
│   ├── events/
│   ├── artifacts/
│   └── control/
│
├── engines/
│   ├── coding/
│   │   ├── context/
│   │   ├── planning/
│   │   ├── editing/
│   │   ├── review/
│   │   ├── testing/
│   │   ├── agents/
│   │   └── workspace/
│   │
│   ├── research/
│   └── automation/
│
├── model_router/
│
├── interfaces/
│   ├── engine_api/
│   ├── knowledge_api/
│   └── model_api/
│
├── specs/
├── tests/
└── docs/
```

实际开发必须先检查现有目录。

可以保留原有模块位置，通过适配层实现逻辑上的架构分层。

不要求为了目录结构统一而重写现有代码。

---

# 13. 开发实施计划

## Phase 0：minAgent 现有工程审计

目标：确定实际代码基础和开发起点。

工作内容：

1. 检查 minAgent 完整代码结构。
2. 检查 Hermes 相关实现。
3. 检查 Grok Build 融合代码。
4. 确认现有 Agent、Session、Memory 和 Gateway。
5. 确认 Coding 相关模块及其依赖。
6. 检查模型适配。
7. 检查工具和权限机制。
8. 检查项目许可证及第三方依赖。
9. 对照本 SPEC 形成实现状态清单。

输出：

- minAgent 架构审计报告。
- 现有功能清单。
- 模块依赖图。
- PAF 目标架构映射表。
- 需要新增和修改的模块清单。

Phase 0 不要求重新设计已经成熟的模块。

## Phase 1：Engine Gateway 与 Coding Engine 同步实施

目标：建立第一条完整的软件工程执行链路。

两条开发线同时启动。

### Gateway 开发内容

- 统一 Engine API。
- Engine Registry。
- Task Dispatcher。
- Context Exchange。
- Event Streaming。
- Execution Control。
- Artifact Management。
- Result Exchange。

### Coding Engine 开发内容

- 项目分析。
- 任务规划。
- 代码读取。
- 文件修改。
- Diff。
- Build。
- Test。
- Git/Worktree。

### 联合验收

以一个真实代码项目完成：

分析 → Plan → 用户授权 → 修改 → 测试 → Diff → 结果返回。

## Phase 2：完善 Knowledge Integration

目标：让 Coding Engine 真正使用 PAF 的统一 Knowledge。

包括：

- Project Knowledge 读取。
- 技术决策读取。
- 项目进度读取。
- 任务经验归档。
- 开发结果更新。
- 跨会话知识连续性。

## Phase 3：完善任务管理与长任务执行

目标：提高 Engine 执行稳定性。

包括：

- 任务暂停。
- 任务恢复。
- 任务取消。
- 任务重试。
- 事件恢复。
- 异常恢复。
- 长任务状态持久化。
- 多任务并行管理。

## Phase 4：完善 Model Router

目标：使 Engine 与模型解耦。

优先复用现有模型 Provider。

逐步统一模型能力声明、选择和调用接口。

## Phase 5：扩展其他 Engine

在 Coding Engine 和 Gateway 经过实际验证后，再扩展：

- Research Engine。
- Automation Engine。
- Data Analysis Engine。
- Browser Engine。

新增 Engine 必须遵循统一 Gateway 协议。

---

# 14. 第一阶段验收标准

第一阶段不是以代码数量或模块数量作为验收标准，而是以实际执行能力为标准。

## A. 项目分析

输入一个现有软件项目。

Coding Engine 能够：

- 识别项目结构。
- 分析依赖。
- 定位相关代码。
- 解释主要模块。
- 输出分析报告。

## B. 开发规划

输入一项开发需求。

Coding Engine 能够：

- 理解需求。
- 分析影响范围。
- 确定修改文件。
- 输出开发计划。
- 识别风险。

默认不直接修改代码。

## C. 代码开发

经过用户授权后：

- 修改多个文件。
- 生成 Diff。
- 检查修改结果。
- 保留可审查的变更记录。

## D. Build & Test

能够：

- 执行编译。
- 执行测试。
- 收集错误。
- 分析错误。
- 在授权范围内修复。
- 重新执行测试。

## E. Agent 会话连续性

在 Coding Engine 执行任务期间：

- 用户可以继续与 Agent 对话。
- Agent 可以查询任务状态。
- 可以接收实时进度。
- 任务完成后结果返回原会话。

## F. Knowledge 连续性

完成任务后：

- 项目进度可以更新。
- 技术决策可以归档。
- 问题解决方案可以保存。
- 后续任务能够读取相关信息。

## G. Gateway 与 Coding Engine 独立性

需要验证：

- Gateway 不依赖 Coding Engine 内部实现。
- Coding Engine 不依赖 Agent 内部 Session。
- Engine 可以独立启动和停止。
- Engine 可以通过标准接口注册。
- Engine 可以被替换。
- 未来其他 Engine 可以使用同一 Gateway。

---

# 15. 非目标

第一阶段不做以下工作：

1. 不重新开发 Hermes Agent。
2. 不重新整合 Hermes 和 Grok Build。
3. 不建立第二套独立 Agent 会话系统。
4. 不开发独立 Coding IDE。
5. 不训练基础模型。
6. 不强制统一所有 Engine 的开发语言。
7. 不强制使用向量数据库。
8. 不为了架构整齐而重写成熟代码。
9. 不在 Coding Engine 尚未完成实际验证时大量开发其他 Engine。
10. 不把 Model Router 变成新的模型服务平台。

---

# 16. 提交给开发模型的执行要求

本 SPEC 是 PAF 的总体架构和实施规范。

开发模型应当直接在现有 minAgent 工程中工作。

## 16.1 首要要求

不得新建替代 minAgent 的工程。

不得未经审计直接重写现有模块。

不得假设现有功能不存在。

先审计现有代码，再确定具体修改位置。

## 16.2 开发方式

采用小步迭代。

每完成一个阶段：

- 提交代码。
- 更新接口文档。
- 更新测试。
- 更新架构说明。
- 记录技术决策。
- 说明与现有代码的兼容性。

## 16.3 Gateway 与 Coding Engine 的协作要求

两者同步开发。

先共同确定最小接口契约，然后分别实施。

不得由 Gateway 单方面设计脱离 Coding Engine 实际需求的接口。

也不得由 Coding Engine 绕过 Gateway 建立独立通信机制。

每个开发阶段必须联合测试。

## 16.4 首个实际试点项目

优先使用已有 KataGo/Sabaki 相关软件工程项目进行验证。

选择一项边界清晰的开发任务，完整测试：

项目分析 → Plan → 修改 → Build/Test → Diff → 结果返回。

这个试点项目既用于验证 Coding Engine 的实际开发能力，也用于检验 Engine Gateway 是否具备足够的通用性。

## 16.5 最终目标

使 minAgent 逐步演化为 PAF：

一个统一的个人 Agent 框架。

用户只需要一个入口。

不同专业能力通过 Engine 接入。

知识长期积累并跨 Engine 共享。

模型可以独立替换。

整个系统能够在现有代码基础上持续演进，而不需要随着某个模型、某个 Engine 或某个上游项目的变化而推倒重来。