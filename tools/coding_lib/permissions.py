"""Permission rules: what an engine may touch, not just how much (PAF §6.3).

Ported from Grok Build's ``xai-grok-permission-rules`` — the rule *model*, not
its 23k lines of config plumbing.  A four-value :class:`PermissionLevel` says
"how much", which cannot express "edits under ``src/`` but never ``vendor/``"
or "``pytest`` is fine, ``rm`` is not".  Rules can.

The model, in one paragraph: a rule is ``(tool, pattern, action)``.  ``tool`` is
``edit`` / ``read`` / ``command`` / ``*``; ``pattern`` is a glob for paths and a
prefix for commands; ``action`` is ``allow`` / ``deny`` / ``ask``.  The **most
specific** matching rule decides — specificity is the count of literal
characters, so ``src/**`` beats ``*``.  Ties are broken by order (later wins),
and ``deny`` beats ``allow`` at equal specificity.  Nothing matching means
``ask``, never a silent allow.

Deterministic and side-effect free: this module only answers questions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, List, Optional, Sequence

from engines.protocol.models import PermissionLevel


class Action(str, Enum):
    """What a rule says about a matching operation."""

    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


class Tool(str, Enum):
    """The operation classes rules can distinguish."""

    READ = "read"
    EDIT = "edit"
    COMMAND = "command"
    ANY = "*"


#: ``deny`` outranks ``ask`` outranks ``allow`` at equal specificity.
_ACTION_RANK = {Action.DENY: 2, Action.ASK: 1, Action.ALLOW: 0}

#: Characters that make a glob literal; used to measure specificity.
_GLOB_CHARS = set("*?[]")


def _literal_length(pattern: str) -> int:
    """Specificity of *pattern* — how many characters are not wildcards."""
    return sum(1 for char in pattern if char not in _GLOB_CHARS)


def _normalise(path: str) -> str:
    """Forward slashes, no leading ``./`` — rules are written posix-style."""
    text = str(path).replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    return text


def _glob_to_regex(pattern: str) -> "re.Pattern[str]":
    """Translate a path glob: ``*``/``?`` stay inside a segment, ``**`` crosses.

    ``fnmatch`` would let ``src/*`` match ``src/deep/a.py`` — wrong for a rule
    that means "directly in src".  A leading ``**/`` is optional, so
    ``**/node_modules/**`` also matches a top-level ``node_modules``.
    """
    out: List[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if pattern[index : index + 2] == "**":
                index += 2
                if pattern[index : index + 1] == "/":
                    out.append("(?:.*/)?")
                    index += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
        index += 1
    return re.compile("^" + "".join(out) + "$")


def _path_matches(pattern: str, target: str) -> bool:
    """Glob match where ``*`` stays inside a segment and ``**`` reaches across."""
    pattern = _normalise(pattern)
    target = _normalise(target)
    if pattern in {"*", "**"}:
        return True
    if _glob_to_regex(pattern).match(target):
        return True
    # ``src/**`` must also match ``src`` itself.
    if pattern.endswith("/**") and target == pattern[:-3]:
        return True
    return False


def _command_matches(pattern: str, command: str) -> bool:
    """A command rule is a *prefix*: ``pytest`` allows ``pytest -q tests/``.

    Matched on token boundaries so ``pytest`` does not allow ``pytest-evil``.
    """
    pattern = pattern.strip()
    command = command.strip()
    if pattern in {"*", "**"}:
        return True
    if command == pattern:
        return True
    if not command.startswith(pattern):
        return False
    return command[len(pattern)] in " \t"


