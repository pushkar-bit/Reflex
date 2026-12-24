"""Typed contracts for local action policy rules and decisions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Tuple


class PolicyDecision(str, Enum):
    """Authoritative local policy decision overriding model advisory risk labels."""

    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    PAUSE_FOR_USER = "pause_for_user"
    DENY = "deny"


@dataclass(frozen=True)
class PolicyRule:
    """Single declarative safety policy rule loaded from action_policy.yaml."""

    id: str
    category: str
    description: str
    decision: PolicyDecision
    actions: Tuple[str, ...]
    keywords: Tuple[str, ...] = ()
    require_in_scope: bool = False
    allowed_only_in_recipe: bool = False

    def __post_init__(self) -> None:
        if not self.id or not self.category:
            raise ValueError("PolicyRule id and category must be non-empty")
        if not self.actions:
            raise ValueError(f"PolicyRule '{self.id}' must declare at least one action")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PolicyRule:
        return cls(
            id=str(data["id"]),
            category=str(data["category"]),
            description=str(data.get("description", "")),
            decision=PolicyDecision(data["decision"]),
            actions=tuple(str(a) for a in data.get("actions", ())),
            keywords=tuple(str(k).lower() for k in data.get("keywords", ())),
            require_in_scope=bool(data.get("require_in_scope", False)),
            allowed_only_in_recipe=bool(data.get("allowed_only_in_recipe", False)),
        )


@dataclass(frozen=True)
class ActionPolicyConfig:
    """Versioned collection of local action policy rules."""

    version: int
    default_decision: PolicyDecision
    rules: Tuple[PolicyRule, ...]

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError(f"Policy version must be >= 1, got {self.version}")
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"Duplicate policy rule id: {rule.id}")
            seen.add(rule.id)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ActionPolicyConfig:
        return cls(
            version=int(data["version"]),
            default_decision=PolicyDecision(data["default_decision"]),
            rules=tuple(PolicyRule.from_dict(r) for r in data.get("rules", ())),
        )
