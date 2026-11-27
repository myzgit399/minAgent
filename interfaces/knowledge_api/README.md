# Knowledge API (PAF §5.2)

**Source of truth:** `knowledge/store.py` · **HTTP surface:** `knowledge/api.py`, mounted at `/v1/knowledge` by `engines.paf.create_paf_app`.

Knowledge outlives engines, sessions and models, so it has no engine identity and no session scope.

## Storage

Markdown + YAML frontmatter on disk — diffable, greppable, independently backup-able (PAF §5.3: "项目知识应当能够独立备份、迁移和管理"). No vector store in phase one.

```
<HERMES_HOME>/knowledge/
├── personal/prefers-concise-replies.md
├── project/katago.md
├── experience/task-1f3c9a2b.md
└── skill/refresh-llms.md
```

## Interface

| Method | HTTP | Notes |
|---|---|---|
| `search(query, scope=, limit=)` | `GET /v1/knowledge/search?q=…` | Deterministic TF scoring; title ×3, tags ×2, body ×1; stopwords dropped |
| `read(scope, key)` | `GET /v1/knowledge/{scope}/{key}` | 404 `artifact_not_found` when absent |
| `list(scope=, tags=, project=)` | `GET /v1/knowledge` | `tags` is AND |
| `create(scope, key, …)` | `POST /v1/knowledge` | 400 `invalid_request` when the key exists — use update |
| `update(scope, key, **fields)` | `PATCH /v1/knowledge/{scope}/{key}` | `created_at` preserved; unknown fields rejected |
| `delete(scope, key)` | `DELETE /v1/knowledge/{scope}/{key}` | idempotent |
| `reference(scope, key)` | — | compact `KnowledgeRef` for `EngineContext` |

Scopes: `personal`, `project`, `experience`, `skill`. Engines may write only `experience` and `project` (`knowledge.models.ENGINE_WRITABLE`).

## Engine integration

Engines never import `knowledge`. They declare:

```python
class KnowledgeAccess(Protocol):
    def load(self, refs) -> list[object]: ...          # objects with .title/.body
    def record_experience(self, *, task_id, objective, summary, details=None) -> object: ...
```

`knowledge.adapter.StoreKnowledge` satisfies it. The Coding Engine renders referenced notes into its plan artifact (`## Knowledge`) and archives a finished task into `experience/task-<id>.md` — re-running the same task updates that note instead of duplicating it.

## Design notes

- **Search is scored, not embedded.** Deterministic and dependency-free; swapping in a vector index later only changes `KnowledgeStore.search`.
- **Broken knowledge never fails a task.** A missing ref is skipped, a failed search is logged — knowledge is an aid, not a precondition.
- **Frontmatter is optional.** A hand-written `.md` with no header still reads back, with the filename as its key.
