"""Model Router — pick a model for a requirement (PAF §9, §13 Phase 4).

Engines never name a model.  They state capabilities and limits; the Router
answers with one model plus *why*, from the same static catalog the pickers
use (``config.yaml`` ``providers.*.models`` + ``model_multipliers``).  No
provider is probed — that would make model selection depend on network
weather.

Ranking is deterministic and explainable, in this order:

1. ``prefer`` — an explicit client order wins outright.
2. Capability coverage — models providing every required capability first.
3. Context — models that fit ``min_context_tokens`` first.
4. Credit multiplier — cheapest first (an operator knob, not a guess).
5. Model id — stable tie-break so the same input always picks the same model.
"""

from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from engines.protocol.errors import ModelUnavailable
from engines.protocol.models import ModelRequirement
from model_router.capabilities import (
    ModelCapability,
    ModelProfile,
    profile_for,
    requirement_capabilities,
)

logger = logging.getLogger(__name__)


class NoModelAvailable(ModelUnavailable):
    """No configured model satisfies the requirement."""


class ModelSelection:
    """The Router's answer: one model and the reasoning behind it."""

    __slots__ = ("model_id", "provider", "base_url", "multiplier", "profile", "reasons")

    def __init__(
        self,
        *,
        model_id: str,
        provider: str,
        base_url: str,
        multiplier: Optional[float],
        profile: ModelProfile,
        reasons: Sequence[str],
    ) -> None:
        self.model_id = model_id
        self.provider = provider
        self.base_url = base_url
        self.multiplier = multiplier
        self.profile = profile
        self.reasons = list(reasons)

    def wire(self) -> dict:
        return {
            "model_id": self.model_id,
            "provider": self.provider,
            "base_url": self.base_url,
            "multiplier": self.multiplier,
            "capabilities": sorted(item.value for item in self.profile.capabilities),
            "context_tokens": self.profile.context_tokens,
            "reasons": list(self.reasons),
        }

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"ModelSelection({self.provider}:{self.model_id}, {self.multiplier})"


def _catalog_from_config() -> Tuple[Dict[str, str], Dict[str, float], Dict[str, dict], Dict[str, str]]:
    """``(models_by_provider, multipliers, capability_overrides, base_urls)`` from config.

    Reads the static catalog only — the same single source of truth as the
    pickers, so a model the user turned off in config.yaml is not selectable.
    """
    try:
        from hermes_cli.model_catalog_static_config import (
            providers_section,
            static_multipliers,
        )
    except Exception:  # noqa: BLE001 - the router must import without hermes_cli
        logger.debug("static model catalog unavailable; router sees an empty catalog")
        return {}, {}, {}, {}

    models: Dict[str, str] = {}
    base_urls: Dict[str, str] = {}
    providers = providers_section()
    for name, entry in providers.items():
        if not isinstance(entry, dict):
            continue
        declared = entry.get("models")
        ids: List[str] = []
        if isinstance(declared, dict):
            ids = [str(key) for key in declared if str(key).strip()]
        elif isinstance(declared, (list, tuple)):
            ids = [str(item).strip() for item in declared if str(item).strip()]
        if not ids:
            fallback = entry.get("default_model") or entry.get("model")
            if fallback:
                ids = [str(fallback).strip()]
        for model_id in ids:
            # First provider wins: a model listed twice resolves deterministically.
            models.setdefault(model_id, str(name))
            base_urls.setdefault(model_id, str(entry.get("api") or entry.get("base_url") or ""))

    overrides = _capability_overrides()
    return models, static_multipliers(), overrides, base_urls


def _capability_overrides() -> Dict[str, dict]:
    """``model_capabilities:`` section, read defensively (config may be absent)."""
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
    except Exception:  # noqa: BLE001
        return {}
    section = config.get("model_capabilities") if isinstance(config, dict) else None
    return section if isinstance(section, dict) else {}


