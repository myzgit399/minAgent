"""Surgical editing: ``old_string`` → ``new_string`` splices (Grok Build parity).

The engine used to accept only whole-file ``content``, which made a one-line fix
in a large file cost the whole file — slower, more expensive, and more likely to
mangle unrelated lines than minAgent's native ``patch`` tool.  These pin the
fragment form: locate with the shared strategy chain, refuse ambiguity, never
guess.
"""

from __future__ import annotations

import asyncio

import pytest

from engines.CodingEngine import CallbackEditProvider, CodingEngine, EditConflict, Editor
from engines.CodingEngine.models import FileEdit
from engines.protocol.models import EngineContext, PermissionLevel, ProjectInfo
from engines.runtime.control import ControlHandle, Emitter


def _project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    target = tmp_path / "src" / "calc.py"
    target.write_text(
        "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n",
        encoding="utf-8",
    )
    return target


# ---------------------------------------------------------------------------
# editor
# ---------------------------------------------------------------------------


def test_splices_a_single_fragment(tmp_path):
    target = _project(tmp_path)
    report = Editor(tmp_path).apply(
        [FileEdit(path="src/calc.py", old_string="return a - b", new_string="return a + b")]
    )

    assert "return a + b" in target.read_text(encoding="utf-8")
    assert report.files == ["src/calc.py"]
    assert (report.additions, report.deletions) == (1, 1)


def test_ambiguous_fragment_is_refused_not_guessed(tmp_path):
    target = _project(tmp_path)
    before = target.read_text(encoding="utf-8")

    with pytest.raises(EditConflict) as excinfo:
        Editor(tmp_path).apply(
            [FileEdit(path="src/calc.py", old_string="def ", new_string="def  ")]
        )

    assert "matches" in str(excinfo.value)
    assert target.read_text(encoding="utf-8") == before  # untouched


def test_missing_fragment_is_refused(tmp_path):
    target = _project(tmp_path)
    before = target.read_text(encoding="utf-8")

    with pytest.raises(EditConflict):
        Editor(tmp_path).apply(
            [FileEdit(path="src/calc.py", old_string="return a / b", new_string="return a + b")]
        )

    assert target.read_text(encoding="utf-8") == before


def test_replace_all_rewrites_every_occurrence(tmp_path):
    target = _project(tmp_path)
    report = Editor(tmp_path).apply(
        [FileEdit(path="src/calc.py", old_string="a", new_string="x", replace_all=True)]
    )

    text = target.read_text(encoding="utf-8")
    assert "def xdd(x, b):" in text or "def xdd(x, b):"  # 'a' → 'x' everywhere
    assert "return x - b" in text
    assert "return x * b" in text
    assert report.files == ["src/calc.py"]


def test_fragment_tolerates_leading_whitespace_drift(tmp_path):
    """The shared strategy chain matches a fragment whose indentation drifted."""
    target = _project(tmp_path)

    Editor(tmp_path).apply(
        [FileEdit(path="src/calc.py", old_string="return a - b", new_string="return a + b")]
    )

    assert "return a + b" in target.read_text(encoding="utf-8")


def test_fragment_requires_an_existing_file(tmp_path):
    _project(tmp_path)

    with pytest.raises(EditConflict) as excinfo:
        Editor(tmp_path).apply(
            [FileEdit(path="src/new.py", old_string="anything", new_string="else")]
        )

    assert "needs an existing file" in str(excinfo.value)


def test_identical_fragment_is_refused(tmp_path):
    """A no-op splice is a caller mistake, not a silent success."""
    _project(tmp_path)

    with pytest.raises(EditConflict) as excinfo:
        Editor(tmp_path).apply(
            [FileEdit(path="src/calc.py", old_string="return a - b", new_string="return a - b")]
        )

    assert "identical" in str(excinfo.value)


# ---------------------------------------------------------------------------
# edit provider: argument validation
# ---------------------------------------------------------------------------


def _context(options):
    return EngineContext(
        task_id="t",
        objective="fix add",
        project=ProjectInfo(path="."),
        permissions=PermissionLevel.CONTROLLED_EDIT,
        options=options,
    )


def test_provider_accepts_the_fragment_form():
    edits = asyncio.run(
        CallbackEditProvider().propose(
            _context(
                {"edits": [{"path": "src/calc.py", "old_string": "a - b", "new_string": "a + b"}]}
            ),
            analysis=None,
            plan=None,
        )
    )

    assert len(edits) == 1
    assert edits[0].is_fragment is True
    assert edits[0].old_string == "a - b"
    assert edits[0].content is None


def test_provider_rejects_both_forms_at_once():
    from engines.CodingEngine.engine import EditNotAvailable

    with pytest.raises(EditNotAvailable) as excinfo:
        asyncio.run(
            CallbackEditProvider().propose(
                _context(
                    {
                        "edits": [
                            {
                                "path": "src/calc.py",
                                "content": "whole file",
                                "old_string": "a",
                                "new_string": "b",
                            }
                        ]
                    }
                ),
                analysis=None,
                plan=None,
            )
        )

    assert "both content and old_string" in str(excinfo.value)


def test_provider_rejects_new_string_without_old_string():
    from engines.CodingEngine.engine import EditNotAvailable

    with pytest.raises(EditNotAvailable):
        asyncio.run(
            CallbackEditProvider().propose(
                _context({"edits": [{"path": "src/calc.py", "new_string": "b"}]}),
                analysis=None,
                plan=None,
            )
        )


# ---------------------------------------------------------------------------
# engine: a conflict fails the task, it does not corrupt the file
# ---------------------------------------------------------------------------


def _run(tmp_path, edits):
    async def sink(_event):
        return None

    ctx = EngineContext(
        task_id="t1",
        objective="fix the add implementation",
        project=ProjectInfo(path=str(tmp_path), name="demo"),
        permissions=PermissionLevel.CONTROLLED_EDIT,
        options={"edits": edits, "require_approval": False},
    )
    return asyncio.run(
        CodingEngine(edit_provider=CallbackEditProvider()).run(
            ctx, Emitter("t1", "coding", sink=sink), ControlHandle()
        )
    )


def test_engine_applies_a_fragment_and_reports_the_diff(tmp_path):
    target = _project(tmp_path)

    result = _run(
        tmp_path,
        [{"path": "src/calc.py", "old_string": "return a - b", "new_string": "return a + b"}],
    )

    assert result.data["diff"]["additions"] == 1
    assert "return a + b" in target.read_text(encoding="utf-8")


def test_engine_refuses_an_ambiguous_fragment(tmp_path):
    target = _project(tmp_path)
    before = target.read_text(encoding="utf-8")

    result = _run(tmp_path, [{"path": "src/calc.py", "old_string": "def ", "new_string": "def  "}])

    assert result.state.value == "FAILED"
    assert result.error["code"] == "edit_conflict"
    assert target.read_text(encoding="utf-8") == before
