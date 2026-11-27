"""Error codes shared by the Gateway and every engine (PAF §6.1 Error Handling).

Wire-visible: a client matches on ``code``, never on the message, so the code
table is the contract and messages stay free-form.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional


class ErrorCode(str, Enum):
    """Stable, machine-readable failure classes."""

    # --- gateway ---------------------------------------------------------
    ENGINE_NOT_FOUND = "engine_not_found"
    ENGINE_UNAVAILABLE = "engine_unavailable"
    ENGINE_TIMEOUT = "engine_timeout"
    TASK_NOT_FOUND = "task_not_found"
    TASK_NOT_CONTROLLABLE = "task_not_controllable"
    INVALID_TRANSITION = "invalid_transition"
    INVALID_REQUEST = "invalid_request"
    ARTIFACT_NOT_FOUND = "artifact_not_found"
    MODEL_UNAVAILABLE = "model_unavailable"
    # --- execution -------------------------------------------------------
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    APPROVAL_DENIED = "approval_denied"
    PERMISSION_DENIED = "permission_denied"
    # --- engine internal -------------------------------------------------
    ENGINE_ERROR = "engine_error"
    CONTEXT_ERROR = "context_error"
    ARTIFACT_STORE_ERROR = "artifact_store_error"


class EngineError(Exception):
    """Base error carrying a wire ``code`` and an optional detail payload."""

    code: ErrorCode = ErrorCode.ENGINE_ERROR

    def __init__(
        self,
        message: str,
        *,
        code: Optional[ErrorCode] = None,
        detail: Optional[dict] = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = message
        self.detail = detail or {}

    def to_dict(self) -> dict:
        payload: dict = {"code": self.code.value, "message": self.message}
        if self.detail:
            payload["detail"] = self.detail
        return payload

    def __str__(self) -> str:  # pragma: no cover - repr helper
        return f"[{self.code.value}] {self.message}"


class InvalidTransition(EngineError):
    """Raised when a task is asked to move along a forbidden edge."""

    code = ErrorCode.INVALID_TRANSITION

    def __init__(self, current, target, *, task_id: str = "") -> None:
        current_value = getattr(current, "value", str(current))
        target_value = getattr(target, "value", str(target))
        super().__init__(
            f"cannot transition {current_value} -> {target_value}",
            detail={"task_id": task_id, "from": current_value, "to": target_value},
        )


class TaskNotFound(EngineError):
    code = ErrorCode.TASK_NOT_FOUND


class ArtifactNotFound(EngineError):
    code = ErrorCode.ARTIFACT_NOT_FOUND


class TaskNotControllable(EngineError):
    code = ErrorCode.TASK_NOT_CONTROLLABLE


class PermissionDenied(EngineError):
    code = ErrorCode.PERMISSION_DENIED


class ModelUnavailable(EngineError):
    code = ErrorCode.MODEL_UNAVAILABLE


class EngineNotFound(EngineError):
    code = ErrorCode.ENGINE_NOT_FOUND


class EngineUnavailable(EngineError):
    code = ErrorCode.ENGINE_UNAVAILABLE
