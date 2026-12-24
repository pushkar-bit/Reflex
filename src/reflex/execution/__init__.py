"""Execution subsystem: local policy engine, target validator, serialized executor, verifier."""

from __future__ import annotations

from reflex.execution.approval_gate import ApprovalGate, ApprovalRequest, PolicyEngine, PolicyEvaluation
from reflex.execution.executor import (
    DryRunBackend,
    FixtureDesktopBackend,
    FixtureWidget,
    InputBackend,
    PyAutoGUIBackend,
    SerializedExecutor,
)
from reflex.execution.outcome_verifier import OutcomeVerifier, RecoveryTracker, VerificationOutcome
from reflex.execution.target_validator import TargetValidator, ValidatorConfig

__all__ = [
    "ApprovalGate",
    "ApprovalRequest",
    "DryRunBackend",
    "FixtureDesktopBackend",
    "FixtureWidget",
    "InputBackend",
    "OutcomeVerifier",
    "PolicyEngine",
    "PolicyEvaluation",
    "PyAutoGUIBackend",
    "RecoveryTracker",
    "SerializedExecutor",
    "TargetValidator",
    "ValidatorConfig",
    "VerificationOutcome",
]
