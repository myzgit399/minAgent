"""Provider adapters for the Model Router (PAF §9 "API 适配").

The Router answers *which* model; an adapter answers *how to call it*.  Keeping
them apart is what lets a new provider arrive without touching selection, and
lets selection be tested without a network.

``StaticAdapter`` is not a stub for tests: it is the offline path an operator
gets when no provider credential is configured, and it makes the engine's
behaviour deterministic and reviewable.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Protocol, Sequence, runtime_checkable

import httpx
from pydantic import BaseModel, ConfigDict, Field

from model_router.router import ModelSelection, NoModelAvailable

logger = logging.getLogger(__name__)


class ChatMessage(BaseModel):
    """One turn of a chat completion."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(..., pattern="^(system|user|assistant|tool)$")
    content: str = ""


class CompletionRequest(BaseModel):
    """Provider-agnostic completion request."""

    model_config = ConfigDict(extra="forbid")

    messages: List[ChatMessage] = Field(default_factory=list)
    temperature: float = 0.0
    max_tokens: Optional[int] = None
    #: Free-form provider options (``tools``, ``response_format``, …).
    options: Dict[str, Any] = Field(default_factory=dict)


class CompletionResult(BaseModel):
    """Provider-agnostic completion result."""

    model_config = ConfigDict(extra="allow")

    text: str = ""
    model: str = ""
    finish_reason: str = ""
    usage: Dict[str, int] = Field(default_factory=dict)


@runtime_checkable
class ModelAdapter(Protocol):
    """How the Router's choice is actually invoked."""

    async def complete(
        self, selection: ModelSelection, request: CompletionRequest
    ) -> CompletionResult:
        """Run one completion for *selection*."""


class StaticAdapter:
    """Deterministic offline adapter — echoes a scripted reply per model.

    ``replies`` maps a model id to its canned answer; the default answer quotes
    the last user message so a test can assert the prompt reached the model.
    """

    def __init__(self, replies: Optional[Dict[str, str]] = None) -> None:
        self.replies = dict(replies or {})
        self.calls: List[tuple[str, CompletionRequest]] = []

    async def complete(
        self, selection: ModelSelection, request: CompletionRequest
    ) -> CompletionResult:
        self.calls.append((selection.model_id, request))
        if selection.model_id in self.replies:
            text = self.replies[selection.model_id]
        else:
            prompt = next(
                (message.content for message in reversed(request.messages) if message.role == "user"),
                "",
            )
            text = f"[{selection.model_id}] {prompt}".strip()
        return CompletionResult(text=text, model=selection.model_id, finish_reason="stop")


class OpenAICompatibleAdapter:
    """``POST {base_url}/chat/completions`` — the shape most providers speak.

    Credentials are resolved per call from ``key_env``/``key_cmd`` in
    ``config.yaml`` so a rotated key is picked up without a restart.  A missing
    credential is an error, never a silent empty completion.
    """

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        timeout: float = 120.0,
    ) -> None:
        self._api_key = api_key
        self._transport = transport
        self._timeout = timeout

    async def complete(
        self, selection: ModelSelection, request: CompletionRequest
    ) -> CompletionResult:
        base_url = (selection.base_url or "").rstrip("/")
        if not base_url:
            raise NoModelAvailable(
                f"model {selection.model_id} has no base_url; cannot call it",
                detail={"model": selection.model_id, "provider": selection.provider},
            )
        api_key = self._api_key or _resolve_key(selection.provider)
        if not api_key:
            raise NoModelAvailable(
                f"no credential for provider {selection.provider!r}",
                detail={"provider": selection.provider, "model": selection.model_id},
            )

        payload: Dict[str, Any] = {
            "model": selection.model_id,
            "messages": [message.model_dump() for message in request.messages],
            "temperature": request.temperature,
            **request.options,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens

        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._timeout, trust_env=False
        ) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {api_key}"},
            )
            response.raise_for_status()
            body = response.json()

        choices = body.get("choices") or []
        message = (choices[0] if choices else {}).get("message") or {}
        return CompletionResult(
            text=str(message.get("content") or ""),
            model=str(body.get("model") or selection.model_id),
            finish_reason=str((choices[0] if choices else {}).get("finish_reason") or ""),
            usage={key: int(value) for key, value in (body.get("usage") or {}).items() if isinstance(value, int)},
        )


def _resolve_key(provider: str) -> str:
    """Read a provider credential from ``config.yaml`` (``key_env``/``key_cmd``)."""
    try:
        from hermes_cli.config import load_config_readonly
        from hermes_cli.model_catalog_static_config import providers_section

        entry = providers_section().get(provider)
        if isinstance(entry, dict):
            explicit = str(entry.get("api_key") or "").strip()
            if explicit:
                return explicit
            key_env = str(entry.get("key_env") or "").strip()
            if key_env:
                import os

                value = os.environ.get(key_env, "").strip()
                if value:
                    return value
        del load_config_readonly  # imported for the side effect of a loaded profile
    except Exception:  # noqa: BLE001 - a missing key is reported by the caller
        logger.debug("could not resolve a credential for provider %s", provider)
    return ""


def first_available(adapters: Sequence[ModelAdapter]) -> Optional[ModelAdapter]:
    """The first adapter in *adapters*, or ``None`` when the list is empty."""
    return adapters[0] if adapters else None


__all__ = [
    "ChatMessage",
    "CompletionRequest",
    "CompletionResult",
    "ModelAdapter",
    "OpenAICompatibleAdapter",
    "StaticAdapter",
    "first_available",
]
