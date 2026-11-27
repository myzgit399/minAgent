"""Tests for the exact-origin egress policy helper (structured, no network code)."""

import json

import pytest

from tools import tool_origin_policy as op


def test_parse_origin_normalization_matches_grok():
    assert op.parse_origin("http://Example.COM") == op.parse_origin("http://example.com:80/")
    assert op.parse_origin("https://example.com.") == op.parse_origin("https://EXAMPLE.com:443")
    assert op.parse_origin("https://EXAMPLE.com:8443").render() == "https://example.com:8443"


@pytest.mark.parametrize("bad", [
    "example.com", "//example.com", "ftp://example.com", "https://user@example.com",
    "https://example.com/path", "https://example.com?x=1", "https://example.com:0",
    "https://127.0.0.1", "https://[::1]", "https://*.example.com", "https://exa mple.com",
    "https://-bad.com", "",
])
def test_parse_origin_refuses_invalid_syntax(bad):
    with pytest.raises(op.OriginError):
        op.parse_origin(bad)


def test_deny_precedence_over_allow():
    policy = op.ExactOriginPolicy(
        allow=["https://api.example.com", "https://example.com"],
        deny=["https://api.example.com"],
    )
    assert policy.evaluate("https://api.example.com").action == "deny"
    assert policy.evaluate("https://example.com").action == "allow"
    # Another scheme or port is a different origin — neither rule applies.
    assert policy.evaluate("http://api.example.com").action == "ask"
    assert policy.evaluate("https://api.example.com:8443").action == "ask"


def test_default_actions():
    assert op.ExactOriginPolicy().evaluate("https://unknown.com").action == "ask"
    assert op.ExactOriginPolicy(default_action="deny").evaluate("https://unknown.com").action == "deny"
    assert op.ExactOriginPolicy(default_action="allow").evaluate("https://unknown.com").action == "allow"
    with pytest.raises(ValueError):
        op.ExactOriginPolicy(default_action="maybe")


def test_from_dict_and_proxy_rules_are_structured():
    policy = op.ExactOriginPolicy.from_dict({
        "allow": ["https://api.example.com"],
        "deny": ["https://evil.example.com"],
        "default": "deny",
    })
    rules = policy.proxy_rules()
    assert rules == {
        "version": 1,
        "allow": ["https://api.example.com:443"],
        "deny": ["https://evil.example.com:443"],
        "default": "deny",
    }
    assert json.loads(policy.to_json()) == rules


def test_check_url_reduces_to_origin_and_rejects_userinfo():
    policy = op.ExactOriginPolicy(allow=["https://api.example.com"])
    assert policy.check_url("https://api.example.com/v1?q=x").action == "allow"
    with pytest.raises(op.OriginError):
        policy.check_url("https://user@api.example.com/")


def test_this_is_not_a_domain_only_policy():
    """Guard: existing docker/website policy is host-only; ours is scheme+port exact."""
    # Distinct origins for the same host must evaluate differently here.
    p = op.ExactOriginPolicy(allow=["https://example.com"])
    assert p.evaluate("https://example.com").action == "allow"
    assert p.evaluate("http://example.com").action == "ask"
    assert p.evaluate("https://example.com:8443").action == "ask"
