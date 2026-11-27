"""Tests for the content-hash anchored editing tool (native port of grok hashline)."""

import json

import pytest

from tools import tool_hashline as th


# ── algorithm parity with grok's util/hash.rs ──────────────────────────────

def test_fnv1a_32_matches_rust_offset_and_determinism():
    assert th.fnv1a_32(b"") == 2_166_136_261  # FNV offset basis
    assert th.fnv1a_32(b"hello world") == th.fnv1a_32(b"hello world")
    assert th.fnv1a_32(b"hello") != th.fnv1a_32(b"world")


def test_line_hash_whitespace_normalization():
    # Same three cases as hash.rs tests: indentation, trailing, internal collapse.
    for variant in ("    let x = 1;", "  let x = 1;", "\tlet x = 1;", "let x = 1;   ", "let  x  =  1;"):
        assert th.encode_hash(th.line_hash(variant)) == th.encode_hash(th.line_hash("let x = 1;"))
    # Token boundaries and content changes stay distinct.
    assert th.line_hash("return x") != th.line_hash("returnx")
    assert th.line_hash("let x = 1;") != th.line_hash("let y = 1;")
    # Empty / whitespace-only lines hash identically.
    assert th.line_hash("") == th.line_hash("   ") == th.line_hash("\t\t")


def test_encode_hash_shape():
    h = th.fnv1a_32(b"test")
    for n in (1, 2, 3, 4):
        enc = th.encode_hash(h, n)
        assert len(enc) == n and all("a" <= c <= "z" for c in enc)
    with pytest.raises(ValueError):
        th.encode_hash(h, 0)
    with pytest.raises(ValueError):
        th.encode_hash(h, 5)


# ── anchor parsing / validation ────────────────────────────────────────────

def test_parse_anchor_valid_and_invalid():
    a = th.ParsedAnchor.parse("22:abc")
    assert a and a.line == 22 and a.local == "abc" and a.context is None
    b = th.ParsedAnchor.parse("22:abc:rst")
    assert b and b.context == "rst" and b.render() == "22:abc:rst"
    for bad in ("0:abc", "abc:22", "22:ABC", "22:", "::", "22:ab1", "22:abc:"):
        assert th.ParsedAnchor.parse(bad) is None


def test_split_and_join_roundtrip_crlf_and_bom():
    for content in ("a\nb\n", "a\r\nb\r\n", "a\rb\r", "\ufeffa\nb", ""):
        lines, nl, bom = th.split_file_lines(content)
        assert th.join_file_lines(lines, nl, bom) == content


# ── shifted-anchor recovery ────────────────────────────────────────────────

def test_find_shifted_found_after_inserting_a_line():
    # "b" used to be line 2; a line was inserted above it, so it is now line 3.
    lines = ["new", "a", "b", "c"]
    anchor = th.ParsedAnchor.parse(f"2:{th.encode_hash(th.line_hash('b'))}")
    result = th.find_shifted(anchor, lines, search_radius=5)
    assert result.status == "found" and result.new_line == 3


def test_find_shifted_rejects_ambiguous_duplicates():
    # Anchor claims line 3 (which is "y") but carries the hash of "dup" —
    # two nearby lines match, so recovery must refuse to guess.
    lines = ["x", "dup", "y", "z", "dup", "w"]
    anchor = th.ParsedAnchor.parse(f"3:{th.encode_hash(th.line_hash('dup'))}")
    result = th.find_shifted(anchor, lines, search_radius=10)
    assert result.status == "ambiguous" and set(result.candidates) == {2, 5}


def test_find_shifted_not_found_when_content_changed():
    anchor = th.ParsedAnchor.parse("2:zzz")
    assert th.find_shifted(anchor, ["a", "b", "c"]).status == "not_found"


# ── the tool ────────────────────────────────────────────────────────────────

def test_anchors_then_edit_replaces_the_right_line(tmp_path):
    p = tmp_path / "sample.py"
    p.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    listed = json.loads(th.hashline_anchors(str(p)))
    assert listed["line_count"] == 4  # trailing newline -> empty line 4
    beta_anchor = listed["anchors"][1].split(" → ")[0]
    result = json.loads(th.hashline_edit(str(p), [{"anchor": beta_anchor, "new": "BETA"}]))
    assert result["success"] and result["edits_applied"][0]["line"] == 2
    assert p.read_text(encoding="utf-8") == "alpha\nBETA\ngamma\n"


