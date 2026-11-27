# Engine API — the eight-API contract

**Source of truth:** `engines/protocol/schema.py` (`API_CONTRACT`).
**Machine-readable:** `python -m engines.cli contract` → JSON Schema per route, also served at `GET /v1/contract`.
**Enforced by:** `tests/engines/test_protocol.py` (contract covers all eight) and `tests/engines/test_gateway_e2e.py` (routes behave as documented).

The Gateway is the only HTTP surface. Engines are separate processes speaking the same contract, so an engine can be started, stopped, replaced or written in another language (PAF §14-G).

```
Agent Layer ──HTTP+SSE──▶ Engine Gateway ──HTTP+SSE──▶ Engine process
                              │                         (coding / research / automation)
                              └── SQLite: tasks, events, artifacts
```

## 1. Engine Registration API

```http
POST /v1/engines
Content-Type: application/json

{
  "engine_id": "coding",
  "name": "Coding Engine",
  "version": "0.1.0",
  "capabilities": ["project_analysis", "planning", "code_editing", "build", "test"],
  "endpoint": "http://127.0.0.1:8901"
}
```

Idempotent: re-registering the same `engine_id` refreshes status, capabilities and `last_seen`. `endpoint` is required — an engine with nowhere to listen is a configuration error (`400`).

`GET /v1/engines` · `POST /v1/engines/{id}/heartbeat` · `DELETE /v1/engines/{id}`

## 2. Task Submission API

```http
POST /v1/tasks
{
  "engine_id": "coding",
  "objective": "review the HTTP API implementation",
  "task_id": "task-demo-1",
  "project": { "path": "C:/work/demo", "name": "demo", "vcs": "git", "branch": "main" },
  "knowledge": [{ "scope": "project", "key": "demo", "title": "demo", "summary": "…" }],
  "model": { "required_capabilities": ["coding", "tool_calling"], "min_context_tokens": 128000 },
  "permissions": "read_only",
  "options": { "require_approval": true }
}
→ 201 { "task_id": "task-demo-1", "state": "QUEUED", … }
```

`task_id` is client-supplied when idempotency matters. Submitting an id that already exists in a live state returns the existing task instead of starting a second run.

`permissions` is the **ceiling** (PAF §11): `read_only < plan < controlled_edit < build_and_test < full_development`. An engine cannot exceed it — the Coding Engine stops at the plan under `read_only`, and the Automation Engine refuses to run commands below `build_and_test`.

## 3. Task Status API

```http
GET /v1/tasks/{task_id} → 200 { "state": "COMPLETED", "revision": 7, "result": {…}, "error": null, … }
GET /v1/tasks?engine_id=coding&state=RUNNING&limit=50 → 200 [ … ]
```

States and legal edges live in `engines/protocol/states.py`. An illegal edge is a `409` with `code: "invalid_transition"`.

## 4. Task Control API

```http
POST /v1/tasks/{task_id}/control
{ "action": "pause" | "resume" | "cancel" | "retry" | "approve" | "reject" | "provide_input",
  "payload": { … }, "if_revision": 7 }
```

`if_revision` is optimistic concurrency; a stale value returns `409 task_not_controllable`. Pause/resume/cancel are honoured at the engine's next `checkpoint()`, so a long build suspends within one step, not after it finishes.

## 5. Event Stream API

```http
GET /v1/tasks/{task_id}/events
Last-Event-ID: 42
Accept: text/event-stream
```

```
id: 43
event: task.progress
data: {"event_id":"evt-…","task_id":"task-demo-1","sequence":43,"status":"RUNNING","data":{"message":"analysing project"}}
```

- `id` is the per-task monotonic sequence — pass it back as `Last-Event-ID` to resume exactly.
- Replay comes from the durable log, so a Gateway restart or a dropped connection loses nothing and duplicates nothing.
- Idle streams receive `: keep-alive` every 15 s.
- Event vocabulary: `task.created|queued|started|progress|plan.created|approval.required|approved|rejected|waiting_input|completed|failed|cancelled|interrupted`, `artifact.created|updated`, `engine.heartbeat|error`.

## 6. Artifact API

```http
GET /v1/tasks/{task_id}/artifacts          → [ { artifact_id, kind, media_type, title, size, sha256, … } ]
GET /v1/tasks/{task_id}/artifacts/{id}     → { …, "body": "<file contents>" }
```

Kinds: `task_plan`, `code_diff`, `modified_files`, `build_log`, `test_report`, `error_report`, `review_report`, `research_report`, `final_report`, `log`, `file`.

Bodies above 64 KiB are spilled to `<HERMES_HOME>/engines/artifacts/<task_id>/` and the row keeps only `path` + `sha256` + `size` — a 5 MB diff never travels the SSE stream.

## 7. Context API

```http
POST /v1/context/resolve
{ "task_id": "…", "objective": "…", "project": {…}, "knowledge": […], "model": {…}, "permissions": "plan" }
→ 200 <same shape>
```

Validates and echoes a context so a client can fail fast before spending a task id. Knowledge refs are *pointers*; hydration is the caller's job (PAF §6.1: never hand an engine the whole agent session).

## 8. Result API

```http
GET /v1/tasks/{task_id}/result
{ "task_id": "task-demo-1", "state": "COMPLETED", "summary": "plan ready …", "data": {…}, "error": null }
```

## Error shape

Every failure is `{ "code": <stable string>, "message": <human text>, "detail": {…}? }`.

| code | HTTP |
|---|---|
| `engine_not_found`, `task_not_found`, `artifact_not_found` | 404 |
| `invalid_request` | 400 |
| `permission_denied` | 403 |
| `invalid_transition`, `task_not_controllable` | 409 |
| `engine_error` | 500 |
| `engine_unavailable` | 503 |
| `engine_timeout` | 504 |
| `model_unavailable` | 400 |

## Running it

```bash
python -m engines.cli gateway --port 8765
python -m engines.cli engine coding --port 8766
```

## Engine-side requirements

An engine implements exactly one method:

```python
class Engine(Protocol):
    info: EngineInfo
    async def run(self, context: EngineContext, emit: Emitter, control: ControlHandle) -> EngineResult: ...
```

It must call `await control.checkpoint()` between units of work (that is where pause/cancel land) and report through `emit`. `engines.runtime.create_engine_app` supplies the HTTP+SSE adapter.
