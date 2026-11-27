"""Fixtures for the PAF engine suite.

``pytest-asyncio`` is not a dependency of this project, so async tests use
``anyio``'s pytest plugin with an explicit asyncio backend.
"""

from __future__ import annotations

import pytest

from engines.gateway import (
    ArtifactStore,
    EngineRegistry,
    EventBus,
    TaskStore,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def store(tmp_path):
    store = TaskStore(tmp_path / "gateway.db")
    yield store
    store.close()


@pytest.fixture
def artifacts(store, tmp_path):
    return ArtifactStore(store, root=tmp_path / "artifacts")


@pytest.fixture
def bus():
    return EventBus()


@pytest.fixture
def registry():
    return EngineRegistry()