@dataclass(frozen=True)
class Rule:
    """One permission rule."""

    tool: str
    pattern: str
    action: Action
    reason: str = ""

    def __post_init__(self) -> None:
        # ``str(Tool.COMMAND)`` is "Tool.COMMAND" under ``(str, Enum)`` — take
        # the value, or every rule silently stops matching.
        tool = getattr(self.tool, "value", self.tool)
        object.__setattr__(self, "tool", str(tool).strip().lower() or "*")
        object.__setattr__(self, "pattern", str(self.pattern).strip() or "*")
        if not isinstance(self.action, Action):
            object.__setattr__(self, "action", Action(str(self.action).lower()))

    @property
    def specificity(self) -> int:
        return _literal_length(self.pattern)

    def matches(self, tool: str, target: str) -> bool:
        if self.tool not in {Tool.ANY.value, str(tool).lower()}:
            return False
        if self.tool == Tool.COMMAND.value:
            return _command_matches(self.pattern, target)
        return _path_matches(self.pattern, target)

    def wire(self) -> dict:
        return {
            "tool": self.tool,
            "pattern": self.pattern,
            "action": self.action.value,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Verdict:
    """The answer for one operation, with the rule that produced it."""

    action: Action
    tool: str
    target: str
    rule: Optional[Rule] = None
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.action is Action.ALLOW

    @property
    def needs_approval(self) -> bool:
        return self.action is Action.ASK

    def wire(self) -> dict:
        return {
            "action": self.action.value,
            "allowed": self.allowed,
            "needs_approval": self.needs_approval,
            "tool": self.tool,
            "target": self.target,
            "rule": self.rule.wire() if self.rule else None,
            "reason": self.reason,
        }


class PermissionDenied(RuntimeError):
    """Raised when a denied operation is attempted anyway."""


@dataclass
class PermissionPolicy:
    """An ordered rule set; the most specific match decides."""

    rules: List[Rule] = field(default_factory=list)
    #: Applied when no rule matches.  ``ask`` — never a silent allow.
    default: Action = Action.ASK

    def __post_init__(self) -> None:
        if not isinstance(self.default, Action):
            self.default = Action(str(self.default).lower())

    # -- construction ----------------------------------------------------
    @classmethod
    def from_config(cls, rules: Iterable[object], *, default: str = "ask") -> "PermissionPolicy":
        """Build from config data: ``[{"tool", "pattern", "action", "reason"}]``.

        Accepts either :class:`Rule` instances or plain dicts, so a policy can
        come from ``config.yaml`` without an import cycle.
        """
        parsed: List[Rule] = []
        for entry in rules:
            if isinstance(entry, Rule):
                parsed.append(entry)
                continue
            if not isinstance(entry, dict):
                raise ValueError(f"permission rule must be an object, got {type(entry).__name__}")
            parsed.append(
                Rule(
                    tool=str(entry.get("tool") or "*"),
                    pattern=str(entry.get("pattern") or "*"),
                    action=Action(str(entry.get("action") or "ask").lower()),
                    reason=str(entry.get("reason") or ""),
                )
            )
        return cls(rules=parsed, default=Action(str(default).lower()))

    def with_rules(self, *rules: Rule) -> "PermissionPolicy":
        """Return a copy with *rules* appended (later wins at equal specificity)."""
        return PermissionPolicy(rules=[*self.rules, *rules], default=self.default)

    # -- evaluation ------------------------------------------------------
    def evaluate(self, tool: str, target: str) -> Verdict:
        """Decide *tool* on *target*.

        Most specific rule wins; ties go to the later rule, and ``deny`` beats
        ``allow`` at equal specificity (an operator's blocklist should not be
        defeated by a sloppy allow).
        """
        best: Optional[Rule] = None
        best_key: tuple[int, int] = (-1, -1)
        for position, rule in enumerate(self.rules):
            if not rule.matches(tool, target):
                continue
            key = (rule.specificity, position)
            if best is None:
                best, best_key = rule, key
                continue
            if rule.specificity > best.specificity:
                best, best_key = rule, key
            elif rule.specificity == best.specificity:
                # Same specificity: deny > ask > allow, then later wins.
                if _ACTION_RANK[rule.action] > _ACTION_RANK[best.action]:
                    best, best_key = rule, key
                elif _ACTION_RANK[rule.action] == _ACTION_RANK[best.action] and position > best_key[1]:
                    best, best_key = rule, key

        if best is None:
            return Verdict(
                action=self.default,
                tool=tool,
                target=target,
                reason=(
                    "no rule matches; default is ask"
                    if self.default is Action.ASK
                    else f"no rule matches; default is {self.default.value}"
                ),
            )
        return Verdict(
            action=best.action,
            tool=tool,
            target=target,
            rule=best,
            reason=best.reason or f"matched {best.tool}:{best.pattern}",
        )

    def require(self, tool: str, target: str) -> Verdict:
        """``evaluate`` but raise on ``deny`` — for call sites that must not continue."""
        verdict = self.evaluate(tool, target)
        if verdict.action is Action.DENY:
            raise PermissionDenied(f"{tool} on {target!r} is denied: {verdict.reason}")
        return verdict

    def wire(self) -> dict:
        return {"rules": [rule.wire() for rule in self.rules], "default": self.default.value}


# ---------------------------------------------------------------------------
# the four presets — what a PermissionLevel means as rules
# ---------------------------------------------------------------------------

#: Paths that are never source: generated, vendored, or build output.
_ALWAYS_DENY = (
    ".git/**",
    "**/node_modules/**",
    "**/.venv/**",
    "**/venv/**",
    "**/__pycache__/**",
    "**/dist/**",
    "**/build/**",
    "**/target/**",
)

#: Commands that destroy state; a build/test runner must never reach them.
_DESTRUCTIVE_COMMANDS = (
    "rm",
    "rmdir",
    "del",
    "format",
    "mkfs",
    "dd",
    "shutdown",
    "reboot",
    "git push",
    "git reset --hard",
    "git clean",
)

#: Command prefixes a build/test runner may execute.
_BUILD_COMMANDS = (
    "python -m pytest",
    "python -m unittest",
    "pytest",
    "npm test",
    "npm run build",
    "npm run lint",
    "pnpm test",
    "pnpm build",
    "yarn test",
    "cargo test",
    "cargo build",
    "cargo check",
    "cargo clippy",
    "go test",
    "go build",
    "go vet",
    "make",
    "tox",
    "nox",
    "ruff",
    "mypy",
    "eslint",
    "tsc",
)


def _base_rules() -> List[Rule]:
    return [
        Rule(Tool.READ, "*", Action.ALLOW, "reads are always safe"),
        *(Rule(Tool.EDIT, pattern, Action.DENY, "not source: generated or vendored") for pattern in _ALWAYS_DENY),
        *(Rule(Tool.COMMAND, pattern, Action.DENY, "destructive command") for pattern in _DESTRUCTIVE_COMMANDS),
    ]


def _build_rules() -> List[Rule]:
    return [Rule(Tool.COMMAND, pattern, Action.ALLOW, "build/test command") for pattern in _BUILD_COMMANDS]


def policy_for(level: PermissionLevel) -> PermissionPolicy:
    """The default policy for a :class:`PermissionLevel`.

    ``full_development`` still denies the destructive list and the generated
    paths — "full" widens *what source you may touch*, never *whether the
    sandbox holds*.
    """
    rules = _base_rules()

    if level is PermissionLevel.READ_ONLY:
        return PermissionPolicy(rules=rules, default=Action.DENY)

    if level is PermissionLevel.PLAN:
        return PermissionPolicy(rules=rules, default=Action.DENY)

    if level is PermissionLevel.CONTROLLED_EDIT:
        rules.append(Rule(Tool.EDIT, "*", Action.ASK, "edits need approval at this level"))
        return PermissionPolicy(rules=rules, default=Action.ASK)

    if level is PermissionLevel.BUILD_AND_TEST:
        rules.append(Rule(Tool.EDIT, "*", Action.ASK, "edits need approval at this level"))
        rules.extend(_build_rules())
        return PermissionPolicy(rules=rules, default=Action.ASK)

    # full_development
    rules.append(Rule(Tool.EDIT, "*", Action.ALLOW, "full development"))
    rules.extend(_build_rules())
    return PermissionPolicy(rules=rules, default=Action.ASK)


__all__ = [
    "Action",
    "PermissionDenied",
    "PermissionPolicy",
    "Rule",
    "Tool",
    "Verdict",
    "policy_for",
]
