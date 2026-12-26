"""Benchmark labels, work counts, and rounding rules for the two CLI tools."""
from collections import defaultdict
from contextlib import redirect_stdout
from io import StringIO
from itertools import combinations_with_replacement
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from compare import COUNTS, METRICS, TSVS, compare, parse
from report import report, rust_timings
from verify_parity import SCHEMAS, vals_eq
from worker_costs import lower_bound, read_trace


class WorkerCosts(unittest.TestCase):
    def test_medians_use_segment_indices_before_ranking(self):
        costs, phases = read_trace([
            "S 0 7000000", "S 1 1000000", "T 1 2 3 4000000 5",
            "S 1 9000000", "S 0 3000000", "T 1 2 3 6000000 5",
        ])
        self.assertEqual(costs, [5, 5])
        self.assertEqual(phases[3], 5)

    def test_trace_integrity(self):
        for rows in ([], ["S 0 1"], ["S 0 1", "S 0 1"], ["S 1 1", "T 1 2 3 4 5"]):
            with self.assertRaises(ValueError):
                read_trace(rows)

    def test_indivisible_jobs(self):
        self.assertEqual(lower_bound([8, 8, 6, 6, 5, 5], 3), 13)
        self.assertEqual(lower_bound([9, 6, 6, 1], 2), 12)
        self.assertEqual(lower_bound([7] * 5, 2), 21)
        self.assertEqual(lower_bound([9, 5, 2], 4), 9)

    def test_bound_never_exceeds_best_small_schedule(self):
        for workers in range(1, 5):
            for count in range(1, 8):
                for costs in combinations_with_replacement(range(5), count):
                    # Enumerate all assignments, merging permutations of identical cores.
                    loads = {(0,) * workers}
                    for cost in costs:
                        loads = {
                            tuple(sorted(row[:i] + (row[i] + cost,) + row[i + 1:]))
                            for row in loads for i in range(workers)
                        }
                    optimum = min(row[-1] for row in loads)
                    self.assertLessEqual(lower_bound(costs, workers), optimum, (costs, workers))


class Timings(unittest.TestCase):
    iteration = '  iter 0: prep=1.234 ms  parse=5.678 ms  stats=0.001 ms  TOTAL=6.913 ms\n'
    output = ('bloodhound bench-cold: fixture.dem (12345 bytes, workers=3, iters=1)\n'
              + 'COUNTS: ' + ' '.join(f'{k}=7' for k in COUNTS.split()) + '\n' + iteration)

    def test_cold(self):
        times, counts = parse('cold', self.output)
        self.assertEqual(times['total'], 6.913)
        self.assertEqual(len(counts), 15)

    def test_rounding(self):
        parse('cold', self.output.replace('6.913 ms', '6.914 ms'))

    def test_untrusted_timings(self):
        for name, bad in {
            'metadata preflight': self.output + 'messages: 1.2 ms (count=7)\n',
            'second iteration': self.output + self.iteration.replace('iter 0', 'iter 1'),
            'wrong mode': self.output.replace('bench-cold:', 'bench:'),
            'duplicate result': self.output + self.iteration,
            'missing dataset': self.output.replace('kills=7 ', ''),
            'inconsistent total': self.output.replace('6.913 ms', '0.001 ms'),
            'missing row': self.output.replace(self.iteration, ''),
        }.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse('cold', bad, workers=3)
        with self.assertRaises(ValueError):
            parse('cold', self.output, workers=2)

    def test_projection_requires_every_event_table(self):
        with self.assertRaises(ValueError):
            parse('events', 'single_event_datasets: 1.000 ms (kills=1 damages=2 shots=3)')

    def test_dump_table_set(self):
        self.assertEqual(TSVS, {name + '.tsv' for name in SCHEMAS})

    def test_exact_values(self):
        self.assertTrue(vals_eq(15.5, '15.5000', exact_floats=True))
        self.assertFalse(vals_eq(15.5, '15.5001', exact_floats=True))
        self.assertFalse(vals_eq(False, 'invalid'))
        self.assertFalse(vals_eq(0, 'null'))
        self.assertFalse(vals_eq(0.0, ''))

    def test_queries_report_cost_of_preparation(self):
        sample = ('query_prepare: 4.000 ms\nquery_midpoint: 1.010 ms (rows=10)\n'
                  'query_total: 5.010 ms\n')
        times, counts = parse('midpoint', sample)
        self.assertEqual(times['query_midpoint'], 1.01)
        self.assertEqual(counts['query_midpoint.rows'], '10')
        with self.assertRaises(ValueError):
            parse('midpoint', sample.replace('5.010', '1.010'))
        with self.assertRaises(ValueError):
            parse('keyframes', sample)

    def test_cache_pipe(self):
        times, counts = parse('cache', 'cache_save: 1.010 ms | cache_view_scan_best: 0.010 ms '
                              '(alive_snaps=8) | cache_load_full_best: 0.020 ms (kills=8, snaps64=10)\n')
        self.assertEqual(len(times), 3)
        self.assertEqual(len(counts), 3)


