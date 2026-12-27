# Batch Concurrency & Worker-Budget Evaluation (BH #78)

This document records how `lib/batch.blood` currently controls worker concurrency,
how `bench/worker_sweep.py` evaluates fixed worker budgets under CPU contention,
and the exact seam that would be needed if an adaptive in-pool policy were ever
justified over existing host controls.

No synthetic benchmark numbers are reported here. Run `bench/worker_sweep.py` on
local corpora and coordinate live replay frame-latency measurements with
`wcygan/deadeye#16` before changing defaults.

## Background Evidence

From Bloodhound issue #76 (referenced in `BH_78.md`): adding 12 CPU competitors
slowed all 75 matched resident decode waves on `7c81bba`.

- Median paired wall time: `+64.63%`
- CPU time: `+3.58%`
- Instructions retired: `-0.006%`
- Effective cores: `17.26 -> 11.00`
- Decode page-ins: `0`

That reproduces contention, but it does **not** establish that lowering the
worker budget improves loaded batch throughput or interactive replay latency.

## Critical Distinction: `BLOOD_THREADS` vs `BatchOptions.max_workers`

In the current checkout, `BatchOptions.max_workers` is **not** an in-pool
concurrency cap for parallel batch decoding. Inspection of `lib/batch.blood`
shows:

| Phase / Call Site | Location | What Controls Concurrency Today |
| --- | --- | --- |
| Effective `workers` local | `lib/batch.blood:2006, 2044, 2084, 2127, 2312` (`821, 945` single) | `if opts.max_workers == 0 { std.tasks.Tasks.width() } else { opts.max_workers }` |
| Wave file mmap | `lib/batch.blood:1927` (`map_wave_files_par`) | `std.tasks.run_workers(nw, ...)` (bounded by `window_size`, sequential if `workers <= 1`) |
| Wave signon + scan | `lib/batch.blood:1101, 1227` (`prepare_wave`) | `std.tasks.run_workers(nw, ...)` (bounded by `window_size`, sequential if `workers <= 1`) |
| Segment plan hint | `lib/batch.blood:1219, 1267` (`plan_parse_request`) | Uses `workers` (partition count hint only) |
| **Batch decode** | `lib/batch.blood:1438` (`decode_wave`), `lib/batch.blood:2244` (`decode_wave_profiled`) | **`std.tasks.par_map_dynamic` on the ambient `std.tasks.Tasks` pool (`BLOOD_THREADS`)**; ignores `opts.max_workers` whenever `workers > 1` |
| **Single cached decode** | `lib/batch.blood:872-873, 898-899` (`parse_match_cached`) | Calls `schedule_segments(..., std.tasks.Tasks.width())` and `par_map_dynamic` on the ambient pool; ignores `opts.max_workers` whenever `workers > 1` |
| Wave merge | `lib/batch.blood:1538, 1545` (`merge_wave_parallel`) | `par_for_chunks_mut` across `nw` slots; sets `merge_workers = 1` when `nw >= 4 && workers > 1` |
| Wave unmap | `lib/batch.blood:1861` (`close_maps_par`) | `std.tasks.run_workers(n, ...)` where `n` receives `workers` |

### Validating Actual Participation

`parse_batch_profiled` (`lib/batch.blood:2341-2347`) computes
`ParseProfile.worker_count` via `bloodhound.profile.normalize_worker_lanes`
(`lib/profile.blood:398-426`). That value is the number of **unique raw OS
thread IDs** that decoded at least one profiled segment span.

Because `decode_wave_profiled` dispatches across the ambient pool, running with
`BLOOD_THREADS=18` and `BatchOptions.max_workers=4` can still report
`worker_count` up to `18`. `bench/worker_sweep.py` therefore tracks:

- `host_pool_width` (`BLOOD_THREADS`)
- `batch_max_workers` (`BatchOptions.max_workers`)
- `control_mode`:
  - `host_pool`: sets `BLOOD_THREADS = budget` and `max_workers = 0`
  - `max_workers_only`: holds `BLOOD_THREADS = fixed_host_pool` and sets
    `max_workers = budget`

Any wave where `observed_worker_count > batch_max_workers` (when
`batch_max_workers > 0`) fails validation with `max_workers_not_enforced`.
Any wave where `observed_worker_count > host_pool_width` fails with
`exceeded_host_pool`.

## Evaluation Protocol (`bench/worker_sweep.py`)

