"""Native build/test verification tool.

Deterministic, manifest-based check planning with **argv-only** command
execution — never ``shell=True``. Builds run first and gate the rest; the
independent test/lint/type checks then fan out over a bounded thread pool.
Mirrors the safety contract of ``tools.coding_lib`` (ported testing helpers) while staying
in-process and synchronous (tool handlers are sync at the registry boundary).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tools.registry import registry

TOOLSET = "coding_native"
_DEFAULT_TIMEOUT = 300.0
_MAX_CONCURRENCY = 4
_MAX_RESULTS = 100


def _resolve_project(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def _available(argv: List[str]) -> bool:
    return bool(shutil.which(argv[0]))


def _python_checks(root: Path) -> List[Tuple[str, List[str]]]:
    test_dirs = [
        name
        for name in ("tests", "test")
        if (root / name).is_dir()
    ]
    target = test_dirs[0] if test_dirs else "."
    test = [sys.executable, "-m", "pytest", "-q", target]
    checks: List[Tuple[str, List[str]]] = []
    if _available(test):
        checks.append(("test", test))
    for name, argv in (
        ("lint", [sys.executable, "-m", "ruff", "check", "."]),
        ("types", [sys.executable, "-m", "mypy", "."]),
    ):
        if _available(argv):
            checks.append((name, argv))
    return checks


def _node_checks(root: Path) -> List[Tuple[str, List[str]]]:
    scripts: set[str] = set()
    try:
        data = json.loads((root / "package.json").read_text(encoding="utf-8"))
        scripts = set((data.get("scripts") or {}).keys())
    except (OSError, ValueError):
        pass
    checks: List[Tuple[str, List[str]]] = []
    test = ["npm", "test", "--silent"]
    if _available(test):
        checks.append(("test", test))
    if "lint" in scripts and _available(["npm"]):
        checks.append(("lint", ["npm", "run", "lint"]))
    return checks


def _rust_checks(root: Path) -> List[Tuple[str, List[str]]]:
    checks: List[Tuple[str, List[str]]] = []
    for name, argv in (
        ("test", ["cargo", "test", "--quiet"]),
        ("lint", ["cargo", "clippy", "--quiet"]),
    ):
        if _available(argv):
            checks.append((name, argv))
    return checks


def _go_checks(root: Path) -> List[Tuple[str, List[str]]]:
    checks: List[Tuple[str, List[str]]] = []
    for name, argv in (
        ("test", ["go", "test", "./..."]),
        ("lint", ["go", "vet", "./..."]),
    ):
        if _available(argv):
            checks.append((name, argv))
    return checks


def plan_checks(root: Path) -> Tuple[Optional[List[str]], List[Tuple[str, List[str]]]]:
    """Return ``(build_argv_or_None, [(name, argv), ...])`` for *root*.

    Manifest detection is deterministic and read-only. Every argv list uses a
    binary that exists on PATH, so a missing tool is reported as "not planned",
    never as a failed check.
    """
    build: Optional[List[str]] = None
    checks: List[Tuple[str, List[str]]] = []

    if (root / "Cargo.toml").is_file():
        if _available(["cargo"]):
            build = ["cargo", "check", "--quiet"]
        checks.extend(_rust_checks(root))
    elif (root / "go.mod").is_file():
        checks.extend(_go_checks(root))
    elif (root / "package.json").is_file():
        checks.extend(_node_checks(root))
    elif any(
        (root / name).exists()
        for name in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")
    ) or any(root.glob("*.py")):
        checks.extend(_python_checks(root))

    # Deduplicate by name, keeping first occurrence.
    seen: set[str] = set()
    unique: List[Tuple[str, List[str]]] = []
    for name, argv in checks:
        if name not in seen:
            seen.add(name)
            unique.append((name, argv))
    return build, unique


def _run_one(name: str, argv: List[str], cwd: Path, timeout: float) -> dict:
    started = time.monotonic()
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_ADDOPTS": "-p no:cacheprovider",
    }
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        exit_code = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        exit_code = -1
        stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = (exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
        stderr += f"\ntimed out after {timeout:.0f}s"
        timed_out = True
    except OSError as exc:
        exit_code = 127
        stdout, stderr = "", f"{type(exc).__name__}: {exc}"
        timed_out = False

    return {
        "name": name,
        "command": list(argv),
        "cwd": str(cwd),
        "exit_code": exit_code,
        "stdout": stdout[-8_000:],
        "stderr": stderr[-8_000:],
        "duration_ms": int((time.monotonic() - started) * 1000),
        "timed_out": timed_out,
        "ok": exit_code == 0 and not timed_out,
    }


def run_checks_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        timeout = float(args.get("timeout_seconds") or _DEFAULT_TIMEOUT)
        if timeout <= 0:
            return json.dumps({"success": False, "error": "timeout_seconds must be positive"})
        plan_only = bool(args.get("plan_only", False))
        only_raw = args.get("only")
        only = (
            {str(item).strip() for item in only_raw if str(item).strip()}
            if isinstance(only_raw, (list, tuple))
            else set()
        )

        build, checks = plan_checks(project)
        if only:
            checks = [(name, argv) for name, argv in checks if name in only]
            build = None  # `only` selects checks; no implicit build gate
        if len(checks) > _MAX_RESULTS:
            checks = checks[:_MAX_RESULTS]

        planned = [
            {"name": name, "argv": argv, "shell": False}
            for name, argv in checks
        ]
        if build is not None:
            planned.insert(0, {"name": "build", "argv": build, "shell": False})

        base = {
            "success": True,
            "project": str(project),
            "shell": False,
            "commands": planned,
            "plan_only": plan_only,
        }
        if plan_only:
            return json.dumps(base, ensure_ascii=False)

        results: List[dict] = []
        errors: List[str] = []

        # Build gate: serial, and a failure stops every dependent check.
        if build is not None:
            result = _run_one("build", build, project, timeout)
            results.append(result)
            if not result["ok"]:
                detail = result["stderr"].strip().splitlines()
                errors.append(
                    f"build: {detail[-1] if detail else 'exit ' + str(result['exit_code'])}"
                )
                base.update(
                    {
                        "passed": 0,
                        "failed": 1,
                        "results": results,
                        "errors": errors,
                        "success": False,
                    }
                )
                return json.dumps(base, ensure_ascii=False)

        if checks:
            workers = min(_MAX_CONCURRENCY, len(checks))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(_run_one, name, argv, project, timeout)
                    for name, argv in checks
                ]
                for future in futures:
                    results.append(future.result())

        passed = 0
        failed = 0
        for result in results:
            if result["ok"]:
                passed += 1
            else:
                failed += 1
                detail = result["stderr"].strip().splitlines()
                errors.append(
                    f"{result['name']}: {detail[-1] if detail else 'exit ' + str(result['exit_code'])}"
                )

        base.update(
            {
                "passed": passed,
                "failed": failed,
                "results": results,
                "errors": errors,
                "success": failed == 0,
            }
        )
        return json.dumps(base, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return json.dumps(
            {"success": False, "error": f"{type(exc).__name__}: {exc}"},
            ensure_ascii=False,
        )


registry.register(
    name="run_checks",
    toolset=TOOLSET,
    schema={
        "name": "run_checks",
        "description": (
            "Plan and run project verification. Build gates parallel test/lint/type "
            "checks; commands come from manifests, argv-only, never shell strings. "
            "Use plan_only=true to inspect without executing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Absolute path of the existing project directory.",
                },
                "plan_only": {
                    "type": "boolean",
                    "description": "Return the planned commands without running them. Default false.",
                },
                "only": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Restrict execution to these check names (e.g. ['test']).",
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Per-command timeout in seconds (default 300).",
                },
            },
            "required": ["project_path"],
        },
    },
    handler=run_checks_tool,
    description="Run build and verification checks",
    emoji="✅",
    max_result_size_chars=120_000,
)
