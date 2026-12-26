<p align="center">
  <img src="assets/brand/logo.png" alt="Bloodhound — CS2 demo parser &amp; spatial analytics in Blood" width="520" />
</p>

<p align="center">
  <strong>A ~100× faster Counter-Strike 2 demo parser &amp; spatial analytics engine, written from scratch in <a href="https://github.com/anomalyco/blood">Blood</a>.</strong><br/>
  Full feature and column-level output parity with Rust <a href="https://docs.rs/awpy/3.7.0/awpy/"><code>awpy 3.7.0</code></a>.
</p>

<p align="center">
  <a href="assets/bloodhound_intro.mp4">
    <img src="assets/bloodhound_intro.gif" alt="Bloodhound vs awpy 3.7.0 — 98 full CS2 demos vs 1 demo in 2.82 seconds (1:1 real-time)" width="820" />
  </a><br/>
  <sub><a href="assets/bloodhound_intro.mp4">Watch 1080p60 with sound (MP4)</a> &nbsp;·&nbsp; 1:1 real-time on Apple M5 Max (18 cores)</sub>
</p>

<p align="center">
  <a href="#benchmarks"><strong>93–107×</strong> cold parse</a> &nbsp;·&nbsp;
  <a href="#parity-verified"><strong>0 diffs</strong> across 4.15M fields</a> &nbsp;·&nbsp;
  <a href="#benchmarks"><strong>7.1–8.2 GB/s</strong> throughput</a> &nbsp;·&nbsp;
  <a href="#reproduce">Reproducible harness</a>
</p>

---

## Why Bloodhound?

Parsing a full 250 MB CS2 pro demo across all 15 datasets takes **~3 seconds** in Rust `awpy 3.7.0`. `bloodhound` produces the **exact same rows and fields** in **~30 milliseconds** — and evaluates 3D raycast visibility, nav-mesh pathfinding, and map control **50–127× faster** on the same hardware.

- **Same inputs, same outputs:** verified row-for-row against serial `awpy 3.7.0` (`AWPY_TICK_SEGMENTS=1`) across Mirage, Anubis, and Nuke (**216,606 rows · 4,149,671 fields · 0 diffs**).
- **Single-pass & zero-copy:** fuses all 15 datasets into one parallel pass over `mmap`'d `.dem` bytes, plus an optional `BHND` v2 binary cache for **0.08–0.11 ms** repeat scans.
- **No `unsafe`:** built with Blood's SIMD (`f32x4`), `SoA` columns, work-stealing tasks, and compile-time `@budget(max_heap_allocs: 0)` checks.

---

## Benchmarks

> **Apple M5 Max (18 cores)** · macOS arm64 · 5-trial interleaved medians · warm page cache · **symmetrical non-PGO** (`blood 0.0.19 --opt 3 --lto thin` vs `rustc 1.100.0` with `RUSTFLAGS="-C target-cpu=native"`, pinned `awpy = "=3.7.0"`).

### Highlights

| Workload | `awpy 3.7.0` (`--native`) | `bloodhound` | Speedup |
| --- | ---: | ---: | ---: |
| **Cold full match** *(all 15 datasets, 18 cores, Mirage 212 MB)* | `2,823.2 ms` | **`28.6 ms`** | **`98.7×`** *(7.4 GB/s)* |
| **Cold full match** *(all 15 datasets, 18 cores, Anubis 248 MB)* | `3,254.6 ms` | **`30.4 ms`** | **`107.2×`** *(8.2 GB/s)* |
| **Cold full match** *(1 core, Mirage)* | `2,823.2 ms` | **`316.2 ms`** | **`8.9×`** |
| **Single dataset:** `item_events` *(18 cores, Anubis)* | `959.6 ms` | **`29.3 ms`** | **`32.8×`** |
| **Single dataset:** `snapshots_64` *(18 cores, Mirage)* | `110.8 ms` | **`28.4 ms`** | **`3.9×`** |
| **3D `.mesh` SAH BVH4 build** *(Mirage / Anubis / Nuke)* | `4.5–27.4 ms` | **`3.1–15.4 ms`** | **`1.4–1.8×`** |
| **Nav `find_area`** *(17.8k–23.6k points, 1 thread)* | `98.5–163.6 ms` | **`0.86–1.82 ms`** | **`90–115×`** |
| **Nav `find_path`** *(500 paths, 18 cores)* | `132.1–144.9 ms` | **`1.12–1.48 ms`** | **`98–127×`** |
| **Exact `map_control` raycast / vision** *(100 ticks, 18 cores)* | `224–806 ms` | **`4.2–14.6 ms`** | **`53–66×`** |
| **Exact `map_control` reachability** *(100 ticks, `AllPairsDist`)* | `98.5–124.0 ms` | **`0.24–0.32 ms`** | **`373–496×`** |
| **Cached `.bhc` mmap snapshot scan** *(separate cached contract)* | `2,823–3,682 ms` | **`0.08–0.11 ms`** | **`32,500×+`** |

