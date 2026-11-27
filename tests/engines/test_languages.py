"""Multi-language symbol extraction: masking and scope unwinding."""

from __future__ import annotations

import pytest

from engines.CodingEngine.languages import SymbolHit, extract_symbols, mask_source


def names(hits: list[SymbolHit]) -> list[str]:
    return [hit.name for hit in hits]


def by_name(hits: list[SymbolHit], name: str) -> SymbolHit:
    return next(hit for hit in hits if hit.name == name)


# ---------------------------------------------------------------------------
# masking
# ---------------------------------------------------------------------------


def test_line_comments_are_blanked_but_offsets_survive():
    text = "def real():\n    pass  # def fake():\n"
    masked = mask_source(text, "python")

    assert "real" in masked
    assert "fake" not in masked
    assert len(masked) == len(text)
    assert masked.count("\n") == 2


def test_block_comments_are_blanked():
    masked = mask_source("a /* class Nope { */ b", "typescript")

    assert "Nope" not in masked
    assert masked.startswith("a ")
    assert masked.endswith(" b")


def test_string_bodies_are_blanked():
    text = 'const s = "class Hidden {}";\n'
    masked = mask_source(text, "javascript")

    assert "Hidden" not in masked
    assert "const s" in masked


def test_unterminated_string_stops_at_the_line_break():
    """A stray quote must not swallow the rest of the file."""
    masked = mask_source('x = "oops\ndef real():\n    pass\n', "python")

    assert "real" in masked


def test_escaped_quotes_do_not_end_the_string():
    masked = mask_source('s = "a \\" class Hidden";\ny = 1\n', "javascript")

    assert "Hidden" not in masked
    assert "y = 1" in masked


def test_mask_preserves_newlines_exactly():
    text = "a\n// b\nc\n"
    expected = "a" + "\n" + " " * 4 + "\n" + "c" + "\n"

    assert mask_source(text, "go") == expected


@pytest.mark.parametrize("language", ["typescript", "go", "rust", "java", "c", "cpp", "php", "scala", "kotlin", "swift"])
def test_c_family_masking_handles_both_comment_styles(language):
    masked = mask_source("// one\n/* two */\nkeep()\n", language)

    assert "one" not in masked
    assert "two" not in masked
    assert "keep()" in masked


# ---------------------------------------------------------------------------
# declarations
# ---------------------------------------------------------------------------


def test_typescript_class_and_function():
    text = "export class Parser {\n  parse() {}\n}\n\nexport function helper() {}\n"
    hits = extract_symbols(text, "typescript")

    assert names(hits) == ["Parser", "parse", "helper"]
    assert by_name(hits, "Parser").kind == "class"
    assert by_name(hits, "parse").scope == "Parser"
    assert by_name(hits, "helper").line == 5


def test_go_receiver_method_and_function():
    text = "func (s *Server) Start() {\n}\n\nfunc NewServer() *Server {\n}\n"
    hits = extract_symbols(text, "go")

    assert by_name(hits, "Start").kind == "method"
    assert by_name(hits, "NewServer").kind == "function"


def test_rust_impl_sets_scope_and_unwinds():
    text = (
        "pub struct Config { pub port: u16 }\n\n"
        "impl Config {\n    pub fn new() -> Self { Config { port: 0 } }\n}\n\n"
        "pub fn run(cfg: Config) {}\n"
    )
    hits = extract_symbols(text, "rust")

    assert by_name(hits, "new").scope == "Config"
    assert by_name(hits, "run").scope == ""  # the impl block closed


def test_ruby_indent_scoping():
    text = "class Order\n  def total\n    0\n  end\nend\n\ndef standalone\nend\n"
    hits = extract_symbols(text, "ruby")

    assert by_name(hits, "total").scope == "Order"
    assert by_name(hits, "standalone").scope == ""


def test_nested_class_scope_is_the_innermost():
    text = "export class Outer {\n  run() {}\n}\nexport class Inner {\n  go() {}\n}\n"
    hits = extract_symbols(text, "typescript")

    assert by_name(hits, "run").scope == "Outer"
    assert by_name(hits, "go").scope == "Inner"


def test_commented_out_declarations_are_skipped():
    text = "// class Fake {}\n/* function nope() {} */\nclass Real {}\n"
    hits = extract_symbols(text, "typescript")

    assert names(hits) == ["Real"]


def test_declaration_inside_a_string_is_skipped():
    text = 'const tpl = "class Hidden {}";\nclass Real {}\n'
    hits = extract_symbols(text, "typescript")

    assert names(hits) == ["Real"]


def test_method_named_new_is_kept():
    """``new`` is a keyword in JS but an ordinary method name elsewhere."""
    hits = extract_symbols("impl Config {\n    pub fn new() {}\n}\n", "rust")

    assert "new" in names(hits)


def test_keyword_calls_are_not_declarations():
    text = "if (x) {}\nfor (;;) {}\nwhile (y) {}\n"
    hits = extract_symbols(text, "typescript")

    assert hits == []


def test_unknown_language_returns_nothing():
    assert extract_symbols("def x():\n", "cobol") == []


def test_java_class_and_method():
    text = "public final class Service {\n    public void run(int x) {\n    }\n}\n"
    hits = extract_symbols(text, "java")

    assert "Service" in names(hits)
    assert by_name(hits, "run").scope == "Service"


def test_c_struct_and_function():
    text = "struct point { int x; };\n\nint add(int a, int b)\n{\n    return a + b;\n}\n"
    hits = extract_symbols(text, "c")

    assert "point" in names(hits)
    assert "add" in names(hits)


def test_php_class_and_function():
    text = "<?php\nclass Repo {\n    public function find($id) {\n    }\n}\nfunction helper() {}\n"
    hits = extract_symbols(text, "php")

    assert "Repo" in names(hits)
    assert by_name(hits, "find").scope == "Repo"
