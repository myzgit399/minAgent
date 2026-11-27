"""Autostart driver: process lifecycle only (routing lives in ``routing``).

The driver must be single-flight, cooldown-guarded, fail-soft and opt-out-able.
It no longer classifies anything — that is minAgent's job.
"""

from __future__ import annotations

import time

import pytest

from engines.autostart import CodeEngineAutostart, maybe_start


class FakeClient:
    """Records ``ensure_running`` calls; optionally fails."""

    instances: list["FakeClient"] = []

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0
        self.closed = False
        FakeClient.instances.append(self)

    async def ensure_running(self) -> dict:
        self.calls += 1
        if self.fail:
            raise RuntimeError("spawn refused")
        return {"started": ["gateway", "coding"], "gateway": "http://g", "engine": "http://e"}

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_fake_clients():
    FakeClient.instances.clear()
    yield
    FakeClient.instances.clear()


def driver(**kwargs) -> CodeEngineAutostart:
    kwargs.setdefault("enabled", lambda: True)
    kwargs.setdefault("client_factory", FakeClient)
    return CodeEngineAutostart(**kwargs)


def test_start_reaches_the_engine_and_closes_the_client():
    autostart = driver()

    result = autostart.maybe_start(block=True)

    assert result["started"] is True
    assert result["reason"] == "started"
    assert len(FakeClient.instances) == 1
    assert FakeClient.instances[0].calls == 1
    assert FakeClient.instances[0].closed is True
    assert result["endpoints"]["engine"] == "http://e"


def test_second_start_is_inside_the_cooldown():
    autostart = driver()

    autostart.maybe_start(block=True)
    second = autostart.maybe_start(block=True)

    assert second["started"] is False
    assert second["reason"] == "cooldown"
    assert len(FakeClient.instances) == 1


def test_failure_is_recorded_and_retried_only_after_backoff():
    autostart = driver(client_factory=lambda: FakeClient(fail=True))

    first = autostart.maybe_start(block=True)
    assert first["started"] is True  # the attempt ran; the outcome is an error
    state = autostart.snapshot()
    assert state["error"].startswith("RuntimeError")
    assert state["reason"] == "failed"

    second = autostart.maybe_start(block=True)
    assert second["reason"] == "cooldown"
    assert len(FakeClient.instances) == 1

    autostart.reset()
    autostart.maybe_start(block=True)
    assert len(FakeClient.instances) == 2


def test_opt_out_short_circuits():
    autostart = driver(enabled=lambda: False)

    result = autostart.maybe_start(block=True)

    assert result["started"] is False
    assert result["reason"] == "disabled"
    assert FakeClient.instances == []


def test_background_start_is_non_blocking():
    """``block=False`` returns immediately and finishes on a daemon thread."""
    autostart = driver()
    result = autostart.maybe_start()
    assert result["started"] is True

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (
        not FakeClient.instances or not FakeClient.instances[0].closed
    ):
        time.sleep(0.01)
    assert FakeClient.instances and FakeClient.instances[0].closed


def test_module_level_maybe_start_uses_the_shared_driver(monkeypatch):
    import engines.autostart as module

    stub = driver()
    monkeypatch.setattr(module, "autostart", stub)

    assert maybe_start(block=True)["started"] is True


def test_env_gate_disables_autostart(monkeypatch):
    from engines.autostart import autostart_enabled

    monkeypatch.setenv("HERMES_CODE_ENGINE_AUTOSTART", "0")
    assert autostart_enabled() is False
    monkeypatch.setenv("HERMES_CODE_ENGINE_AUTOSTART", "1")
    assert autostart_enabled() is True
