---
name: Refresh-LLMs
description: "Refresh the static model catalog (model lists + credit multipliers) in config.yaml and sync it to Grok Build. Use when the user says Refresh-LLMs, asks to refresh model configs, update the LLM list, or sync model lists/multipliers between minAgent and grok build."
version: 1.0.0
author: minAgent
license: MIT
platforms: [windows, macos, linux]
metadata:
  hermes:
    tags: [models, catalog, multipliers, grok-build, config, refresh]
---

# Refresh-LLMs

Rebuilds the **static** model catalog that both **minAgent** and the embedded
**Grok Build** component read. The running apps never fetch model lists from a
supplier; they only read `config.yaml` (minAgent) and `~/.grok/config.toml`
(Grok Build). This skill is the single writer that refreshes those files.

## When to use

- The user says **Refresh-LLMs** or asks to refresh/update the model list.
- New models or changed pricing (倍率) need to appear in either picker.
- Model lists disagree between minAgent and the Grok Build xGrok tab.

## What it does

1. Probes each configured provider **once** for its current model ids, using
   the credentials already configured in minAgent (`key_cmd` / API keys).
2. Re-reads the latest credit multipliers from the local CodeBuddy / WPS 灵犀 /
   DashScope product sources.
3. Merges the result into `config.yaml` — **only** `providers.*.models`,
   `model_multipliers`, and `model_catalog.static_only: true`. All other config
   sections (and all explicit user overrides) are preserved.
4. Syncs the model list into `~/.grok/config.toml`, adds missing `[model.<id>]`
   stubs, and forces `[features] remote_fetch = false` so Grok Build also stays
   read-only for model discovery.
5. Prints a JSON report: which providers were probed, which lists changed, the
   multiplier/model counts, and the grok sync result.

A provider that times out or rejects the probe **keeps its previous static
list** — a transient outage never empties a picker. That also means a provider
whose credential is missing from the *current shell* keeps the list it already
had; export the key (`DEEPSEEK_API_KEY`, `GEMINI_KEY`, …) before running if you
expect it to update.

## How to run

From the repo root (`C:/Users/<user>/grok/minAgent`):

```bash
python -m hermes_cli.refresh_llms_cli
```

Optional flags:

- `--no-grok-sync` — only update `config.yaml`, leave `~/.grok/config.toml` untouched.

The command is safe to re-run (idempotent). Report the JSON result back to the
user: number of models, providers probed, and whether grok config was synced.

## Notes

- **Do not hand-edit `config.yaml`** outside this skill — it can corrupt the
  live gateway. This skill writes it atomically and preserves unrelated keys.
- No credentials are printed; only provider slugs and counts appear in the report.
- If `static_only` is `false` in config, the running app resumes live discovery;
  this skill still sets it back to `true` on refresh.

## Files

- `hermes_cli/model_catalog_refresh_static.py` — refresh engine.
- `hermes_cli/refresh_llms_cli.py` — CLI entry point.
- `hermes_cli/model_catalog_static_config.py` — the read-only runtime mirror.
