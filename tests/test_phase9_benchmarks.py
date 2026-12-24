"""Phase 9 tests: sequential vs concurrent benchmark harness across all 10 PRD scenarios."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from reflex.benchmarks import DEFAULT_SCENARIOS, export_reports, run_suite


class TestBenchmarkSuite(unittest.TestCase):
    def test_all_ten_scenarios_run_and_concurrent_beats_baseline(self) -> None:
        self.assertEqual(len(DEFAULT_SCENARIOS), 10)
        results = asyncio.run(run_suite(trials=1))
        self.assertEqual(len(results), 20)

        conc = {r.scenario: r for r in results if r.architecture == "concurrent"}
        seq = {r.scenario: r for r in results if r.architecture == "sequential"}

        # Idle screen: 0 model calls on concurrent vs >0 on sequential
        self.assertEqual(conc["idle_desktop"].idle_model_calls, 0)
        self.assertGreater(seq["idle_desktop"].idle_model_calls, 0)

        # Approved recipe: 0 model calls on concurrent
        self.assertEqual(conc["repeat_recipe"].model_calls, 0)
        self.assertGreater(seq["repeat_recipe"].model_calls, 0)

        # Moving target & interruption: 0 stale actions executed on concurrent
        self.assertEqual(conc["moving_target"].stale_actions_executed, 0)
        self.assertGreater(conc["moving_target"].stale_proposals_rejected, 0)
        self.assertEqual(conc["mid_sentence_correction"].stale_actions_executed, 0)
        self.assertLess(conc["mid_sentence_correction"].interruption_to_stop_ms, 100.0)  # type: ignore[arg-type]

        # Open app overlap: concurrent beats sequential total time
        self.assertLess(conc["open_app"].total_time_ms, seq["open_app"].total_time_ms)

        with tempfile.TemporaryDirectory() as tmpdir:
            md_path = Path(tmpdir) / "BENCHMARK_REPORT.md"
            summary = export_reports(results, output_dir=Path(tmpdir), markdown_path=md_path, trials=1)
            self.assertTrue(Path(summary["json_path"]).is_file())
            self.assertTrue(Path(summary["csv_path"]).is_file())
            self.assertTrue(md_path.is_file())
            self.assertIn("synthetic_mock", md_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
