"""Read-only scored project search / analysis for the agent.

``tools/tool_fuzzy_files.py`` only calls ``project.index_files()`` and ranks
paths with a subsequence (nucleo-style) fuzzy scorer.  It cannot answer an
objective like "fix the broken ``add()`` implementation and prove the tests
pass", where the useful file is the one *defining the symbol*, not the one whose
path resembles the query — and a naive keyword hit on ``tests/`` is a false
positive.

``engines.CodingEngine.project`` already provides that.  ``analyse()`` builds a
bounded project context (manifest/dependency parsing, language stats, test
directories, instructions) and ``search()`` ranks files with a *scoring* model:
basename match (3) > symbol definition named in the objective (4) > directory
match (1) > body match (1), minus a penalty for test files when the objective
only *runs* tests.  This tool exposes those two pure functions in-process; it
never edits, shells out or spawns a process, and returns JSON.

Two actions:

* ``analyse`` — full project context for an objective, including its scored
  ``relevant_files``.
* ``search``  — just the scored, best-first relevant file list (with the same
  objective-derived keywords/symbols/test intent that ``analyse`` uses).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from tools.registry import registry

TOOLSET = "coding_native"
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100


def _resolve_project(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def _payload_error(exc: Exception) -> str:
    return json.dumps(
        {"success": False, "error": f"{type(exc).__name__}: {exc}"},
        ensure_ascii=False,
    )


def project_search_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    """Score project files against an objective via ``CodingEngine.project``."""
    try:
        from engines.CodingEngine.project import (
            MAX_SEARCH_HITS,
            _edits_tests,
            _keywords,
            _symbols,
            analyse,
            index_files,
            search,
        )

        project = _resolve_project(str(args.get("project_path") or ""))
        objective = str(args.get("objective") or "").strip()
        if not objective:
            return json.dumps({"success": False, "error": "objective is required"})

        action = str(args.get("action") or "analyse").strip().lower()
        limit = min(max(1, int(args.get("limit") or _DEFAULT_LIMIT)), _MAX_LIMIT)

        if action == "search":
            # Keyword/symbol/test-intent extraction is exactly what analyse()
            # feeds to search(); reuse it so the two actions stay consistent.
            files = index_files(project)
            keywords = list(args.get("keywords") or []) or _keywords(objective)
            symbols = list(args.get("symbols") or []) or _symbols(objective)
            edits_tests = bool(args.get("edits_tests", _edits_tests(objective)))
            hits = search(
                project,
                [str(k) for k in keywords],
                files,
                symbols=[str(s) for s in symbols],
                edits_tests=edits_tests,
                max_hits=min(limit, MAX_SEARCH_HITS),
            )
            return json.dumps({
                "success": True,
                "action": "search",
                "project": str(project),
                "objective": objective,
                "keywords": [str(k) for k in keywords],
                "symbols": [str(s) for s in symbols],
                "edits_tests": edits_tests,
                "scoring": {
                    "basename": 3,
                    "symbol_definition": 4,
                    "directory": 1,
                    "file_body": 1,
                    "test_file_penalty_when_only_running_tests": 6,
                },
                "files": hits,
            }, ensure_ascii=False)

        if action != "analyse":
            raise ValueError("action must be 'analyse' or 'search'")

        report = analyse(str(project), objective)
        payload = report.model_dump(mode="json")
        payload["relevant_files"] = payload.get("relevant_files", [])[:limit]
        payload.update({
            "success": True,
            "action": "analyse",
            "project": str(project),
            "objective": objective,
        })
        return json.dumps(payload, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return _payload_error(exc)


registry.register(
    name="project_search",
    toolset=TOOLSET,
    schema={
        "name": "project_search",
        "description": (
            "Read-only scored project analysis / file relevance. 'analyse' returns bounded "
            "project context (files, languages, manifests, dependencies, tests, instructions) "
            "plus relevant_files ranked by symbol/basename scoring; 'search' returns just the "
            "scored, best-first relevant files. Complements fuzzy_files (path matching)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path of the project directory.",
                },
                "objective": {
                    "type": "string",
                    "description": "Natural-language task objective used for scoring relevance.",
                },
                "action": {
                    "type": "string",
                    "enum": ["analyse", "search"],
                    "description": "analyse (default) for full context, search for ranked files only.",
                },
                "keywords": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Override objective-derived keywords (search only).",
                },
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Override objective-derived symbols (search only).",
                },
                "edits_tests": {
                    "type": "boolean",
                    "description": "Override test-intent detection (search only).",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum relevant files to return (default 20, max 100).",
                },
            },
            "required": ["project_path", "objective"],
        },
    },
    handler=project_search_tool,
    description="Scored project analysis and relevant-file search (read-only)",
    emoji="🎯",
    max_result_size_chars=60_000,
)

__all__ = ["TOOLSET", "project_search_tool"]
