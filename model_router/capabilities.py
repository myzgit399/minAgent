"""Model capability declarations (PAF §9).

An Engine states *what it needs* (``required_capabilities``); the Router answers
*which model provides it*.  For that to be possible without hardcoding a model
name into an engine, capability must be data.

Two sources, most specific first:

1. ``model_capabilities:`` in ``config.yaml`` — an explicit operator override.
2. :data:`PATTERNS` — a substring table so a brand-new model id still resolves
   to a sane capability set instead of "unknown".

No network access, no provider probing: this is the same static-catalog
principle the pickers use (``docs/static-model-catalog.md``).
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

from engines.protocol.models import ModelRequirement


class ModelCapability(str, Enum):
    """What a model can be asked to do (PAF §9's example list, extended)."""

    CODING = "coding"
    REASONING = "reasoning"
    LONG_CONTEXT = "long_context"
    TOOL_CALLING = "tool_calling"
    VISION = "vision"
    FAST = "fast"
    GENERAL = "general"


#: ``(substring, capabilities, context_tokens)``.  First match wins, so order
#: matters: put the specific families before the generic ones.
PATTERNS: Tuple[Tuple[str, FrozenSet[ModelCapability], int], ...] = (
    (
        "claude",
        frozenset(
            {
                ModelCapability.CODING,
                ModelCapability.REASONING,
                ModelCapability.LONG_CONTEXT,
                ModelCapability.TOOL_CALLING,
                ModelCapability.VISION,
            }
        ),
        200_000,
    ),
    (
        "gpt-5",
        frozenset(
            {
                ModelCapability.CODING,
                ModelCapability.REASONING,
                ModelCapability.LONG_CONTEXT,
                ModelCapability.TOOL_CALLING,
            }
        ),
        200_000,
    ),
    (
        "gemini",
        frozenset(
            {
                ModelCapability.LONG_CONTEXT,
                ModelCapability.VISION,
                ModelCapability.TOOL_CALLING,
            }
        ),
        1_000_000,
    ),
    (
        "kimi",
        frozenset({ModelCapability.CODING, ModelCapability.LONG_CONTEXT, ModelCapability.TOOL_CALLING}),
        200_000,
    ),
    (
        "glm",
        frozenset({ModelCapability.CODING, ModelCapability.TOOL_CALLING}),
        128_000,
    ),
    (
        "qwen",
        frozenset(
            {ModelCapability.GENERAL, ModelCapability.TOOL_CALLING, ModelCapability.LONG_CONTEXT}
        ),
        128_000,
    ),
    (
        "deepseek-reason",
        frozenset({ModelCapability.REASONING, ModelCapability.CODING}),
        64_000,
    ),
    (
        "deepseek",
        frozenset({ModelCapability.CODING, ModelCapability.TOOL_CALLING}),
        64_000,
    ),
    (
        "flash",
        frozenset({ModelCapability.FAST, ModelCapability.TOOL_CALLING}),
        32_000,
    ),
)

#: Applied when no pattern matches.
FALLBACK_CAPABILITIES: FrozenSet[ModelCapability] = frozenset({ModelCapability.GENERAL})
FALLBACK_CONTEXT = 32_000


class ModelProfile:
    """Capabilities and limits for one model id."""

    __slots__ = ("model_id", "capabilities", "context_tokens")

    def __init__(
        self, model_id: str, capabilities: Iterable[ModelCapability], context_tokens: int
    ) -> None:
        self.model_id = model_id
        self.capabilities = frozenset(capabilities)
        self.context_tokens = context_tokens

    def supports(self, capability: ModelCapability) -> bool:
        return capability in self.capabilities

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        names = ",".join(sorted(item.value for item in self.capabilities))
        return f"ModelProfile({self.model_id!r}, [{names}], {self.context_tokens})"


def _coerce_capabilities(raw: Any) -> FrozenSet[ModelCapability]:
    """Config values may be strings or ``ModelCapability`` members; unknown names are ignored."""
    if isinstance(raw, str):
        raw = [raw]
    found = set()
    for item in raw or ():
        try:
            found.add(ModelCapability(str(item)))
        except ValueError:
            continue
    return frozenset(found)


def profile_for(model_id: str, overrides: Optional[Dict[str, Any]] = None) -> ModelProfile:
    """Capability profile for *model_id*.

    ``overrides`` is the ``model_capabilities:`` config section; an entry may
    set ``capabilities`` and/or ``context_tokens``.  An override that names only
    one of them inherits the pattern value for the other.
    """
    lowered = str(model_id).lower()
    capabilities: FrozenSet[ModelCapability] = FALLBACK_CAPABILITIES
    context = FALLBACK_CONTEXT
    for needle, pattern_capabilities, pattern_context in PATTERNS:
        if needle in lowered:
            capabilities = pattern_capabilities
            context = pattern_context
            break

    override = (overrides or {}).get(model_id) or (overrides or {}).get(lowered)
    if isinstance(override, dict):
        declared = _coerce_capabilities(override.get("capabilities"))
        if declared:
            capabilities = declared
        try:
            context = int(override.get("context_tokens", context))
        except (TypeError, ValueError):
            pass
    return ModelProfile(model_id, capabilities, context)


def requirement_capabilities(requirement: ModelRequirement) -> FrozenSet[ModelCapability]:
    """Parse an engine's requirement; unknown names are dropped, not fatal."""
    return _coerce_capabilities(requirement.required_capabilities)


def describe(requirement: ModelRequirement) -> List[str]:
    """Human-readable requirement, for a plan or a log line."""
    capabilities = sorted(item.value for item in requirement_capabilities(requirement))
    parts = [f"capabilities={capabilities}"]
    if requirement.min_context_tokens:
        parts.append(f"min_context_tokens={requirement.min_context_tokens}")
    if requirement.prefer:
        parts.append(f"prefer={requirement.prefer}")
    return parts


__all__ = [
    "FALLBACK_CAPABILITIES",
    "FALLBACK_CONTEXT",
    "ModelCapability",
    "ModelProfile",
    "PATTERNS",
    "describe",
    "profile_for",
    "requirement_capabilities",
]
