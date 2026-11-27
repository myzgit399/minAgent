"""Named custom agent definitions from ``.grok/agents/*.md`` / ``.claude/agents/*.md``.

Gap this fills: minAgent's ``AGENTS.md`` chain is *generic project instructions*
merged into the system prompt (``agent/prompt_builder.py``), and ``delegate_task``
spawns generic subagents from a task description. Neither is a **named, reusable
agent definition** with its own frontmatter (name / description / tools / model /
prompt body) that can be listed in a Task-tool description and spawned by name —
which is what grok's ``xai-grok-agent/src/discovery.rs`` provides.

This is a low-cost discovery/loading helper, not a spawn runtime: it finds and
parses definitions with the same scope precedence as grok (project > user >
built-in, dedup by name) and reuses minAgent's existing ``parse_frontmatter``.
The main agent can wire the resulting list into ``delegate_task``; this module
does not modify shared files or spawn anything itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from agent.skill_utils import parse_frontmatter

# Scope priority: higher wins on a name collision (matches grok's discover()).
SCOPE_PRIORITY = {"project": 3, "user": 2, "bundled": 1}
AGENT_SUBDIRS = (".grok/agents", ".claude/agents")


@dataclass(frozen=True)
class AgentDef:
    """A parsed custom agent definition."""

    name: str
    description: str = ""
    prompt_body: str = ""
    tools: tuple[str, ...] = ()
    disallowed_tools: tuple[str, ...] = ()
    model: str = ""
    skills: tuple[str, ...] = ()
    scope: str = "project"
    source: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "prompt_body": self.prompt_body,
            "tools": list(self.tools),
            "disallowed_tools": list(self.disallowed_tools),
            "model": self.model,
            "skills": list(self.skills),
            "scope": self.scope,
            "source": self.source,
        }


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(str(v) for v in value)
    return (str(value),)


def parse_agent_file(path: Path, scope: str = "project") -> Optional[AgentDef]:
    """Parse one ``*.md`` agent file; return ``None`` if it has no ``name``.

    Frontmatter keys mirror grok's ``AgentDefinition``: ``name``, ``description``,
    ``tools``, ``disallowed_tools``, ``model``, ``skills``. The markdown body is
    the agent's custom prompt. Malformed YAML degrades gracefully via the shared
    ``parse_frontmatter`` helper.
    """
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    front, body = parse_frontmatter(content)
    if not isinstance(front, dict):
        return None
    name = str(front.get("name") or "").strip()
    if not name:
        return None  # not an agent definition — just a markdown file
    return AgentDef(
        name=name,
        description=str(front.get("description") or "").strip(),
        prompt_body=body.strip(),
        tools=_as_tuple(front.get("tools")),
        disallowed_tools=_as_tuple(front.get("disallowed_tools")),
        model=str(front.get("model") or "").strip(),
        skills=_as_tuple(front.get("skills")),
        scope=scope,
        source=str(path),
        extra=front,
    )


def _walk_project_dirs(cwd: Path, git_root: Optional[Path]) -> list[Path]:
    """Project agent dirs from git root down to cwd (deeper = higher priority)."""
    root = Path(git_root).resolve() if git_root else cwd.resolve()
    try:
        chain = [root]
        if cwd.resolve().is_relative_to(root):
            cur = root
            for part in cwd.resolve().relative_to(root).parts:
                cur = cur / part
                chain.append(cur)
        else:
            chain.append(cwd.resolve())
    except (OSError, ValueError):
        chain = [root, cwd]
    dirs: list[Path] = []
    for directory in reversed(chain):  # deepest first
        for sub in AGENT_SUBDIRS:
            dirs.append(directory / sub)
    return dirs


def discover_agents(
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
    git_root: Optional[Path] = None,
) -> list[AgentDef]:
    """Discover custom agent definitions in scope precedence order.

    Order: project ``.grok/agents`` / ``.claude/agents`` (deepest first), then
    user ``~/.grok/agents`` / ``~/.claude/agents``. A name is kept only once;
    the higher-priority scope wins. Returns JSON-serializable summaries via
    :meth:`AgentDef.to_dict` for callers.
    """
    cwd = Path(cwd or Path.cwd()).expanduser()
    home = Path(home or Path.home()).expanduser()

    sources: list[tuple[Path, str]] = [(d, "project") for d in _walk_project_dirs(cwd, git_root)]
    sources += [
        (home / ".grok" / "agents", "user"),
        (home / ".claude" / "agents", "user"),
    ]

    by_name: dict[str, AgentDef] = {}
    for directory, scope in sources:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            definition = parse_agent_file(path, scope)
            if definition is None:
                continue
            existing = by_name.get(definition.name)
            if existing is None or SCOPE_PRIORITY.get(scope, 0) > SCOPE_PRIORITY.get(existing.scope, 0):
                by_name[definition.name] = definition
    # Higher priority first, then alphabetical for a stable Task-tool listing.
    return sorted(
        by_name.values(),
        key=lambda d: (-SCOPE_PRIORITY.get(d.scope, 0), d.name),
    )


def find_agent(name: str, cwd: Optional[Path] = None, home: Optional[Path] = None) -> Optional[AgentDef]:
    """Look up a single agent by name using the same discovery precedence."""
    target = str(name).strip()
    for definition in discover_agents(cwd=cwd, home=home):
        if definition.name == target:
            return definition
    return None


def list_agents_json(cwd: Optional[Path] = None, home: Optional[Path] = None) -> str:
    """JSON summary suitable for a Task-tool 'available agent types' description."""
    import json
    return json.dumps([d.to_dict() for d in discover_agents(cwd=cwd, home=home)], ensure_ascii=False)


__all__ = [
    "SCOPE_PRIORITY", "AGENT_SUBDIRS", "AgentDef", "parse_agent_file",
    "discover_agents", "find_agent", "list_agents_json",
]
