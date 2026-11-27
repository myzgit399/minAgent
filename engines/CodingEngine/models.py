"""Data shapes the Coding Engine works with (PAF §7.1 A–E).

Kept separate from ``engine.py`` so the planner, the editor and the test
runner can be unit-tested without a running engine, and so every shape that
reaches an event or an artifact is JSON-serialisable by construction.
"""

from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field


class Language(str, Enum):
    PYTHON = "python"
    TYPESCRIPT = "typescript"
    JAVASCRIPT = "javascript"
    RUST = "rust"
    GO = "go"
    JAVA = "java"
    CSHARP = "csharp"
    RUBY = "ruby"
    KOTLIN = "kotlin"
    SWIFT = "swift"
    SCALA = "scala"
    PHP = "php"
    C = "c"
    CPP = "cpp"
    SHELL = "shell"
    MARKDOWN = "markdown"
    OTHER = "other"


#: Extension → language.  Sorted by lookup time is irrelevant; this is a table read.
_EXTENSIONS: Dict[str, Language] = {
    ".py": Language.PYTHON,
    ".pyi": Language.PYTHON,
    ".ts": Language.TYPESCRIPT,
    ".tsx": Language.TYPESCRIPT,
    ".js": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".rs": Language.RUST,
    ".go": Language.GO,
    ".java": Language.JAVA,
    ".cs": Language.CSHARP,
    ".rb": Language.RUBY,
    ".kt": Language.KOTLIN,
    ".kts": Language.KOTLIN,
    ".swift": Language.SWIFT,
    ".scala": Language.SCALA,
    ".sc": Language.SCALA,
    ".php": Language.PHP,
    ".c": Language.C,
    ".h": Language.C,
    ".cc": Language.CPP,
    ".cpp": Language.CPP,
    ".cxx": Language.CPP,
    ".hpp": Language.CPP,
    ".hh": Language.CPP,
    ".hxx": Language.CPP,
    ".sh": Language.SHELL,
    ".bash": Language.SHELL,
    ".md": Language.MARKDOWN,
}


def language_of(path: str) -> Language:
    """Language for a path, by suffix.  ``OTHER`` when unknown."""
    lowered = path.lower()
    for suffix, language in _EXTENSIONS.items():
        if lowered.endswith(suffix):
            return language
    return Language.OTHER


class FileInfo(BaseModel):
    """One file in the project index."""

    model_config = ConfigDict(extra="forbid")

    path: str
    language: Language = Language.OTHER
    size: int = 0
    lines: int = 0
    is_test: bool = False


class DependencyGroup(BaseModel):
    """Dependencies declared by one manifest."""

    model_config = ConfigDict(extra="forbid")

    manifest: str
    ecosystem: str
    dependencies: List[str] = Field(default_factory=list)
    dev_dependencies: List[str] = Field(default_factory=list)
    scripts: Dict[str, str] = Field(default_factory=dict)


class Analysis(BaseModel):
    """Result of :func:`engines.CodingEngine.project.analyse` (PAF §7.1 A)."""

    model_config = ConfigDict(extra="forbid")

    root: str
    name: str = ""
    vcs: str = "none"
    branch: str = ""
    file_count: int = 0
    total_lines: int = 0
    languages: Dict[str, int] = Field(default_factory=dict)
    manifests: List[str] = Field(default_factory=list)
    dependencies: List[DependencyGroup] = Field(default_factory=list)
    test_dirs: List[str] = Field(default_factory=list)
    top_level: List[str] = Field(default_factory=list)
    instructions: List[str] = Field(default_factory=list)
    #: Files whose path or content matched the objective — the search result.
    relevant_files: List[str] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


class PlanStep(BaseModel):
    """One step of the development plan."""

    model_config = ConfigDict(extra="forbid")

    index: int
    action: str
    target: str = ""
    detail: str = ""


class Plan(BaseModel):
    """PAF §7.1 B — analysis, scope, files to touch, risks."""

    model_config = ConfigDict(extra="forbid")

    objective: str
    summary: str = ""
    steps: List[PlanStep] = Field(default_factory=list)
    files_to_change: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    test_strategy: List[str] = Field(default_factory=list)
    #: ``False`` when the engine could not produce an actionable plan.
    actionable: bool = True


class FileEdit(BaseModel):
    """A proposed change to one file.

    Two forms, mutually exclusive:

    * **whole file** — ``content`` replaces the file (``content=None`` +
      ``delete=True`` removes it);
    * **fragment** — ``old_string`` is located in the pre-image and replaced by
      ``new_string`` (``replace_all`` rewrites every occurrence).  This is the
      surgical form: the caller names only the text that changes, so a one-line
      fix in an 800-line file costs one line of output, and an ``old_string``
      that is not unique is refused rather than guessed at.
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    content: Optional[str] = None
    #: Fragment form: the text to replace (must match exactly one place unless
    #: ``replace_all``).
    old_string: Optional[str] = None
    new_string: Optional[str] = None
    replace_all: bool = False
    #: Pre-image, filled by the editor so a diff can be produced and reverted.
    original: Optional[str] = None
    create: bool = False
    delete: bool = False
    rationale: str = ""

    @property
    def is_fragment(self) -> bool:
        """True when this edit splices ``new_string`` over ``old_string``."""
        return self.old_string is not None


class CommandResult(BaseModel):
    """Outcome of one build/test command."""

    model_config = ConfigDict(extra="forbid")

    command: List[str]
    cwd: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    #: True when a sandbox policy vetted the command before it ran.
    sandboxed: bool = False
    #: True only when a real namespace wrapper isolated the network.  Never
    #: assume: ``SubprocessRunner`` leaves both flags false.
    network_isolated: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class TestReport(BaseModel):
    """PAF §7.1 E — structured build & test outcome."""

    model_config = ConfigDict(extra="forbid")

    commands: List[CommandResult] = Field(default_factory=list)
    passed: int = 0
    failed: int = 0
    errors: List[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ok(self) -> bool:
        """Every command succeeded.  Serialised so a client never has to re-derive it."""
        return all(result.ok for result in self.commands)


class DiffReport(BaseModel):
    """PAF §7.1 D — what changed, reviewable and revertible."""

    model_config = ConfigDict(extra="forbid")

    unified: str = ""
    files: List[str] = Field(default_factory=list)
    additions: int = 0
    deletions: int = 0