class ModelRouter:
    """Deterministic, catalog-backed model selection."""

    def __init__(
        self,
        *,
        catalog: Optional[Dict[str, str]] = None,
        multipliers: Optional[Dict[str, float]] = None,
        overrides: Optional[Dict[str, dict]] = None,
        base_urls: Optional[Dict[str, str]] = None,
    ) -> None:
        if catalog is None:
            catalog, multipliers, overrides, base_urls = _catalog_from_config()
        self._catalog: Dict[str, str] = dict(catalog)
        self._multipliers: Dict[str, float] = dict(multipliers or {})
        self._overrides: Dict[str, dict] = dict(overrides or {})
        self._base_urls: Dict[str, str] = dict(base_urls or {})

    # -- introspection ---------------------------------------------------
    def catalog(self) -> List[str]:
        return sorted(self._catalog)

    def profile(self, model_id: str) -> ModelProfile:
        return profile_for(model_id, self._overrides)

    # -- selection -------------------------------------------------------
    def select(self, requirement: Optional[ModelRequirement] = None) -> ModelSelection:
        """Pick a model for *requirement*; raises :class:`NoModelAvailable`."""
        requirement = requirement or ModelRequirement()
        known = {item.value for item in ModelCapability}
        unknown = [name for name in requirement.required_capabilities if name not in known]
        if unknown:
            # An engine asking for a capability nobody defines is a contract
            # error, not an empty requirement: fail loudly.
            raise NoModelAvailable(
                f"unknown model capabilities: {sorted(unknown)}",
                detail={"unknown": sorted(unknown), "known": sorted(known)},
            )
        wanted = requirement_capabilities(requirement)
        candidates = list(self._catalog)

        if not candidates:
            raise NoModelAvailable(
                "the static model catalog is empty; run the Refresh-LLMs skill",
                detail={"required": sorted(item.value for item in wanted)},
            )

        preferred = [model for model in requirement.prefer if model in self._catalog]
        ordered = preferred + [model for model in candidates if model not in preferred]

        scored = [self._score(model, wanted, requirement.min_context_tokens) for model in ordered]
        # A preferred model wins even when it is not the cheapest or best equipped:
        # an explicit client order is a stronger signal than the heuristics.
        preferred_rank = {model: index for index, model in enumerate(preferred)}
        scored.sort(
            key=lambda item: (
                preferred_rank.get(item[0], len(preferred_rank)),
                0 if item[1] else 1,  # covers every requirement
                0 if item[2] else 1,  # fits the context floor
                self._multipliers.get(item[0], float("inf")),
                item[0],
            )
        )

        model_id, covers, fits, missing = scored[0]
        if wanted and not covers:
            raise NoModelAvailable(
                f"no configured model provides {sorted(item.value for item in wanted)}",
                detail={
                    "required": sorted(item.value for item in wanted),
                    "missing": sorted(item.value for item in missing),
                    "catalog": candidates,
                },
            )

        reasons = [f"required={sorted(item.value for item in wanted) or 'any'}"]
        if model_id in preferred_rank:
            reasons.append("explicitly preferred by the caller")
        if covers and wanted:
            reasons.append("provides every required capability")
        if requirement.min_context_tokens:
            reasons.append(
                f"context {self.profile(model_id).context_tokens} "
                f"{'>=' if fits else '<'} {requirement.min_context_tokens}"
            )
        multiplier = self._multipliers.get(model_id)
        if multiplier is not None:
            reasons.append(f"multiplier {multiplier:g}X")

        return ModelSelection(
            model_id=model_id,
            provider=self._catalog[model_id],
            base_url=self._base_urls.get(model_id, ""),
            multiplier=multiplier,
            profile=self.profile(model_id),
            reasons=reasons,
        )

    def _score(
        self, model_id: str, wanted: frozenset, min_context: int
    ) -> Tuple[str, bool, bool, frozenset]:
        profile = self.profile(model_id)
        missing = wanted - profile.capabilities
        covers = not missing
        fits = profile.context_tokens >= min_context
        return model_id, covers, fits, missing

    # -- compatibility ---------------------------------------------------
    def candidates_for(self, capability: ModelCapability) -> List[ModelSelection]:
        """Every model providing *capability*, cheapest first."""
        matches = [
            model_id
            for model_id in self._catalog
            if capability in self.profile(model_id).capabilities
        ]
        matches.sort(key=lambda model: (self._multipliers.get(model, float("inf")), model))
        return [self.select(ModelRequirement(required_capabilities=[capability.value], prefer=[model])) for model in matches]


def select_model(requirement: Optional[ModelRequirement] = None) -> ModelSelection:
    """Convenience wrapper over the default (config-backed) router."""
    return ModelRouter().select(requirement)


def describe_catalog(router: Optional[ModelRouter] = None) -> List[dict]:
    """``[{model, provider, capabilities, context, multiplier}]`` — a diagnostic view."""
    router = router or ModelRouter()
    rows = []
    for model_id in router.catalog():
        profile = router.profile(model_id)
        rows.append(
            {
                "model": model_id,
                "provider": router._catalog[model_id],
                "capabilities": sorted(item.value for item in profile.capabilities),
                "context": profile.context_tokens,
                "multiplier": router._multipliers.get(model_id),
            }
        )
    return rows


__all__ = [
    "ModelRouter",
    "ModelSelection",
    "NoModelAvailable",
    "describe_catalog",
    "select_model",
]
