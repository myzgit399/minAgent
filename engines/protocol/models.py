"""Wire models for the Engine Gateway <-> engine contract (PAF §8.3).

Everything crossing the HTTP+SSE boundary is one of these.  They are Pydantic
models so the same definitions produce the JSON Schema served at
``/v1/openapi.json`` (see :mod:`engines.protocol.schema`), which keeps the
contract, the implementation and the tests in lockstep.

Field discipline: ``extra="forbid"`` on requests so a typo can never be
silently dropped, ``extra="allow"`` on events/artifacts so an engine may carry
engine-specific payloads through the Gateway without a Gateway release.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    """Timezone-aware UTC now.  Naive datetimes never reach the wire."""
    return datetime.now(timezone.utc)


def isoformat(value: datetime) -> str:
    """``2026-11-26T10:00:00Z`` — the SPEC's event timestamp form."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    """Short collision-resistant id, e.g. ``task-1f3c9a2b``."""
    return f"{prefix}-{secrets.token_hex(4)}"


# ---------------------------------------------------------------------------
# enums
# ---------------------------------------------------------------------------


class TaskState(str, Enum):
    """Lifecycle states (PAF §6.3).  Transitions live in ``states.py``."""

    CREATED = "CREATED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    WAITING_INPUT = "WAITING_INPUT"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED = "INTERRUPTED"


class EngineStatus(str, Enum):
    AVAILABLE = "available"
    BUSY = "busy"
    UNAVAILABLE = "unavailable"
    DRAINING = "draining"


class EngineCapability(str, Enum):
    """Capability vocabulary.  Model Router matches model capabilities to these."""

    PROJECT_ANALYSIS = "project_analysis"
    PLANNING = "planning"
    CODE_EDITING = "code_editing"
    DIFF_REVIEW = "diff_review"
    BUILD = "build"
    TEST = "test"
    GIT = "git"
    WORKTREE = "worktree"
    #: Task-scoped todo list that survives turns and restarts.
    TASKS = "tasks"
    #: Bounded fan-out over independent steps.
    PARALLEL = "parallel"
    #: Independent plan steps delegated to subagents (``delegate_task``).
    SUBAGENTS = "subagents"
    RESEARCH = "research"
    AUTOMATION = "automation"


class TaskControlAction(str, Enum):
    """Execution control verbs (PAF §6.1)."""

    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"
    RETRY = "retry"
    APPROVE = "approve"
    REJECT = "reject"
    PROVIDE_INPUT = "provide_input"


class ArtifactKind(str, Enum):
    """Artifact taxonomy (PAF §6.5)."""

    TASK_PLAN = "task_plan"
    CODE_DIFF = "code_diff"
    MODIFIED_FILES = "modified_files"
    BUILD_LOG = "build_log"
    TEST_REPORT = "test_report"
    ERROR_REPORT = "error_report"
    REVIEW_REPORT = "review_report"
    RESEARCH_REPORT = "research_report"
    FINAL_REPORT = "final_report"
    FILE = "file"
    LOG = "log"


class PermissionLevel(str, Enum):
    """PAF §11 permission ladder — the *ceiling* a task may reach."""

    READ_ONLY = "read_only"
    PLAN = "plan"
    CONTROLLED_EDIT = "controlled_edit"
    BUILD_AND_TEST = "build_and_test"
    FULL_DEVELOPMENT = "full_development"


_LEVEL_ORDER: Dict[PermissionLevel, int] = {
    PermissionLevel.READ_ONLY: 0,
    PermissionLevel.PLAN: 1,
    PermissionLevel.CONTROLLED_EDIT: 2,
    PermissionLevel.BUILD_AND_TEST: 3,
    PermissionLevel.FULL_DEVELOPMENT: 4,
}


def permission_at_least(level: PermissionLevel, floor: PermissionLevel) -> bool:
    """Whether *level* grants at least *floor* (PAF §11: one ladder, not per-engine rules)."""
    return _LEVEL_ORDER[level] >= _LEVEL_ORDER[floor]


# ---------------------------------------------------------------------------
# engine identity
# ---------------------------------------------------------------------------


