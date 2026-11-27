"""Tests for the agent-facing grok-compat discovery tools."""

import json

import pytest

from tools.registry import registry


@pytest.fixture(autouse=True)
def _import_tools():
    import tools.tool_grok_compat  # noqa: F401 - registers the tools
    yield


def test_three_tools_registered():
    names = set(registry.get_all_tool_names())
    assert {"list_agent_defs", "preview_agent_config", "list_hook_specs"} <= names


@pytest.mark.parametrize("name", ["list_agent_defs", "preview_agent_config", "list_hook_specs"])
def test_schema_has_short_description_and_no_required(name):
    schema = registry.get_schema(name)
    assert schema is not None
    first = schema["description"].split(".")[0]
    assert len(first) <= 80, f"{name} description first sentence too long: {len(first)}"
    assert schema["parameters"].get("required", []) == []


def test_list_agent_defs_on_empty_project(tmp_path):
    out = registry.dispatch("list_agent_defs", {"project_path": str(tmp_path)})
    # discover_agents returns [] on an empty dir -> list_agents_json emits [] or {}
    assert isinstance(out, (str, list))
    if isinstance(out, str):
        json.loads(out)


def test_preview_agent_config_shape(tmp_path):
    out = registry.dispatch("preview_agent_config", {"project_path": str(tmp_path)})
    data = json.loads(out)
    assert data["permissions"] == []
    assert data["summary"]["total"] == 0
    assert data.get("read_only") is True


def test_list_hook_specs_shape(tmp_path):
    out = registry.dispatch("list_hook_specs", {"project_path": str(tmp_path)})
    data = json.loads(out)
    assert data["success"] is True
    assert isinstance(data["specs"], list)
    assert isinstance(data["discovered_files"], list)
    assert isinstance(data["errors"], list)


def test_no_shell_true_in_source():
    import pathlib

    src = pathlib.Path(__file__).parents[2] / "tools" / "tool_grok_compat.py"
    assert "shell=True" not in src.read_text(encoding="utf-8")
