"""Model Router — decouple engines from models (PAF §9, §13 Phase 4).

Modules:
    capabilities — model → capability/context table plus config overrides
    router       — ``ModelRouter.select()``: deterministic, explainable choice
    adapters     — how the chosen model is invoked (static offline / OpenAI-compatible)
"""

from __future__ import annotations

from model_router.adapters import (
    ChatMessage,
    CompletionRequest,
    CompletionResult,
    ModelAdapter,
    OpenAICompatibleAdapter,
    StaticAdapter,
)
from model_router.capabilities import (
    ModelCapability,
    ModelProfile,
    describe,
    profile_for,
    requirement_capabilities,
)
from model_router.router import (
    ModelRouter,
    ModelSelection,
    NoModelAvailable,
    describe_catalog,
    select_model,
)

__all__ = [
    "ChatMessage",
    "CompletionRequest",
    "CompletionResult",
    "ModelAdapter",
    "ModelCapability",
    "ModelProfile",
    "ModelRouter",
    "ModelSelection",
    "NoModelAvailable",
    "OpenAICompatibleAdapter",
    "StaticAdapter",
    "describe",
    "describe_catalog",
    "profile_for",
    "requirement_capabilities",
    "select_model",
]
