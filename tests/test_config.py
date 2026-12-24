"""Unit tests for configuration loading, action policy loading, and secret redaction."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reflex.config import (
    load_action_policy,
    load_settings,
    redact_secrets,
)
from reflex.contracts.policy import PolicyDecision


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestConfigAndPolicy(unittest.TestCase):
    def test_default_settings_safe_defaults(self) -> None:
        settings = load_settings(REPO_ROOT / "config" / "settings.yaml", env={})
        self.assertEqual(settings.runtime.mode, "dry_run")
        self.assertEqual(settings.runtime.target_fps, 30)
        self.assertEqual(settings.runtime.latest_frame_capacity, 1)
        self.assertTrue(settings.execution.dry_run)
        self.assertTrue(settings.execution.require_explicit_live_activation)
        self.assertFalse(settings.persistence.record_raw_screenshots)
        self.assertFalse(settings.persistence.record_raw_audio)
        self.assertEqual(settings.server.host, "127.0.0.1")

    def test_env_overrides(self) -> None:
        settings = load_settings(
            REPO_ROOT / "config" / "settings.yaml",
            env={
                "REFLEX_MODE": "observe_only",
                "REFLEX_MODEL_PROVIDER": "anthropic",
                "REFLEX_MODEL_ID": "claude-test",
                "REFLEX_WS_PORT": "9001",
                "REFLEX_RECORD_RAW_MEDIA": "true",
            },
        )
        self.assertEqual(settings.runtime.mode, "observe_only")
        self.assertEqual(settings.inference.provider, "anthropic")
        self.assertEqual(settings.inference.model_id, "claude-test")
        self.assertEqual(settings.server.port, 9001)
        self.assertTrue(settings.persistence.record_raw_screenshots)
        self.assertTrue(settings.persistence.record_raw_audio)

    def test_live_mode_conflicts_with_dry_run(self) -> None:
        with self.assertRaises(ValueError):
            load_settings(
                REPO_ROOT / "config" / "settings.yaml",
                env={"REFLEX_MODE": "live"},
            )

    def test_non_loopback_host_rejected(self) -> None:
        with self.assertRaises(ValueError):
            load_settings(
                REPO_ROOT / "config" / "settings.yaml",
                env={"REFLEX_WS_HOST": "0.0.0.0"},
            )

    def test_invalid_latest_frame_capacity_rejected(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as tmp:
            tmp.write("runtime:\n  latest_frame_capacity: 5\n")
            tmp_path = Path(tmp.name)
        try:
            with self.assertRaises(ValueError):
                load_settings(tmp_path, env={})
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_default_action_policy_rules(self) -> None:
        policy = load_action_policy(REPO_ROOT / "config" / "action_policy.yaml")
        self.assertEqual(policy.version, 1)
        self.assertEqual(policy.default_decision, PolicyDecision.REQUIRE_APPROVAL)
        by_category = {r.category: r for r in policy.rules}
        self.assertEqual(by_category["credentials"].decision, PolicyDecision.PAUSE_FOR_USER)
        self.assertEqual(by_category["system_permissions"].decision, PolicyDecision.PAUSE_FOR_USER)
        self.assertEqual(by_category["financial_transaction"].decision, PolicyDecision.DENY)
        self.assertEqual(by_category["send_message"].decision, PolicyDecision.REQUIRE_APPROVAL)
        self.assertEqual(by_category["delete_files"].decision, PolicyDecision.REQUIRE_APPROVAL)
        self.assertTrue(by_category["terminal_command"].allowed_only_in_recipe)

    def test_redact_secrets(self) -> None:
        redacted = redact_secrets(
            {
                "api_key": "sk-secret-value",
                "nested": {"ws_token": "tok-123", "model": "mock"},
                "empty_password": "",
                "tokens_input": 1234,
                "tokens_output": 56,
                "tokens_in": 12,
                "tokens_out": 34,
            }
        )
        self.assertEqual(redacted["api_key"], "[REDACTED]")
        self.assertEqual(redacted["nested"]["ws_token"], "[REDACTED]")
        self.assertEqual(redacted["nested"]["model"], "mock")
        self.assertEqual(redacted["empty_password"], "")
        self.assertEqual(redacted["tokens_input"], 1234)
        self.assertEqual(redacted["tokens_output"], 56)
        self.assertEqual(redacted["tokens_in"], 12)
        self.assertEqual(redacted["tokens_out"], 34)


if __name__ == "__main__":
    unittest.main()
