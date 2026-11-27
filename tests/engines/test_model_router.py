"""Model Router behaviour (PAF §9, §13 Phase 4).

Selection must be deterministic, explainable and provider-independent: the same
requirement always yields the same model, an explicitly preferred model wins,
and an unsatisfiable requirement fails loudly instead of silently degrading.
"""

from __future__ import annotations

import httpx
import pytest

from engines.protocol.models import ModelRequirement
from model_router import (
    ChatMessage,
    CompletionRequest,
    ModelCapability,
    ModelRouter,
    NoModelAvailable,
    OpenAICompatibleAdapter,
    StaticAdapter,
    describe,
    describe_catalog,
    profile_for,
)

CATALOG = {
    "deepseek-chat": "deepseek",
    "deepseek-flash": "deepseek",
    "glm-5.4": "codebuddy",
    "kimi-k3.1-pro": "codebuddy",
    "gemini-3.5-flash": "gemini",
}
MULTIPLIERS = {
    "deepseek-chat": 1.0,
    "deepseek-flash": 0.1,
    "glm-5.4": 0.69,
    "kimi-k3.1-pro": 1.1,
    "gemini-3.5-flash": 0.3,
}
BASE_URLS = {model: f"https://{provider}.example/v1" for model, provider in CATALOG.items()}


def router(**overrides) -> ModelRouter:
    return ModelRouter(
        catalog=dict(CATALOG),
        multipliers=dict(MULTIPLIERS),
        base_urls=dict(BASE_URLS),
        overrides=overrides.get("overrides"),
    )


def test_profile_patterns_resolve_families():
    assert ModelCapability.CODING in profile_for("deepseek-chat").capabilities
    assert ModelCapability.TOOL_CALLING in profile_for("deepseek-flash").capabilities
    # A "flash" id outside the gemini/deepseek families is the fast tier.
    assert ModelCapability.FAST in profile_for("acme-flash").capabilities
    assert ModelCapability.VISION in profile_for("gemini-3.5-flash").capabilities
    assert profile_for("gemini-3.5-flash").context_tokens == 1_000_000
    assert profile_for("totally-unknown-model").capabilities == {ModelCapability.GENERAL}


def test_profile_override_wins_over_pattern():
    profile = profile_for("glm-5.4", {"glm-5.4": {"capabilities": ["vision"], "context_tokens": 8_000}})
    assert profile.capabilities == {ModelCapability.VISION}
    assert profile.context_tokens == 8_000


def test_select_requires_every_capability():
    selection = router().select(
        ModelRequirement(required_capabilities=["coding", "long_context"])
    )
    # kimi is the only catalog model with both.
    assert selection.model_id == "kimi-k3.1-pro"
    assert any("required" in reason for reason in selection.reasons)


def test_select_prefers_cheapest_among_equals():
    selection = router().select(ModelRequirement(required_capabilities=["coding"]))
    # deepseek-flash is the only "coding" model under 0.5X.
    assert selection.model_id == "deepseek-flash"
    assert selection.multiplier == 0.1


def test_select_honours_an_explicit_preference():
    selection = router().select(
        ModelRequirement(required_capabilities=["coding"], prefer=["glm-5.4"])
    )
    assert selection.model_id == "glm-5.4"
    assert any("preferred" in reason for reason in selection.reasons)


def test_select_uses_multiplier_as_the_tie_break():
    selection = router().select(ModelRequirement())
    assert selection.model_id == "deepseek-flash"
    assert selection.multiplier == 0.1


def test_select_rejects_an_unknown_capability():
    """A capability nobody defines is a contract error, not an empty requirement."""
    with pytest.raises(NoModelAvailable) as excinfo:
        router().select(ModelRequirement(required_capabilities=["telepathy"]))
    payload = excinfo.value.to_dict()
    assert payload["code"] == "model_unavailable"
    assert payload["detail"]["unknown"] == ["telepathy"]


def test_select_reports_a_requirement_no_model_meets():
    # vision + coding: only claude/gpt-5 pattern models have both, and neither
    # is in this catalog.
    with pytest.raises(NoModelAvailable) as excinfo:
        router().select(ModelRequirement(required_capabilities=["coding", "vision"]))
    payload = excinfo.value.to_dict()
    assert payload["code"] == "model_unavailable"
    assert "vision" in payload["detail"]["missing"]


def test_empty_catalog_points_at_the_refresh_skill():
    with pytest.raises(NoModelAvailable) as excinfo:
        ModelRouter(catalog={}).select(ModelRequirement())
    assert "Refresh-LLMs" in str(excinfo.value)


def test_selection_wire_is_serialisable():
    selection = router().select(ModelRequirement(required_capabilities=["coding"]))
    payload = selection.wire()
    assert payload["model_id"] == "deepseek-flash"
    assert payload["provider"] == "deepseek"
    assert payload["base_url"].endswith("/v1")
    assert "coding" in payload["capabilities"]


def test_describe_and_catalog_view():
    requirement = ModelRequirement(required_capabilities=["coding"], min_context_tokens=1000, prefer=["x"])
    described = describe(requirement)
    assert any("coding" in part for part in described)

    rows = describe_catalog(router())
    assert {row["model"] for row in rows} == set(CATALOG)
    assert all("capabilities" in row for row in rows)


def test_default_router_reads_the_static_catalog(tmp_path, monkeypatch):
    """The default router reads ``config.yaml``, never a hardcoded model list."""
    (tmp_path / "config.yaml").write_text(
        """
providers:
  deepseek:
    api: https://api.deepseek.com/v1
    models:
      - deepseek-chat
model_multipliers:
  deepseek-chat: 1.0
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    router_from_config = ModelRouter()

    assert router_from_config.catalog() == ["deepseek-chat"]
    selection = router_from_config.select(ModelRequirement(required_capabilities=["coding"]))
    assert selection.model_id == "deepseek-chat"
    assert selection.base_url == "https://api.deepseek.com/v1"
    assert selection.multiplier == 1.0


@pytest.mark.anyio
async def test_static_adapter_echoes_and_records_calls():
    adapter = StaticAdapter(replies={"deepseek-chat": "pong"})
    selection = router().select(ModelRequirement(prefer=["deepseek-chat"]))

    result = await adapter.complete(
        selection, CompletionRequest(messages=[ChatMessage(role="user", content="ping")])
    )

    assert result.text == "pong"
    assert result.model == "deepseek-chat"
    assert adapter.calls[0][0] == "deepseek-chat"


@pytest.mark.anyio
async def test_openai_adapter_posts_chat_completions():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            },
        )

    adapter = OpenAICompatibleAdapter(
        api_key="sk-test", transport=httpx.MockTransport(handler)
    )
    selection = router().select(ModelRequirement(prefer=["deepseek-chat"]))

    result = await adapter.complete(
        selection, CompletionRequest(messages=[ChatMessage(role="user", content="hello")])
    )

    assert result.text == "hi"
    assert result.usage == {"prompt_tokens": 3, "completion_tokens": 1}
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url).endswith("/chat/completions")
    assert request.headers["authorization"] == "Bearer sk-test"


@pytest.mark.anyio
async def test_openai_adapter_requires_a_credential():
    selection = router().select(ModelRequirement(prefer=["deepseek-chat"]))
    adapter = OpenAICompatibleAdapter(api_key="")

    with pytest.raises(NoModelAvailable) as excinfo:
        await adapter.complete(selection, CompletionRequest())
    assert "credential" in str(excinfo.value)
