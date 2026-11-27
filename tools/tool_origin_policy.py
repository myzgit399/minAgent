"""Exact-origin egress policy helper — native port of grok's origin model.

Gap this fills: minAgent's egress controls are real but **host-level**:

* ``tools/environments/docker_egress.py`` + ``agent/proxy_sources/iron_proxy.py``
  route sandboxes through a proxy whose allowlist is a list of *domains* (no
  scheme, no port, no per-request decision surface).
* ``apps/desktop/electron/network-policy.ts`` gates by ``hostname`` only.
* ``tools/website_policy.py`` is a domain blocklist.

None models an **exact origin** — ``scheme://host:port`` with deny-over-allow
precedence, strict raw syntax, and a structured allow / deny / ask decision that
a proxy's ``Decider`` can consume. That is grok's ``WebsiteOrigin`` +
``NetworkPolicySnapshot`` (``xai-grok-sandbox/src/network_policy.rs``) and the
``Decider`` (``xai-grok-egress-proxy/src/decider.rs``).

This is a pure structured-policy helper: parse origins, evaluate rules, and
produce a proxy-rule dict. It deliberately does **not** implement sockets, TLS,
or a proxy — the existing iron-proxy plumbing remains the network layer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

# Mirrors the default ports in grok's url::Url::port_or_known_default.
_DEFAULT_PORTS = {"http": 80, "https": 443}
_SCHEMES = frozenset(_DEFAULT_PORTS)


class OriginError(ValueError):
    """Raised for an origin that grok's ``WebsiteOrigin::parse`` would refuse."""


@dataclass(frozen=True, order=True)
class Origin:
    """An exact HTTP(S) origin: lowercase ASCII host + effective nonzero port.

    Equality never includes subdomains, redirects, paths, or a different scheme
    or port — same contract as grok's ``WebsiteOrigin``.
    """

    scheme: str
    hostname: str
    port: int

    def render(self) -> str:
        return f"{self.scheme}://{self.hostname}:{self.port}"

    def __str__(self) -> str:
        return self.render()


def parse_origin(value: str) -> Origin:
    """Parse strict ``http(s)://authority`` (optional trailing ``/``).

    Refuses (like grok): other schemes, userinfo, query/fragment/path content,
    IP literals, wildcards, invalid DNS labels, and port 0. Normalizes case, a
    trailing dot, IDNA, and default ports.
    """
    if not isinstance(value, str):
        raise OriginError("website origin must be a string")
    raw = value.strip()
    if not raw:
        raise OriginError("website origin must not be empty")
    if any(ch in raw for ch in ("@", "?", "#", "*")):
        raise OriginError("website origin must not contain userinfo, query, fragment or wildcards")
    # Only http(s)://authority[/] is valid — no path, no scheme-relative form.
    if "://" not in raw or not any(raw.startswith(s + "://") for s in _SCHEMES):
        raise OriginError("website origin must use exact http(s)://authority syntax")
    scheme, _, authority = raw.partition("://")
    scheme = scheme.lower()
    if "/" in authority:
        rest = authority.split("/", 1)[1]
        authority = authority.split("/", 1)[0]
        if rest.strip("/"):
            raise OriginError("website origin must not contain a path")
    if not authority:
        raise OriginError("website origin must have an authority")

    # urlsplit gives us IDNA + port parsing; keep its authority semantics.
    try:
        parts = urlsplit(f"{scheme}://{authority}")
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise OriginError(f"invalid website origin {value!r}: {exc}") from exc
    if not host:
        raise OriginError("website origin must have a hostname")

    # Reject IP literals (v4 and bracketed/unbracketed v6) and trailing-dot forms
    # that urlsplit may treat as an IP.
    host = host.rstrip(".")
    import ipaddress
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise OriginError("website origin must not use an IP literal")
    try:
        ascii_host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise OriginError(f"invalid website origin hostname {host!r}: {exc}") from exc
    if not ascii_host or len(ascii_host) > 253:
        raise OriginError("invalid website origin hostname")
    for label in ascii_host.split("."):
        if not label or len(label) > 63 or label[0] == "-" or label[-1] == "-":
            raise OriginError(f"invalid website origin hostname {ascii_host!r}")
        if any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in label):
            raise OriginError(f"invalid website origin hostname {ascii_host!r}")
    if port is None:
        port = _DEFAULT_PORTS[scheme]
    if port == 0:
        raise OriginError("website origin port must be nonzero")
    if port > 65535:
        raise OriginError("website origin port out of range")
    return Origin(scheme=scheme, hostname=ascii_host, port=port)


@dataclass(frozen=True)
class Evaluation:
    """Structured decision, mirroring grok's ``WebsiteAction`` + ``Decision``."""

    action: str  # "allow" | "deny" | "ask" (default when neither allow nor deny)
    origin: Origin
    rule: Optional[str] = None  # the exact origin string that matched, if any

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "origin": self.origin.render(), "rule": self.rule}


class ExactOriginPolicy:
    """Immutable exact-origin rules with deny precedence over allow, then default.

    Mirrors grok's ``NetworkPolicySnapshot::evaluate``: deny exact match first,
    then allow exact match, then ``default_action`` (``"ask"`` by default, the
    gate that parks a connection until a Decider answers).
    """

    def __init__(
        self,
        allow: Iterable[str] = (),
        deny: Iterable[str] = (),
        default_action: str = "ask",
    ) -> None:
        if default_action not in ("allow", "deny", "ask"):
            raise ValueError("default_action must be allow/deny/ask")
        self._allow = {parse_origin(o) for o in allow}
        self._deny = {parse_origin(o) for o in deny}
        self.default_action = default_action

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExactOriginPolicy":
        """Build from a config dict ``{"allow": [...], "deny": [...], "default": "ask"}``."""
        if not isinstance(data, dict):
            raise ValueError("policy must be a dict")
        return cls(
            allow=data.get("allow") or (),
            deny=data.get("deny") or (),
            default_action=str(data.get("default", data.get("default_action", "ask"))).lower(),
        )

    def evaluate(self, origin: str | Origin) -> Evaluation:
        parsed = origin if isinstance(origin, Origin) else parse_origin(origin)
        if parsed in self._deny:
            return Evaluation("deny", parsed, parsed.render())
        if parsed in self._allow:
            return Evaluation("allow", parsed, parsed.render())
        return Evaluation(self.default_action, parsed)

    def check_url(self, url: str) -> Evaluation:
        """Evaluate a full URL by reducing it to its exact origin (path ignored)."""
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise OriginError(f"invalid URL {url!r}: {exc}") from exc
        if not parts.hostname:
            raise OriginError(f"URL has no host: {url!r}")
        authority = parts.netloc
        # urlsplit.netloc may carry userinfo; refuse it just like parse_origin.
        return self.evaluate(f"{parts.scheme.lower()}://{authority}".split("@")[-1] if "@" in authority
                             else f"{parts.scheme.lower()}://{authority}")

    def proxy_rules(self) -> dict[str, Any]:
        """Render a structured rule set a proxy/Decider can consume.

        Kept separate from iron-proxy's *domain* allowlist: origins here are
        scheme+host+port exact, so a caller can AND them with the domain-level
        firewall rather than replacing it.
        """
        return {
            "version": 1,
            "allow": sorted(o.render() for o in self._allow),
            "deny": sorted(o.render() for o in self._deny),
            "default": self.default_action,
        }

    def to_json(self) -> str:
        return json.dumps(self.proxy_rules(), ensure_ascii=False)


__all__ = [
    "Origin", "OriginError", "Evaluation", "ExactOriginPolicy", "parse_origin",
]
