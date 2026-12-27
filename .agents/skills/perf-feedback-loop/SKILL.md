---
name: perf-feedback-loop
description: >-
  Run Bloodhound's performance and telemetry feedback loop with downstream
  consumers (especially Deadeye): triage incoming perf/API GitHub issues from
  Deadeye's $bloodhound-feedback, measure phase-split speed limits, verify zero
  parity/allocation regressions, and crosslink fixes back to wcygan/deadeye.
  Don't use for routine demo parsing or standalone packaging (use
  $bloodhound-library for consumer pin bumps).
---

# Bloodhound performance & telemetry feedback loop

Bloodhound is the performance-critical core beneath downstream apps like
[Deadeye](https://github.com/wcygan/deadeye). This skill closes the loop
between consumer telemetry, engine optimization, and crosslinked GitHub issues.

## Related skills & repositories

- **In `wcygan/bloodhound`:**
  - `$bloodhound-library` (`.agents/skills/bloodhound-library/SKILL.md`): consumer
    GitHub dependency integration, pin updates, and `./examples/test-github.sh`.
- **In `wcygan/deadeye`:**
  - `$bloodhound-feedback`: pre-authorized consumer skill that files anonymized
    `perf(...)`, `api(...)`, and `bug(...)` issues onto `wcygan/bloodhound`.
  - `$perf-feedback-loop`: measures Deadeye's end-to-end waterfall (ingest,
    DuckDB/SQLite, 2D/3D frames), routes engine bottlenecks here, and re-tests
    after bumping Deadeye's `package.blood` pin.
- **Anchor telemetry issues:** `wcygan/bloodhound#22` (engine `ParseProfile` /
  `CacheProfile` / `SpatialProfile` + Chrome Trace) ↔ `wcygan/deadeye#13`
  (ingest waterfall, storage counters, 512-frame hitch ring) & `wcygan/deadeye#12`
  (dual-store `library.sqlite3` + `analytics.duckdb` + BHND v3 architecture).

## 1. Triage incoming consumer perf/API issues

Inspect open performance and API issues before profiling or coding:

```sh
gh issue list -R wcygan/bloodhound --state open --limit 50
gh issue list -R wcygan/deadeye --state open --limit 50
```

For each incoming `perf(...)` or `api(...)` report from Deadeye:
1. **Check the pinned rev:** Compare the reporter's pinned commit in the issue
   body against `wcygan/bloodhound` `main`. If already fixed on `main`, comment
   with the fixing SHA so Deadeye can bump its pin via `$bloodhound-library`.
2. **Verify boundary attribution:** Confirm whether wall time or RSS sits in
   Bloodhound core (`prep`, `parse`, `merge`, `stats`, Layer-2 analytics, BHND
   v3 encode/decode, `.bl*` load, spatial queries) vs. Deadeye host work
   (process spawn, `staging/` I/O, DuckDB append, SQLite WAL, GPU). If it is
   host-side, note the exact split and crosslink onto `wcygan/deadeye`.
3. **Establish the hardware speed limit:** Anchor the target against Bloodhound
   baselines on 18-core M5 Max (cold full-match parse ~11–13 GB/s / ~20–25 ms
   per 270 MB match, BHND v3 `CacheView` scan `0.091 ms`, full reload `1.05 ms`,
   `AllPairsDist` reachability `0.27 ms` / 100 ticks) and worker straggler
   balance (`p50 / max > 0.85`).

## 2. Measure, fix, and verify without regressing `DS_ALL`

- Prefer fixing root causes in `lib/` over asking consumers to work around
  them: expose zero-alloc `_into` / scratch-reusing `_with` APIs, `SchemaCache`
  / `ReplayIndex` / `CacheView` reuse, compact interval/bitset encodings, or
  optional BHND v3 TLV tags rather than forcing copies downstream.
- Preserve every Bloodhound invariant:
  - Frozen `awpy 3.7.0` 15-table parity (`0` diffs across all 15 datasets,
    `1w == par` byte-identical TSVs).
  - Zero `unsafe` in `lib/`, single external dependency (`snappy`), no hot
    struct bloat on `PawnState`/`EntityWorld`, all `@budget(max_heap_allocs: 0)`
    tests green.
- Run the verification gate before claiming a gain:
  ```sh
  blood check && blood test --all-reaching && blood lint
  ./bench/run.sh <match.dem> <map.nav> <map.mesh> 5 --native
  ```
  Keep cold full-match, single-dataset, cached `.bhc`, and spatial numbers
  strictly separate.

## 3. Crosslink fixes back to `wcygan/deadeye`

Always scrub private data before posting to public GitHub issues (never post
local paths, real demo filenames, player names, SteamIDs, or match IDs).
Publishing, pushing, or editing GitHub issues requires explicit user approval
unless already granted for the task.

Once a perf/API fix is pushed to `wcygan/bloodhound` `main`:
1. Close or update the `wcygan/bloodhound` issue with the commit SHA, hardware,
   method, and exact before/after numbers.
2. Post a short crosslink comment on the corresponding `wcygan/deadeye` issue
   (e.g., `gh issue comment -R wcygan/deadeye <num>`) with the new Bloodhound
   SHA and any new opt-in API/flag so Deadeye's `$perf-feedback-loop` can bump
   its pin and verify the end-to-end improvement.
