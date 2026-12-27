# Benchmarking Bloodhound for CS2

[Measured results and limits](PERFORMANCE.md) cover parsing, projections, spatial queries and cache operations. The harness runs on local files. Keep demos, outputs and raw logs private. The environment report includes file names and hashes.

## Compare against Rust

Use [Blood](https://github.com/anomalyco/blood) 0.0.19, Cargo and rustc with Rust 2024 support, Python 3.9 or newer and a CS2 demo with its matching map. To get map assets, run `uvx awpy get navs` and `uvx awpy get tris`. Select a single patch directory under `~/.awpy/`.

```sh
demo=/path/to/match.dem
nav=/path/to/de_mirage.nav
mesh=/path/to/de_mirage.mesh
./bench/run.sh "$demo" "$nav" "$mesh" 7 --native
```

[run.sh](run.sh) runs the Blood checks and builds both executables in release mode. Blood uses `--opt 3 --lto thin`. Cargo uses the [locked oracle](awpy-oracle/) with `awpy = "=3.7.0"`. Use `--native` to apply `-C target-cpu=native` to Rust. Omitting it measures Cargo's default target. Neither uses profile feedback in these runs.

Every run checks these results before reporting medians.

1. The serial Rust parser writes JSON with `AWPY_TICK_SEGMENTS=1`. Serial parsing preserves unchanged baselines across full packets. The default parallel snapshot query in awpy 3.7.0 can lose weapon variants at those boundaries ([issue 8](https://github.com/wcygan/bloodhound/issues/8)).
2. [verify_parity.py](verify_parity.py) compares every exported TSV field in row order against that JSON. Its `--exact-floats` option requires numerical equality after parsing the text. The gate also compares all 15 TSV files byte for byte between one worker and the full pool. The schema list in the verifier defines coverage. Raw tabs and newlines in strings cannot be represented unambiguously by this TSV format.
3. The untimed warmup pair writes temporary binary files for `cmp`. They contain every area lookup, route and ray result, the sampled tick IDs, every area control label and team flag, and all five control summaries as raw f32 bits. Both CLIs accept an optional check file after the mesh path. Use new paths for these files. They are test fixtures with no stable storage contract.
4. [report.py](report.py) checks counts for the full match and each projection, plus spatial totals for each trial. The Blood CLI also checks serial and parallel paths and rays directly, compares reachability with and without the distance matrix and checks the cache scans against the parsed positions.

The Rust parser uses its default parallel settings for all timings. The script clears inherited `AWPY_TICK_SEGMENTS` and Rayon thread overrides. Trials alternate which implementation runs first. The operating system's file cache is warm. Both sides start the full-match timer after opening a fresh mapping and stop with results still live. This includes first access to mapped pages, parsing all requested data, sampling snapshots every 64 ticks and computing player statistics. It excludes process startup, file opening, output and destruction. Both implementations create fresh parsers for individual projections.

The spatial benchmark uses all sampled positions, 500 fixed area pairs, 100,000 ray pairs from xorshift32 seed `0x5EED1234`, and up to 100 ticks with at least eight observers. Ray endpoints are 64 and 46 units above area centroids. Raycast and vision include the same smoke sphere. Reachability has no blocked areas in this workload. Asset load, query input preparation, distance-matrix construction and queries have separate timing boundaries. The original ray workload repeated after one cycle through the area list. Use the current driver for both binaries.

The Rust mesh loader uses its native API and Bloodhound builds its hierarchy in parallel. Rust runs all spatial queries serially first. Then a warm [Rayon](https://github.com/rayon-rs/rayon) pool runs each area lookup, path and control tick independently, and calls `occluded_into` on chunks of 256 rays. Rayon is confined to the benchmark. Every parallel answer must match its serial counterpart before reporting results. Only equal-width batches contribute to the parallel speedup column. The stock serial control timings have a separate table.

## Compare Bloodhound builds

To reproduce the comparison with `8759d24`, start at the repository root with that revision available in Git. [prepare_baseline.py](prepare_baseline.py) builds four binaries from a temporary archive. It leaves your checkout in place. The output directory must be new.

```sh
blood build cli.main --opt 3 --lto thin -o ./bloodhound
before="$(mktemp -d)/before"
python3 -B bench/prepare_baseline.py "$before"
compare_bloodhound() {
  base="$1"
  shift
  python3 -B bench/compare.py "$before/$base" ./bloodhound "$demo" "$@"
}
for workers in 18 1; do
  compare_bloodhound cold --trials 13 --workers "$workers" --modes cold
  compare_bloodhound queries --trials 7 --workers "$workers" --modes every1 every4 every64 midpoint keyframes
done
compare_bloodhound stock --trials 11 --workers 18 --modes full
compare_bloodhound cold --trials 11 --workers 18 --modes events projectiles items snapshots
compare_bloodhound export --trials 11 --workers 18 --modes dump cache
compare_bloodhound queries --trials 11 --workers 18 --modes spatial --nav "$nav" --mesh "$mesh"
```

The `stock` binary uses the original CLI. The `cold` binary uses the original library with today's timing boundaries. The `export` binary changes only the order of fused velocity operations so that the output bytes can be compared. The `queries` binary combines the current driver, original algorithms, corrected velocity and [matching navigation rounding](nav-rounding.patch). For parallel area lookup, the baseline driver runs the original single-point method in 128-point batches. The old pathfinder chooses three different tied routes in the Anubis workload, so the last command correctly fails there. Use `run.sh` for a comparison against Rust on all three maps.

[compare.py](compare.py) sets `BLOOD_THREADS` and the CLI worker argument together. It discards a warmup pair, alternates both binaries and reports medians, quartiles and the ratio of medians as TSV. A mismatch stops the comparison. Both binaries need to support the requested command and its result checks.

| Mode | What the numbers measure |
| --- | --- |
| `cold` | `bench-cold` performs one fresh full parse. The separate `wall` measurement covers the entire subprocess. |
| `full` | `bench` reads metadata and lists messages before parsing. These steps bring the mapping and task pool into use. This is a different workload from `cold`. |
| `events`, `projectiles`, `items`, `snapshots` | Each `bench-single` invocation includes preparation and one projection. The event projection comprises kills, damages, bomb, blinds and shots. |
| `every1`, `every4`, `every64`, `midpoint`, `keyframes` | `bench-query` reports index preparation, the snapshot query and their total. The first three use the tick-step sampler. Midpoint selects the middle entry in the distinct tick index. Keyframes selects each full-packet tick. The warmup compares complete BHND v2 bytes, and measured runs check row counts without writing files. |
| `spatial` | Each trial compares all binary answers after the timers stop. The optional all-pairs table takes eight bytes per ordered area pair. |
| `dump` | End-to-end subprocess time including preparation, statistics and writing 15 files. Each file must match byte for byte. |
| `cache` | Saving the full cache, then opening, scanning and closing a mapped view (best of ten), and materializing the match (best of five). The script reports medians of these values and compares complete cache bytes. |

### Compare a collection

Run one demo at a time to avoid competing for the same cores. The [larger comparison](PERFORMANCE.md#full-matches) used five pairs per file after warmup. It excluded the three reference matches, shuffled the remaining files once, and counted a win when the new median was lower. The following example takes a directory of distinct demos. It reports each rejected case by its position in the shuffled list so a failed check cannot silently change the sample.

```sh
python3 -B - "$before/cold" ./bloodhound /path/to/other/demos <<'PY'
import csv, io, pathlib, random, statistics, subprocess, sys
files = sorted(pathlib.Path(sys.argv[3]).glob("*.dem"))
random.Random(6130008).shuffle(files)
speedups = []
for i, demo in enumerate(files):
    result = subprocess.run(
        [sys.executable, "-B", "bench/compare.py", sys.argv[1], sys.argv[2], demo,
         "--trials", "5", "--workers", "18", "--modes", "cold"],
        text=True, stdout=subprocess.PIPE,
    )
    if result.returncode:
        print("Rejected file", i, file=sys.stderr)
        continue
    rows = csv.DictReader(io.StringIO(result.stdout), delimiter="\t")
    row = next(r for r in rows if r["metric"] == "total")
    speedups.append(float(row["before_ms"]) / float(row["after_ms"]))
if not speedups:
    sys.exit("No comparable results")
print("Compared", len(speedups), "of", len(files), "files")
print("Wins", sum(s > 1 for s in speedups), "median speedup", statistics.median(speedups))
if len(speedups) > 1:
    q = statistics.quantiles(speedups, n=10, method="inclusive")
    print("10th and 90th percentiles", q[0], q[-1])
if len(speedups) != len(files):
    sys.exit("Investigate rejected files before using the comparison.")
PY
```

## Check memory and instruction counts

On macOS, `/usr/bin/time -l` reports peak memory footprint, maximum resident set size and instructions retired for a process. On Linux, use `/usr/bin/time -v` for maximum resident set size (reported in KiB) and `perf stat` for instruction counts. Run each command once to warm the file cache, then collect five alternating pairs in fresh processes. The footprint and resident set size are in bytes on macOS. For instruction counts, use the last pair of commands. Each process reads metadata and parses the demo three times.

```sh
for exe in "$before/cold" ./bloodhound; do
  BLOOD_THREADS=18 /usr/bin/time -l "$exe" bench-cold "$demo" 18 >/dev/null
done
for exe in "$before/queries" ./bloodhound; do
  BLOOD_THREADS=18 /usr/bin/time -l "$exe" bench-query "$demo" every1 >/dev/null
done
for exe in "$before/stock" ./bloodhound; do
  BLOOD_THREADS=1 /usr/bin/time -l "$exe" bench "$demo" 1 3 >/dev/null
done
```

## Build standalone probes

These small programs run against the library in this checkout. Build them in temporary workspaces so the CLI stays unchanged. Run the following commands from the repository root in one shell.

```sh
probes="$(mktemp -d)"
(
  set -e
  for probe in verify_queries repeated_routes streaming; do
    dest="$probes/$probe"
    mkdir -p "$dest/cli"
    cp -R lib workspace.blood package.lock "$dest/"
    cp cli/package.blood "$dest/cli/"
    cp "bench/$probe.blood" "$dest/cli/main.blood"
    (cd "$dest" && blood build cli.main --opt 3 --lto thin -o ./probe)
  done
)
```

## Verify individual queries

[verify_queries.blood](verify_queries.blood) compares 23 dataset masks at each worker count. It checks row counts and exact BHND v2 section bytes against a full parse. For lightweight shots it clears the five omitted fields in the full records. Snapshot name IDs depend on whether the parser also collected names at economy boundaries, so the reference uses the same economy setting.

It also compares selective chat and four sparse snapshot queries with the default decoder. The snapshot queries cover ticks on both sides of keyframes, scattered ticks, an interval sample and a short window. Each successful invocation reports 54 checks. Use the serial Rust gate above to check exported values independently.

```sh
BLOOD_THREADS=1 "$probes/verify_queries/probe" "$demo" &&
  BLOOD_THREADS=18 "$probes/verify_queries/probe" "$demo"
```

## Test repeated route origins

[repeated_routes.blood](repeated_routes.blood) compares 500 independent searches against `find_paths_par` at the same worker count. Both approaches reuse search buffers. The driver tests all four weights, alternates the order of the two implementations and reports median nanoseconds across 13 pairs after a warmup. It checks each area ID in every returned path against a serial search outside the timer.

```sh
BLOOD_THREADS=1 "$probes/repeated_routes/probe" "$nav" &&
  BLOOD_THREADS=18 "$probes/repeated_routes/probe" "$nav"
```

The driver selects origins and destinations by area index. The named origin counts assume at least 500 areas and a stride of 37 that is coprime to the area count. The mixed case alternates five frequent origins with 250 other origins. The duplicates case repeats the same 20 pairs.

## Measure memory throughput

[streaming.blood](streaming.blood) first touches one byte per 16 KiB in a fresh mapping. It then times 16 pairs of serial and parallel XOR reductions over the entire file, checking their agreement. Parallel work uses 512 KiB chunks. Exclude pass 0 and divide file size in bytes by median nanoseconds for decimal GB/s. Repeat in fresh processes for independent first-touch samples. These timings describe the machine and file access pattern. They cannot bound a parser that skips bytes.

```sh
BLOOD_THREADS=18 "$probes/streaming/probe" "$demo"
```

## Cross-demo PGO

```sh
./bench/run.sh "$demo" "$nav" "$mesh" 7 --native \
  --pgo-train /path/to/other.dem /path/to/de_nuke.nav /path/to/de_nuke.mesh
```

This trains only Bloodhound on a separate match and map. The harness rejects the same demo, navigation file or geometry file by SHA-256, even after renaming. It uses `llvm-profdata` or Apple's `xcrun llvm-profdata`. Keep these results separate from the matched non-PGO measurements.

## Measure worker costs

The [scheduling model](PERFORMANCE.md#how-close-is-the-parser-to-its-limit) uses a temporary instrumented build. Run these commands from the checkout with an absolute path in `demo`.

```sh
lab="$(mktemp -d)"
cp -R cli lib workspace.blood package.lock "$lab/"
patch -s -d "$lab" -p1 < bench/worker-times.patch
(cd "$lab" && blood build cli.main --opt 3 --lto thin -o ./trace)
for pool in 1 18; do
  BLOOD_THREADS="$pool" "$lab/trace" bench "$demo" 18 12 >/dev/null 2>"$lab/jobs-$pool"
done
```

The CLI argument stays at 18 so both pools receive the same jobs. Each `S` line records a zero-based segment index and its duration in nanoseconds. Each `T` line records setup, schema compilation, reservation, worker execution and merge durations in nanoseconds. The temporary build prints only after merging.

Use the uninstrumented build for end-to-end timings. The following commands reuse `compare_bloodhound` from the build comparison above. [worker_costs.py](worker_costs.py) ranks segment medians, computes a scheduling lower bound and adds the remaining phases. It also calculates the bound using segment costs measured with the full pool active. For other inputs the bound may be unattainable.

```sh
compare_bloodhound cold --trials 13 --workers 18 --modes cold > "$lab/cold.tsv"
python3 -B bench/worker_costs.py "$lab/jobs-1" "$lab/jobs-18" \
  --prep-ms "$(awk '$2 == "prep" { print $4 }' "$lab/cold.tsv")" \
  --stats-ms "$(awk '$2 == "stats" { print $4 }' "$lab/cold.tsv")"
```

## Contention-aware batch regression gates (macOS)

[waves.py](waves.py) builds two temporary Git archives with the same
[benchmark client](waves.blood), `--opt 3 --lto thin` and no PGO, leaving
production sources and your checkout untouched. Both instrumented wave
diagnostics and uninstrumented release throughput comparisons share the same
client, pair alternation, warmup exclusion and validation rules.

**Platform support:** `waves.py` requires macOS (Darwin) because per-wave
counters read `proc_pid_rusage` (`rusage_info_v4`) and whole-process summaries
read `getrusage(RUSAGE_CHILDREN)`. On Linux, use `compare.py` with
`/usr/bin/time -v` and `perf stat` instead. Keep logs and reports free of file
paths, hostnames, usernames and player identifiers; `waves.py` and
`wave_report.py` omit all of them by design.

**CPU stress is strictly opt-in:** `--load 0` is the default. Only pass
`--load N` on a machine where controlled CPU contention is acceptable.

### Short local check (no CPU stress)

Run an uninstrumented throughput comparison first (no `lib/batch.blood`
patching, no handshake overhead) and an instrumented wave check with zero
competing processes.

```sh
lab=$(mktemp -d)
# 1. Uninstrumented release throughput comparison (resident subset)
python3 -B bench/waves.py "$BASE" "$CAND" "$FIX" "$lab/throughput.jsonl" \
  --uninstrumented --pairs 5 --workers 18 --subset 12 --count 188
python3 -B bench/wave_report.py "$lab/throughput.jsonl"

# 2. Instrumented per-wave check (no competing load)
python3 -B bench/waves.py "$BASE" "$CAND" "$FIX" "$lab/waves-quiet.jsonl" \
  --pairs 5 --workers 18 --subset 12 --count 188
python3 -B bench/wave_report.py "$lab/waves-quiet.jsonl"
```

### Extended controlled-load experiment

Start with a same-binary control (`$CAND` against `$CAND`) to calibrate noise
bounds for your machine, then run alternating baseline/candidate pairs under
opt-in CPU load. Run a resident cycled subset and the full (partly resident)
corpus as separate series and pass both logs to `wave_report.py` so they are
grouped separately.

```sh
lab=$(mktemp -d)
# 1. Same-binary control and threshold calibration (opt-in load)
python3 -B bench/waves.py "$CAND" "$CAND" "$FIX" "$lab/control.jsonl" \
  --pairs 5 --workers 18 --subset 12 --count 188 --load 8
python3 -B bench/wave_report.py --calibrate "$lab/control.jsonl"

# 2. Resident cycled subset under steady and toggled opt-in load
python3 -B bench/waves.py "$BASE" "$CAND" "$FIX" "$lab/resident-step.jsonl" \
  --pairs 5 --workers 18 --subset 12 --count 188 --load 12 --period 4

# 3. Full corpus (typically partly resident; preparation dominates page-ins)
python3 -B bench/waves.py "$BASE" "$CAND" "$FIX" "$lab/full-fixed.jsonl" \
  --pairs 5 --workers 18 --load 8

# 4. Combined report (separates resident and partly-resident series; --json for CI)
python3 -B bench/wave_report.py \
  "$lab/resident-step.jsonl" "$lab/full-fixed.jsonl"
```

`--uninstrumented` skips `lib/batch.blood` instrumentation entirely and measures
only the whole-batch `total` line plus process CPU/page-ins; it does not allow
`--period` because toggling load requires wave boundaries. Without
`--uninstrumented`, the driver inserts temporary boundaries in
`parse_batch_profiled` only inside the temporary archive. Pair zero is warmup
and is excluded by the report. Later pairs alternate revision order. Every run
must match the input byte and file counts, snapshot and kill totals, schema hit
and miss counts, workers and load schedule. Competitors (`--load`) are killed on
exit and have a 1,400-second time limit.

Each JSON line records `mode` (`instrumented` or `uninstrumented`),
`load_schedule`, `window_size`, `platform` (`system`, `release`, `machine`
only), revision SHA, side (0 baseline, 1 candidate), outer process counters,
timed batch call counters and (when instrumented) per-wave phase deltas for
map, prepare, decode, merge, deliver and unmap. Batch wall time minus phase
times is stored as `unmeasured_ns`. All times are nanoseconds.

### Validation, buckets and decision outcomes

`wave_report.py` validates complete wave series (rejecting zero-wave,
truncated, extra, out-of-order, mixed-mode and missing-phase records), checks
both slowdown directions (`candidate_slower` and `baseline_slower`), separates
resident and partly-resident series, and classifies every decode wave pair into
one of three visible buckets:

- **Low-page-in core-matched** (`max(pageins) <= --max-resident-pageins`,
  effective cores within `--core-tolerance`).
- **Low-page-in core-shifted** (low page-ins, effective cores outside
  tolerance). Because internal waits also reduce `CPU / wall`, slowdowns here
  are **never discarded** solely on the effective-core ratio.
- **High-page-in residency bucket** (`max(pageins) > --max-resident-pageins`).
  Residency stalls stay visible in their own bucket and are never silently
  dropped.

Default thresholds are exploratory starting points from #76/#79 (`--gap-threshold
0.25`, `--cpu-gap-threshold 0.10`, `--core-tolerance 0.05`,
`--max-resident-pageins 2`, `--min-comparable-pairs 5`, `--batch-gap-threshold
0.10`). Recalibrate them against same-binary control runs with `--calibrate`.
Every report emits one of three outcomes (text or `--json`, `schema_version: 1`,
shared with `wcygan/deadeye#13` and `wcygan/deadeye#14`):

- **`PASS`**: no wall or CPU gaps exceed thresholds, no unresolved high-page-in
  residency gaps occurred, and at least `--min-comparable-pairs` comparable
  observations were collected.
- **`INVESTIGATE`**: a low-page-in wall gap occurred in either direction (even
  if effective cores dropped, to avoid hiding internal waits), a low-page-in
  CPU-work increase exceeded threshold, or a resident uninstrumented batch gap
  exceeded `--batch-gap-threshold`.
- **`INCONCLUSIVE`**: no qualifying low-page-in regression fired, but comparable
  sample count fell below `--min-comparable-pairs`, high-page-in residency gaps
  occurred, or a partly-resident series showed batch-level gaps requiring a
  resident rerun.

## Test the harness

```sh
python3 -B -m unittest discover -s bench
(cd bench/awpy-oracle && cargo fmt --check && cargo check --release --locked)
```
