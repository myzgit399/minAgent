"""Static model catalog contract (minAgent side).

Both the minAgent pickers and the embedded Grok Build picker read the same
``config.yaml`` catalog.  These tests pin the read-only mirror
(``model_catalog_static_config``) and the single-writer refresh engine's
behaviour, including the probe window that keeps the refresh from reading back
the list it is about to write.
"""

from __future__ import annotations

import textwrap

import pytest

from hermes_cli import model_catalog_static_config as static_config

CONFIG = textwrap.dedent(
    """
    model_catalog:
      static_only: true
    providers:
      deepseek:
        api: https://api.deepseek.com/v1
        default_model: deepseek-flash
        models:
          - deepseek-flash
          - deepseek-chat
      codebuddy:
        api: https://copilot.tencent.com/v2
        default_model: auto
        models:
          auto: {}
          glm-5.4: {}
    model_multipliers:
      deepseek-chat: 0.6
      "custom:codebuddy::glm-5.4": 0.69
    """
)


@pytest.fixture
def catalog_home(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(CONFIG, encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # The suite-wide autouse fixture opts into live discovery; this file is the
    # one place that exercises the shipped static default.
    monkeypatch.delenv("HERMES_MODEL_CATALOG_STATIC_ONLY", raising=False)
    return tmp_path


def _use_config(tmp_path, monkeypatch, text: str):
    (tmp_path / "config.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_MODEL_CATALOG_STATIC_ONLY", raising=False)


def test_static_only_defaults_to_true_when_section_absent(tmp_path, monkeypatch):
    _use_config(tmp_path, monkeypatch, "providers: {}\n")
    assert static_config.static_only() is True


def test_static_only_escape_hatch(tmp_path, monkeypatch):
    _use_config(tmp_path, monkeypatch, "model_catalog:\n  static_only: false\n")
    assert static_config.static_only() is False


def test_static_only_env_override_wins(tmp_path, monkeypatch):
    _use_config(tmp_path, monkeypatch, "model_catalog:\n  static_only: true\n")
    monkeypatch.setenv("HERMES_MODEL_CATALOG_STATIC_ONLY", "0")
    assert static_config.static_only() is False
    monkeypatch.setenv("HERMES_MODEL_CATALOG_STATIC_ONLY", "1")
    assert static_config.static_only() is True


def test_probe_window_temporarily_disables_static_only(catalog_home):
    assert static_config.static_only() is True
    with static_config.probe_window():
        assert static_config.static_only() is False
        with static_config.probe_window():
            assert static_config.static_only() is False
        assert static_config.static_only() is False
    assert static_config.static_only() is True


def test_probe_window_restores_after_exception(catalog_home):
    with pytest.raises(RuntimeError):
        with static_config.probe_window():
            raise RuntimeError("boom")
    assert static_config.static_only() is True


def test_configured_provider_models_reads_list_and_mapping(catalog_home):
    assert static_config.configured_provider_models("deepseek") == ["deepseek-flash", "deepseek-chat"]
    # A per-model mapping contributes its keys.
    assert static_config.configured_provider_models("codebuddy") == ["auto", "glm-5.4"]
    # ``custom:`` prefix and unknown providers.
    assert static_config.configured_provider_models("custom:deepseek") == ["deepseek-flash", "deepseek-chat"]
    assert static_config.configured_provider_models("nope") == []


def test_configured_provider_models_falls_back_to_default_model(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        "providers:\n  solo:\n    default_model: only-one\n", encoding="utf-8"
    )
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert static_config.configured_provider_models("solo") == ["only-one"]


def test_multiplier_labels_collapse_qualified_keys(catalog_home):
    labels = static_config.multiplier_labels_by_bare_id()
    assert labels["deepseek-chat"] == "0.6X"
    # ``custom:codebuddy::glm-5.4`` must collapse to the bare model id, not to
    # its provider half.
    assert labels["glm-5.4"] == "0.69X"
    assert "custom:codebuddy" not in labels


def test_broken_config_never_raises(tmp_path, monkeypatch):
    _use_config(tmp_path, monkeypatch, "\tnot: [valid\n")
    assert static_config.static_only() is True
    assert static_config.configured_provider_models("deepseek") == []
    assert static_config.static_multipliers() == {}
