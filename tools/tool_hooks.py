"""Claude-compatible hook file discovery → minAgent's native shell-hook executor.

What is *not* reimplemented: the blocking hook executor itself. ``agent/shell_hooks.py``
already runs hook scripts synchronously (``_spawn``: ``shell=False``, timeout with
process-tree kill, exit-code-2 blocking, fail-closed, Claude ``decision``/``reason``
stdout dialect) and ``invoke_hook`` dispatches ``pre_tool_call`` / ``post_tool_call`` /
``pre_llm_call``. That is the grok ``PreToolUse`` / ``PostToolUse`` /
``UserPromptSubmit`` semantics under different names.

What *is* missing (the real gap this module fills): minAgent only reads its own
``hooks:`` config block. It never discovers the Claude/grok on-disk hook files that
grok's ``xai-grok-hooks/src/discovery.rs`` reads:

* ``~/.claude/settings.json`` and ``settings.local.json``
* project ``.claude/settings.json`` (from cwd up to the git root)
* ``~/.grok/hooks/*.json`` and project ``.grok/hooks/*.json``

This module parses those files' ``hooks`` object into native ``ShellHookSpec``
objects and registers them through the normal allowlist-gated path. Nothing is
executed at import time, and no config files are written.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterable, Optional

from agent.shell_hooks import ShellHookSpec, _parse_single_entry, register_from_config

logger = logging.getLogger(__name__)

# grok's canonical event key -> minAgent's native blocking-capable event name.
# Only these three are migrated: the other events have no minAgent consumer.
EVENT_MAP = {
    "PreToolUse": "pre_tool_call",
    "PostToolUse": "post_tool_call",
    "UserPromptSubmit": "pre_llm_call",
}


def parse_claude_hook_file(
    content: str, source: Optional[Path] = None
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Parse the ``hooks`` object of a Claude/grok hook JSON file.

    Accepts both the Claude shape (``{"hooks": {"PreToolUse": [{"hooks": [...]}]}}``)
    and grok's direct shape (``{"PreToolUse": [...]}``, as in ``.grok/hooks/*.json``).
    Returns ``(hooks_by_native_event, errors)``; malformed entries are skipped with
    an error string rather than raising. Unknown events are ignored (lenient, as
    grok's ``parse_hook_file`` is).
    """
    errors: list[str] = []
    try:
        data = json.loads(content)
    except (TypeError, ValueError) as exc:
        return {}, [f"{source or '<content>'}: invalid JSON: {exc}"]
    if not isinstance(data, dict):
        return {}, [f"{source or '<content>'}: expected a JSON object"]

    raw_hooks = data.get("hooks", data)
    if not isinstance(raw_hooks, dict):
        return {}, [f"{source or '<content>'}: 'hooks' must be an object"]

    out: dict[str, list[dict[str, Any]]] = {native: [] for native in EVENT_MAP.values()}
    for key, native in EVENT_MAP.items():
        entries = raw_hooks.get(key)
        if entries is None:
            continue
        if not isinstance(entries, list):
            errors.append(f"{source or '<content>'}: hooks.{key} must be a list")
            continue
        for group in entries:
            # Claude nests handler dicts under group["hooks"]; grok may put them
            # directly in the event array. Support both.
            handlers = group.get("hooks", [group]) if isinstance(group, dict) else []
            if not isinstance(handlers, list):
                errors.append(f"{source or '<content>'}: hooks.{key} group has non-list 'hooks'")
                continue
            for handler in handlers:
                if not isinstance(handler, dict):
                    errors.append(f"{source or '<content>'}: hooks.{key} handler is not an object")
                    continue
                if handler.get("type", "command") != "command":
                    continue  # only command hooks map onto shell hooks
                item = dict(handler)
                # Claude puts `matcher` on the matcher group, not the handler;
                # grok's direct shape may put it on the handler. Normalize both.
                if "matcher" not in item and isinstance(group, dict) and "matcher" in group:
                    item["matcher"] = group["matcher"]
                out[native].append(item)
    return out, errors


