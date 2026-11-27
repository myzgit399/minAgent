"""Tests for named custom-agent definition discovery (``.grok/agents/*.md``)."""

import json

from tools import tool_agent_defs as ta


REVIEWER = """---
name: reviewer
description: Reviews code for correctness
tools: [read_file, search_files]
disallowed_tools: [terminal]
model: gpt-5
skills: [code-review]
---
You are a strict reviewer. Focus on correctness.
"""


def test_parse_agent_file_extracts_frontmatter_and_body(tmp_path):
    p = tmp_path / "reviewer.md"
    p.write_text(REVIEWER, encoding="utf-8")
    d = ta.parse_agent_file(p)
    assert d and d.name == "reviewer" and d.description == "Reviews code for correctness"
    assert d.tools == ("read_file", "search_files")
    assert d.disallowed_tools == ("terminal",)
    assert d.model == "gpt-5" and d.skills == ("code-review",)
    assert d.prompt_body.startswith("You are a strict reviewer.")


def test_non_agent_markdown_is_ignored(tmp_path):
    p = tmp_path / "readme.md"
    p.write_text("# Just docs\nNo frontmatter here.", encoding="utf-8")
    assert ta.parse_agent_file(p) is None
    p.write_text("---\ndescription: no name\n---\nbody", encoding="utf-8")
    assert ta.parse_agent_file(p) is None


def test_discover_precedence_project_shadows_user(tmp_path):
    cwd = tmp_path / "project"
    (cwd / ".grok" / "agents").mkdir(parents=True)
    (cwd / ".grok" / "agents" / "reviewer.md").write_text(REVIEWER, encoding="utf-8")
    home = tmp_path / "home"
    (home / ".grok" / "agents").mkdir(parents=True)
    (home / ".grok" / "agents" / "reviewer.md").write_text(
        "---\nname: reviewer\ndescription: user-level reviewer\n---\nold", encoding="utf-8")
    (home / ".claude" / "agents").mkdir(parents=True)
    (home / ".claude" / "agents" / "drafter.md").write_text(
        "---\nname: drafter\ndescription: Drafts text\n---\ndraft", encoding="utf-8")

    found = ta.discover_agents(cwd=cwd, home=home, git_root=cwd)
    by_name = {d.name: d for d in found}
    assert set(by_name) == {"reviewer", "drafter"}
    assert by_name["reviewer"].scope == "project"  # project wins
    assert "Focus on correctness" in by_name["reviewer"].prompt_body


def test_find_agent_and_json_summary(tmp_path):
    cwd = tmp_path / "project"
    (cwd / ".claude" / "agents").mkdir(parents=True)
    (cwd / ".claude" / "agents" / "reviewer.md").write_text(REVIEWER, encoding="utf-8")
    d = ta.find_agent("reviewer", cwd=cwd, home=tmp_path / "home")
    assert d and d.name == "reviewer"
    assert ta.find_agent("missing", cwd=cwd, home=tmp_path / "home") is None
    data = json.loads(ta.list_agents_json(cwd=cwd, home=tmp_path / "home"))
    assert data[0]["name"] == "reviewer" and "prompt_body" in data[0]


def test_agients_md_is_not_an_agent_definition(tmp_path):
    """Guard: AGENTS.md is generic instructions, not a named definition."""
    p = tmp_path / "AGENTS.md"
    p.write_text("# Project conventions\nAlways use tabs.", encoding="utf-8")
    assert ta.parse_agent_file(p) is None


def test_malformed_yaml_falls_back_gracefully(tmp_path):
    p = tmp_path / "odd.md"
    p.write_text("---\nname: odd\ndescription: [unclosed\n---\nbody text", encoding="utf-8")
    # parse_frontmatter degrades to key:value line splitting on bad YAML.
    d = ta.parse_agent_file(p)
    assert d and d.name == "odd"
