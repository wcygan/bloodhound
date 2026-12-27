# Bloodhound (`bloodhound`)

Bloodhound for CS2 is a Counter-Strike 2 demo parser and spatial analytics engine written from scratch in pure [Blood](https://github.com/anomalyco/blood) (`lib/package.blood`, single external dependency: `snappy`). It achieves 135–138× faster cold full-match parsing than native Rust `awpy 3.7.0`, with zero `unsafe` and 0-diff column-level output parity across all 15 datasets.

---

## CLI and library

For dependency setup, version pinning, or changes to the package boundary, use [$bloodhound-library](.agents/skills/bloodhound-library/SKILL.md).

- Build `cli.main` from the workspace root for command-line use. The CLI owns host services and the task pool.
- Import `bloodhound` from `lib/` for application use. Keep executable entry points and service providers out of the library. External apps install their own task pool.
- Run `./examples/test-github.sh [match.dem]` for integration changes. It checks a pinned GitHub revision independently of the workspace. See [examples](examples/README.md) for updates.

## Non-Negotiable Invariants

1. **Frozen `awpy 3.7.0` parity checkpoint (Option C).**
   `awpy 3.7.0` (`AWPY_TICK_SEGMENTS=1`) is Bloodhound's frozen 15-table regression oracle. We no longer chase `awpy 3.8+` schema churn. Every change to demo framing, bitstream/entity decoding, dataset projection, or spatial math must maintain:
   - **0 column diffs** against serial Rust `awpy 3.7.0` (`AWPY_TICK_SEGMENTS=1`) across all 15 canonical datasets (`bench/verify_parity.py`).
   - **Byte-identical determinism** between single-worker (`1w`) and parallel (`18w`) TSV dumps (`45/45` tables).
   - **Additive opt-in boundary:** All new Bloodhound-native 64 Hz/subtick and spatial primitives live in opt-in `DatasetMask` flags (`1 << 16+`, never added to `DS_ALL`) and Layer-2 post-processing modules.
   - **Raw-measurements-first boundary:** `lib/` exposes exact, reproducible physical telemetry and geometric quantities — no black-box composite ratings or vendor-specific hardware actuation heuristics in `lib/`.
   - Never introduce lossy approximations into exact paths (for example, `ShadowCache` and `DatasetMask` pruning must produce identical results to brute-force evaluation). If an optimization changes the data contract or adds precomputation, expose it as an explicit opt-in API (like `.bhc` caching or `AllPairsDist`).

2. **Honest, reproducible benchmarks.**
   - Keep **cold full-match** (`mmap`'d `.dem` → all 15 datasets), **single-dataset**, **cached `.bhc`**, **symmetrical non-PGO**, and **cross-demo PGO** measurements strictly separate.
   - Never train PGO on the demo being benchmarked (`bench/run.sh --pgo-train` enforces distinct SHA-256 hashes).
   - Use `AWPY_TICK_SEGMENTS=1` for parity ground truth only; always benchmark `awpy 3.7.0` with its default parallel execution (and `--native` for symmetrical CPU tuning). Serial ground truth avoids `awpy 3.7.0`'s parallel `snapshots_query` bug where unchanged `instancebaseline` string tables are dropped across a `DEM_FullPacket` boundary (misclassifying weapons such as `m4a1_silencer` as `m4a1`; see issue #8).

3. **Zero `unsafe` and allocation discipline on hot paths.**
   - Do not introduce `unsafe` blocks or FFI shortcuts for core parsing/spatial paths.
   - Preserve `@budget(max_heap_allocs: 0)` tests and keep inner decode/query loops allocation-free (pre-allocated scratch buffers reused via `.clear()`, columnar `SoA` storage, `f32x4` SIMD, and `DatasetMask` bit-skipping).

---

## Architecture Overview

### End-to-End Pipeline

```text
.dem (mmap_ro_os)
  │
  ├─► Parallel speculative keyframe scan (demo.blood, ~2 ms)
  │     └─ locates DEM_FullPacket offsets with inductive exact-boundary proof
  │        (automatic sequential framing fallback on any mismatch)
  │
  ├─► Every-keyframe LPT work-stealing workers (demo.blood)
  │     ├─ DatasetMask compiles only required entity classes & fields
  │     ├─ Fused Huffman FieldPath + 8-byte FastField decode (field_path.blood, entity.blood)
  │     └─ Untouched entities skip immediately (limit == 0)
  │
  ├─► Deterministic cross-segment reconciliation & SoA merge (demo.blood, datasets.blood, stats.blood)
  │     └─ rounds, players, kills, damages, bomb, blinds, shots, grenades,
  │        fires, smokes, item_events, chat, round_economy, player_stats, snapshots
  │
  └─► Optional BHND v3 binary cache (cache.blood)
        └─ O(1) section directory + optional TLV extensions + zero-copy mmap CacheView (~0.09 ms scans)
```

### Module Map

Library filenames below are relative to `lib/`. The executable lives in `cli/`, the C ABI in `cabi/`, and Python bindings in `python/`.

| Layer | Files | Responsibility |
| --- | --- | --- |
| **Wire & Bitstream** | `bits.blood`, `wire.blood`, `quantized.blood`, `field_path.blood` | Source 2 bit reader, protobuf wire decoding, quantized float decoding, fused Huffman `FieldPath` op table. |
| **Schema & Entity State** | `serializer.blood`, `string_table.blood`, `tables.blood`, `entity.blood` | SendTable/serializer schema compilation, `instancebaseline` & string table tracking, 8-byte `FastField` descriptors, entity delta decode & O(1) bit-skips. |
| **Demo & Datasets** | `demo.blood`, `batch.blood`, `datasets.blood`, `stats.blood`, `cache.blood`, `error.blood` | Parallel keyframe discovery, LPT worker scheduling, cross-demo `SchemaCache` batching, deterministic cross-segment merge, `DatasetMask`, 15 dataset schemas + SoA `Snapshots`, `player_stats`/`round_economy`, `BHND` v3 binary cache & `CacheView`. |
| **Spatial Engine** | `nav.blood`, `geometry.blood`, `dynamic_scene.blood`, `map_control.blood` | `.nav` parser + 32×32 spatial grid `find_area` + Morton ordering + CSR A*/`NavAlt` `find_path` + `AllPairsDist`; `.mesh` parser + parallel SAH BVH4 + 4-wide `f32x4` `TriQuad4` leaves + exact 8-slot `ShadowCache`; dynamic OBBs & smoke voxel DDA; exact `MapControlPvs` + `raycast_control`, `vision_control`, and `reachability_control`. |
| **Profiling & Telemetry** | `profile.blood`, `cabi/profile.blood`, `profile*_tests.blood` | Zero-allocation, PII-free `ParseProfile`, `CacheProfile`, `SpatialProfile`, per-worker `WorkerSpan` lane normalization, and Perfetto / Chrome Trace JSON export (`encode_chrome_trace_parse`, `encode_chrome_trace_events`). |
| **CLI, C ABI & Python** | `cli/main.blood`, `cli/bench.blood`, `cabi/lib.blood`, `python/src/bloodhound/_native.py` | CLI entrypoints (`export`, `batch`, `find`, `info`, `spatial`, `bench*`, `dump`), Arrow C Data Interface / IPC cdylib (`cabi/bloodhound.h`), and PyArrow/Polars Python bindings. |
| **Benchmark Harness** | `bench/run.sh`, `bench/verify_parity.py`, `bench/awpy-oracle/` | End-to-end parity gate + multi-trial interleaved benchmark runner against pinned `awpy = "=3.7.0"`. |
| **Brand Assets** | `BRANDING.md`, `assets/brand/` | Pixel-grid logo generator (`src/grid.py`, `src/build.py`), brand rules, and README intro media. |

---

## Blood Toolchain & Dev Loop

This is a store-backed Blood workspace (`.blood/` auto-syncs disk edits). Use `blood guide` for language laws, `blood guide std` for typed stdlib signatures, and `blood guide list` for topic guides.

- **Inner loop:** edit `.blood` files, then run `blood test` (fast; checks touched tests and reachable code).
- **Finish gate (required before claiming done):**
  ```sh
  blood check && blood test && blood lint
  ```
  (`blood-lint.json` intentionally allows `unwired_export` for library APIs.)
- **Release binary build:**
  ```sh
  blood build cli.main --opt 3 --lto thin -o ./bloodhound
  ```
- **CLI subcommands:**
  ```sh
  ./bloodhound export <match.dem> --out <dir> [--preset awpy|mechanics|tactical] [--format arrow|tsv|csv|jsonl|bhc]
  ./bloodhound batch <dir-or-demos...> --out <dir> [--preset awpy|mechanics|tactical] [--concurrency <n>]
  ./bloodhound find <dir-or-demos...> [--event kill|weak-peek|smoke|info] [--weapon <name>] [--player <name-or-id>]
  ./bloodhound info <match.dem> [--convars] [--json]
  ./bloodhound bench <match.dem> [workers] [iters] [--profile-json] [--trace <file.json>]
  ./bloodhound bench-cold <match.dem> [workers] [--profile-json] [--trace <file.json>]
  ./bloodhound bench-single <match.dem> <all|events|projectiles|items|snapshots> [workers]
  ./bloodhound dump <match.dem> <out_dir> [workers]
  ./bloodhound bench-spatial <match.dem> <map.nav> <map.mesh> [check.bin] [--profile-json] [--trace <file.json>]
  ./bloodhound bench-cache <match.dem> [cache.bhc] [--profile-json] [--trace <file.json>]
  ```
- **Analytics presets (`export` / `batch`):**
  - `--preset awpy` — frozen 15-table `awpy 3.7.0` schema (`tick_step=64`).
  - `--preset mechanics` — core tables plus `shot_contexts` (64 Hz + subtick) and `grenade_throws` (`tick_step=64`; pass `--tick-step 4` for 16 Hz snapshots).
  - `--preset tactical` — `mechanics` plus `round_triggers`, and `engagements`/`tick_spatial` when `--nav`/`--mesh` are provided (`tick_step=64`; pass `--tick-step 4` for 16 Hz snapshots/engagements).
- **Full parity & benchmark verification (when demos and `.nav`/`.mesh` assets are available):**
  ```sh
  ./bench/run.sh <match.dem> <map.nav> <map.mesh> 5 --native
  ```
  See [bench/README.md](bench/README.md) for cross-demo `--pgo-train` and asset download (`uvx awpy get navs`, `uvx awpy get tris`).

---

## Performance Work & Telemetry Guidance

Before optimizing any path, measure where wall-clock time actually goes (`prep`, `keyframe_scan`, `parse`, `merge`, `stats`, cache encode/decode, spatial build, or query) and establish the hardware speed limit (memory bandwidth, branch/decode bound, or straggler tail). For consumer-driven performance triage, telemetry profiling, and crosslinked `wcygan/bloodhound` ↔ `wcygan/deadeye` feedback loops, use [$perf-feedback-loop](.agents/skills/perf-feedback-loop/SKILL.md).

### Built-In Telemetry & Profiling (`lib/profile.blood`)

Bloodhound ships zero-allocation, PII-free-by-construction profile structs and Perfetto / Chrome Trace export behind opt-in `*_profiled` entrypoints so default hot paths (`parse_match`, `is_occluded`, `find_path`, `DS_ALL`) stay at **0% observer overhead**:

- **CLI profiling & Chrome Trace export** (always write traces to a temp directory outside the repo; outputs contain zero file paths, demo names, player names, or SteamIDs):
  ```sh
  ./bloodhound bench <match.dem> 18 3 --profile-json --trace /tmp/bench_trace.json
  ./bloodhound bench-spatial <match.dem> <map.nav> <map.mesh> --profile-json --trace /tmp/spatial_trace.json
  ./bloodhound bench-cache <match.dem> /tmp/match.bhc --profile-json --trace /tmp/cache_trace.json
  ```
- **Library opt-in APIs (`lib/`):**
  - `ParseProfile` via `bloodhound.demo.parse_match_profiled` / `parse_match_profiled_traced` and `bloodhound.batch.parse_batch_profiled` (`prep_ns`, `keyframe_scan_ns`, `parse_ns`, `merge_ns`, `stats_ns`, `l2_ns`, `worker_count`, `worker_min_ns`, `worker_p50_ns`, `worker_max_ns`, `straggler_ratio`, `fallback_sequential`, `input_bytes`, `decompressed_bytes`, `entity_updates`, `fast_skips_limit0`, `peak_scratch_bytes`).
  - `CacheProfile` via `bloodhound.cache.encode_match_profiled` / `decode_match_profiled` / `inspect_cache_profile` / `CacheView.profile` and `bloodhound.batch.SchemaCache.profile` (`encode_ns`, `decode_ns`, `total_bytes`, `ext_bytes_by_tag: [u64; 12]`, `schema_cache_hits`, `schema_cache_misses`, `schema_compile_ns`).
  - `SpatialProfile` via opt-in `*_profiled` methods on `VisibilityMesh`, `VisibilityScene`, `Nav` / `NavAlt`, and `MapControlPvs` (`bvh_nodes_visited`, `tri_quads_tested`, `shadow_cache_hits`, `shadow_cache_misses`, `dynamic_obb_tests`, `smoke_dda_cells`, `dijkstra_pops`, `alt_pruned_count`).
  - Perfetto / Chrome Trace JSON via `bloodhound.profile.encode_chrome_trace_parse` (main phase lane + per-worker `worker 0..N-1` lanes) and `encode_chrome_trace_events`.
- **C ABI & Python accessors:** `bh_parse_profile_json`, `bh_parse_profile_bytes_json`, `bh_parse_trace_json`, `bh_schema_cache_profile_json`, `bh_cache_view_profile_json`, `bh_mesh_handle_occluded_profile_json`, `bh_nav_handle_path_profile_json`, and Python wrappers (`parse_profile`, `parse_profile_bytes`, `parse_trace`, `SchemaCache.profile`, `CacheView.profile`, `VisibilityMesh.occluded_profile`, `Nav.find_path_profile`).

### Bottleneck Diagnosis Checklist

Use these telemetry signals to locate real bottlenecks before editing hot code:

- **Demo parsing (`demo.blood`, `entity.blood`, `field_path.blood`):** Cold full-match throughput is ~11.2–13.4 GB/s on 18-core M5 Max (~140.5× faster than `awpy 3.7.0`; warm profiled parse ~21.2 ms / 12.7 GB/s).
  - `fallback_sequential == true` on a normal match → speculative keyframe framing missed a boundary and dropped to sequential scan.
  - `straggler_ratio > 1.25` (`worker_max_ns / worker_p50_ns`) → load imbalance / long tail segment; open `--trace` in Perfetto to inspect per-worker `seg_*` lanes.
  - Drop in `fast_skips_limit0 / entity_updates` (baseline ~75% on `DS_ALL`) → `DatasetMask` pruning or `limit == 0` fast-skip regression.
  - Spike in `peak_scratch_bytes` (baseline ~324 KiB) or `schema_compile_ns` → scratch growth or `SchemaCache` misses across batch windows.
- **BHND v3 cache (`cache.blood`):** Check `ext_bytes_by_tag` (tags `1..11`) when `.bhc` size or `encode_ns`/`decode_ns` grows unexpectedly; `CacheView` scans should stay ~0.09 ms.
- **Spatial queries (`nav.blood`, `geometry.blood`, `dynamic_scene.blood`, `map_control.blood`):** Keep BVH4 nodes and `TriQuad4` leaves cache-friendly and SIMD-aligned; keep `.nav` lookup tables dense and CSR-backed. Check `shadow_cache_hits / (hits + misses)` (~75–80% on coherent rays), `bvh_nodes_visited`, `tri_quads_tested`, `dynamic_obb_tests`, `smoke_dda_cells`, `dijkstra_pops`, and `alt_pruned_count` to verify pruning/caching effectiveness.
- **Open roadmap:** Larger consumer-driven optimizations and architectural changes are tracked in GitHub Issues (`wcygan/bloodhound/issues`) and coordinated with downstream telemetry (`wcygan/deadeye`).

---

## Branding, Privacy & Git Hygiene

- **Brand & voice:** Follow [BRANDING.md](BRANDING.md) for any docs, visuals, or release materials. Exact palette: Blood `#dc1f3a`, Black `#0e0e0e`, Bone `#f1ede4`. Keep logo artwork flat and scaled by whole-integer multiples of `assets/brand/src/grid.py` (never blur, glow, rotate, stretch, or recolor pixels). Write "Bloodhound for CS2" on first mention, keep CLI/dataset/error names literal, and report plain measurements with hardware and method.
- **Keep private and build artifacts out of git:** Never commit `.dem`, `.nav`, `.mesh`, `.bhc`, `.profraw`, `.profdata`, compiled binaries (`/bloodhound`), `__pycache__/`, or personal local filesystem paths/match identifiers.
- **Explicit approval before publishing:** Do not commit, push, merge, delete branches, or open/edit GitHub issues or releases without explicit user approval.
