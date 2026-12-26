"""Check the work done by each timed process before reporting medians."""
from pathlib import Path
import re
from statistics import median
import sys

from compare import COUNTS, parse


def rust_timings(output, cores):
    widths = re.findall(r"^rayon_threads: (\d+)$", output, re.M)
    if widths != [str(cores)]:
        raise ValueError(f"expected a Rayon pool of {cores} workers, saw {widths}")
    times = {}
    for name, ms in re.findall(r"^(\S+) +([0-9.]+) ms$", output, re.M):
        if name in times:
            raise ValueError(f"duplicate Rust timing for {name}")
        times[name] = float(ms)
    return times


def read_trial(directory, trial, cores):
    def read(prefix):
        return (directory / f"{prefix}_{trial}.txt").read_text()

    def check(name, actual, expected):
        if actual != expected:
            sys.exit(f"Trial {trial} differs on {name} ({actual} vs {expected})")

    rust = read("awpy")
    aw = rust_timings(rust, cores)
    counts = dict(re.findall(r"\b(\w+)=([\d./eE+-]+)(?= |$)", rust, re.M))
    single = read("bsingle")
    times, data = parse("cold", read("bpar"), cores)
    serial, one = parse("cold", read("b1w"), 1)
    check("serial and parallel counts", one, data)
    times["one"] = serial["total"]
    for field in COUNTS.split():
        check(field, data[f"counts.{field}"], counts[field])
    for mode in ("events", "projectiles", "items", "snapshots", "cache"):
        ms, results = parse(mode, read("bcache") if mode == "cache" else single)
        times.update(ms)
        for key, value in results.items():
            field = key.split(".")[-1]
            if field != "alive_snaps":
                check(field, value, data[f"counts.{field}"])

    ms, results = parse("spatial", read("bsp"))
    times.update(ms)
    for key, value in results.items():
        field = key.split(".")[-1]
        if field == "ticks":
            ticks, = re.findall(r"^control_ticks: (\d+)$", rust, re.M)
            check("sampled ticks", value, ticks)
        elif field in ("rc", "vc", "rch"):
            check(field, float(value), float(counts[field]))
        else:
            check(field, value, counts[field])
    return aw, times, int(results["ticks"])


def report(directory, trials, cores):
    runs = [read_trial(directory, t, cores) for t in range(1, trials + 1)]
    ticks, = {n for _, _, n in runs}

    def value(metric):
        return median(b[metric] for _, b, _ in runs)

    def rust_ms(metric):
        return median(r[metric] for r, _, _ in runs)

    rows = [
        ("Full match, Bloodhound 1 worker", "FULL_MATCH_ALL", "one"),
        (f"Full match, Bloodhound {cores} workers", "FULL_MATCH_ALL", "total"),
        ("Event datasets", "event_datasets(ALL)", "single_event_datasets"),
        ("Projectiles", "projectiles(ALL)", "single_projectiles"),
        ("Item events", "item_events", "single_item_events"),
        ("Snapshots every 64 ticks", "snapshots_every_64", "single_snapshots_64"),
        ("Load navigation, serial", "nav_from_file", "nav_from_file"),
        ("Load mesh and build BVH, serial Rust vs parallel Bloodhound", "vis_from_file", "vis_from_file_par"),
        ("Find areas for all snapshots, serial", "nav_find_area_all_snaps", "nav_find_area_all_snaps"),
        ("Find areas for all snapshots, both parallel", "nav_find_area_all_snaps_rayon", "nav_find_area_all_snaps (par)"),
    ]
    for name, key in (("500 paths", "nav_find_path_500"), ("100,000 rays", "vis_occluded_100k")):
        rows.append((f"{name}, serial", key, f"{key} (1t)"))
        rows.append((f"{name}, both parallel", f"{key}_rayon", f"{key} (par)"))
    controls = (("Raycast", "raycast"), ("Vision", "vision"), ("Reachability", "reach"))
    for label, name in controls:
        key = f"map_control_{name}_100t"
        rows.append((f"{label}, {ticks} ticks, both parallel", f"{key}_rayon", f"{key} (par)"))

    lines = []
    for label, rust, blood in rows:
        a = rust_ms(rust)
        b = value(blood)
        ratio = f"{a / b:.1f}x" if a and b else "-"
        lines.append(f"| {label} | {a:.2f} ms | {b:.3f} ms | {ratio} |")

    print(f"\n### Interleaved medians ({trials} trials, {cores} cores)\n")
    print("Full matches and projections start from fresh mappings on a warm page cache.")
    print("The Rust parser uses awpy defaults. Full-match worker counts apply to Bloodhound.")
    print(f"Both parallel spatial batches use {cores} workers. The Rust harness uses a warm Rayon pool.\n")
    print("| Workload | awpy 3.7.0 | Bloodhound | Speedup |")
    print("| --- | ---: | ---: | ---: |")
    print("\n".join(lines))
    print(f"\nBloodhound phase medians were {value('prep'):.3f} ms for preparation, "
          f"{value('parse'):.3f} ms for parsing and merging, and {value('stats'):.3f} ms for statistics.")
    print(f"\n### Serial Rust map control ({ticks} ticks, no Rayon)\n")
    print("| Operation | awpy 3.7.0 |")
    print("| --- | ---: |")
    for label, name in controls:
        print(f"| {label} | {rust_ms(f'map_control_{name}_100t'):.2f} ms |")
    print("\n### Optional cached and precomputed operations\n")
    print("| Operation | Bloodhound |")
    print("| --- | ---: |")
    for label, key in (
        ("Cache save", "cache_save"),
        ("CacheView open, scan and close (best of 10)", "cache_view_scan_best"),
        ("Full MatchData reload (best of 5)", "cache_load_full_best"),
        ("AllPairsDist build", "all_pairs_dist_build (par)"),
        (f"Reachability for {ticks} ticks with AllPairsDist", "map_control_reach_100t (allpair)"),
    ):
        print(f"| {label} | {value(key):.3f} ms |")


if __name__ == "__main__":
    try:
        report(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"Invalid benchmark data ({error})")
