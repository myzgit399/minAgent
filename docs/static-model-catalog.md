# Static model catalog (minAgent + Grok Build)

Both the minAgent model picker and the embedded Grok Build (xGrok tab) picker
now read the **same static model catalog**. Neither app fetches model lists from
a supplier at runtime — only the `Refresh-LLMs` skill writes the catalog.

## How it works

```
                   Refresh-LLMs skill (on demand, one-shot)
                   probes providers once + reads local multiplier sources
                                │
                                ▼
        ┌───────────────────────────────────────────────┐
        │  config.yaml  (single source of truth)        │
        │   model_catalog.static_only: true             │
        │   providers.<key>.models: [...]               │
        │   model_multipliers: {model: 0.6X}            │
        └───────────────────────────────────────────────┘
                    │ read-only               │ synced by skill
                    ▼                         ▼
        minAgent picker              ~/.grok/config.toml
        (models.py,                    [model.<id>] stubs
         model_multipliers.py,         [features] remote_fetch = false
         model_switch_providers.py)          │
                    │                        ▼
                    ▼              Grok Build native TUI
        xGrok tab picker (Electron)  — no /v1/models fetch
        grouping + multiplier badges
```

## Key files

| File | Role |
|---|---|
| `hermes_cli/model_catalog_static_config.py` | Read-only runtime mirror: `static_only()`, `configured_provider_models()`, `static_multipliers()` |
| `hermes_cli/model_catalog_refresh_static.py` | Refresh engine (the only writer) |
| `hermes_cli/refresh_llms_cli.py` | CLI: `python -m hermes_cli.refresh_llms_cli` |
| `skills/software-development/refresh-llms/SKILL.md` | The `Refresh-LLMs` skill |
| `apps/desktop/electron/xgrok-model-ipc.ts` | Exposes multiplier badges to the xGrok picker from config.yaml |
| `~/.grok/config.toml` | Grok Build static model list + `remote_fetch = false` |

## Behaviour

- **Default:** `model_catalog.static_only: true` (absent key also means true).
  All `/v1/models` fetches, SWR refresh threads and multiplier discovery are skipped.
- **Escape hatch:** set `model_catalog.static_only: false` to restore legacy live
  discovery for debugging. The running app then probes providers again. The
  `HERMES_MODEL_CATALOG_STATIC_ONLY=0|1` env var overrides the file (used by the
  test suite so existing live-discovery suites keep their semantics).
- **Refresh:** run the `Refresh-LLMs` skill. It live-probes each provider once,
  re-reads CodeBuddy/WPS/DashScope multipliers, writes them into config.yaml,
  and syncs grok's config.toml. A failed probe keeps the previous static list.
- **Probe window:** the refresh engine is the *only* code that may talk to a
  provider, and it does so inside `model_catalog_static_config.probe_window()`,
  which temporarily flips `static_only()` to `False`. Without it the probe
  would call back into the static readers and "discover" the very list it is
  about to write (that bug silently reduced DeepSeek's catalog to its
  `default_model`). The refresh also passes `force=True` to
  `refresh_configured_custom_providers` so the watcher's 1 h catalog cache never
  short-circuits a user-triggered refresh.

## Display

Both pickers show models grouped by provider with a sky-blue `0.6X`-style credit
multiplier badge. The xGrok picker reads the very same `model_multipliers` from
config.yaml as the minAgent composer, so labels never drift. Qualified keys
(`custom:codebuddy::glm-5.4`) collapse to the bare model id on **both** sides —
`rsplit`/`lastIndexOf`, never `split(…, 1)`, which would keep the provider half.
