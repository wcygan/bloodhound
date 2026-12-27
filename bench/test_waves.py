"""Protocol, time units, isolation, validation and decision checks for waves."""
import contextlib
import ctypes
from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

import wave_report
import waves


def make_phase(ns=100_000_000, cpu_ns=1_000_000_000, pageins=0):
    return dict(
        ns=ns,
        user_ns=cpu_ns,
        system_ns=0,
        pageins=pageins,
        disk_read_bytes=0,
        instructions=0,
        cycles=0,
    )


def make_wave(first, count=6, competitors=0, decode=None, prepare_pageins=0):
    phases = {name: make_phase() for name in waves.PHASES[1:]}
    if prepare_pageins:
        phases["prepare"]["pageins"] = prepare_pageins
    if decode is not None:
        ns, cpu_ns, pageins = decode
        phases["decode"] = make_phase(ns=ns, cpu_ns=cpu_ns, pageins=pageins)
    return dict(first=first, count=count, competitors=competitors, phases=phases)


def make_record(
    rep,
    side,
    decode_values=None,
    *,
    revision=None,
    workers=18,
    count=None,
    instrumented=True,
    wall_ns=1_000_000_000,
    process_pageins=0,
    prepare_pageins=0,
    load_schedule=None,
    distinct_inputs=None,
    competitors=0,
):
    if revision is None:
        revision = "a" * 40 if side == 0 else "b" * 40
    if instrumented:
        values = decode_values if decode_values is not None else [(100_000_000, 1_000_000_000, 0)]
        wave_list = []
        total_count = 0
        for i, dec in enumerate(values):
            first = waves.WINDOW_SIZE * i
            wcount = waves.WINDOW_SIZE
            if count is not None:
                wcount = min(waves.WINDOW_SIZE, max(0, count - first))
            wave_list.append(
                make_wave(
                    first,
                    count=wcount,
                    competitors=competitors,
                    decode=dec,
                    prepare_pageins=prepare_pageins,
                )
            )
            total_count += wcount
        if count is None:
            count = total_count
    else:
        wave_list = []
        if count is None:
            count = 6
    total = dict(
        wall_ns=wall_ns,
        count=count,
        bytes=42 * count,
        snapshots=5 * count,
        kills=count,
        hits=0,
        misses=1,
        prep_ns=100_000,
        parse_ns=200_000,
        merge_ns=50_000,
    )
    return dict(
        rep=rep,
        side=side,
        revision=revision,
        workers=workers,
        distinct_inputs=count if distinct_inputs is None else distinct_inputs,
        window_size=waves.WINDOW_SIZE,
        instrumented=instrumented,
        mode="instrumented" if instrumented else "uninstrumented",
        load_schedule=dict(competitors=competitors, period=0) if load_schedule is None else load_schedule,
        total=total,
        process=dict(ns=wall_ns + 10_000, cpu_ns=wall_ns * 4, pageins=process_pageins, reclaims=0),
        waves=wave_list,
    )


def make_paired_runs(base_waves, cand_waves, *, same_rev=False, prepare_pageins=0):
    rev_b = "a" * 40 if same_rev else "b" * 40
    warmup = [
        make_record(0, 1, base_waves, revision=rev_b, prepare_pageins=prepare_pageins),
        make_record(0, 0, base_waves, revision="a" * 40, prepare_pageins=prepare_pageins),
    ]
    a = make_record(1, 0, base_waves, revision="a" * 40, prepare_pageins=prepare_pageins)
    b = make_record(1, 1, cand_waves, revision=rev_b, prepare_pageins=prepare_pageins)
    return wave_report.pairs(warmup + [b, a])


