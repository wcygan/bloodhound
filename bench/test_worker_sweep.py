"""Unit tests for the Bloodhound #78 worker-budget sweep harness."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import worker_sweep as ws


def _make_record(**overrides) -> ws.WaveRecord:
    base = dict(
        budget=8,
        schedule="idle",
        control_mode="host_pool",
        host_pool_width=8,
        batch_max_workers=0,
        corpus_mode="resident",
        trial_index=0,
        wave_index=0,
        phase="baseline",
        competitors=0,
        bytes_total=100_000_000,
        wall_ns=50_000_000,
        decode_ns=40_000_000,
        prep_ns=5_000_000,
        merge_ns=5_000_000,
        cpu_user_s=0.32,
        cpu_sys_s=0.04,
        peak_rss_bytes=512 * 1024 * 1024,
        page_ins=0,
        observed_worker_count=8,
        worker_min_ns=10_000_000,
        worker_p50_ns=12_000_000,
        worker_max_ns=15_000_000,
        segment_count=24,
        fallback_sequential=False,
        segment_heap_allocs=1000,
        segment_heap_bytes=409600,
        peak_scratch_bytes=16384,
        output_order_ok=True,
        parity_ok=True,
        determinism_ok=True,
        alloc_budget_ok=True,
        is_warmup=False,
        policy="fixed",
        order_position=0,
    )
    base.update(overrides)
    return ws.WaveRecord(**base)


class ScheduleAndCorpusTests(unittest.TestCase):
    def test_resident_corpus_cycles_12_over_188_anonymously(self):
        entries = ws.build_anonymous_corpus("resident", total_entries=188, resident_count=12)
        self.assertEqual(len(entries), 188)
        self.assertEqual(len(set(entries)), 12)
        self.assertEqual(entries[0], entries[12])
        self.assertTrue(all(e.startswith("input_") and "/" not in e and ".dem" not in e for e in entries))

    def test_distinct_corpus_has_188_unique_ids(self):
        entries = ws.build_anonymous_corpus("distinct", total_entries=188)
        self.assertEqual(len(entries), 188)
        self.assertEqual(len(set(entries)), 188)

    def test_idle_steady_and_toggled_schedules(self):
        idle = ws.generate_schedule("idle", total_entries=188, window_size=6)
        self.assertEqual(len(idle), 32)  # 31 * 6 + 2
        self.assertEqual(len(idle[-1].input_ids), 2)
        self.assertTrue(all(w.competitors == 0 and w.phase == "baseline" for w in idle))

        steady = ws.generate_schedule("steady", total_entries=188, window_size=6, steady_competitors=8)
        self.assertEqual(len(steady), 32)
        self.assertTrue(all(w.competitors == 8 and w.phase == "contended" for w in steady))

        toggled = ws.generate_schedule(
            "toggled",
            total_entries=188,
            window_size=6,
            toggled_competitors=12,
            toggle_period=4,
        )
        self.assertEqual([w.competitors for w in toggled[:12]], [0, 0, 0, 0, 12, 12, 12, 12, 0, 0, 0, 0])
        self.assertEqual([w.phase for w in toggled[:12]], [
            "baseline", "baseline", "baseline", "baseline",
            "contended", "contended", "contended", "contended",
            "recovery", "recovery", "recovery", "recovery",
        ])

    def test_invalid_schedule_parameters_rejected(self):
        with self.assertRaises(ValueError):
            ws.generate_schedule("burst")
        with self.assertRaises(ValueError):
            ws.generate_schedule("idle", window_size=0)
        with self.assertRaises(ValueError):
            ws.generate_schedule("toggled", toggle_period=0)
        with self.assertRaises(ValueError):
            ws.generate_schedule("steady", steady_competitors=-1)


class AlternatingPlanTests(unittest.TestCase):
    def test_alternating_order_after_warmup(self):
        plan = ws.build_sweep_plan(
            budgets=(4, 8, 12, 18),
            schedules=("idle",),
            warmup_trials=1,
            measured_trials=3,
            control_mode="host_pool",
        )
        by_trial = {}
        for item in plan:
            by_trial.setdefault(item.trial_index, []).append((item.budget, item.is_warmup))

        self.assertEqual(by_trial[0], [(4, True), (8, True), (12, True), (18, True)])
        self.assertEqual(by_trial[1], [(4, False), (8, False), (12, False), (18, False)])
        self.assertEqual(by_trial[2], [(18, False), (12, False), (8, False), (4, False)])
        self.assertEqual(by_trial[3], [(4, False), (8, False), (12, False), (18, False)])

    def test_host_pool_vs_max_workers_only_separation(self):
        hp = ws.resolve_worker_controls(4, "host_pool", fixed_host_pool=18)
        mw = ws.resolve_worker_controls(4, "max_workers_only", fixed_host_pool=18)
        self.assertEqual(hp, (4, 0))
        self.assertEqual(mw, (18, 4))


class WorkerValidationTests(unittest.TestCase):
    def test_host_pool_exact_match_passes(self):
        res = ws.validate_worker_participation(
            host_pool_width=8, batch_max_workers=0, observed_worker_count=8, segment_count=20
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.expected_cap, 8)
        self.assertEqual(res.mismatches, ())
        self.assertEqual(res.warnings, ())

    def test_detects_max_workers_not_enforced_in_wide_pool(self):
        res = ws.validate_worker_participation(
            host_pool_width=18, batch_max_workers=4, observed_worker_count=17, segment_count=30
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.expected_cap, 4)
        self.assertIn("max_workers_not_enforced", res.mismatches)

    def test_detects_exceeded_host_pool(self):
        res = ws.validate_worker_participation(
            host_pool_width=4, batch_max_workers=0, observed_worker_count=6, segment_count=20
        )
        self.assertFalse(res.ok)
        self.assertIn("exceeded_host_pool", res.mismatches)

    def test_warns_on_under_utilized_pool_when_segments_sufficient(self):
        res = ws.validate_worker_participation(
            host_pool_width=18, batch_max_workers=0, observed_worker_count=9, segment_count=30
        )
        self.assertTrue(res.ok)
        self.assertIn("under_utilized_pool", res.warnings)

    def test_detects_missing_worker_count_when_segments_ran(self):
        res = ws.validate_worker_participation(
            host_pool_width=8, batch_max_workers=0, observed_worker_count=0, segment_count=10
        )
        self.assertFalse(res.ok)
        self.assertIn("missing_worker_count", res.mismatches)


class MetricsAndRecoveryTests(unittest.TestCase):
    def test_percentile_and_rss_normalization(self):
        self.assertAlmostEqual(ws.percentile([10.0, 20.0, 30.0, 40.0], 50.0), 25.0)
        self.assertAlmostEqual(ws.percentile([10.0, 20.0, 30.0, 40.0], 95.0), 38.5)
        self.assertEqual(ws.rss_to_bytes(4096, platform="darwin"), 4096)
        self.assertEqual(ws.rss_to_bytes(4096, platform="linux"), 4096 * 1024)

    def test_wave_record_derived_metrics(self):
        rec = _make_record(bytes_total=200_000_000, wall_ns=100_000_000, cpu_user_s=1.0, cpu_sys_s=0.2)
        self.assertAlmostEqual(rec.throughput_gb_s, 2.0)
        self.assertAlmostEqual(rec.cpu_s, 1.2)
        self.assertAlmostEqual(rec.effective_cores, 12.0)
        self.assertAlmostEqual(rec.straggler_ratio, 1.25)

    def test_post_contention_recovery_metrics(self):
        recs = [
            # Baseline waves: 100 ms
            _make_record(schedule="toggled", wave_index=0, phase="baseline", decode_ns=100_000_000),
            _make_record(schedule="toggled", wave_index=1, phase="baseline", decode_ns=100_000_000),
            # Contended waves: 165 ms (+65%)
            _make_record(schedule="toggled", wave_index=2, phase="contended", competitors=12, decode_ns=165_000_000),
            _make_record(schedule="toggled", wave_index=3, phase="contended", competitors=12, decode_ns=165_000_000),
            # Recovery: wave 4 still warm/elevated (120 ms), wave 5 recovers (102 ms <= 105 ms)
            _make_record(schedule="toggled", wave_index=4, phase="recovery", decode_ns=120_000_000),
            _make_record(schedule="toggled", wave_index=5, phase="recovery", decode_ns=102_000_000),
        ]
        m = ws.compute_recovery_metrics(recs, tolerance=0.05)
        self.assertTrue(m["applicable"])
        self.assertAlmostEqual(m["baseline_p50_ms"], 100.0)
        self.assertAlmostEqual(m["contended_p50_ms"], 165.0)
        self.assertAlmostEqual(m["contended_slowdown_pct"], 65.0)
        self.assertAlmostEqual(m["recovery_first_wave_ms"], 120.0)
        self.assertEqual(m["waves_to_recover"], 2)
        self.assertTrue(m["recovered"])

    def test_unrecovered_episode_is_flagged(self):
        recs = [
            _make_record(schedule="toggled", wave_index=0, phase="baseline", decode_ns=100_000_000),
            _make_record(schedule="toggled", wave_index=1, phase="contended", competitors=12, decode_ns=160_000_000),
            _make_record(schedule="toggled", wave_index=2, phase="recovery", decode_ns=130_000_000),
            _make_record(schedule="toggled", wave_index=3, phase="recovery", decode_ns=125_000_000),
        ]
        m = ws.compute_recovery_metrics(recs, tolerance=0.05)
        self.assertTrue(m["applicable"])
        self.assertFalse(m["recovered"])
        self.assertIsNone(m["waves_to_recover"])

    def test_idle_schedule_recovery_not_applicable(self):
        recs = [_make_record(schedule="idle", wave_index=0, phase="baseline")]
        self.assertFalse(ws.compute_recovery_metrics(recs)["applicable"])


class PrivacyScrubbingTests(unittest.TestCase):
    def test_scrubs_paths_assets_and_steamids(self):
        raw = (
            "failed reading /Users/alice/demos/match_final.dem and "
            "C:\\Users\\bob\\de_mirage.nav for ~/cache/test.bhc player 76561198012345678"
        )
        cleaned = ws.scrub_text(raw)
        self.assertNotIn("/Users/alice", cleaned)
        self.assertNotIn("match_final.dem", cleaned)
        self.assertNotIn("C:\\Users\\bob", cleaned)
        self.assertNotIn("de_mirage.nav", cleaned)
        self.assertNotIn("~/cache", cleaned)
        self.assertNotIn("test.bhc", cleaned)
        self.assertNotIn("76561198012345678", cleaned)

    def test_scrub_data_drops_forbidden_keys_recursively(self):
        payload = {
            "path": "/Users/secret/match.dem",
            "player_name": "ProPlayer",
            "nested": {"steamid": "76561198000000001", "note": "saw /home/user/foo.dem"},
        }
        cleaned = ws.scrub_data(payload)
        self.assertNotIn("path", cleaned)
        self.assertNotIn("player_name", cleaned)
        self.assertNotIn("steamid", cleaned["nested"])
        self.assertNotIn("foo.dem", cleaned["nested"]["note"])


class DecisionSummaryTests(unittest.TestCase):
    def test_picks_best_fixed_and_ignores_failed_checks(self):
        recs = [
            # Budget 12 is fastest valid overall
            _make_record(budget=12, host_pool_width=12, observed_worker_count=12, schedule="idle", wall_ns=40_000_000),
            _make_record(budget=12, host_pool_width=12, observed_worker_count=12, schedule="steady", wall_ns=50_000_000),
            # Budget 18 is faster on paper but fails parity
            _make_record(budget=18, host_pool_width=18, observed_worker_count=18, schedule="idle", wall_ns=30_000_000, parity_ok=False),
            _make_record(budget=18, host_pool_width=18, observed_worker_count=18, schedule="steady", wall_ns=35_000_000, parity_ok=False),
            # Budget 8 is valid but slower
            _make_record(budget=8, host_pool_width=8, observed_worker_count=8, schedule="idle", wall_ns=55_000_000),
            _make_record(budget=8, host_pool_width=8, observed_worker_count=8, schedule="steady", wall_ns=65_000_000),
        ]
        summary = ws.build_decision_summary(recs)
        self.assertEqual(summary["best_fixed_overall"], 12)
        self.assertEqual(summary["recommendation"], "use_host_pool_controls_keep_defaults")
        self.assertFalse(summary["has_max_workers_not_enforced_gap"])
        self.assertEqual(len(summary["disqualified"]), 2)

    def test_flags_max_workers_gap_in_decision_summary(self):
        recs = [
            _make_record(
                budget=4,
                control_mode="max_workers_only",
                host_pool_width=18,
                batch_max_workers=4,
                observed_worker_count=16,
                schedule="steady",
            ),
        ]
        summary = ws.build_decision_summary(recs)
        self.assertTrue(summary["has_max_workers_not_enforced_gap"])
        self.assertEqual(summary["recommendation"], "use_host_pool_controls_keep_defaults")
        self.assertIn("NOT enforced", summary["seam_note"])

    def test_adaptive_policy_threshold_evaluation(self):
        fixed = [
            _make_record(budget=12, host_pool_width=12, observed_worker_count=12, schedule="idle", wall_ns=50_000_000),
            _make_record(budget=12, host_pool_width=12, observed_worker_count=12, schedule="steady", wall_ns=100_000_000),
        ]
        # Only +2% contended gain -> rejected
        weak_adaptive = [
            _make_record(policy="adaptive", budget=12, host_pool_width=12, observed_worker_count=12, schedule="idle", wall_ns=50_000_000),
            _make_record(policy="adaptive", budget=12, host_pool_width=12, observed_worker_count=12, schedule="steady", wall_ns=98_000_000),
        ]
        s_weak = ws.build_decision_summary(fixed + weak_adaptive, min_adaptive_gain_pct=5.0)
        self.assertFalse(s_weak["adaptive"]["beats_fixed"])

        # +10% contended gain and equal idle -> accepted
        strong_adaptive = [
            _make_record(policy="adaptive", budget=12, host_pool_width=12, observed_worker_count=12, schedule="idle", wall_ns=50_000_000),
            _make_record(policy="adaptive", budget=12, host_pool_width=12, observed_worker_count=12, schedule="steady", wall_ns=90_000_000),
        ]
        s_strong = ws.build_decision_summary(fixed + strong_adaptive, min_adaptive_gain_pct=5.0)
        self.assertTrue(s_strong["adaptive"]["beats_fixed"])
        self.assertEqual(s_strong["recommendation"], "evaluate_in_pool_cap_seam")

        # +10% contended gain but -5% idle regression -> rejected
        idle_regress = [
            _make_record(policy="adaptive", budget=12, host_pool_width=12, observed_worker_count=12, schedule="idle", wall_ns=53_000_000),
            _make_record(policy="adaptive", budget=12, host_pool_width=12, observed_worker_count=12, schedule="steady", wall_ns=90_000_000),
        ]
        s_reg = ws.build_decision_summary(fixed + idle_regress, min_adaptive_gain_pct=5.0, max_idle_loss_pct=2.0)
        self.assertFalse(s_reg["adaptive"]["beats_fixed"])


class ExecutionAndCliTests(unittest.TestCase):
    def test_execute_wave_command_sets_blood_threads_and_scrubs_errors(self):
        plan = ws.build_sweep_plan(
            budgets=(4,), schedules=("idle",), warmup_trials=0, measured_trials=1,
            control_mode="max_workers_only", fixed_host_pool=18, total_entries=6,
        )
        item = plan[0]
        wave = item.waves[0]
        seen = {}

        def fake_run(argv, env, text, stdout, stderr, check):
            seen["argv"] = argv
            seen["BLOOD_THREADS"] = env["BLOOD_THREADS"]
            return subprocess.CompletedProcess(
                argv, 0,
                stdout=json.dumps({
                    "bytes_total": 1000, "wall_ns": 1000, "decode_ns": 800,
                    "observed_worker_count": 4, "segment_count": 8,
                }) + "\n",
                stderr="",
            )

        rec = ws.execute_wave_command("runner --max-workers {max_workers} --wave {wave_index}", item, wave, runner=fake_run)
        self.assertEqual(seen["BLOOD_THREADS"], "18")
        self.assertIn("--max-workers", seen["argv"])
        self.assertEqual(rec.host_pool_width, 18)
        self.assertEqual(rec.batch_max_workers, 4)

    def test_cli_plan_and_analyze_jsonl_scrub_private_fields(self):
        buf = StringIO()
        with redirect_stdout(buf):
            rc = ws.main(["--plan", "--budgets", "4,8", "--schedules", "idle,toggled", "--format", "json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["budgets"], [4, 8])

        with tempfile.TemporaryDirectory() as tmp:
            jsonl = Path(tmp) / "sample.jsonl"
            jsonl.write_text(json.dumps({
                "path": "/Users/private/secret.dem",
                "player_name": "HiddenName",
                "budget": 8,
                "schedule": "idle",
                "host_pool_width": 8,
                "batch_max_workers": 0,
                "bytes_total": 50_000_000,
                "wall_ns": 25_000_000,
                "decode_ns": 20_000_000,
                "observed_worker_count": 8,
                "segment_count": 12,
            }) + "\n", encoding="utf-8")

            out = StringIO()
            with redirect_stdout(out):
                rc = ws.main(["--analyze", str(jsonl), "--format", "md"])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertNotIn("/Users/private", text)
            self.assertNotIn("secret.dem", text)
            self.assertNotIn("HiddenName", text)
            self.assertIn("BH #78 Worker-Budget Sweep Summary", text)

    def test_zero_competitor_pool_is_noop(self):
        with ws.CompetitorPool(0) as pool:
            self.assertEqual(pool.count, 0)


if __name__ == "__main__":
    unittest.main()