With **cross-demo PGO** (trained strictly on Nuke, benchmarked on Mirage), cold full-match drops further to **`27.23 ms` (`102.0×`, 7.8 GB/s)**.

<details>
<summary><strong>Full 3-map benchmark table (Mirage, Anubis, Nuke), cross-demo PGO &amp; tradeoffs</strong></summary>

#### Symmetrical Non-PGO Medians (5 interleaved trials)

| Benchmark | Mirage (212 MB, 15r)<br>`awpy` → `bloodhound` | Anubis (248 MB, 22r)<br>`awpy` → `bloodhound` | Nuke (282 MB, 18r)<br>`awpy` → `bloodhound` | Speedup |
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

- **Cold breakdown (`prep + parse`)**: Mirage `1.91 + 26.97 ms` (7.4 GB/s), Anubis `2.08 + 28.39 ms` (8.2 GB/s), Nuke `2.62 + 37.20 ms` (7.1 GB/s).
- **One-time per-map `AllPairsDist` build**: `15.44 ms` (Mirage), `17.75 ms` (Anubis), `21.81 ms` (Nuke).
- **Cached `.bhc` v2** (`cache_save`: `15.2–17.3 ms`): zero-copy mmap snapshot scan `0.08 / 0.10 / 0.11 ms`; full `MatchData` deserialization `2.12 / 2.55 / 2.89 ms`.

#### Cross-Demo PGO Delta (Mirage, trained strictly on Nuke)

| Benchmark | Non-PGO `bloodhound` | Cross-Demo PGO `bloodhound` | vs `awpy 3.7.0 --native` |
| --- | ---: | ---: | ---: |
| `FULL_MATCH_ALL` (18w, cold) | 28.60 ms | **27.23 ms** | **102.0×** *(7.8 GB/s)* |
| `FULL_MATCH_ALL` (1w, cold) | 316.22 ms | **304.48 ms** | **9.1×** |
| `vis_from_file` (par SAH BVH4) | 3.14 ms | **2.99 ms** | **1.4×** |
| `vis_occluded_100k` (1t) | 21.89 ms | **19.71 ms** | **2.2×** |

#### Honest Tradeoffs & Notes

- **`.nav` load time (`0.36–0.46 ms` vs `0.31–0.36 ms`):** spends ~0.04–0.15 ms extra on load to build a 32×32 grid, Morton order, dense ID table, and flat CSR weights — paying back **90–127×** on queries.
- **Bug found in `awpy 3.7.0` parallel snapshots:** on the 22-round Anubis demo, `awpy 3.7.0`'s default parallel `snapshots_query` misclassifies 750 active-weapon and 1,376 primary-weapon `m4a1_silencer` rows as `m4a1` across a `DEM_FullPacket` boundary that omits an unchanged `instancebaseline` string table. Serial `awpy` (`AWPY_TICK_SEGMENTS=1`) and `bloodhound` (both 1w and 18w) preserve `m4a1_silencer` with **0 diffs** (tracked in [#8](https://github.com/wcygan/bloodhound/issues/8)).

</details>

---

## Use Bloodhound as a library

From a standalone Blood package, add the library at a tested GitHub commit. Blood 0.0.19 resolves `snappy` automatically.

```sh
blood pkg add github:wcygan/bloodhound@decbcf718b75e3dfe0e8890469e4c755e40cb3fa \
  --path=lib --name=bloodhound --caps=Fs --caps=Scheduler
```

Keep `package.blood` and `package.lock` together. The [example application](examples/github/main.blood) supplies the task pool, maps a demo and reads match data through `bloodhound.demo.parse_match`. Run the [GitHub integration test](examples/README.md) to verify the pin independently of the local workspace.

## Use the CLI

```bash
# Build & verify
blood check && blood test && blood lint
blood build cli.main --opt 3 --lto thin -o ./bloodhound

# Parse a CS2 demo (18 workers, 3 iterations)
./bloodhound bench path/to/match.dem 18 3

# Single-dataset cold parse (all | events | projectiles | items | snapshots)
./bloodhound bench-single path/to/match.dem all 18

# Spatial & map-control benchmarks
./bloodhound bench-spatial path/to/match.dem path/to/de_mirage.nav path/to/de_mirage.mesh

# Dump all 15 datasets as TSVs
./bloodhound dump path/to/match.dem /tmp/out 18
```

---

## What's Included