class EngineInfo(BaseModel):
    """Engine registration payload (PAF §6.1 Engine Registry)."""

    model_config = ConfigDict(extra="forbid")

    engine_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1)
    version: str = Field(..., min_length=1)
    status: EngineStatus = EngineStatus.AVAILABLE
    capabilities: List[EngineCapability] = Field(default_factory=list)
    endpoint: str = ""
    description: str = ""
    #: Monotonic counter the Gateway bumps on every heartbeat.
    heartbeat: int = 0
    last_seen: Optional[str] = None

    @field_validator("engine_id")
    @classmethod
    def _slug(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned.replace("-", "").replace("_", "").isalnum():
            raise ValueError("engine_id must be a slug (a-z, 0-9, -, _)")
        return cleaned

    def public(self) -> dict:
        """Serialise without leaking the internal endpoint to callers that ask for a list."""
        return self.model_dump(mode="json")


# ---------------------------------------------------------------------------
# context exchange
# ---------------------------------------------------------------------------


class ModelRequirement(BaseModel):
    """What the engine needs from the Model Router (PAF §9)."""

    model_config = ConfigDict(extra="forbid")

    required_capabilities: List[str] = Field(default_factory=list)
    min_context_tokens: int = 0
    prefer: List[str] = Field(default_factory=list)


class KnowledgeRef(BaseModel):
    """A pointer into the Knowledge Layer — never the whole document (PAF §6.1)."""

    model_config = ConfigDict(extra="forbid")

    scope: str
    key: str
    title: str = ""
    summary: str = ""


class ProjectInfo(BaseModel):
    """Project identity handed to the engine.  Absent ``path`` means "no project"."""

    model_config = ConfigDict(extra="forbid")

    path: str = ""
    name: str = ""
    vcs: Literal["git", "none"] = "none"
    branch: str = ""
    instructions: List[str] = Field(default_factory=list)


class EngineContext(BaseModel):
    """Everything an engine receives for one task (PAF §6.1 Context Exchange).

    Deliberately *not* the agent session: only the objective, the project, the
    referenced knowledge and the granted permissions cross the boundary.
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    objective: str = Field(..., min_length=1)
    project: ProjectInfo = Field(default_factory=ProjectInfo)
    knowledge: List[KnowledgeRef] = Field(default_factory=list)
    model: ModelRequirement = Field(default_factory=ModelRequirement)
    permissions: PermissionLevel = PermissionLevel.READ_ONLY
    #: Prior turns the engine needs, oldest first.  Bounded by the caller.
    history: List[Dict[str, str]] = Field(default_factory=list)
    options: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# events
# ---------------------------------------------------------------------------


class EventType(str, Enum):
    """Event vocabulary (PAF §6.4).  Unknown types are still relayed as strings."""

    TASK_CREATED = "task.created"
    TASK_QUEUED = "task.queued"
    TASK_STARTED = "task.started"
    TASK_PROGRESS = "task.progress"
    TASK_PLAN_CREATED = "task.plan.created"
    TASK_APPROVAL_REQUIRED = "task.approval.required"
    TASK_APPROVED = "task.approved"
    TASK_REJECTED = "task.rejected"
    TASK_WAITING_INPUT = "task.waiting_input"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    TASK_CANCELLED = "task.cancelled"
    TASK_INTERRUPTED = "task.interrupted"
    ARTIFACT_CREATED = "artifact.created"
    ARTIFACT_UPDATED = "artifact.updated"
    ENGINE_HEARTBEAT = "engine.heartbeat"
    ENGINE_ERROR = "engine.error"


class TaskEvent(BaseModel):
    """One entry on the event stream (PAF §6.4).

    ``sequence`` is per-task and monotonic; it is the resume cursor for
    ``Last-Event-ID`` reconnects.
    """

    model_config = ConfigDict(extra="allow")

    event_id: str = Field(default_factory=lambda: new_id("evt"))
    task_id: str
    engine_id: str = ""
    event_type: str
    timestamp: datetime = Field(default_factory=utcnow)
    status: Optional[TaskState] = None
    sequence: int = 0
    data: Dict[str, Any] = Field(default_factory=dict)

    def wire(self) -> dict:
        """JSON-ready form, with the SPEC's ``Z``-suffixed timestamp."""
        payload = self.model_dump(mode="json", exclude_none=True)
        payload["timestamp"] = isoformat(self.timestamp)
        return payload


# ---------------------------------------------------------------------------
# artifacts
# ---------------------------------------------------------------------------


class Artifact(BaseModel):
    """A result the engine produced (PAF §6.5).

    Large payloads are spilled to disk by the Gateway and referenced by
    ``path``; ``content`` stays empty in that case so the stream never carries
    a 10 MB diff.
    """

    model_config = ConfigDict(extra="allow")

    artifact_id: str = Field(default_factory=lambda: new_id("art"))
    task_id: str
    kind: ArtifactKind = ArtifactKind.FILE
    media_type: str = "text/plain"
    title: str = ""
    content: str = ""
    path: str = ""
    sha256: str = ""
    size: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def wire(self) -> dict:
        payload = self.model_dump(mode="json", exclude_none=True)
        payload["created_at"] = isoformat(self.created_at)
        return payload


# ---------------------------------------------------------------------------
# tasks
# ---------------------------------------------------------------------------


class TaskRequest(BaseModel):
    """``POST /v1/tasks`` body (PAF §8.3 Task Submission API)."""

    model_config = ConfigDict(extra="forbid")

    engine_id: str = Field(..., min_length=1)
    objective: str = Field(..., min_length=1)
    project: ProjectInfo = Field(default_factory=ProjectInfo)
    knowledge: List[KnowledgeRef] = Field(default_factory=list)
    model: ModelRequirement = Field(default_factory=ModelRequirement)
    permissions: PermissionLevel = PermissionLevel.READ_ONLY
    history: List[Dict[str, str]] = Field(default_factory=list)
    options: Dict[str, Any] = Field(default_factory=dict)
    #: Client-supplied id for idempotent retries.
    task_id: str = ""


class Task(BaseModel):
    """The Gateway's canonical task record."""

    model_config = ConfigDict(extra="allow")

    task_id: str
    engine_id: str
    state: TaskState = TaskState.CREATED
    objective: str = ""
    context: Optional[EngineContext] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    #: Bumped on every mutation; a control request can carry ``if_revision``.
    revision: int = 0
    result: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[Dict[str, Any]] = None
    artifact_ids: List[str] = Field(default_factory=list)

    def wire(self) -> dict:
        payload = self.model_dump(mode="json", exclude_none=True)
        payload["created_at"] = isoformat(self.created_at)
        payload["updated_at"] = isoformat(self.updated_at)
        return payload


class ControlRequest(BaseModel):
    """``POST /v1/tasks/{id}/control`` body."""

    model_config = ConfigDict(extra="forbid")

    action: TaskControlAction
    payload: Dict[str, Any] = Field(default_factory=dict)
    #: Optimistic concurrency: reject when the task moved since the client read it.
    if_revision: Optional[int] = None


class EngineResult(BaseModel):
    """What an engine returns when its run loop finishes."""

    model_config = ConfigDict(extra="allow")

    state: TaskState = TaskState.COMPLETED
    summary: str = ""
    data: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[Dict[str, Any]] = None