def test_edit_recovers_after_line_number_drift(tmp_path):
    p = tmp_path / "drift.py"
    p.write_text("a\nb\nc\n", encoding="utf-8")
    anchor = th.anchor_for("b", 2)  # "b" used to be line 2
    p.write_text("new\na\nb\nc\n", encoding="utf-8")  # now line 3
    result = json.loads(th.hashline_edit(str(p), [{"anchor": anchor, "new": "B"}]))
    assert result["success"] and result["edits_applied"][0]["shifted"] is True
    assert p.read_text(encoding="utf-8") == "new\na\nB\nc\n"


def test_stale_anchor_is_rejected_without_writing(tmp_path):
    p = tmp_path / "stale.py"
    p.write_text("a\nb\nc\n", encoding="utf-8")
    anchor = th.anchor_for("b", 2)
    p.write_text("a\nCHANGED\nc\n", encoding="utf-8")
    result = json.loads(th.hashline_edit(str(p), [{"anchor": anchor, "new": "X"}]))
    assert "error" in result and "stale" in result["error"]
    assert p.read_text(encoding="utf-8") == "a\nCHANGED\nc\n"


def test_ambiguous_anchor_is_rejected(tmp_path):
    p = tmp_path / "ambig.py"
    p.write_text("a\ndup\nc\ndup\ne\n", encoding="utf-8")
    # Claim the anchor is line 3 ("c") but carry "dup"'s hash: two nearby lines
    # match, so the tool must refuse rather than edit the wrong duplicate.
    anchor = f"3:{th.encode_hash(th.line_hash('dup'))}"
    result = json.loads(th.hashline_edit(str(p), [{"anchor": anchor, "new": "X"}]))
    assert "error" in result and "ambiguous" in result["error"]
    assert p.read_text(encoding="utf-8") == "a\ndup\nc\ndup\ne\n"


def test_old_guard_prevents_editing_a_changed_file(tmp_path):
    p = tmp_path / "guard.py"
    p.write_text("a\nb\nc\n", encoding="utf-8")
    anchor = th.anchor_for("b", 2)
    result = json.loads(th.hashline_edit(str(p), [{"anchor": anchor, "old": "SOMETHING ELSE", "new": "X"}]))
    assert "error" in result and "'old' does not match" in result["error"]
    assert p.read_text(encoding="utf-8") == "a\nb\nc\n"


def test_dry_run_preserves_crlf_and_bom_without_writing(tmp_path):
    p = tmp_path / "win.py"
    original = "\ufeffa\r\nb\r\nc\r\n"
    p.write_bytes(original.encode("utf-8"))
    anchor = th.anchor_for("b", 2)
    result = json.loads(th.hashline_edit(str(p), [{"anchor": anchor, "new": "B"}], dry_run=True))
    assert result["success"] and result["dry_run"] is True
    assert p.read_bytes().decode("utf-8") == original  # untouched
    result = json.loads(th.hashline_edit(str(p), [{"anchor": anchor, "new": "B"}]))
    assert result["newline"] == "'\\r\\n'"
    assert p.read_bytes().decode("utf-8") == "\ufeffa\r\nB\r\nc\r\n"


def test_multi_line_replacement_and_bottom_up_application(tmp_path):
    p = tmp_path / "multi.py"
    p.write_text("a\nb\nc\nd\ne\n", encoding="utf-8")
    edits = [
        {"anchor": th.anchor_for("b", 2), "new": "B1\nB2", "count": 2},  # lines 2-3
        {"anchor": th.anchor_for("e", 5), "new": "E"},
    ]
    result = json.loads(th.hashline_edit(str(p), edits))
    assert result["success"] and len(result["edits_applied"]) == 2
    assert p.read_text(encoding="utf-8") == "a\nB1\nB2\nd\nE\n"


def test_overlapping_edits_are_rejected(tmp_path):
    p = tmp_path / "overlap.py"
    p.write_text("a\nb\nc\nd\n", encoding="utf-8")
    edits = [
        {"anchor": th.anchor_for("b", 2), "new": "X", "count": 2},
        {"anchor": th.anchor_for("c", 3), "new": "Y"},
    ]
    result = json.loads(th.hashline_edit(str(p), edits))
    assert "error" in result and "overlap" in result["error"]
    assert p.read_text(encoding="utf-8") == "a\nb\nc\nd\n"


def test_bad_anchor_and_missing_file_errors(tmp_path):
    assert "error" in json.loads(th.hashline_edit(str(tmp_path / "none.py"), [{"anchor": "22:abc", "new": "x"}]))
    p = tmp_path / "ok.py"
    p.write_text("a\n", encoding="utf-8")
    for bad in ("garbage", "22:ABC", "22:", ""):
        result = json.loads(th.hashline_edit(str(p), [{"anchor": bad, "new": "x"}]))
        assert "error" in result and "malformed anchor" in result["error"]


def test_registry_exposes_hashline_edit():
    from tools.registry import registry
    assert "hashline_edit" in registry.get_all_tool_names()
