# blawpy

`blawpy` is a high-performance Counter-Strike 2 demo parser, spatial engine, and analytics library written from scratch in [Blood](https://github.com/blood-lang/blood), targeting full feature and column-level output parity with Rust [`awpy 3.7.0`](https://docs.rs/awpy/3.7.0/awpy/).

On an 18-core Apple M5 Max (macOS arm64), `blawpy` parses a full CS2 match demo across all 15 datasets in **28.6–39.6 ms cold** (**7.1–8.2 GB/s** end-to-end) — **92.9–107.2× faster** than Rust `awpy 3.7.0` compiled with `-C target-cpu=native` (and **102.0×** on Mirage with cross-demo PGO) — while producing **0 diffs across 216,606 rows and 4,149,671 fields** verified against `awpy 3.7.0` serial ground truth (`AWPY_TICK_SEGMENTS=1`).

---

## Feature Parity with `awpy 3.7.0`

- **Demo metadata & raw event access**: `DEM_FileHeader`, `DEM_FileInfo`, outer message index (`list_messages`), filtered raw game-event stream (`read_events`).
- **All 15 match datasets in a single fused parallel pass**:
  - `rounds`, `players`, `kills` (including trade windows), `damages` (with weapon-variant refinement), `bomb`, `blinds`, `shots` (full & lite), `grenades`, `fires`, `smokes`, `item_events` (purchases, pickups, drops), `chat` (`UM_SayText`, `UM_SayText2`, `UM_SayTextChannel`, `CS_UM_SayText`, `CS_UM_SayText2`), `round_economy`, `player_stats` (ADR, KAST, multikills, clutches, opening kills/deaths, flash assists, utility damage), and `snapshots` (configurable tick interval or explicit tick set, column-oriented SoA layout).
- **Navigation mesh (`Nav`)**: CS2 `.nav` parser, point-in-area lookup (`find_area`), A* shortest path (`find_path`, `find_paths_par`), and optional precomputed `AllPairsDist`.
- **3D Visibility (`VisibilityMesh`)**: parallel `.mesh` SAH BVH4 builder with 4-wide SIMD `TriQuad4` leaves (`from_file_par`), exact ray-triangle occlusion (`is_occluded`, `is_occluded_cached`, `occluded_batch_par`).
- **Map Control (`map_control`)**: exact `raycast_control`, `vision_control`, and `reachability_control` (plus `AllPairsDist`-accelerated reachability).
- **Zero-copy binary cache (`BLWP` v2)**: compact `.blwp` cache with a fixed 264-byte section directory and `mmap`-backed `CacheView` for sub-millisecond snapshot scans without re-parsing `.dem`.

---

## Architecture Highlights

Why `blawpy` is **92.9–107.2× faster** than `awpy 3.7.0` on full-match extraction (**8.8–9.1×** even single-threaded) and **3.9–32.8× faster** on single-dataset extraction:

1. **Single fused multi-dataset pass**: `awpy` exposes separate dataset queries that each re-open and re-parse the demo. `blawpy` fuses any subset of datasets (`DatasetMask`) into one pass over the `mmap`'d `.dem` buffer, with per-dataset minimal watched-field compilation (`CompiledPlan.build_filtered`) so single-dataset queries skip unneeded entity fields and ignored netmessages in O(1) bit-skips.
2. **Parallel speculative keyframe scan with deterministic proof**: Instead of sequentially pointer-chasing 115k–160k outer varint frames (`~15–19 ms`), `prepare_demo_par` speculatively locates chunk anchors across all cores, walks all chunks in parallel, and verifies exact byte-boundary alignment by induction from `signon_end_offset` (automatically falling back to a sequential scan on any mismatch). Signon parsing and O(K) `instancebaseline` string-table pre-merging overlap with index scanning, reducing total prep to **`1.9–2.6 ms`**.
3. **Every-keyframe LPT scheduling & zero-copy SoA merge**: Each `DEM_FullPacket` spawns an independent segment scheduled longest-first (`par_map_dynamic(..., 1)`), with deterministic cross-segment boundary reconciliation, binary-search projectile lifetime stitching, and column-wise `PlayerTickSoA` bulk moves.
4. **Packed 8-byte `FastField` + fused Huffman decode & dirty-gated flush**: Compiles depth-0/1/2 entity schemas into 8-byte `FastField` descriptors (encoding watched slot, decoder kind, and fixed skip width), fuses Huffman `FieldPath` decoding directly with `FastField` resolution into a pre-sized buffer, caches decoded class baselines, uses a lazy-grown dense `EntityWorld`, and gates per-tick dataset emission with dirty flags and a 2-cycle sampled-tick bitset.
5. **Parallel adaptive SAH BVH4 + 4-wide SIMD `TriQuad4` leaves + exact 8-slot `ShadowCache`**: `VisibilityMesh.from_file_par` validates triangles, builds an adaptive LPT-scheduled SAH BVH4, and packs `1..=4`-triangle leaves directly into `TriQuad4` SIMD blocks inside parallel workers (**1.4–1.8× faster** than `awpy` to build on all three maps). Every leaf occlusion test evaluates all 4 triangles in one `f32x4` Möller–Trumbore pass, and `map_control` walks nav areas in Morton order with an inline 8-slot SIMD `ShadowCache` (0 false negatives, **52.9–66.0× faster** than `awpy`).
6. **Spatial grid + dense ID map + CSR graph for `Nav`**: Builds a 32×32 spatial grid, O(N) Morton order, dense area-ID table, and flat CSR adjacency weights on `.nav` load so `find_area` runs **89.9–115.1× faster** and parallel `find_path` runs **97.9–127.3× faster**.

---

## Benchmarks

### Methodology & Fairness

- **Machine**: Apple M5 Max (18 logical cores), macOS `Darwin 25.5.0 arm64`.
- **Compilers**: `blood 0.0.19` (`blood build --opt 3 --lto thin`) vs `rustc 1.100.0` (`RUSTFLAGS="-C target-cpu=native" cargo build --release`, pinned `awpy = "=3.7.0"`).
- **Symmetrical non-PGO headline**: Neither `blawpy` nor `awpy` uses PGO in the headline tables below. Both run warm page cache, interleaved across **5 trials** (medians reported).
- **Cross-demo PGO**: Measured separately by training `blawpy` strictly on a *different* map's demo (Nuke → Mirage) so there is zero benchmark overfitting.
- **Full-match vs single-dataset contract**: `FULL_MATCH_ALL` extracts all 15 datasets (`rounds`, `players`, `kills`, `damages`, `bomb`, `blinds`, `shots`, `grenades`, `fires`, `smokes`, `item_events`, `chat`, `round_economy`, `player_stats`, `snapshots` every 64 ticks). Single-dataset rows measure cold `prepare + parse` for each dataset group independently against `awpy`'s corresponding query.
- **Parity gate**: Every benchmark run first verifies `blawpy 1w == blawpy 18w` byte-identically on all 15 TSVs and **0 column diffs** against `AWPY_TICK_SEGMENTS=1` serial `awpy 3.7.0`.

### Symmetrical Non-PGO Medians (`awpy 3.7.0 --native` vs `blawpy`, 5 interleaved trials)

| Benchmark | Mirage (212 MB, 15r)<br>`awpy` → `blawpy` | Anubis (248 MB, 22r)<br>`awpy` → `blawpy` | Nuke (282 MB, 18r)<br>`awpy` → `blawpy` | Speedup |
| --- | ---: | ---: | ---: | ---: |
| **Cold full match (18w, all 15 datasets)** | 2,823.22 → **28.60 ms** | 3,254.58 → **30.36 ms** | 3,681.78 → **39.63 ms** | **92.9–107.2×** |
| Cold full match (1w, all 15 datasets) | 2,823.22 → **316.22 ms** | 3,254.58 → **359.27 ms** | 3,681.78 → **420.56 ms** | **8.8–9.1×** |
| Single dataset: `event_datasets` (18w) | 199.34 → **25.58 ms** | 238.13 → **27.69 ms** | 253.69 → **35.87 ms** | **7.1–8.6×** |
| Single dataset: `projectiles` (18w) | 715.52 → **26.15 ms** | 882.59 → **28.56 ms** | 946.33 → **37.54 ms** | **25.2–30.9×** |
| Single dataset: `item_events` (18w) | 791.35 → **25.33 ms** | 959.58 → **29.26 ms** | 1,044.19 → **35.70 ms** | **29.2–32.8×** |
| Single dataset: `snapshots_64` (18w) | 110.75 → **28.37 ms** | 123.44 → **31.40 ms** | 152.59 → **39.53 ms** | **3.9×** |
| `nav_from_file` *(builds grid+Morton+CSR)* | 0.32 → **0.36 ms** | 0.31 → **0.46 ms** | 0.36 → **0.44 ms** | **0.7–0.9×** |
| `vis_from_file` *(par SAH BVH4)* | 4.53 → **3.14 ms** | 27.39 → **15.39 ms** | 6.12 → **3.98 ms** | **1.4–1.8×** |
| `nav_find_area_all_snaps` (1t) | 98.53 → **0.86 ms** | 119.74 → **1.04 ms** | 163.61 → **1.82 ms** | **89.9–115.1×** |
| `nav_find_path_500` (1t) | 132.07 → **11.98 ms** | 142.60 → **12.98 ms** | 144.87 → **14.96 ms** | **9.7–11.0×** |
| `nav_find_path_500` (18w par) | 132.07 → **1.25 ms** | 142.60 → **1.12 ms** | 144.87 → **1.48 ms** | **97.9–127.3×** |
| `vis_occluded_100k` (1t) | 43.04 → **21.89 ms** | 60.94 → **32.73 ms** | 55.23 → **25.23 ms** | **1.9–2.2×** |
| `vis_occluded_100k` (18w par) | 43.04 → **1.65 ms** | 60.94 → **2.46 ms** | 55.23 → **1.82 ms** | **24.8–30.3×** |
| `map_control_raycast_100t` (18w par) | 572.40 → **10.21 ms** | 790.56 → **14.56 ms** | 806.32 → **12.22 ms** | **54.3–66.0×** |
| `map_control_vision_100t` (18w par) | 224.23 → **4.24 ms** | 365.22 → **6.11 ms** | 448.03 → **6.79 ms** | **52.9–66.0×** |
| `map_control_reach_100t` (18w par) | 98.48 → **1.03 ms** | 124.01 → **1.08 ms** | 119.27 → **1.32 ms** | **90.4–114.8×** |
| `map_control_reach_100t` *(AllPairsDist)* | 98.48 → **0.24 ms** | 124.01 → **0.25 ms** | 119.27 → **0.32 ms** | **372.7–496.0×** |

Cold full-match breakdown (`prep + parse`): Mirage `1.91 + 26.97 ms` (7.4 GB/s), Anubis `2.08 + 28.39 ms` (8.2 GB/s), Nuke `2.62 + 37.20 ms` (7.1 GB/s). One-time per-map `AllPairsDist` build: `15.44 ms` (Mirage), `17.75 ms` (Anubis), `21.81 ms` (Nuke).

### Cross-Demo PGO Delta (Mirage, trained strictly on Nuke)

| Benchmark | Non-PGO `blawpy` | Cross-Demo PGO `blawpy` | vs `awpy 3.7.0 --native` |
| --- | ---: | ---: | ---: |
| `FULL_MATCH_ALL` (18w, cold) | 28.60 ms | **27.23 ms** | **102.0×** *(7.8 GB/s)* |
| `FULL_MATCH_ALL` (1w, cold) | 316.22 ms | **304.48 ms** | **9.1×** |
| `vis_from_file` (par SAH BVH4) | 3.14 ms | **2.99 ms** | **1.4×** |
| `vis_occluded_100k` (1t) | 21.89 ms | **19.71 ms** | **2.2×** |

### Cached `.blwp` v2 Zero-Copy Reload (Separate Contract from Cold `.dem` Parse)

Once a match is saved to `.blwp` (`cache_save`: `15.2–17.3 ms`), repeated analytics do not need to re-parse the `.dem` file:

| Cached Operation | Mirage | Anubis | Nuke |
| --- | ---: | ---: | ---: |
| `CacheView` mmap snapshot scan (zero-copy) | **0.08 ms** | **0.10 ms** | **0.11 ms** |
| Full `MatchData` binary deserialization | **2.12 ms** | **2.55 ms** | **2.89 ms** |

### Honest Tradeoffs & Notes

- **Upfront spatial indexing on `.nav` load**: `nav_from_file` (`0.36–0.46 ms` vs `awpy`'s `0.31–0.36 ms`) spends ~0.04–0.15 ms extra on load to construct a 32×32 spatial grid, Morton order, dense area-ID table, and flat CSR edge weights. That small upfront investment pays back **90–127×** on `find_area` and `find_path` queries.
- **Correctness bug found in `awpy 3.7.0` parallel snapshots**: On the 22-round Anubis demo, `awpy 3.7.0`'s default parallel `snapshots_query` misclassifies 750 active-weapon and 1,376 primary-weapon `m4a1_silencer` rows as `m4a1` across a `DEM_FullPacket` boundary that omits an unchanged `instancebaseline` string table. Serial `awpy` (`AWPY_TICK_SEGMENTS=1`) and `blawpy` (both 1-worker and 18-worker) preserve `m4a1_silencer` with **0 diffs**.

---

## Parity Verification Summary

| Map | Rows | Fields | `1w == 18w` TSVs | Diffs vs `awpy 3.7.0` (`AWPY_TICK_SEGMENTS=1`) |
| --- | ---: | ---: | :---: | ---: |
| Mirage (212 MB, 15 rounds) | 64,582 | 1,214,917 | 15/15 byte-identical | **0** |
| Anubis (248 MB, 22 rounds) | 70,014 | 1,367,817 | 15/15 byte-identical | **0** |
| Nuke (282 MB, 18 rounds) | 82,010 | 1,566,937 | 15/15 byte-identical | **0** |
| **Total** | **216,606** | **4,149,671** | **45/45 byte-identical** | **0** |

---

## Quickstart

### Build & Test

```bash
blood check
blood test
blood lint
blood build --opt 3 --lto thin -o ./blawpy
```

### CLI Commands

```bash
# Cold full-match parse benchmark (18 workers, 3 iterations)
./blawpy bench path/to/match.dem 18 3

# Single-dataset cold parse benchmarks (all | events | projectiles | items | snapshots)
./blawpy bench-single path/to/match.dem all 18

# Dump all 15 datasets as TSVs (for parity verification or inspection)
./blawpy dump path/to/match.dem /tmp/out 18

# Spatial & map-control benchmarks
./blawpy bench-spatial path/to/match.dem path/to/de_mirage.nav path/to/de_mirage.mesh

# Zero-copy BLWP v2 cache benchmark
./blawpy bench-cache path/to/match.dem /tmp/match.blwp
```

### Reproducing Benchmarks & Parity Checks

Everything required to reproduce both the **15-dataset 0-diff parity gate** and the **interleaved head-to-head benchmarks against pinned Rust `awpy = "=3.7.0"`** is included under [bench/](bench/).

1. **Install prerequisites**: [Blood](https://github.com/blood-lang/blood) (`blood` in `PATH`), Rust (`cargo` / `rustc`), and Python 3 (stdlib only).
2. **Obtain a public CS2 `.dem` file and matching `.nav` + `.mesh` map assets**:
   - Download any public CS2 tournament `.dem` (for example from [HLTV.org](https://www.hltv.org/results) match pages).
   - Fetch the matching official map `.nav` and `.mesh` assets via the [`awpy`](https://github.com/pnxenopoulos/awpy) CLI (which caches them under `~/.awpy/<patch>/navs/` and `~/.awpy/<patch>/geometry/`):

```bash
# Install awpy CLI (or run with uvx) to fetch map .nav and .mesh assets
uvx awpy get navs
uvx awpy get tris
```

3. **Run the automated parity gate + 5-trial interleaved benchmark**:

```bash
# Symmetrical non-PGO benchmark (with -C target-cpu=native for Rust awpy 3.7.0)
./bench/run.sh /path/to/match.dem ~/.awpy/*/navs/de_mirage.nav ~/.awpy/*/geometry/de_mirage.mesh 5 --native

# Optional: cross-demo PGO (trained strictly on a different match/map; identical SHA-256 rejected)
./bench/run.sh \
  /path/to/mirage.dem ~/.awpy/*/navs/de_mirage.nav ~/.awpy/*/geometry/de_mirage.mesh \
  5 --native \
  --pgo-train /path/to/nuke.dem ~/.awpy/*/navs/de_nuke.nav ~/.awpy/*/geometry/de_nuke.mesh
```

`bench/run.sh` automatically prints OS/CPU/compiler/SHA-256 metadata, runs `blood check && blood test && blood lint`, builds both `blawpy` and `bench/awpy-oracle` (`Cargo.lock` pinned to `awpy = "=3.7.0"`), fails fast unless all 15 datasets match serial `awpy 3.7.0` (`AWPY_TICK_SEGMENTS=1`) with **0 diffs**, and outputs the interleaved 5-trial median Markdown table. See [bench/README.md](bench/README.md) for full details.

---

## License

MIT — see [LICENSE](LICENSE). Inspired by and verified against [`awpy`](https://github.com/pnxenopoulos/awpy).