class WaveTests(unittest.TestCase):
    def test_temporary_instrumentation(self):
        source = (waves.HERE.parent / "lib/batch.blood").read_text()
        result = waves.instrument(source)
        start = source.index("pub fn parse_batch_profiled(")
        end = source.index("\n}", start)
        self.assertTrue(result.startswith(source[:start]))
        self.assertTrue(result.endswith(source[end:] + waves.MARKER))
        self.assertEqual(result.count("wave_boundary(start,"), len(waves.PHASES))
        for phase in waves.PHASES:
            self.assertIn(f'wave_boundary(start, "{phase}",', result)
        with self.assertRaises(ValueError):
            waves.instrument(source.replace("decode_wave_profiled(", "renamed("))

    def test_darwin_layout_and_timebase(self):
        self.assertEqual(ctypes.sizeof(waves.RusageV4), 296)
        c = object.__new__(waves.ProcessCounters)
        c.buf = waves.RusageV4()
        words = (ctypes.c_uint64 * 37).from_buffer(c.buf)
        for i in range(37):
            words[i] = 3 * i
        c.numer, c.denom = 125, 3
        c.read = lambda *args: 0
        self.assertEqual(c(1), dict(user_ns=250, system_ns=375, pageins=18,
                                    disk_read_bytes=54, instructions=93, cycles=96))

    def test_inputs(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with self.assertRaises(ValueError):
                waves.inputs(directory, 0, 0)
            files = [directory / f"{k}.dem" for k in range(5)]
            for f in files:
                f.touch()
            self.assertEqual(waves.inputs(directory, 2, 5), [files[i] for i in [0, 2, 0, 2, 0]])
            self.assertEqual(waves.inputs(directory, 0, 0), files)

    def test_phase_deltas_partial_window_and_load(self):
        lines = [f"wave {offset} {phase} {10+i}\n" for offset in (0, 6)
                 for i, phase in enumerate(waves.PHASES)]
        lines.append("total 200 7 500 12 7 18 3 24 26 28\n")
        child = SimpleNamespace(pid=4, stdin=BytesIO(), stdout=BytesIO("".join(lines).encode()))
        ticks = iter(range(14))

        def sample(pid):
            self.assertEqual(pid, 4)
            t = next(ticks)
            return dict(user_ns=t * 2, pageins=t // 3)

        total, rows = waves.collect(child, 7, sample, lambda i: 8 * i)
        self.assertEqual(total["snapshots"], 12)
        self.assertEqual(child.stdin.getvalue(), b"." * 14)
        self.assertEqual([r["count"] for r in rows], [6, 1])
        self.assertEqual([r["competitors"] for r in rows], [0, 8])
        self.assertEqual(rows[0]["phases"]["decode"], dict(ns=13, user_ns=2, pageins=1))
        self.assertEqual(rows[1]["phases"]["map"], dict(ns=11, user_ns=2, pageins=0))

    def test_reject_incomplete_out_of_order_and_backwards(self):
        for stream in (b"", b"wave 0 unmap 1\n", b"wave 0 begin 0\nwave 0 map 1\n"):
            child = SimpleNamespace(pid=4, stdin=BytesIO(), stdout=BytesIO(stream))
            counter = iter((2, 1))
            with self.assertRaises(ValueError):
                waves.collect(child, 1, lambda pid: {"pageins": next(counter)}, lambda i: 0)

    def test_uninstrumented_collect_and_reject_wave_lines(self):
        stream = b"total 200 7 500 12 7 18 3 24 26 28\n"
        child = SimpleNamespace(pid=4, stdin=None, stdout=BytesIO(stream))
        total, rows = waves.collect(child, 7, None, lambda i: 0, instrumented=False)
        self.assertEqual(rows, [])
        self.assertEqual(total["wall_ns"], 200)
        self.assertEqual(total["parse_ns"], 26)
        unexpected = BytesIO(b"wave 0 begin 0\n" + stream)
        with self.assertRaises(ValueError):
            waves.collect(SimpleNamespace(pid=4, stdin=None, stdout=unexpected), 7, None,
                          lambda i: 0, instrumented=False)

    def test_uninstrumented_build_leaves_batch_source_untouched(self):
        orig_source = "pub fn parse_batch_profiled() needs { std.sys.Fs, std.tasks.Tasks } {\n}\n"
        captured = {}

        def fake_check_output(cmd, **kwargs):
            if cmd[:2] == ["git", "rev-parse"]:
                return "deadbeef" * 5 + "\n"
            return b"fake-archive"

        def fake_run(cmd, cwd=None, input=None, check=False):
            if cmd[0] == "tar":
                root = Path(cwd) if cwd else Path(cmd[cmd.index("-C") + 1])
                (root / "lib").mkdir(parents=True, exist_ok=True)
                (root / "cli").mkdir(parents=True, exist_ok=True)
                (root / "lib/batch.blood").write_text(orig_source)
                captured["root"] = root
            elif cmd[:2] == ["blood", "build"]:
                captured["batch_text"] = (Path(cwd) / "lib/batch.blood").read_text()
                captured["build_cmd"] = cmd

        with TemporaryDirectory() as tmp:
            out_bin = Path(tmp) / "client"
            with patch.object(waves.subprocess, "check_output", side_effect=fake_check_output), \
                    patch.object(waves.subprocess, "run", side_effect=fake_run):
                sha = waves.build("HEAD", out_bin, instrumented=False)
            self.assertEqual(sha, "deadbeef" * 5)
            self.assertEqual(captured["batch_text"], orig_source)
            self.assertNotIn("wave_boundary", captured["batch_text"])
            self.assertIn("--opt", captured["build_cmd"])
            self.assertIn("--lto", captured["build_cmd"])

    def test_uninstrumented_measure_and_run_metadata_without_paths(self):
        with TemporaryDirectory() as tmp:
            demo = Path(tmp) / "SECRET_PLAYER_NAME.dem"
            demo.write_bytes(b"x" * 123)
            out_log = Path(tmp) / "out.jsonl"
            load_calls = []

            class FakeChild:
                def __init__(self, cmd, **kwargs):
                    self.pid = 9
                    self.stdin = None
                    self.stdout = BytesIO(b"total 200 1 123 5 1 0 1 40 100 30\n")
                    self.kwargs = kwargs

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def wait(self):
                    return 0

                def kill(self):
                    pass

            with patch.object(waves.subprocess, "Popen", side_effect=FakeChild):
                waves.run(
                    [(Path(tmp) / "b0", "1" * 40), (Path(tmp) / "b1", "2" * 40)],
                    [demo],
                    out_log,
                    pairs=1,
                    workers=4,
                    load=lambda w: load_calls.append(w) or 0,
                    instrumented=False,
                    load_count=0,
                    period=0,
                )
            text = out_log.read_text()
            self.assertNotIn("SECRET_PLAYER_NAME", text)
            self.assertNotIn(tmp, text)
            records = [json.loads(line) for line in text.splitlines()]
            self.assertEqual(len(records), 4)
            self.assertEqual(load_calls, [0, 0, 0, 0])
            for rec in records:
                self.assertFalse(rec["instrumented"])
                self.assertEqual(rec["mode"], "uninstrumented")
                self.assertEqual(rec["waves"], [])
                self.assertEqual(rec["load_schedule"], {"competitors": 0, "period": 0})
                self.assertNotIn("nodename", rec["platform"])

    def test_cli_rejects_period_with_uninstrumented(self):
        stderr = StringIO()
        with patch.object(sys, "argv", ["waves.py", "a", "b", "d", "o.jsonl",
                                        "--uninstrumented", "--load", "4", "--period", "2"]), \
                patch.object(sys, "platform", "darwin"), \
                contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as ctx:
                waves.main()
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertIn("--period requires instrumented wave boundaries", stderr.getvalue())


class ReportTests(unittest.TestCase):
    def test_pair_order_and_complete_series_validation(self):
        warmup = [make_record(0, 1), make_record(0, 0)]
        a, b = make_record(1, 0), make_record(1, 1)
        self.assertEqual(wave_report.pairs(warmup + [b, a]), [(a, b)])

        # Existing structural rejections
        for runs in (
            [a, b],
            warmup,
            warmup + [a],
            warmup + [a, b, a],
            warmup + [a, dict(b, workers=12)],
        ):
            with self.assertRaises(ValueError):
                wave_report.pairs(runs)

        # 0-wave record claiming count > 0 must be rejected
        zero_waves = make_record(1, 0)
        zero_waves["waves"] = []
        with self.assertRaises(ValueError):
            wave_report.pairs(warmup + [zero_waves, make_record(1, 1)])

        # Truncated wave series (claims 12 inputs -> needs 2 waves, only 1 provided)
        truncated = make_record(1, 0, decode_values=[(100, 1000, 0)], count=12)
        with self.assertRaises(ValueError):
            wave_report.pairs(warmup + [truncated, make_record(1, 1, decode_values=[(100, 1000, 0)], count=12)])

        # Extra wave beyond total.count
        extra = make_record(1, 0, decode_values=[(100, 1000, 0), (100, 1000, 0)], count=6)
        with self.assertRaises(ValueError):
            wave_report.pairs(warmup + [extra, make_record(1, 1)])

        # Wrong wave size
        bad_size = make_record(1, 0)
        bad_size["waves"][0]["count"] = 5
        with self.assertRaises(ValueError):
            wave_report.pairs(warmup + [bad_size, make_record(1, 1)])

        # Missing phase in a wave
        missing_phase = make_record(1, 0)
        del missing_phase["waves"][0]["phases"]["merge"]
        with self.assertRaises(ValueError):
            wave_report.pairs(warmup + [missing_phase, make_record(1, 1)])

        # Negative metric
        neg_metric = make_record(1, 0)
        neg_metric["waves"][0]["phases"]["decode"]["pageins"] = -1
        with self.assertRaises(ValueError):
            wave_report.pairs(warmup + [neg_metric, make_record(1, 1)])

        # Uninstrumented mode accepts empty waves and rejects mixed modes / stray waves
        uninst = [
            make_record(0, 1, instrumented=False),
            make_record(0, 0, instrumented=False),
            make_record(1, 0, instrumented=False),
            make_record(1, 1, instrumented=False),
        ]
        self.assertEqual(len(wave_report.pairs(uninst)), 1)
        with self.assertRaises(ValueError):
            wave_report.pairs(uninst[:3] + [make_record(1, 1, instrumented=True)])
        stray = make_record(1, 1, instrumented=False)
        stray["waves"] = [make_wave(0)]
        with self.assertRaises(ValueError):
            wave_report.pairs(uninst[:3] + [stray])

    def test_screen_buckets_both_directions_and_keep_high_pageins(self):
        base = [(100, 1000, 0)] * 4
        cand = [
            (125, 1250, 2),  # candidate slower, +25% wall & CPU, core-matched
            (80, 1000, 0),   # baseline slower (100/80 = 1.25), core-shifted
            (150, 1500, 3),  # high page-in residency stall (must STAY visible!)
            (101, 1010, 0),  # clean match
        ]
        runs = make_paired_runs(base, cand)
        screened = wave_report.screen(runs)
        c = screened["counts"]
        self.assertEqual(c["total_decode_pairs"], 4)
        self.assertEqual(c["low_pagein"], 3)
        self.assertEqual(c["low_pagein_core_matched"], 2)
        self.assertEqual(c["low_pagein_cpu_shifted"], 1)
        self.assertEqual(c["high_pagein"], 1)
        self.assertEqual(c["high_pagein_gaps"], 1)
        self.assertEqual(c["total_gaps"], 3)
        self.assertEqual(c["gaps_candidate_slower"], 2)
        self.assertEqual(c["gaps_baseline_slower"], 1)
        self.assertEqual(screened["residency"], "partly_resident")
        high = screened["buckets"]["high_pagein"]
        self.assertEqual(len(high), 1)
        self.assertTrue(high[0]["is_gap"])
        self.assertIn("high_pagein_residency_stall", high[0]["notes"])

    def test_known_cpu_work_slowdown_is_investigate(self):
        base = [(100, 1000, 0)] * 5
        cand = [(100, 1000, 0)] * 4 + [(130, 1300, 0)]
        result = wave_report.evaluate(make_paired_runs(base, cand))
        self.assertEqual(result["outcome"], "INVESTIGATE")
        self.assertIn("low_pagein_core_matched_wall_gap", result["reasons"])
        self.assertIn("low_pagein_cpu_work_increase", result["reasons"])
        self.assertEqual(result["counts"]["low_pagein_cpu_work_increases"], 1)

    def test_inserted_wait_slowdown_not_discarded_when_cores_drop(self):
        # Wall time increases +35% while CPU barely moves (+1%): effective cores drop ~25%.
        # Because internal waits also reduce effective cores, this must still be INVESTIGATE.
        base = [(100, 1000, 0)] * 5
        cand = [(100, 1000, 0)] * 4 + [(135, 1010, 0)]
        result = wave_report.evaluate(make_paired_runs(base, cand))
        self.assertEqual(result["outcome"], "INVESTIGATE")
        self.assertIn("low_pagein_cpu_shifted_wall_gap_check_internal_wait", result["reasons"])
        shifted = [o for o in result["buckets"]["low_pagein_cpu_shifted"] if o["is_gap"]]
        self.assertEqual(len(shifted), 1)
        self.assertLess(shifted[0]["candidate_cores"], shifted[0]["baseline_cores"])
        self.assertIn("unmatched_effective_cores_possible_wait", shifted[0]["notes"])

    def test_high_pagein_residency_slowdown_visible_and_inconclusive(self):
        base = [(100, 1000, 0)] * 6
        cand = [(100, 1000, 0)] * 5 + [(150, 1050, 5)]
        result = wave_report.evaluate(make_paired_runs(base, cand, prepare_pageins=100))
        self.assertEqual(result["residency"], "partly_resident")
        self.assertEqual(result["outcome"], "INCONCLUSIVE")
        self.assertIn("high_pagein_residency_gaps", result["reasons"])
        self.assertGreater(result["prepare_pagein_share"], 0.99)
        rendered = wave_report.format_report(result)
        self.assertIn("high-page-in residency bucket", rendered)
        self.assertIn("page-ins 0 -> 5", rendered)

    def test_insufficient_comparable_samples_and_pass(self):
        # Only 2 comparable pairs < min_comparable_pairs=5 -> INCONCLUSIVE
        base_short = [(100, 1000, 0)] * 2
        cand_short = [(102, 1020, 0), (99, 990, 0)]
        short_res = wave_report.evaluate(make_paired_runs(base_short, cand_short))
        self.assertEqual(short_res["outcome"], "INCONCLUSIVE")
        self.assertIn("insufficient_comparable_samples", short_res["reasons"])

        # 5 clean low-page-in core-matched pairs -> PASS
        base_ok = [(100, 1000, 0)] * 5
        cand_ok = [(103, 1030, 0), (98, 980, 0), (101, 1005, 0), (100, 1010, 0), (99, 995, 0)]
        ok_res = wave_report.evaluate(make_paired_runs(base_ok, cand_ok))
        self.assertEqual(ok_res["outcome"], "PASS")
        self.assertEqual(ok_res["residency"], "resident")
        self.assertEqual(ok_res["reasons"], ["no_gaps_within_thresholds"])

    def test_uninstrumented_outcomes(self):
        def build_uninst(n_pairs, cand_wall, pageins=0):
            recs = [make_record(0, 1, instrumented=False, wall_ns=1000, process_pageins=pageins),
                    make_record(0, 0, instrumented=False, wall_ns=1000, process_pageins=pageins)]
            for i in range(1, n_pairs + 1):
                recs.append(make_record(i, 0, instrumented=False, wall_ns=1000, process_pageins=pageins))
                recs.append(make_record(i, 1, instrumented=False, wall_ns=cand_wall, process_pageins=pageins))
            return wave_report.pairs(recs)

        self.assertEqual(wave_report.evaluate(build_uninst(5, 1020))["outcome"], "PASS")
        self.assertEqual(wave_report.evaluate(build_uninst(2, 1020))["outcome"], "INCONCLUSIVE")
        self.assertEqual(wave_report.evaluate(build_uninst(5, 1200))["outcome"], "INVESTIGATE")
        partly = wave_report.evaluate(build_uninst(5, 1200, pageins=10))
        self.assertEqual(partly["residency"], "partly_resident")
        self.assertEqual(partly["outcome"], "INCONCLUSIVE")

    def test_calibration_from_same_binary_control(self):
        base = [(100, 1000, 0)] * 5
        cand = [(108, 1040, 0), (96, 980, 0), (104, 1010, 0), (100, 1000, 0), (102, 1020, 0)]
        cal = wave_report.calibrate(make_paired_runs(base, cand, same_rev=True))
        self.assertEqual(cal["mode"], "instrumented")
        self.assertEqual(cal["observed_low_pagein_pairs"], 5)
        self.assertGreater(cal["suggested_gap_threshold"], 0.08)
        with self.assertRaises(ValueError):
            wave_report.calibrate(make_paired_runs(base, cand, same_rev=False))

    def test_cli_separates_residency_and_omits_file_paths(self):
        with TemporaryDirectory() as tmp:
            res_path = Path(tmp) / "SECRET_RESIDENT_PATH.jsonl"
            part_path = Path(tmp) / "SECRET_PARTLY_PATH.jsonl"
            ok = [(100, 1000, 0)] * 5
            hi = [(100, 1000, 0)] * 4 + [(150, 1050, 4)]
            for path, cand in ((res_path, ok), (part_path, hi)):
                recs = [
                    make_record(0, 1, ok),
                    make_record(0, 0, ok),
                    make_record(1, 0, ok),
                    make_record(1, 1, cand),
                ]
                path.write_text("\n".join(json.dumps(r) for r in recs) + "\n")

            stdout = StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = wave_report.main([str(res_path), str(part_path)])
            self.assertEqual(rc, 0)
            out = stdout.getvalue()
            self.assertIn("=== Resident series ===", out)
            self.assertIn("=== Partly resident series ===", out)
            self.assertNotIn("SECRET_RESIDENT_PATH", out)
            self.assertNotIn("SECRET_PARTLY_PATH", out)
            self.assertNotIn(tmp, out)

            json_out = StringIO()
            with contextlib.redirect_stdout(json_out):
                rc = wave_report.main(["--json", str(res_path), str(part_path)])
            self.assertEqual(rc, 0)
            parsed = json.loads(json_out.getvalue())
            self.assertEqual(parsed["schema_version"], 1)
            self.assertEqual([s["residency"] for s in parsed["series"]], ["resident", "partly_resident"])
            self.assertNotIn("SECRET_", json_out.getvalue())
