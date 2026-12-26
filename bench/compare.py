#!/usr/bin/env python3
"""Compare two Bloodhound builds. Print TSV medians after all parity checks pass."""
import argparse
import csv
import os
from pathlib import Path
import re
from statistics import median, quantiles
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


# Required CLI timings and the result fields to compare for each one.
METRICS = {
    "cold": {},
    "full": {"file_header": "", "file_info": "ticks", "messages": "count"},
    "events": {"single_event_datasets": "kills damages bomb blinds shots"},
    "projectiles": {"single_projectiles": "grenades fires smokes"},
    "items": {"single_item_events": "items"},
    "snapshots": {"single_snapshots_64": "snaps64"},
    "cache": {
        "cache_save": "",
        "cache_view_scan_best": "alive_snaps",
        "cache_load_full_best": "kills snaps64",
    },
    "dump": {},
    "spatial": {
        "nav_from_file": "areas",
        "vis_from_file_par": "tris",
        "nav_find_area_all_snaps": "found",
        "nav_find_area_all_snaps (par)": "found",
        "nav_find_path_500 (1t)": "path_sum",
        "nav_find_path_500 (par)": "path_sum",
        "vis_occluded_100k (1t)": "occ",
        "vis_occluded_100k (par)": "occ",
        "map_control_raycast_100t (par)": "rc",
        "map_control_vision_100t (par)": "vc",
        "map_control_reach_100t (par)": "rch",
        "all_pairs_dist_build (par)": "",
        "map_control_reach_100t (allpair)": "rch",
    },
}
QUERIES = ("every1", "every4", "every64", "midpoint", "keyframes")
for query in QUERIES:
    METRICS[query] = {"query_prepare": "", f"query_{query}": "rows", "query_total": ""}
COUNTS = "rounds players kills damages bomb blinds shots grenades fires smokes items chat econ stats snaps64"
TABLE_NAMES = {
    "items": "item_events", "econ": "round_economy", "stats": "player_stats", "snaps64": "snapshots_64",
}
TSVS = {TABLE_NAMES.get(name, name) + ".tsv" for name in COUNTS.split()}


def parse(mode, output, workers=None):
    times, results = {}, {}
    if mode == "cache":
        output = output.replace(" | ", "\n")

    def require(pattern, label):
        matches = list(re.finditer(pattern, output, re.MULTILINE))
        if len(matches) != 1:
            raise ValueError(f"expected exactly one {label}")
        return matches[0].groups()

    def record(name, details, fields):
        values = dict(re.findall(r"\b(\w+)=(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?:/\d+)?)(?=[, ]|$)", details))
        for field in fields.split():
            if field not in values:
                raise ValueError(f"missing {name}.{field}")
            results[f"{name}.{field}"] = values[field]

    for metric, fields in METRICS[mode].items():
        ms, details = require(rf"^{re.escape(metric)}: +([\d.]+) ms(?: \((.*)\))?$", metric)
        times[metric] = float(ms)
        record(metric, details or "", fields)
    if mode in ("full", "cold"):
        command = "bench-cold" if mode == "cold" else "bench"
        (width,) = require(rf"^bloodhound {command}: .* workers=(\d+), iters=1\)$", f"{command} invocation")
        if workers is not None and int(width) != workers:
            raise ValueError(f"expected {workers} workers, saw {width}")
        if mode == "cold" and re.search(r"^(file_header|file_info|messages):", output, re.M):
            raise ValueError("metadata preflight in cold run")
        if len(re.findall(r"^ +iter \d+:", output, re.M)) != 1:
            raise ValueError("expected a single iteration")
        (counts,) = require(r"^COUNTS: (.*)$", "dataset counts")
        record("counts", counts, COUNTS)
        parts = require(
            r"^ +iter 0: prep=([\d.]+) ms +parse=([\d.]+) ms +stats=([\d.]+) ms +TOTAL=([\d.]+) ms$",
            "full parse timings",
        )
        times.update(zip(("prep", "parse", "stats", "total"), map(float, parts)))
        # Legacy 'bench' truncates each time to hundredths of a millisecond.
        tolerance = 0.003 if mode == "cold" else 0.03
        if abs(times["prep"] + times["parse"] + times["stats"] - times["total"]) > tolerance:
            raise ValueError("total differs from the three phase timings")
    if mode in QUERIES:
        if abs(times["query_prepare"] + times[f"query_{mode}"] - times["query_total"]) > 0.003:
            raise ValueError("query total differs from preparation plus lookup")
    if mode == "spatial":
        (results["ticks"],) = require(r"^control_ticks: (\d+)$", "control ticks")
        if results["nav_find_area_all_snaps.found"] != results["nav_find_area_all_snaps (par).found"]:
            raise ValueError("area counts differ between serial and parallel")
        for metric, count in (("nav_find_path_500", "path_sum"), ("vis_occluded_100k", "occ")):
            if results[f"{metric} (1t).{count}"] != results[f"{metric} (par).{count}"]:
                raise ValueError(f"{metric} results differ between serial and parallel")
        if results["map_control_reach_100t (par).rch"] != results["map_control_reach_100t (allpair).rch"]:
            raise ValueError("reachability differs with precomputed distances")
    return times, results


