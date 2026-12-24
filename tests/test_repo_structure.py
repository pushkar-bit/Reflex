"""Repository structure, documentation, secret hygiene, and CLI smoke tests."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestRepoStructure(unittest.TestCase):
    def test_docs_exist_and_prd_preserved(self) -> None:
        prd_root = (REPO_ROOT / "prd.txt").read_bytes()
        prd_docs = (REPO_ROOT / "docs" / "PRD.md").read_bytes()
        self.assertEqual(prd_docs, prd_root)
        for doc in ("ARCHITECTURE.md", "IMPLEMENTATION_STATUS.md", "ACCEPTANCE_CHECKLIST.md"):
            path = REPO_ROOT / "docs" / doc
            self.assertTrue(path.is_file(), f"Missing docs/{doc}")
            self.assertGreater(path.stat().st_size, 200)

    def test_modular_packages_and_no_monolith(self) -> None:
        self.assertFalse((REPO_ROOT / "agent.py").exists())
        expected_packages = (
            "contracts",
            "runtime",
            "perception",
            "inference",
            "execution",
            "tasks",
            "overlay",
            "telemetry",
            "benchmarks",
        )
        for pkg in expected_packages:
            self.assertTrue(
                (REPO_ROOT / "src" / "reflex" / pkg / "__init__.py").is_file(),
                f"Missing package reflex.{pkg}",
            )
        self.assertTrue((REPO_ROOT / "dashboard").is_dir())
        self.assertTrue((REPO_ROOT / "pyproject.toml").is_file())
        self.assertTrue((REPO_ROOT / "Makefile").is_file())

    def test_gitignore_and_env_template_hygiene(self) -> None:
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for pattern in (".env", ".venv/", "*.sqlite3", "logs/", "recordings/", "*.jsonl"):
            self.assertIn(pattern, gitignore)

        env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        for line in env_example.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key, _, val = stripped.partition("=")
            if any(marker in key.lower() for marker in ("api_key", "secret", "token", "password")):
                self.assertEqual(val.strip(), "", f"Secret value populated in .env.example: {key}")

    def test_cli_status_and_validate_config(self) -> None:
        env = {"PYTHONPATH": str(REPO_ROOT / "src")}
        status_proc = subprocess.run(
            [sys.executable, "-m", "reflex.cli", "status"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(status_proc.stdout)
        self.assertEqual(payload["initial_state"], "IDLE")
        self.assertEqual(payload["latest_frame_capacity"], 1)
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["raw_media_recording"])

        validate_proc = subprocess.run(
            [sys.executable, "-m", "reflex.cli", "validate-config"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("OK: settings valid", validate_proc.stdout)


if __name__ == "__main__":
    unittest.main()