| Module | What it provides |
| --- | --- |
| **Demo Parser** | Metadata (`DEM_FileHeader`, `DEM_FileInfo`, `list_messages`, `read_events`) + all 15 datasets in one pass: `rounds`, `players`, `kills`, `damages`, `bomb`, `blinds`, `shots`, `grenades`, `fires`, `smokes`, `item_events`, `chat`, `round_economy`, `player_stats`, and `snapshots` (SoA). |
| **Navigation (`Nav`)** | CS2 `.nav` parser, O(1) spatial-grid `find_area`, CSR A* `find_path` / `find_paths_par`, and optional `AllPairsDist`. |
| **3D Visibility** | Parallel SAH BVH4 + 4-wide SIMD `TriQuad4` leaf builder (`from_file_par`) and exact occlusion queries (`is_occluded`, `occluded_batch_par`). |
| **Map Control** | Exact `raycast_control`, `vision_control`, and `reachability_control` (plus `AllPairsDist` fast path). |
| **Zero-Copy Cache** | `BHND` v2 binary format with a 264-byte section directory and `mmap`-backed `CacheView` (`0.08–0.11 ms` snapshot scans). |

---

## How It Works

```mermaid
flowchart LR
    A[".dem (mmap)"] --> B["Parallel Speculative<br/>Keyframe Scan<br/>(~2 ms)"]
    B --> C["Every-Keyframe<br/>LPT Workers (18 cores)"]
    C --> D["Fused Huffman +<br/>8B FastField Decode"]
    D --> E["Columnar SoA Merge<br/>& 15 Datasets"]
    E --> F[".bhc v2 Cache<br/>(0.08 ms mmap scan)"]
```

- **One fused pass, minimal fields:** `DatasetMask` compiles only the entity classes and fields required for the requested tables — skipping everything else in O(1) bit-skips.
- **No sequential framing wall:** parallel speculative chunk scanning locates `DEM_FullPacket` keyframes with an inductive exact-boundary proof (falling back cleanly to sequential scan on any mismatch).
- **Every keyframe = one work-stealing task:** longest-first (`LPT`) scheduling eliminates multi-keyframe stragglers, with deterministic cross-segment reconciliation for rounds, grenades, smokes, fires, and inventories.
- **8-byte `FastField` + fused Huffman decode:** decodes `FieldPath` ops directly into pre-compiled slot/skip descriptors, skipping untouched entities immediately (`limit == 0`).
- **SIMD-first spatial engine:** parallel SAH BVH4 with `f32x4` `TriQuad4` leaves, Morton-ordered 8-slot `ShadowCache` (exact, 0 false negatives), and a 32×32 grid + CSR graph for `.nav`.

---

## Parity Verified

Every benchmark run enforces **0 column diffs** against serial `awpy 3.7.0` (`AWPY_TICK_SEGMENTS=1`) and byte-identical `1w == 18w` TSVs across all 15 datasets:

| Match | Rows | Fields Verified | `1w == 18w` | Diffs |
| --- | ---: | ---: | :---: | ---: |
| Mirage (`212 MB`, 15 rounds) | `64,582` | `1,214,917` | `15/15` | **0** |
| Anubis (`248 MB`, 22 rounds) | `70,014` | `1,367,817` | `15/15` | **0** |
| Nuke (`282 MB`, 18 rounds) | `82,010` | `1,566,937` | `15/15` | **0** |
| **Total** | **`216,606`** | **`4,149,671`** | **`45/45`** | **0** |

---

## Reproduce

Everything needed to run the parity gate and head-to-head benchmarks against pinned `awpy = "=3.7.0"` lives in [`bench/`](bench/).

1. **Prerequisites:** [Blood](https://github.com/anomalyco/blood) (`blood` in `PATH`), Rust (`cargo` / `rustc`), and Python 3 (stdlib only).
2. **Get a public CS2 `.dem` and matching map assets** (any public tournament `.dem` from [HLTV.org](https://www.hltv.org/results), plus official `.nav`/`.mesh` files via `awpy`):

```bash
uvx awpy get navs
uvx awpy get tris
```

3. **Run the parity gate + 5-trial interleaved benchmark:**

```bash
# Symmetrical non-PGO (with -C target-cpu=native for Rust awpy 3.7.0)
./bench/run.sh /path/to/match.dem ~/.awpy/*/navs/de_mirage.nav ~/.awpy/*/geometry/de_mirage.mesh 5 --native

# Optional: cross-demo PGO (trained strictly on a different demo; identical SHA-256 rejected)
./bench/run.sh \
  /path/to/mirage.dem ~/.awpy/*/navs/de_mirage.nav ~/.awpy/*/geometry/de_mirage.mesh \
  5 --native \
  --pgo-train /path/to/nuke.dem ~/.awpy/*/navs/de_nuke.nav ~/.awpy/*/geometry/de_nuke.mesh
```

See [bench/README.md](bench/README.md) for full details and options.

---

## Roadmap & License

Planned optimizations and ecosystem work (schema-specialized decoders, exact volumetric PVS, ALT pathfinding, `.bhmesh`/`.bhnav` caches, Arrow/Parquet + Python bindings, Linux/Windows CI) are tracked in [GitHub Issues](https://github.com/wcygan/bloodhound/issues).

MIT — see [LICENSE](LICENSE). Inspired by and verified against [`awpy`](https://github.com/pnxenopoulos/awpy).