def run(args, binary, mode, directory, warmup):
    demo, workers = args.demo, str(args.workers)
    cache, dump = directory / "match.bhc", directory / "dump"
    check = directory / "spatial.bin"
    command = {
        "cold": ["bench-cold", demo, workers],
        "full": ["bench", demo, workers, "1"],
        "cache": ["bench-cache", demo, cache],
        "dump": ["dump", demo, dump, workers],
        "spatial": ["bench-spatial", demo, args.nav, args.mesh, check],
    }.get(mode, ["bench-single", demo, mode, workers])
    if mode in QUERIES:
        command = ["bench-query", demo, mode]
        if warmup:
            command.append(cache)
    env = dict(os.environ, BLOOD_THREADS=workers)
    start = perf_counter_ns()
    proc = subprocess.run([binary, *command], env=env, capture_output=True)
    wall_ms = (perf_counter_ns() - start) / 1_000_000
    # Older builds may report failures on stderr with a zero exit status.
    if proc.returncode or proc.stderr.strip():
        raise ValueError(f"CLI failed or wrote to stderr (exit {proc.returncode})")
    output = proc.stdout.decode(errors="replace")
    times, results = parse(mode, output, args.workers)
    if mode in ("full", "cold", "dump"):
        times["wall"] = wall_ms
    if mode == "dump":
        if not output.startswith("dumped to ") or {p.name for p in dump.glob("*.tsv")} != TSVS:
            raise ValueError("expected all 15 TSV files")
        results.update({name: (dump / name).read_bytes() for name in TSVS})
    elif mode == "cache" or (mode in QUERIES and warmup):
        if not cache.is_file() or not cache.stat().st_size:
            raise ValueError("missing or empty cache")
        results[".bhc file"] = cache.read_bytes()
    elif mode == "spatial":
        if not check.is_file() or not check.stat().st_size:
            raise ValueError("spatial comparison requires a CLI with check file support")
        results["spatial answers"] = check.read_bytes()
    return times, results


def compare(args, mode):
    samples = [[], []]
    reference = None
    for trial in range(args.trials + 1):
        for side in ((0, 1) if trial % 2 == 0 else (1, 0)):
            binary = (args.before, args.after)[side]
            label = ("before", "after")[side]
            phase = f"trial {trial}" if trial else "warmup"
            try:
                with TemporaryDirectory() as directory:
                    times, results = run(args, binary, mode, Path(directory), trial == 0)
            except (OSError, ValueError) as error:
                reason = error.strerror if isinstance(error, OSError) else str(error)
                sys.exit(f"{mode} {label} {phase} failed ({reason})")
            if reference is None:
                reference = results
            for field in reference:
                if reference[field] != results.get(field):
                    sys.exit(f"{mode} {label} {phase} differs from the baseline warmup ({field})")
            if trial:
                samples[side].append(times)
        # Dense snapshots can take hundreds of MB. Compare their full bytes
        # in the warmup pair and keep the measured runs free of cache writes.
        if mode in QUERIES and not trial:
            del reference[".bhc file"]

    for metric in samples[0][0]:
        before, after = (median(s[metric] for s in runs) for runs in samples)
        ratio = f"{before / after:.3f}" if before and after else ""
        spread = []
        for runs in samples:
            if len(runs) > 1:
                q = quantiles((s[metric] for s in runs), n=4, method="inclusive")
                spread.extend((f"{q[0]:.4f}", f"{q[2]:.4f}"))
            else:
                spread.extend(("", ""))
        yield mode, metric, f"{before:.4f}", f"{after:.4f}", ratio, args.trials, args.workers, *spread


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Speedup is before / after, blank for timings rounded to zero. "
               "Cache view and load report medians of the CLI's best times.",
    )
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("demo", type=Path)
    parser.add_argument("--nav", type=Path)
    parser.add_argument("--mesh", type=Path)
    parser.add_argument("--trials", type=int, default=5, help="measured pairs after one warmup pair (default 5)")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1, help="CLI and task pool size")
    parser.add_argument("--modes", nargs="+", choices=METRICS,
                        help="cold and prepared queries are opt-in. Spatial needs both map assets")
    args = parser.parse_args()
    if min(args.trials, args.workers) < 1:
        parser.error("trials and workers must be positive")
    if bool(args.nav) != bool(args.mesh) or ("spatial" in (args.modes or []) and not args.nav):
        parser.error("spatial requires both --nav and --mesh")
    for name in ("before", "after", "demo", "nav", "mesh"):
        path = getattr(args, name)
        if path and not path.is_file():
            parser.error(f"missing {name} file")
    args.before, args.after = args.before.absolute(), args.after.absolute()
    modes = args.modes or [m for m in METRICS if m != "cold" and m not in QUERIES and (m != "spatial" or args.nav)]
    if len(modes) != len(set(modes)):
        parser.error("each mode may appear only once")
    rows = [row for mode in modes for row in compare(args, mode)]
    writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    writer.writerow(("mode", "metric", "before_ms", "after_ms", "speedup", "trials", "workers",
                     "before_p25", "before_p75", "after_p25", "after_p75"))
    writer.writerows(rows)


if __name__ == "__main__":
    main()