def discover_hook_files(
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
    git_root: Optional[Path] = None,
) -> list[Path]:
    """Return candidate hook files in discovery order (missing files included).

    Order mirrors grok: user-level (``~/.claude/settings*.json``,
    ``~/.grok/hooks/*.json``) first, then project-level from the git root down to
    cwd. Callers deduplicate by resolved path.
    """
    cwd = Path(cwd or Path.cwd()).expanduser()
    home = Path(home or Path.home()).expanduser()
    root = Path(git_root) if git_root else cwd

    candidates: list[Path] = [
        home / ".claude" / "settings.json",
        home / ".claude" / "settings.local.json",
    ]
    for hooks_dir in (home / ".grok" / "hooks", root / ".grok" / "hooks", cwd / ".grok" / "hooks"):
        if hooks_dir.is_dir():
            candidates.extend(sorted(hooks_dir.glob("*.json")))

    # Walk from the git root down to cwd so deeper settings override shallower ones.
    try:
        chain = list(root.resolve().parents) + [root.resolve()]
        cwd_resolved = cwd.resolve()
        if cwd_resolved != root.resolve() and cwd_resolved.is_relative_to(root.resolve()):
            parts = cwd_resolved.relative_to(root.resolve()).parts
            cur = root.resolve()
            chain = [cur]
            for part in parts:
                cur = cur / part
                chain.append(cur)
    except (OSError, ValueError):
        chain = [root, cwd]
    for directory in chain:
        candidates.append(directory / ".claude" / "settings.json")
        candidates.append(directory / ".claude" / "settings.local.json")

    seen: set[str] = set()
    unique: list[Path] = []
    for path in candidates:
        key = str(path.resolve())
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def load_hook_specs(
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
    git_root: Optional[Path] = None,
) -> tuple[list[ShellHookSpec], list[str]]:
    """Discover hook files and translate their handlers into native specs.

    Deduplicates by ``(event, matcher, command)`` — a later file's identical
    handler overrides an earlier one, matching grok's name-based dedup intent.
    Specs are only *parsed* here; registration (with consent) is separate.
    """
    by_file, errors = {}, []
    for path in discover_hook_files(cwd, home, git_root):
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append(f"{path}: cannot read: {exc}")
            continue
        hooks, file_errors = parse_claude_hook_file(content, path)
        errors.extend(file_errors)
        by_file[path] = hooks

    specs: list[ShellHookSpec] = []
    seen: set[tuple[str, Optional[str], str]] = set()
    for path, hooks in by_file.items():
        for event, handlers in hooks.items():
            for handler in handlers:
                spec = _parse_single_entry(event, 0, handler)
                if spec is None:
                    errors.append(f"{path}: malformed {event} handler: {handler}")
                    continue
                key = (spec.event, spec.matcher, spec.command)
                if key in seen:
                    continue
                seen.add(key)
                # The native parser zeroes fail_closed on non-blocking-capable
                # events (pre_llm_call). UserPromptSubmit is a blocking gate in
                # grok, so preserve the operator's failClosed intent here.
                if spec.event == "pre_llm_call" and handler.get("fail_closed", handler.get("failClosed", False)):
                    spec.fail_closed = True
                specs.append(spec)
    return specs, errors


def run_prompt_gate(
    specs: Iterable[ShellHookSpec],
    prompt: str,
    **kwargs: Any,
) -> Optional[str]:
    """Synchronously run UserPromptSubmit gates; return a block reason or ``None``.

    Reuses ``shell_hooks._spawn`` (the single subprocess site: ``shell=False``,
    timeout + process-tree kill) and its native stdout dialect parser. Adds only
    the fail-closed semantics the native executor reserves for ``pre_tool_call``:
    a ``fail_closed`` prompt gate blocks when the script errors, times out, exits
    non-zero without a directive, or emits unparseable stdout. A healthy script
    may explicitly allow (empty / no ``block`` directive) or block via
    ``{"decision": "block", "reason": ...}`` / exit code 2.
    """
    from agent import shell_hooks

    payload = shell_hooks._serialize_payload("pre_llm_call", {"prompt": prompt, **kwargs})
    for spec in specs:
        if spec.event != "pre_llm_call":
            continue
        result = shell_hooks._spawn(spec, payload)
        if result["error"] or result["timed_out"]:
            if spec.fail_closed:
                return f"hook {spec.command} failed closed: {result['error'] or f'timed out after {spec.timeout}s'}"
            continue
        parsed = shell_hooks._parse_response("pre_llm_call", (result["stdout"] or "").strip())
        if isinstance(parsed, dict) and parsed.get("action") == "block":
            return str(parsed.get("message") or "Blocked by UserPromptSubmit hook.")
        if result["returncode"] == 2:
            return (result["stderr"] or "").strip()[:400] or "Blocked by UserPromptSubmit hook."
        if spec.fail_closed and (
            result["returncode"] != 0 or (result["stdout"] and not shell_hooks._is_json_object(result["stdout"]))
        ):
            return f"hook {spec.command} failed closed: no valid directive (exit {result['returncode']})"
    return None


def register_discovered_hooks(
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
    *,
    accept_hooks: bool = False,
) -> tuple[list[ShellHookSpec], list[str]]:
    """Discover, translate, and register hooks through the native path.

    Registration obeys the existing shell-hook allowlist: a command that has not
    been approved is skipped unless ``accept_hooks`` (the same opt-in as
    ``--accept-hooks``). Returns ``(registered_specs, errors)``.
    """
    specs, errors = load_hook_specs(cwd=cwd, home=home)
    if not specs:
        return [], errors
    # Translate specs back into a `hooks:` config block so the existing,
    # consent-aware register_from_config path remains the single registration gate.
    cfg: dict[str, list[dict[str, Any]]] = {}
    for spec in specs:
        entry: dict[str, Any] = {"command": spec.command}
        if spec.matcher is not None:
            entry["matcher"] = spec.matcher
        entry["timeout"] = spec.timeout
        if spec.fail_closed:
            entry["fail_closed"] = True
        cfg.setdefault(spec.event, []).append(entry)
    registered = register_from_config({"hooks": cfg}, accept_hooks=accept_hooks)
    return registered, errors


__all__ = [
    "EVENT_MAP", "parse_claude_hook_file", "discover_hook_files", "load_hook_specs",
    "run_prompt_gate", "register_discovered_hooks",
]
