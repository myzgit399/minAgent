"""Project context: structure, dependencies, tests and keyword search (PAF §7.1 A).

Pure standard library, read-only, and bounded: a 300k-file tree must not make
``analyse`` slow or memory-hungry, so every walk has a file budget and the
skip list is explicit.  No model is involved — this is what lets the Coding
Engine answer "what is this project" without spending tokens.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from engines.CodingEngine.models import (
    Analysis,
    DependencyGroup,
    FileInfo,
    language_of,
)

#: Directories that are never source: vendored code, build output, VCS metadata.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "target",
        "dist",
        "build",
        ".next",
        ".turbo",
        "coverage",
        ".idea",
        ".vscode",
    }
)

MANIFESTS = frozenset(
    {"pyproject.toml", "setup.py", "setup.cfg", "package.json", "Cargo.toml", "go.mod", "requirements.txt"}
)

TEST_DIR_NAMES = frozenset({"tests", "test", "__tests__", "spec", "specs"})

INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md")

#: Hard ceiling so a runaway tree cannot stall the engine.
MAX_FILES = 20_000
MAX_CONTENT_SCAN_BYTES = 512 * 1024
MAX_SEARCH_HITS = 40


def _git(root: Path, *args: str) -> Optional[str]:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _iter_files(root: Path) -> Iterable[Path]:
    """Every non-skipped file under *root*, breadth-first, capped by ``MAX_FILES``."""
    seen = 0
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
        except (OSError, PermissionError):
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in SKIP_DIRS and not entry.name.startswith("."):
                    stack.append(entry)
                continue
            seen += 1
            if seen > MAX_FILES:
                return
            yield entry


def _is_test_path(relative: str) -> bool:
    parts = Path(relative).parts
    return any(part in TEST_DIR_NAMES for part in parts[:-1]) or Path(relative).name.startswith("test_")


def index_files(root: Path) -> List[FileInfo]:
    """Index the project's files (path, language, size, lines)."""
    files: List[FileInfo] = []
    for path in _iter_files(root):
        relative = path.relative_to(root).as_posix()
        try:
            size = path.stat().st_size
        except OSError:
            continue
        lines = 0
        if size <= MAX_CONTENT_SCAN_BYTES:
            try:
                with path.open("rb") as handle:
                    lines = handle.read().count(b"\n")
            except OSError:
                lines = 0
        files.append(
            FileInfo(
                path=relative,
                language=language_of(relative),
                size=size,
                lines=lines,
                is_test=_is_test_path(relative),
            )
        )
    return files


def _parse_requirements(path: Path) -> List[str]:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line.strip() for line in raw if line.strip() and not line.strip().startswith("#")]


def _parse_pyproject(path: Path) -> DependencyGroup:
    """Top-level ``dependencies`` / ``optional-dependencies`` / ``scripts``.

    A TOML parse failure degrades to an empty group: a broken manifest is a
    finding for the *plan*, not a reason to abort analysis.
    """
    group = DependencyGroup(manifest=path.name, ecosystem="python")
    try:
        import tomllib

        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return group
    project = data.get("project") or {}
    group.dependencies = [str(item) for item in project.get("dependencies") or []]
    for name, items in (project.get("optional-dependencies") or {}).items():
        group.dev_dependencies.extend(f"{name}:{item}" for item in items)
    group.scripts = {str(k): str(v) for k, v in (project.get("scripts") or {}).items()}
    return group


def _parse_package_json(path: Path) -> DependencyGroup:
    group = DependencyGroup(manifest=path.name, ecosystem="node")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return group
    group.dependencies = list((data.get("dependencies") or {}).keys())
    group.dev_dependencies = list((data.get("devDependencies") or {}).keys())
    group.scripts = {str(k): str(v) for k, v in (data.get("scripts") or {}).items()}
    return group


def _parse_cargo(path: Path) -> DependencyGroup:
    group = DependencyGroup(manifest=path.name, ecosystem="rust")
    try:
        import tomllib

        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return group
    group.dependencies = list((data.get("dependencies") or {}).keys())
    group.dev_dependencies = list((data.get("dev-dependencies") or {}).keys())
    return group