class ParallelSpatial(unittest.TestCase):
    def test_rayon_width_and_unique_times(self):
        row = 'nav_find_path_500_rayon   5.00 ms\n'
        valid = 'rayon_threads: 3\n' + row
        self.assertEqual(rust_timings(valid, 3), {'nav_find_path_500_rayon': 5.0})
        for bad in (row, valid + row, valid.replace('threads: 3', 'threads: 1')):
            with self.subTest(output=bad), self.assertRaises(ValueError):
                rust_timings(bad, 3)

    def test_parallel_rows_use_rayon(self):
        serial = defaultdict(lambda: 12.0)
        batches = ('nav_find_area_all_snaps', 'nav_find_path_500', 'vis_occluded_100k',
                   'map_control_raycast_100t', 'map_control_vision_100t', 'map_control_reach_100t')
        for name in batches:
            serial[name + '_rayon'] = 3.0
        trial = (serial, defaultdict(lambda: 1.0), 100)
        out = StringIO()
        with patch('report.read_trial', return_value=trial), redirect_stdout(out):
            report(None, 1, 3)
        rows = [line for line in out.getvalue().splitlines() if 'both parallel' in line]
        self.assertEqual(len(rows), len(batches))
        for row in rows:
            self.assertIn('| 3.00 ms | 1.000 ms | 3.0x |', row)
        self.assertIn('| Raycast | 12.00 ms |', out.getvalue())


class FileChecks(unittest.TestCase):
    def test_equal_counts_do_not_hide_different_or_missing_output(self):
        args = SimpleNamespace(demo='fixture.dem', workers=3, before='a', after='b',
                               nav='map.nav', mesh='map.mesh', trials=1)
        for mode, missing in [('dump', False), ('cache', False), ('every4', False), ('spatial', False), ('spatial', True)]:
            def stub(argv, **kwargs):
                data = b'X' if argv[0] == 'a' else b'Y'
                lines = []
                if mode == 'dump':
                    dest = Path(argv[3])
                    dest.mkdir()
                    for name in TSVS:
                        (dest / name).write_bytes(data if name == 'kills.tsv' else b'')
                    lines.append('dumped to temp')
                elif not missing:
                    Path(argv[-1]).write_bytes(data)
                if mode == 'spatial':
                    lines.append('control_ticks: 100')
                for key, fields in METRICS[mode].items():
                    details = ' '.join(f'{name}=8' for name in fields.split())
                    ms = '2.000' if key == 'query_total' else '1.000'
                    lines.append(f'{key}: {ms} ms' + (f' ({details})' if details else ''))
                return subprocess.CompletedProcess(argv, 0, '\n'.join(lines).encode(), b'')

            error = 'requires a CLI' if missing else 'differs from the baseline warmup'
            with self.subTest(mode=mode, missing=missing), patch('compare.subprocess.run', side_effect=stub):
                with self.assertRaisesRegex(SystemExit, error):
                    list(compare(args, mode))


if __name__ == '__main__':
    unittest.main()
