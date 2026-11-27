"""Refresh-LLMs: rebuild the STATIC model catalog in config.yaml.

This is the *only* writer of the model list / multiplier sections that both
minAgent and the embedded Grok Build read at runtime.  It is deliberately not
called by the app: it runs on demand, invoked by the ``Refresh-LLMs`` skill.

What it does (in order):

1. Live-probe each configured provider exactly once to get its current model
   ids (via the existing cached-provider fetch path, forced).
2. Discover the latest per-model credit multipliers from the local product
   sources CodeBuddy / WPS 灵犀 / DashScope, plus any existing config values.
3. Deep-merge the result into ``config.yaml`` under ``providers.*.models``,
   ``model_multipliers`` and ``model_catalog.static_only``.  Nothing else in
   the config is touched.
4. Sync the very same model ids into grok build's ``~/.grok/config.toml`` so
   the two pickers show the same list, and keep ``remote_fetch = false``.

Every step is fail-soft: a provider that does not answer keeps its previous
static list, so a transient outage never empties a picker.  Returns a JSON-
serialisable report describing what changed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _hermes_config_path() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return get_hermes_home() / "config.yaml"
    except Exception:
        return Path.home() / ".hermes" / "config.yaml"


def _grok_config_path() -> Path:
    return Path.home() / ".grok" / "config.toml"


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_yaml(path: Path, config: dict[str, Any]) -> None:
    """Atomic, credential-safe YAML write that preserves unrelated sections."""
    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".refresh-tmp")
    tmp.write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False, width=120),
        encoding="utf-8",
    )
    tmp.replace(path)
    try:
        path.chmod(0o600)
    except Exception:
        pass


def _probe_model_lists() -> dict[str, list[str]]:
    """Live-fetch model ids for every configured provider (one-shot).

    Reuses :func:`refresh_configured_custom_providers` which already resolves
    ``key_cmd`` credentials, applies provider-native catalog quirks and writes
    through the normalised cache slug.  Returns ``{slug: [ids]}``; providers
    that fail are simply absent (their static list is kept).
    """
    try:
        from hermes_cli.model_catalog_refresh import refresh_configured_custom_providers
        from hermes_cli.model_catalog_static_config import probe_window

        # The probe path is `cached_provider_model_ids(force_refresh=True)`,
        # which in static mode answers from config.yaml — i.e. it would read
        # back the list we are about to write.  Open the probe window so this
        # one call really talks to the provider.
        with probe_window():
            return refresh_configured_custom_providers(force=True)
    except Exception as exc:
        logger.warning("Refresh-LLMs: provider probe failed: %s", exc)
        return {}


def _discover_multipliers() -> dict[str, float]:
    """Latest per-model multipliers from local product sources.

    These readers are read-only and fail-soft.  In static mode they are not
    used by the running app, so calling them HERE is the single allowed
    network/local-DB discovery pass.
    """
    from hermes_cli.model_multipliers import (
        _discover_codebuddy,
        _discover_dashscope,
        _discover_wps_lingxi,
    )

    merged: dict[str, float] = {}
    for discover in (_discover_codebuddy, _discover_wps_lingxi, _discover_dashscope):
        try:
            merged.update(discover() or {})
        except Exception as exc:
            logger.debug("Refresh-LLMs: multiplier source %s failed: %s", discover.__name__, exc)
    return merged


def _slug_matches_provider(slug: str, name: str) -> bool:
    """Match a normalised cache slug to a config ``providers:`` key."""
    s = slug.strip().lower()
    n = name.strip().lower()
    if s == n:
        return True
    # custom provider slugs are often "custom:<key>" or "<key>-<hash>".
    if s.startswith("custom:"):
        s = s.split(":", 1)[1]
    if n.startswith("custom:"):
        n = n.split(":", 1)[1]
    return bool(s) and (s == n or s.startswith(n) or n.startswith(s))


def _update_config_models(config: dict[str, Any], probed: dict[str, list[str]]) -> list[str]:
    """Set ``providers.<key>.models`` from the probed ids. Returns changed keys."""
    providers = config.get("providers")
    if not isinstance(providers, dict):
        return []
    changed: list[str] = []
    for name, entry in providers.items():
        if not isinstance(entry, dict):
            continue
        match = next((ids for slug, ids in probed.items() if _slug_matches_provider(slug, str(name))), None)
        if not match:
            continue  # keep the previous static list on a failed/absent probe
        old = entry.get("models")
        if old != match:
            entry["models"] = list(match)
            changed.append(str(name))
    return changed


def _sync_grok_config(model_ids: list[str]) -> dict[str, Any]:
    """Ensure grok build sees the same static list, with remote_fetch disabled.

    Only adds ``[model.<id>]`` stubs missing from ``~/.grok/config.toml`` and
    forces ``[features] remote_fetch = false``.  Existing per-model overrides
    (base_url, api_key, name, …) are never replaced.
    """
    try:
        import tomlkit

        path = _grok_config_path()
        if not path.exists():
            return {"ok": False, "reason": f"missing {path}"}
        doc = tomlkit.parse(path.read_text(encoding="utf-8"))
        models = doc.setdefault("model", tomlkit.table())
        added: list[str] = []
        for mid in model_ids:
            if mid not in models:
                table = tomlkit.table()
                table["model"] = mid
                table["name"] = mid
                models[mid] = table
                added.append(mid)
        features = doc.setdefault("features", tomlkit.table())
        features["remote_fetch"] = False
        tmp = path.with_name(path.name + ".refresh-tmp")
        tmp.write_text(tomlkit.dumps(doc), encoding="utf-8")
        tmp.replace(path)
        return {"ok": True, "added": added, "remote_fetch": False}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


def refresh_static_catalog(*, sync_grok: bool = True) -> dict[str, Any]:
    """Rebuild the static catalog. Returns a JSON-serialisable report."""
    config_path = _hermes_config_path()
    config = _read_yaml(config_path)
    if not config:
        return {"ok": False, "reason": f"cannot read {config_path}"}

    probed = _probe_model_lists()
    discovered = _discover_multipliers()

    # Merge multipliers: existing config wins (explicit user overrides), new
    # discoveries fill in gaps.
    multipliers = config.get("model_multipliers")
    merged_mult = dict(discovered)
    if isinstance(multipliers, dict):
        merged_mult.update({str(k): float(v) for k, v in multipliers.items() if _positive(v)})
    multipliers_changed = merged_mult != multipliers
    if merged_mult:
        config["model_multipliers"] = merged_mult

    # Enforce static-only: this is the mode the whole feature is built around.
    catalog = config.get("model_catalog")
    if not isinstance(catalog, dict):
        catalog = {}
    catalog["static_only"] = True
    config["model_catalog"] = catalog

    changed_providers = _update_config_models(config, probed)
    _write_yaml(config_path, config)

    all_ids: list[str] = []
    for entry in config.get("providers", {}).values():
        if isinstance(entry, dict) and isinstance(entry.get("models"), (list, tuple)):
            all_ids.extend(str(m) for m in entry["models"])
    all_ids = list(dict.fromkeys(all_ids))

    grok = _sync_grok_config(all_ids) if sync_grok else {"ok": False, "reason": "skipped"}

    return {
        "ok": True,
        "config": str(config_path),
        "probed_providers": sorted(probed),
        "changed_providers": changed_providers,
        "multiplier_count": len(merged_mult),
        "multipliers_changed": multipliers_changed,
        "model_count": len(all_ids),
        "static_only": True,
        "grok_sync": grok,
    }


def _positive(value: Any) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False