_PARSERS = {
    "pyproject.toml": _parse_pyproject,
    "package.json": _parse_package_json,
    "Cargo.toml": _parse_cargo,
}


def dependencies(root: Path) -> List[DependencyGroup]:
    """Parse every manifest at the project root."""
    groups: List[DependencyGroup] = []
    for name in sorted(MANIFESTS):
        path = root / name
        if not path.is_file():
            continue
        parser = _PARSERS.get(name)
        if parser is not None:
            groups.append(parser(path))
        elif name == "requirements.txt":
            groups.append(
                DependencyGroup(manifest=name, ecosystem="python", dependencies=_parse_requirements(path))
            )
        else:
            groups.append(DependencyGroup(manifest=name, ecosystem="python"))
    return groups


#: Tokens that carry no locating signal (articles, filler, edit verbs).
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "into", "onto",
        "add", "fix", "make", "please", "check", "analyse", "analyze",
        "implement", "improve", "update", "should", "must", "need", "needs",
        "then", "when", "where", "which", "all", "any", "use", "using",
    }
)

#: ``name(`` in the objective — a symbol the caller names by call syntax.
_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\s*\(")

#: ``def name`` / ``class name`` in the objective — a symbol named by kind.
_DEFINITION_RE = re.compile(
    r"\b(?:def|class|func|fn|function|interface|struct|type)\s+([A-Za-z_][A-Za-z0-9_]{2,})"
)

#: ``add a test`` / ``write unit specs`` — the objective *edits* tests.
_EDIT_TEST_RE = re.compile(
    r"\b(?:add|write|create|update|extend|new)\s+(?:a\s+|an\s+|the\s+|some\s+)?"
    r"(?:unit\s+|integration\s+)?(?:test|tests|spec|specs)\b"
)

#: Call-like tokens that are language keywords, not project symbols.
_CALL_STOP = frozenset(
    {
        "if", "for", "while", "return", "print", "len", "str", "int", "list",
        "dict", "set", "range", "open", "super", "self", "cls", "not", "and",
        "or", "is", "in", "def", "class", "elif", "else", "try", "except",
    }
)

# Scoring: what a match is worth (see :func:`search`).
_SCORE_BASENAME = 3    # keyword is part of the file's own name
_SCORE_DIRECTORY = 1   # keyword only in a directory component
_SCORE_SYMBOL = 4      # the file defines or calls a symbol the objective named
_SCORE_CONTENT = 1     # keyword appears somewhere in the body
_PENALTY_TEST = 6      # test file while the objective only *runs* tests


def _keywords(objective: str) -> List[str]:
    """Identifier-ish tokens from the objective, longest first, deduped."""
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", objective)
    unique: dict[str, None] = {}
    for token in tokens:
        if token.lower() not in _STOPWORDS:
            unique.setdefault(token, None)
    return sorted(unique, key=len, reverse=True)[:12]


def _symbols(objective: str) -> List[str]:
    """Symbols the objective names — ``add()``, ``def add``, ``class Parser``.

    Keyword search alone cannot tell *which* file a name lives in: ``add`` is a
    stop word, and ``tests`` matches the ``tests/`` directory of every test
    file.  Naming a symbol explicitly is the caller pointing at a definition.
    """
    found: dict[str, None] = {}
    for pattern in (_CALL_RE, _DEFINITION_RE):
        for match in pattern.finditer(objective):
            name = match.group(1)
            # ``_STOPWORDS`` filters *keywords*; here the objective wrote
            # ``add(`` — the call syntax is the evidence, so a stop word like
            # "add" is exactly the symbol to locate.
            if name.lower() not in _CALL_STOP:
                found.setdefault(name, None)
    return list(found)


def _edits_tests(objective: str) -> bool:
    """True when the objective *changes* tests, not merely runs them."""
    return bool(_EDIT_TEST_RE.search(objective))


def _defines(text: str, symbol: str) -> bool:
    """True when *text* defines or calls *symbol* (word-boundary matched)."""
    escaped = re.escape(symbol)
    return bool(
        re.search(rf"\b(?:def|class|func|fn|function|interface|struct|type)\s+{escaped}\b", text)
        or re.search(rf"\b{escaped}\s*\(", text)
    )


def search(
    root: Path,
    keywords: Sequence[str],
    files: Sequence[FileInfo],
    *,
    symbols: Sequence[str] = (),
    edits_tests: bool = False,
    max_hits: int = MAX_SEARCH_HITS,
) -> List[str]:
    """Files relevant to the objective, best first.

    Scored rather than first-match, because the two ways a file can match pull
    in opposite directions: a keyword in the file *name* is strong evidence, a
    keyword in a *directory* is weak, and a test file is a false positive when
    the objective only asks that the tests pass.  Without the test penalty,
    "fix the broken add() implementation and prove the tests pass" resolves to
    ``tests/test_calc.py`` — the file that proves the fix, not the file with
    the bug.
    """
    if not keywords and not symbols:
        return []
    lowered = [keyword.lower() for keyword in keywords]
    wanted = [symbol.lower() for symbol in symbols]
    scored: List[tuple[int, str]] = []

    for info in files:
        path_lower = info.path.lower()
        name = Path(info.path).name.lower()
        score = 0

        if any(keyword in name for keyword in lowered):
            score += _SCORE_BASENAME
        elif any(keyword in path_lower for keyword in lowered):
            score += _SCORE_DIRECTORY

        if info.size <= MAX_CONTENT_SCAN_BYTES:
            try:
                text = (root / info.path).read_text(encoding="utf-8", errors="ignore").lower()
            except OSError:
                text = None
            if text is not None:
                if wanted and any(_defines(text, symbol) for symbol in wanted):
                    score += _SCORE_SYMBOL
                elif any(keyword in text for keyword in lowered):
                    score += _SCORE_CONTENT

        if info.is_test and not edits_tests:
            score -= _PENALTY_TEST

        if score > 0:
            scored.append((score, info.path))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [path for _score, path in scored[:max_hits]]


def _read_instructions(root: Path) -> List[str]:
    found: List[str] = []
    for name in INSTRUCTION_FILES:
        path = root / name
        if path.is_file():
            found.append(name)
    return found


def analyse(root: str | Path, objective: str = "") -> Analysis:
    """Build the project analysis for *root* (PAF §7.1 A).

    Never raises for a missing or unreadable project: an absent path yields an
    analysis with ``notes`` explaining it, which the planner turns into a
    blocked plan instead of a crash.
    """
    path = Path(root).expanduser()
    if not str(root).strip() or not path.exists() or not path.is_dir():
        return Analysis(root=str(root), notes=[f"project path is not a directory: {root}"])

    files = index_files(path)
    languages: dict[str, int] = {}
    for info in files:
        if info.language.value != "other":
            languages[info.language.value] = languages.get(info.language.value, 0) + 1

    test_dirs = sorted({info.path.split("/", 1)[0] for info in files if info.is_test})
    top_level = sorted(
        entry.name for entry in path.iterdir() if not entry.name.startswith(".") and entry.name not in SKIP_DIRS
    )

    notes: List[str] = []
    if len(files) >= MAX_FILES:
        notes.append(f"file index truncated at {MAX_FILES} files")

    branch = _git(path, "rev-parse", "--abbrev-ref", "HEAD") or ""
    vcs = "git" if _git(path, "rev-parse", "--git-dir") is not None else "none"

    return Analysis(
        root=str(path),
        name=path.name,
        vcs=vcs,
        branch=branch,
        file_count=len(files),
        total_lines=sum(info.lines for info in files),
        languages=dict(sorted(languages.items(), key=lambda item: -item[1])),
        manifests=sorted(group.manifest for group in dependencies(path)),
        dependencies=dependencies(path),
        test_dirs=test_dirs,
        top_level=top_level,
        instructions=_read_instructions(path),
        relevant_files=search(
            path,
            _keywords(objective),
            files,
            symbols=_symbols(objective),
            edits_tests=_edits_tests(objective),
        ),
        notes=notes,
    )
