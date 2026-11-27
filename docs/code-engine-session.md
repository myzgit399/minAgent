# Code Engine 会话通道 —— 已退役

> **状态：已下线（Phase 4+5，enMinAgent 能力内化）。** 本文仅作历史留档，不再描述现行架构。

`code_engine` / `code_engine_query` 工具、`routing/`（`intent` / `task_router` / `dispatch`）、
`tools/code_engine_tool.py` 以及 `engines.cli` 进程层均已删除。会话里不再有「按任务性质路由到引擎」
这条路径，也没有每轮注记、会话粘滞或工具可见性门控。

能力已内化为普通原生工具，和 `patch` 一样是一次直接的工具调用：

| 原引擎能力 | 现在的工具 |
|---|---|
| 符号搜索 / outline / 定义 / 引用 | `symbol_search` / `outline` / `goto_definition` / `find_references` |
| 路径模糊搜索 | `fuzzy_files` |
| git 状态 | `git_status` |
| 构建与测试 | `run_checks` |

这些工具注册在 `coding_native` toolset，并随 `coding` / `hermes-cli` 等编码姿态工具集启用；
`engine` 的概念消失，判断权完全归主模型。`engines/` 目录保留为薄库命名空间
（`graph` / `treesitter` / `diffview` 等纯算法模块），供上述工具调用，但不再有引擎进程、网关或路由。

历史细节见 [`paf-implementation.md`](paf-implementation.md) 与 [`paf-ab-parity.md`](paf-ab-parity.md)。
