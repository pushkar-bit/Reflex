"""Authoritative local action policy engine and expiring approval gate."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from typing import Optional

from reflex.contracts.actions import ActionProposal
from reflex.contracts.policy import ActionPolicyConfig, PolicyDecision, PolicyRule
from reflex.contracts.time import monotonic_ns


_DECISION_SEVERITY = {
    PolicyDecision.ALLOW: 0,
    PolicyDecision.REQUIRE_APPROVAL: 1,
    PolicyDecision.PAUSE_FOR_USER: 2,
    PolicyDecision.DENY: 3,
}


@dataclass(frozen=True)
class PolicyEvaluation:
    decision: PolicyDecision
    rule_id: str
    reason: str
    category: str


class PolicyEngine:
    """Evaluates ActionProposals locally; model risk labels and screen text are untrusted."""

    def __init__(self, policy: ActionPolicyConfig) -> None:
        self.policy = policy

    def evaluate(
        self,
        proposal: ActionProposal,
        *,
        in_scope: bool = True,
        in_approved_recipe: bool = False,
        context_text: str = "",
    ) -> PolicyEvaluation:
        action_name = proposal.action.value
        # Only inspect the proposal's own action target/text + caller context;
        # never trust advisory_risk to downgrade a rule.
        haystack = " ".join(
            part for part in (proposal.target_description, proposal.text or "", context_text) if part
        ).lower()

        matched: list[PolicyRule] = []
        for rule in self.policy.rules:
            if action_name not in rule.actions:
                continue
            if rule.keywords:
                if any(kw in haystack for kw in rule.keywords):
                    matched.append(rule)
            elif rule.require_in_scope:
                if in_scope:
                    matched.append(rule)
            else:
                matched.append(rule)

        if not matched:
            return PolicyEvaluation(
                decision=self.policy.default_decision,
                rule_id="default_decision",
                reason="No specific policy rule matched; falling back to default decision.",
                category="default",
            )

        # Restrictive rules (DENY > PAUSE_FOR_USER > REQUIRE_APPROVAL > ALLOW) always win.
        winning: Optional[PolicyRule] = None
        for rule in matched:
            effective_decision = rule.decision
            if rule.allowed_only_in_recipe:
                effective_decision = (
                    PolicyDecision.ALLOW if in_approved_recipe else PolicyDecision.REQUIRE_APPROVAL
                )
            if winning is None or _DECISION_SEVERITY[effective_decision] > _DECISION_SEVERITY[winning.decision]:
                winning = PolicyRule(
                    id=rule.id,
                    category=rule.category,
                    description=rule.description,
                    decision=effective_decision,
                    actions=rule.actions,
                    keywords=rule.keywords,
                    require_in_scope=rule.require_in_scope,
                    allowed_only_in_recipe=rule.allowed_only_in_recipe,
                )

        assert winning is not None
        return PolicyEvaluation(
            decision=winning.decision,
            rule_id=winning.id,
            reason=winning.description or f"Matched rule {winning.id}",
            category=winning.category,
        )


@dataclass(frozen=True)
class ApprovalRequest:
    approval_id: str
    proposal: ActionProposal
    reason: str
    rule_id: str
    created_monotonic_ns: int
    expires_monotonic_ns: int
    approved: Optional[bool] = None


class ApprovalGate:
    """Thread-safe approval queue with expiration and revision binding."""

    def __init__(self, timeout_seconds: float = 60.0) -> None:
        self.timeout_ns = int(max(0.001, timeout_seconds) * 1_000_000_000)
        self._lock = threading.Lock()
        self._pending: dict[str, ApprovalRequest] = {}
        self._approved_request_ids: dict[str, tuple[int, int]] = {}  # req_id -> (intent_rev, expires_ns)

    def request_approval(
        self,
        proposal: ActionProposal,
        reason: str,
        rule_id: str,
        now_ns: Optional[int] = None,
    ) -> ApprovalRequest:
        ts = monotonic_ns() if now_ns is None else now_ns
        req = ApprovalRequest(
            approval_id=f"apr-{uuid.uuid4().hex[:10]}",
            proposal=proposal,
            reason=reason,
            rule_id=rule_id,
            created_monotonic_ns=ts,
            expires_monotonic_ns=ts + self.timeout_ns,
        )
        with self._lock:
            self._pending[req.approval_id] = req
        return req

    def list_pending(self, now_ns: Optional[int] = None) -> list[ApprovalRequest]:
        ts = monotonic_ns() if now_ns is None else now_ns
        with self._lock:
            expired = [aid for aid, r in self._pending.items() if ts > r.expires_monotonic_ns]
            for aid in expired:
                self._pending.pop(aid, None)
            return list(self._pending.values())

    def decide(
        self,
        approval_id: str,
        approved: bool,
        now_ns: Optional[int] = None,
    ) -> Optional[ApprovalRequest]:
        ts = monotonic_ns() if now_ns is None else now_ns
        with self._lock:
            req = self._pending.pop(approval_id, None)
            if req is None or ts > req.expires_monotonic_ns:
                return None
            if approved:
                self._approved_request_ids[req.proposal.request_id] = (
                    req.proposal.intent_revision,
                    req.expires_monotonic_ns,
                )
            return ApprovalRequest(
                approval_id=req.approval_id,
                proposal=req.proposal,
                reason=req.reason,
                rule_id=req.rule_id,
                created_monotonic_ns=req.created_monotonic_ns,
                expires_monotonic_ns=req.expires_monotonic_ns,
                approved=approved,
            )

    def is_approved(
        self,
        proposal: ActionProposal,
        now_ns: Optional[int] = None,
    ) -> bool:
        ts = monotonic_ns() if now_ns is None else now_ns
        with self._lock:
            entry = self._approved_request_ids.get(proposal.request_id)
            if entry is None:
                return False
            intent_rev, expires_ns = entry
            if ts > expires_ns or intent_rev != proposal.intent_revision:
                self._approved_request_ids.pop(proposal.request_id, None)
                return False
            return True

    def invalidate_below(self, min_intent_revision: int) -> int:
        with self._lock:
            removed = [
                aid
                for aid, req in self._pending.items()
                if req.proposal.intent_revision < min_intent_revision
            ]
            for aid in removed:
                self._pending.pop(aid, None)
            stale_approved = [
                rid
                for rid, (rev, _) in self._approved_request_ids.items()
                if rev < min_intent_revision
            ]
            for rid in stale_approved:
                self._approved_request_ids.pop(rid, None)
            return len(removed) + len(stale_approved)
