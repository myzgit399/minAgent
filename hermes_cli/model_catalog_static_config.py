"""Static model catalog — the single source of truth for both model pickers.

minAgent and its embedded Grok Build component must agree on *which* models
exist and *what* each model's credit multiplier (倍率) is.  Both now read that
information from one place: ``config.yaml``.

Schema (all keys optional)::

    model_catalog:
      static_only: true          # runtime never probes a provider for its catalog
    providers:
      deepseek:
        models: [deepseek-flash, deepseek-chat]
        default_model: deepseek-flash
    model_multipliers:
      deepseek-flash: 0.6
      custom:codebuddy::hy4flash-free: 0.29

``static_only`` is the switch that makes every picker read-only with respect to
provider catalogs.  When true (the default — the app is explicitly offline with
respect to model *discovery*), all ``/v1/models`` fetches, SWR refresh threads
and multiplier discovery are skipped.  The only code allowed to write model
lists is the ``Refresh-LLMs`` skill, which runs on demand.

This module deliberately has no side effects and never raises: every picker
path calls it defensively.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Config access
# ---------------------------------------------------------------------------


def _config_path() -> Optional[Path]:
    try:
        from hermes_constants import get_hermes_home

        return get_hermes_home() / "config.yaml"
    except Exception:
        return None


def _raw_config() -> dict[str, Any]:
    """Raw (un-normalised) config.yaml as a dict, or ``{}`` on any error."""
    path = _config_path()
    if path is None:
        return {}
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


#: Set while the Refresh-LLMs engine probes providers.  Without it the probe
#: would call back into the static-config readers and "discover" the very list
#: it is about to write.
_PROBE_WINDOW = False


class probe_window:
    """Context manager that lets one caller bypass static mode.

    Only :mod:`hermes_cli.model_catalog_refresh_static` uses this: it is the
    single writer of the catalog, so it is the only code allowed to talk to a
    provider.  Re-entrant and exception-safe.
    """

    def __enter__(self) -> None:
        global _PROBE_WINDOW
        self._previous = _PROBE_WINDOW
        _PROBE_WINDOW = True

    def __exit__(self, *_exc: object) -> None:
        global _PROBE_WINDOW
        _PROBE_WINDOW = self._previous


def static_only() -> bool:
    """Whether pickers must use config.yaml only (never fetch from providers).

    Defaults to ``True`` — the requested behaviour is that neither minAgent nor
    Grok Build actively discovers models.  Set ``model_catalog.static_only:
    false`` explicitly to restore live discovery.  Always ``False`` inside
    :class:`probe_window`.
    """
    if _PROBE_WINDOW:
        return False
    # Operational escape hatch: flip without editing config.yaml (tests,
    # debugging). An explicit value wins over the config file.
    override = os.environ.get("HERMES_MODEL_CATALOG_STATIC_ONLY")
    if override is not None and override.strip():
        return override.strip().lower() not in {"0", "false", "no", "off"}
    section = _raw_config().get("model_catalog")
    if not isinstance(section, dict):
        return True
    value = section.get("static_only", True)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {"0", "false", "no", "off"}


def providers_section() -> dict[str, Any]:
    """The raw ``providers:`` mapping from config.yaml."""
    raw = _raw_config().get("providers")
    return raw if isinstance(raw, dict) else {}


def configured_provider_models(provider: Optional[str]) -> list[str]:
    """The static ``models:`` allowlist for *provider*, or ``[]``.

    Accepts a bare config key, a ``custom:<key>`` slug, or a provider display
    name.  A ``models`` mapping (per-model metadata) contributes its keys.  A
    ``default_model``/``model`` is used only when no explicit list exists, so
    the picker shows the one model the user actually configured rather than an
    empty group.
    """
    if not provider:
        return []
    name = str(provider).strip()
    if name.startswith("custom:"):
        name = name.split(":", 1)[1]
    providers = providers_section()

    entry = providers.get(name)
    if not isinstance(entry, dict):
        # Fall back to a case-insensitive key / a ``name:`` match.
        lowered = name.lower()
        for key, value in providers.items():
            if not isinstance(value, dict):
                continue
            if str(key).lower() == lowered or str(value.get("name") or "").strip().lower() == lowered:
                entry = value
                break
    if not isinstance(entry, dict):
        return []

    models = entry.get("models")
    ids: list[str] = []
    if isinstance(models, dict):
        ids = [str(k) for k in models if str(k).strip()]
    elif isinstance(models, (list, tuple)):
        ids = [str(m).strip() for m in models if isinstance(m, (str, int)) and str(m).strip()]
    if not ids:
        fallback = entry.get("default_model") or entry.get("model") or ""
        if fallback:
            ids = [str(fallback).strip()]

    # Stable order, de-duplicated.
    return list(dict.fromkeys(ids))


def all_configured_models() -> list[str]:
    """Every model id listed under any ``providers:`` entry, in config order."""
    out: list[str] = []
    for name in providers_section():
        out.extend(configured_provider_models(str(name)))
    return list(dict.fromkeys(out))


def static_multipliers() -> dict[str, float]:
    """``model_multipliers:`` from config.yaml, normalised to positive floats."""
    section = _raw_config().get("model_multipliers")
    if not isinstance(section, dict):
        return {}
    out: dict[str, float] = {}
    for key, value in section.items():
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            out[str(key)] = number
    return out


def static_multiplier_labels() -> dict[str, str]:
    """``{model: "0.6X"}`` for the static config multipliers."""
    try:
        from hermes_cli.model_multipliers import format_multiplier
    except Exception:
        return {k: f"{v}X" for k, v in static_multipliers().items()}
    return {k: format_multiplier(v) for k, v in static_multipliers().items()}


def multiplier_labels_by_bare_id() -> dict[str, str]:
    """Bare model id → label, with ``custom:<provider>::<model>`` keys collapsed.

    Both the main minAgent picker and the Grok Build picker ultimately label a
    bare id, so this is the shape both surfaces consume.
    """
    labels = static_multiplier_labels()
    out: dict[str, str] = {}
    # First the unqualified keys, then the qualified ones (more specific wins).
    # ``rsplit`` matters: ``custom:codebuddy::glm-5.4`` must collapse to
    # ``glm-5.4``, not to its provider half.
    for key, label in labels.items():
        if "::" not in key and ":" not in key:
            out[key] = label
    for key, label in labels.items():
        if "::" in key:
            out[key.rsplit("::", 1)[-1]] = label
        elif ":" in key:
            out[key.rsplit(":", 1)[-1]] = label
    return out
