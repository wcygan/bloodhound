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
  └─► Optional BHND v2 binary cache (cache.blood)
        └─ 264-byte section directory + zero-copy mmap CacheView (~0.08–0.11 ms scans)
```

### Module Map

Library filenames below are relative to `lib/`. The executable lives in `cli/`.

| Layer | Files | Responsibility |
| --- | --- | --- |
| **Wire & Bitstream** | `bits.blood`, `wire.blood`, `quantized.blood`, `field_path.blood` | Source 2 bit reader, protobuf wire decoding, quantized float decoding, fused Huffman `FieldPath` op table. |
| **Schema & Entity State** | `serializer.blood`, `string_table.blood`, `tables.blood`, `entity.blood` | SendTable/serializer schema compilation, `instancebaseline` & string table tracking, 8-byte `FastField` descriptors, entity delta decode & O(1) bit-skips. |
| **Demo & Datasets** | `demo.blood`, `datasets.blood`, `stats.blood`, `cache.blood`, `error.blood` | Parallel keyframe discovery, LPT worker scheduling, deterministic cross-segment merge, `DatasetMask`, 15 dataset schemas + SoA `Snapshots`, `player_stats`/`round_economy`, `BHND` v2 binary cache & `CacheView`. |
| **Spatial Engine** | `nav.blood`, `geometry.blood`, `map_control.blood` | `.nav` parser + 32×32 spatial grid `find_area` + Morton ordering + CSR A* `find_path` + `AllPairsDist`; `.mesh` parser + parallel SAH BVH4 + 4-wide `f32x4` `TriQuad4` leaves + exact 8-slot `ShadowCache`; exact `raycast_control`, `vision_control`, and `reachability_control`. |
| **CLI & Tests** | `cli/main.blood`, `bits_tests.blood`, `spatial_tests.blood` | CLI entrypoints (`bench`, `bench-single`, `dump`, `bench-spatial`, `bench-cache`) and unit/budget tests. |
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
  ./bloodhound bench <match.dem> [workers] [iters]
  ./bloodhound bench-single <match.dem> <all|events|projectiles|items|snapshots> [workers]
  ./bloodhound dump <match.dem> <out_dir> [workers]
  ./bloodhound bench-spatial <match.dem> <map.nav> <map.mesh>
  ./bloodhound bench-cache <match.dem> [cache.bhc]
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

## Performance Work Guidance

Before optimizing any path, measure where wall-clock time actually goes (`prep`, `parse`, `stats`, spatial build, or query) and establish the hardware speed limit (memory bandwidth, branch/decode bound, or straggler tail). For consumer-driven performance triage, telemetry profiling, and crosslinked `wcygan/bloodhound` ↔ `wcygan/deadeye` feedback loops, use [$perf-feedback-loop](.agents/skills/perf-feedback-loop/SKILL.md):

- **Demo parsing (`demo.blood`, `entity.blood`, `field_path.blood`):** Cold full-match throughput is already ~11.2–13.4 GB/s on 18-core M5 Max (~139.5× faster than `awpy 3.7.0`). Avoid changes that bloat per-entity state or break `limit == 0` fast skips, `DatasetMask` pruning, or per-keyframe LPT balance.
- **Spatial queries (`nav.blood`, `geometry.blood`, `map_control.blood`):** Keep BVH4 nodes and `TriQuad4` leaves cache-friendly and SIMD-aligned; keep `.nav` lookup tables dense and CSR-backed.
- **Open roadmap:** Larger architectural ideas (schema-specialized decoders, exact volumetric PVS, ALT pathfinding, `.blmesh`/`.blnav` caches, Arrow/Parquet + Python bindings, Linux/Windows CI) are tracked in GitHub Issues (`wcygan/bloodhound/issues`).

---

## Branding, Privacy & Git Hygiene

- **Brand & voice:** Follow [BRANDING.md](BRANDING.md) for any docs, visuals, or release materials. Exact palette: Blood `#dc1f3a`, Black `#0e0e0e`, Bone `#f1ede4`. Keep logo artwork flat and scaled by whole-integer multiples of `assets/brand/src/grid.py` (never blur, glow, rotate, stretch, or recolor pixels). Write "Bloodhound for CS2" on first mention, keep CLI/dataset/error names literal, and report plain measurements with hardware and method.
- **Keep private and build artifacts out of git:** Never commit `.dem`, `.nav`, `.mesh`, `.bhc`, `.profraw`, `.profdata`, compiled binaries (`/bloodhound`), `__pycache__/`, or personal local filesystem paths/match identifiers.
- **Explicit approval before publishing:** Do not commit, push, merge, delete branches, or open/edit GitHub issues or releases without explicit user approval.
