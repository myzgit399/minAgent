"""Tests for tools.tool_migrate_agent_config (read-only config import preview)."""

import json

from tools.tool_migrate_agent_config import preview_importable_config


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_empty_home_and_project(tmp_path):
    out = preview_importable_config(home_dir=tmp_path / "home",
                                    project_dir=tmp_path / "proj")
    assert out["read_only"] is True
    assert out["summary"]["total"] == 0
    for key in ("permissions", "env", "mcp_servers", "hooks", "paths"):
        assert out[key] == []


def test_global_claude_settings_permissions_and_env(tmp_path):
    home = tmp_path / "home"
    _write(home / ".claude" / "settings.json", json.dumps({
        "permissions": {"allow": ["Bash(npm test:*)", "Read"], "deny": ["Bash(rm -rf:*)"]},
        "env": {"API_TOKEN": "supersecret", "EDITOR": "vim"},
    }))
    out = preview_importable_config(home_dir=home, project_dir=tmp_path / "proj")
    assert any(p["rule"] == "Bash(npm test:*)" and p["scope"] == "global"
               for p in out["permissions"])
    deny = next(p for p in out["permissions"] if p["action"] == "deny")
    assert deny["rule"] == "<redacted>"
    env = {e["key"]: e["value"] for e in out["env"]}
    assert env["EDITOR"] == "vim"
    assert env["API_TOKEN"] == "<redacted>", "secret env values must never be echoed"


def test_hooks_extracted(tmp_path):
    home = tmp_path / "home"
    _write(home / ".claude" / "settings.json", json.dumps({
        "hooks": {"PostToolUse": [{"hooks": [{"command": "echo hi"}]}]}
    }))
    out = preview_importable_config(home_dir=home, project_dir=tmp_path / "proj")
    assert any(h["event"] == "PostToolUse" and h["command"] == "echo hi"
               for h in out["hooks"])


def test_mcp_servers_from_claude_json_and_project_mcp_json(tmp_path):
    home, project = tmp_path / "home", tmp_path / "proj"
    _write(home / ".claude.json", json.dumps({
        "mcpServers": {"github": {"command": "npx", "args": ["-y", "gh"]}}
    }))
    _write(project / ".mcp.json", json.dumps({
        "mcpServers": {"local": {"url": "http://localhost:3000"}}
    }))
    out = preview_importable_config(home_dir=home, project_dir=project)
    by_name = {m["name"]: m for m in out["mcp_servers"]}
    assert by_name["github"]["scope"] == "global"
    assert by_name["github"]["transport"] == "stdio"
    assert by_name["local"]["scope"] == "project"
    assert by_name["local"]["transport"] == "sse"


def test_codex_config_toml_mcp_names_only(tmp_path):
    home = tmp_path / "home"
    _write(home / ".codex" / "config.toml",
           '[mcp_servers.hermes]\ncommand = "npx"\n'
           '[mcp_servers."other-server"]\nurl = "http://x"\n')
    out = preview_importable_config(home_dir=home, project_dir=tmp_path / "proj")
    names = {m["name"] for m in out["mcp_servers"]}
    assert names == {"hermes", "other-server"}
    assert all("command" not in m and "url" not in m for m in out["mcp_servers"])


def test_paths_deduped_across_global_and_project(tmp_path):
    home, project = tmp_path / "home", tmp_path / "proj"
    (home / ".claude" / "skills").mkdir(parents=True)
    (project / ".claude" / "rules").mkdir(parents=True)
    out = preview_importable_config(home_dir=home, project_dir=project)
    kinds = {(p["kind"], p["scope"]) for p in out["paths"]}
    assert ("skill", "global") in kinds
    assert ("rule", "project") in kinds


def test_same_dir_not_double_counted(tmp_path):
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    # project == home: the same skills dir appears in both scans, must appear once.
    out = preview_importable_config(home_dir=home, project_dir=home)
    skills = [p for p in out["paths"] if p["kind"] == "skill"]
    assert len(skills) == 1


def test_malformed_json_is_skipped(tmp_path):
    home = tmp_path / "home"
    _write(home / ".claude" / "settings.json", "{not json")
    _write(home / ".claude.json", "also broken")
    out = preview_importable_config(home_dir=home, project_dir=tmp_path / "proj")
    assert out["summary"]["total"] == 0


def test_read_only_no_files_written(tmp_path):
    home = tmp_path / "home"
    original = home / ".claude" / "settings.json"
    _write(original, json.dumps({"permissions": {"allow": ["Read"]}}))
    before = original.read_text(encoding="utf-8")
    out = preview_importable_config(home_dir=home, project_dir=tmp_path / "proj")
    assert out["read_only"] is True
    assert original.read_text(encoding="utf-8") == before
    assert not (tmp_path / "proj").exists() or list((tmp_path / "proj").iterdir()) == []
