# CodingEngine

The Coding Engine, embedded in minAgent as **independent code**.

```
engines/CodingEngine/
├── engine.py      CodingEngine — the analysis → plan → edit → test pipeline
├── models.py      Analysis / Plan / FileEdit / DiffReport / TestReport
├── project.py     structure, manifests, dependencies, keyword search
├── planner.py     deterministic planning (actionable=False instead of guessing)
├── editor.py      apply edits inside the project, produce a unified diff
├── testing.py     allowlisted build & test commands (argv, no shell)
├── graph.py       symbol index + navigator        (from xai-codebase-graph)
│                  mtime+size fingerprint → incremental rebuild (xai-fsnotify)
├── lsp_nav.py     LSP definition/references       (from xai-grok-tools/lsp)
├── permissions.py permission rule engine          (from xai-grok-permission-rules)
├── sandbox.py     sandboxed build/test runner     (from xai-grok-sandbox)
├── compaction.py  compacted transcript rendering  (from xai-compaction-transcript)
├── fuzzy.py       fuzzy path matching             (from xai-fuzzy-file-search)
├── gitstatus.py   structured git status           (from xai-gix-status)
├── worktree.py    isolated git worktrees          (from xai-fast-worktree)
│                  + cross-platform lock, GC, disk usage
└── diffview.py    line-tagged diff hunks          (from xai-grok-pager-diff)
                   + hunk attribution (xai-hunk-tracker), gutter & side-by-side
```

## Independence contract

The package imports:

- the standard library,
- `engines.protocol.models` — the wire types (`EngineContext`, `EngineResult`, `Artifact`, …),
- `engines.runtime.control` — `Emitter` / `ControlHandle`, the two execution primitives,
- `tools.fuzzy_match` — **stdlib-only** text matcher (`bisect`, `re`, `difflib`), used by
  the editor to locate an `old_string` fragment with the same 9-strategy tolerance as
  the native `patch` tool. Imported deliberately: re-implementing the matcher would
  make the engine's edits drift from the agent's edits, and a wrong splice is worse
  than no splice. It pulls in no agent, gateway or session state.

It does **not** import `engines.gateway`, `engines.client`, `agent/` or `gateway/`.
Consequences:

- **Embedded** — `CodingEngine().run(context, emit, control)` works in-process, no
  HTTP, no ports (`tests/engines/test_coding_engine.py`).
- **Served** — `engines.runtime.create_engine_app(engine)` exposes the same code
  over HTTP+SSE, which is what `engines.cli engine coding` runs.
- **Replaceable** — the Gateway only knows the contract, never this package.

## Who writes the code

The engine does not author code; it executes a plan.

| Permission | Behaviour |
|---|---|
| `read_only` / `plan` | analyse + plan, write nothing |
| `controlled_edit` | apply `options["edits"]`, produce the diff |
| `build_and_test` | additionally run the derived build/test commands |
| `full_development` | same, with a longer command budget |

`CallbackEditProvider` reads `options["edits"]` — the caller (the agent, mid
conversation) supplies full file contents, and the engine keeps the parts that
must not be improvised: the permission ceiling, worktree isolation, the path
escape check, the unified diff, the build/test run and the artifacts.

With no `edits` the engine stops at an actionable plan (`actionable=False`) and
never fabricates a diff.

## Options

| Option | Effect |
|---|---|
| `edits` | `[{"path", "old_string", "new_string", "replace_all"?}]` — **preferred**, surgical; or `[{"path", "content"}]` — whole file; or `[{"path", "delete": true}]` |
| `require_approval` | park in `WAITING_APPROVAL` before writing (default `true` in-process; the tool sets `false`) |
| `worktree` | run in `<repo>.paf-worktrees/task-<id>` |
| `worktree_base` | git ref the worktree comes from (default `HEAD`) |
| `worktree_copy_dirty` | replicate uncommitted files into the worktree (default `true`) |
| `commands` | override the derived build/test commands |

## Not in this package

Git history operations beyond status/diff, the LLM call itself (Model Router +
adapters), and the Gateway.  Those live in `engines/gateway`, `model_router/`
and `engines/client.py` respectively.
