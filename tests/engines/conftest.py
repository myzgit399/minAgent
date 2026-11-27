"""Fixtures for the in-process engine library tests.

``pytest-asyncio`` is not a dependency; async tests use ``anyio``'s pytest
plugin with an explicit asyncio backend. Gateway fixtures were removed with
the engine process layer (see docs/code-engine-session.md).
"""

from __future__ import annotations

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
