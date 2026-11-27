"""tree-sitter backend: real AST parity with ``xai-codebase-graph``."""

from __future__ import annotations

import pytest

from engines.CodingEngine import treesitter


def by_name(hits, name):
    return next(hit for hit in hits if hit.name == name)


# ---------------------------------------------------------------------------
# availability
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["python", "javascript", "typescript", "go", "rust"])
def test_installed_grammars_are_available(language):
    assert treesitter.available(language) is True


def test_unknown_language_has_no_grammar():
    assert treesitter.available("cobol") is False
    assert "no tree-sitter" in treesitter.unavailable_reason("cobol")


def test_unavailable_language_returns_no_hits():
    assert treesitter.extract_symbols("def x():\n", "cobol") == []


# ---------------------------------------------------------------------------
# extraction accuracy
# ---------------------------------------------------------------------------


def test_typescript_class_method_and_function():
    text = (
        "// class Fake {}\n"
        "export class Parser {\n"
        "  parse(input: string) {\n"
        "    return input;\n"
        "  }\n"
        "}\n"
        "\n"
        "export function helper(x: string) { return x; }\n"
    )
    hits = treesitter.extract_symbols(text, "typescript")

    assert [hit.name for hit in hits] == ["Parser", "parse", "helper"]
    assert by_name(hits, "parse").kind == "method"
    assert by_name(hits, "parse").scope == "Parser"
    assert by_name(hits, "parse").line == 3


def test_commented_declarations_are_not_nodes():
    text = "// class Fake {}\n/* function nope() {} */\nclass Real {}\n"
    hits = treesitter.extract_symbols(text, "typescript")

    assert [hit.name for hit in hits] == ["Real"]


def test_declaration_inside_a_string_is_not_a_node():
    text = 'const tpl = "class Hidden {}";\nclass Real {}\n'
    hits = treesitter.extract_symbols(text, "typescript")

    assert [hit.name for hit in hits] == ["Real"]


def test_go_struct_interface_and_receiver_method():
    text = (
        "package main\n\n"
        "type Server struct {\n    port int\n}\n\n"
        "type Handler interface{ Serve() }\n\n"
        "type Alias = int\n\n"
        "func (s *Server) Start() {}\n"
    )
    hits = treesitter.extract_symbols(text, "go")

    assert by_name(hits, "Server").kind == "struct"
    assert by_name(hits, "Handler").kind == "interface"
    assert by_name(hits, "Alias").kind == "type"
    assert by_name(hits, "Start").kind == "method"


def test_rust_impl_scope_and_items():
    text = (
        "pub struct Config { pub port: u16 }\n\n"
        "impl Config {\n    pub fn new() -> Self { Config { port: 0 } }\n}\n\n"
        "pub fn run(cfg: Config) {}\n"
    )
    hits = treesitter.extract_symbols(text, "rust")

    assert by_name(hits, "Config").kind == "struct"
    assert by_name(hits, "new").kind == "method"
    assert by_name(hits, "new").scope == "Config"
    assert by_name(hits, "run").scope == ""  # the impl block closed


def test_python_definitions_and_methods():
    text = "class A:\n    def method(self):\n        pass\n\n\ndef top():\n    pass\n"
    hits = treesitter.extract_symbols(text, "python")

    assert by_name(hits, "method").kind == "method"
    assert by_name(hits, "method").scope == "A"
    assert by_name(hits, "top").scope == ""


def test_javascript_arrow_function_assignment():
    text = "const handler = (req) => req;\nclass C {}\n"
    hits = treesitter.extract_symbols(text, "javascript")

    assert "C" in [hit.name for hit in hits]


def test_nested_scopes_are_innermost():
    text = "class Outer {\n  inner() {\n    const f = () => 1;\n  }\n}\n"
    hits = treesitter.extract_symbols(text, "typescript")

    assert by_name(hits, "inner").scope == "Outer"


def test_signature_is_a_single_trimmed_line():
    text = "export function helper(\n  a: number,\n  b: number,\n) { return a + b; }\n"
    hits = treesitter.extract_symbols(text, "typescript")

    signature = by_name(hits, "helper").signature
    assert "\n" not in signature
    assert len(signature) <= 160


def test_syntax_error_still_yields_partial_symbols():
    text = "class Good {}\nfunction broken( {\n"
    hits = treesitter.extract_symbols(text, "typescript")

    assert "Good" in [hit.name for hit in hits]


def test_empty_file_returns_no_hits():
    assert treesitter.extract_symbols("", "typescript") == []


# ---------------------------------------------------------------------------
# graph integration: tree-sitter wins, scanner is the fallback
# ---------------------------------------------------------------------------


def test_graph_uses_the_tree_sitter_backend(tmp_path):
    from engines.CodingEngine.graph import IndexBuilder

    (tmp_path / "a.ts").write_text("export class Parser {\n  parse() {}\n}\n", encoding="utf-8")

    symbols = IndexBuilder().build(tmp_path).symbols

    assert [symbol.name for symbol in symbols] == ["Parser", "parse"]


def test_graph_falls_back_when_no_grammar(tmp_path):
    """Ruby has no grammar installed here — the scanner must answer."""
    from engines.CodingEngine.graph import IndexBuilder

    (tmp_path / "a.rb").write_text("class Order\n  def total\n  end\nend\n", encoding="utf-8")

    symbols = IndexBuilder().build(tmp_path).symbols

    assert {"Order", "total"} <= {symbol.name for symbol in symbols}
