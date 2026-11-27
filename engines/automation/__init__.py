"""Automation Engine — allowlisted command workflows (PAF §13 Phase 5)."""

from __future__ import annotations

from engines.automation.engine import (
    DEFAULT_ALLOWLIST,
    VERSION,
    AutomationEngine,
    CommandNotAllowed,
    log_summary,
)

__all__ = [
    "AutomationEngine",
    "CommandNotAllowed",
    "DEFAULT_ALLOWLIST",
    "VERSION",
    "log_summary",
]
