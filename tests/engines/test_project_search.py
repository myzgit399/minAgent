"""Relevance scoring: which file does the objective actually point at?

First-match keyword search resolved "fix the broken add() implementation and
prove the tests pass" to ``tests/test_calc.py`` — the file that *proves* the
fix, not the file with the bug.  These pin the scoring that fixes it.
"""

from __future__ import annotations

import asyncio

import pytest

from engines.CodingEngine.models import Analysis, FileInfo, Language
from engines.CodingEngine.planner import DeterministicPlanner
from engines.CodingEngine.project import _edits_tests, _keywords, _symbols, analyse, search


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (tmp_path / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8"
    )
    return tmp_path


# ---------------------------------------------------------------------------
# tokenisation
# ---------------------------------------------------------------------------


def test_keywords_drop_filler():
    assert "the" not in [k.lower() for k in _keywords("fix the broken add() implementation")]
    assert "broken" in [k.lower() for k in _keywords("fix the broken add() implementation")]


def test_symbols_keep_a_stop_word_named_by_call_syntax():
    """``add`` is a stop word as a *keyword* but the symbol under discussion."""
    assert _symbols("fix the broken add() implementation") == ["add"]
    assert _symbols("def add(a, b)") == ["add"]
    assert _symbols("class Parser") == ["Parser"]


def test_symbols_ignore_language_keywords():
    assert _symbols("if (x) return len(y)") == []


@pytest.mark.parametrize(
    ("objective", "expected"),
    [
        ("add a unit test for mul", True),
        ("write integration tests for the parser", True),
        ("prove the tests pass", False),
        ("make the test suite green", False),
        ("fix the handler", False),
    ],
)
def test_edits_tests_detects_test_editing_intent(objective, expected):
    assert _edits_tests(objective) is expected


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------


def test_named_symbol_wins_over_the_test_directory(project):
    """The regression: the bug is in src/calc.py, not tests/test_calc.py."""
    relevant = analyse(project, "fix the broken add() implementation and prove the tests pass").relevant_files

    assert relevant[:1] == ["src/calc.py"]
    assert "tests/test_calc.py" not in relevant


def test_test_file_ranks_when_the_objective_edits_tests(project):
    relevant = analyse(project, "add a unit test for mul").relevant_files

    assert "tests/test_calc.py" in relevant


def test_basename_beats_a_directory_only_match(project):
    (project / "misc").mkdir()
    (project / "misc" / "notes.txt").write_text("calc calc calc\n", encoding="utf-8")

    relevant = analyse(project, "refactor calc").relevant_files

    assert relevant[0] == "src/calc.py"
    assert "misc/notes.txt" in relevant  # still relevant, just ranked lower


def test_no_keywords_and_no_symbols_matches_nothing(project):
    assert analyse(project, "the and for with").relevant_files == []


def test_search_accepts_symbols_without_keywords(project):
    files = [
        FileInfo(path="src/calc.py", language=Language.PYTHON, size=60, lines=5),
        FileInfo(path="tests/test_calc.py", language=Language.PYTHON, size=60, lines=5, is_test=True),
    ]

    assert search(project, [], files, symbols=["add"]) == ["src/calc.py"]


def test_search_respects_max_hits(project):
    files = [
        FileInfo(path=f"src/m{i}.py", language=Language.PYTHON, size=5, lines=1) for i in range(10)
    ]
    for i in range(10):
        (project / "src" / f"m{i}.py").write_text("needle\n", encoding="utf-8")

    assert len(search(project, ["needle"], files, max_hits=3)) == 3


# ---------------------------------------------------------------------------
# the planner consumes the ranking
# ---------------------------------------------------------------------------


def test_planner_files_to_change_follows_the_ranking(project):
    objective = "fix the broken add() implementation and prove the tests pass"
    analysis = analyse(project, objective)
    plan = asyncio.run(DeterministicPlanner().build(objective, analysis))

    assert plan.files_to_change[:1] == ["src/calc.py"]


def test_planner_reports_unverified_scope_when_nothing_matches(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    analysis = Analysis(root=str(tmp_path), file_count=1)

    plan = asyncio.run(DeterministicPlanner().build("zzz qqq", analysis))

    assert plan.files_to_change == []
    assert any("no file" in risk for risk in plan.risks)