Hold constant: `DS_ALL`, snapshot step `64`, `window_size = 6`, input order,
and cache lifetime. Target machine: 18-core M5 Max.

- **Fixed budgets:** `4, 8, 12, 18` (`--budgets`)
- **Corpus modes:**
  - `resident`: 12 resident inputs cycled over 188 entries (`input_000..input_011`)
  - `distinct`: 188 distinct inputs (`input_000..input_187`), page-ins reported separately
- **Load schedules:**
  - `idle`: 0 competitors on every wave
  - `steady`: 8 CPU-bound competitors on every wave
  - `toggled`: 12 competitors toggled every 4 waves (`baseline` -> `contended` -> `recovery`)
- **Order control:** Warmup trial(s) discarded; measured trials alternate forward
  and reverse budget order.
- **Metrics:** Batch decimal GB/s, decode wall p50/p95 (ms), CPU seconds,
  effective cores (`cpu_s / wall_s`), peak RSS (MiB), page-ins, straggler ratio,
  allocation counters, and post-contention recovery (slowdown %, first recovery
  wave, recovery tail ratio, waves to recover within 5% of baseline).
- **Correctness gates:** Output order, frozen parity, determinism, allocation
  budgets, and `ParseProfile.worker_count` validation must all pass before a
  configuration can be selected.
- **Privacy:** Local paths, demo/asset filenames, player names, and SteamID64
  values are stripped or redacted from all outputs.

### Commands

Inspect the alternating plan without touching demos or spawning load:

```sh
python3 -B bench/worker_sweep.py --plan --control-mode host_pool --corpus-mode resident
```

Run against a wave-level runner command that prints one JSON object per line
(the harness sets `BLOOD_THREADS={pool_width}` automatically):

```sh
python3 -B bench/worker_sweep.py \
  --control-mode host_pool \
  --corpus-mode resident \
  --budgets 4,8,12,18 \
  --schedules idle,steady,toggled \
  --out-jsonl /tmp/bh78-resident.jsonl \
  --command '<runner> --max-workers {max_workers} --window {window_size} --wave {wave_index}'
```

Analyze previously collected JSONL telemetry:

```sh
python3 -B bench/worker_sweep.py --analyze /tmp/bh78-resident.jsonl --format md
```

## Decision: Do Existing Host Controls Suffice?

**Current decision: keep defaults unchanged and use host-side pool sizing.**

1. Deadeye owns foreground scheduling and the task pool. Bloodhound should stay
   usable without host load sensors.
2. Today, `BLOOD_THREADS` / `std.tasks.Tasks` pool width is the **only** control
   that actually bounds parallel batch decode workers for `workers > 1`.
3. Do not add an adaptive concurrency API or change `BatchOptions.max_workers: 0`
   unless measured sweeps on both the 12-input resident cycle and the 188-input
   distinct corpus show a clear gain over the best fixed budget **and** live
   Deadeye replay measurements (`wcygan/deadeye#16`) confirm an interactive
   frame-latency benefit.

## Exact In-Pool Cap Seam (Only If Later Justified)

If Deadeye must share a single wide `std.tasks.Tasks` pool (e.g., 18 threads)
while strictly capping Bloodhound decode concurrency below `Tasks.width()`, the
minimal seam required is:

1. **Bounded dynamic map in `std.tasks`:** Add or expose a worker-capped variant
   of `par_map_dynamic` accepting `max_workers: u64` (effective cap
   `min(max_workers, Tasks.width())` when `max_workers > 0`).
2. **Decode call sites in `lib/batch.blood`:** Replace the uncapped
   `std.tasks.par_map_dynamic(...)` calls in:
   - `decode_wave` (`lib/batch.blood:1438`)
   - `decode_wave_profiled` (`lib/batch.blood:2244`)
   - `parse_match_cached` (`lib/batch.blood:873, 899`)
3. **Consistent scheduling hints:** Pass the same effective cap
   (`min(workers, Tasks.width())`) into `schedule_segments`
   (`lib/batch.blood:872, 898`) and keep `plan_parse_request`
   (`lib/batch.blood:1219, 1267`) aligned with it.
4. **Regression guard:** Assert `ParseProfile.worker_count <= effective_cap` in
   `parse_batch_profiled` tests (and verify with `--control-mode max_workers_only`
   in `bench/worker_sweep.py`).

Until sweep and replay measurements justify that change, leave `lib/batch.blood`
and its public API untouched.
