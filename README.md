[![BloodPkg](https://bloodpkg.org/badge/wcygan/bloodhound.svg)](https://bloodpkg.org/pkg/wcygan/bloodhound/)

<p align="center">
  <img src="assets/brand/logo.png" alt="Bloodhound for CS2" width="564" />
</p>

<p align="center">
  <strong>Bloodhound for CS2 parses Counter-Strike 2 demos and answers spatial queries in <a href="https://github.com/anomalyco/blood">Blood</a>.</strong><br/>
  <a href="#benchmarks">Benchmarks</a> &nbsp;·&nbsp; <a href="#how-it-works">How it works</a> &nbsp;·&nbsp; <a href="#use-the-cli">CLI</a> &nbsp;·&nbsp; <a href="#python-and-c-abi">Python</a> &nbsp;·&nbsp; <a href="#use-bloodhound-as-a-library">Library</a> &nbsp;·&nbsp; <a href="bench/">Reproduce the results</a>
</p>

<p align="center">
  <a href="assets/bloodhound_intro.mp4">
    <img src="assets/bloodhound_intro.gif" alt="Bloodhound vs native awpy 3.7.0 — 138 full CS2 demos vs 1 demo in 2.92 seconds (1:1 real-time)" width="820" />
  </a><br/>
  <sub><a href="assets/bloodhound_intro.mp4">Watch 1080p60 with sound (MP4)</a> &nbsp;·&nbsp; 1:1 real-time on Apple M5 Max (18 cores)</sub>
</p>

On an 18-core Apple M5 Max, Bloodhound parsed a 248 MB Anubis demo into all 15 datasets in **21.1 ms**. That includes snapshots every 64 ticks and player statistics. A separate check against serial [awpy 3.7.0](https://docs.rs/awpy/3.7.0/awpy/) found **zero differences in 371,982,200 exported fields** across 189 demos.

## Benchmarks

Apple M5 Max (18 cores) · 7-trial interleaved medians · warm page cache · symmetrical non-PGO (`-C target-cpu=native` for Rust, default parallel `awpy 3.7.0`).

| Workload | `awpy 3.7.0` | Bloodhound | Speedup |
| --- | ---: | ---: | ---: |
| **Full match — Mirage** (212 MB, 18w) | 2,921.4 ms | **21.2 ms** | **138.1×** |
| **Full match — Anubis** (248 MB, 18w) | 3,123.0 ms | **23.0 ms** | **135.8×** |
| **Full match — Nuke** (282 MB, 18w) | 3,581.4 ms | **26.6 ms** | **134.8×** |
| **Full match — 1 worker** (Mirage–Nuke) | 2,921–3,581 ms | **184–243 ms** | **14.7–16.4×** |
| **Nav area lookup** (all snapshots, 18w) | 8.75–14.75 ms | **0.13–0.16 ms** | **67–93×** |
| **Nav paths** (500 paths, 18w) | 10.66–13.28 ms | **1.01–1.20 ms** | **10.6–11.1×** |
| **3D map control — raycast** (100 ticks, 18w) | 48.48–67.90 ms | **4.29–6.52 ms** | **10.4–14.5×** |

- Parallel spatial rows compare 18-worker Bloodhound against `awpy 3.7.0` wrapped in a warmed Rayon pool.
- See the [full performance report](bench/PERFORMANCE.md) for all datasets, projections, cache, memory, and edge cases, or the [benchmark guide](bench/README.md) to reproduce them.

## How it works

Written in safe Blood with zero `unsafe`, one dependency (`snappy`), and compile-time zero-allocation checks on inner loops.

- **Speculative parallel indexing ([`demo.blood`](lib/demo.blood))** — Splits the memory-mapped `.dem` and runs parallel walks to find full-packet keyframes, verifying exact byte boundaries with an automatic sequential fallback.
- **Keyframe work stealing ([`demo.blood`](lib/demo.blood))** — Decodes the largest keyframe intervals first across cores, then merges all 15 datasets in tick order so 1-worker and 18-worker outputs match byte for byte.
- **Skip what you don't need ([`entity.blood`](lib/entity.blood), [`field_path.blood`](lib/field_path.blood))** — Compiles schemas into compact field descriptors, skips unwatched entities and byte runs in bulk, and uses a fused Huffman table plus a fast Snappy path.
- **Columnar memory & zero-copy cache ([`datasets.blood`](lib/datasets.blood), [`cache.blood`](lib/cache.blood))** — Stores snapshots in columnar `SoA` blocks (cutting peak memory by 70–80 MiB on every-tick runs), dictionary-encodes opt-in `DS_SNAP_INVENTORY` across segments, and supports a memory-mapped `BHND` v2 cache (~0.1 ms scans).
- **Multi-demo batch engine ([`batch.blood`](lib/batch.blood))** — Shares one `SchemaCache` (keyed and byte-verified on `DEM_SEND_TABLES` and `DEM_CLASS_INFO`) and one LPT worker pool across bounded concurrency windows, isolating missing or corrupt demos.
- **Arrow IPC & text export ([`export/`](export/))** — Writes exact 40-column `awpy 3.7.0` schemas (including `is_reloading`, `is_silent_reloading`, and opt-in `inventory`) as Feather v2 Arrow IPC, streaming IPC, contiguous `BHIP` v1 bundles, RFC-4180 CSV, reversible-escaped TSV, and JSONL.
- **SIMD 4-wide ray tracing ([`geometry.blood`](lib/geometry.blood), [`map_control.blood`](lib/map_control.blood))** — Builds a parallel 4-way BVH over `.mesh` triangles, tests 4 boxes or triangles at a time, uses an exact blocker cache with zero approximation, and supports `.blmesh` binary caches plus conservative volumetric `MapControlPvs` (`.blpvs` cache).
- **Fast nav queries ([`nav.blood`](lib/nav.blood))** — Uses an adaptive spatial grid for point lookup, shares one graph search across routes from the same origin, and adds opt-in exact directed `NavAlt` pathfinding, `AllPairsDist`, and `.blnav` binary caches.

## Use the CLI

Requires [Blood 0.0.19](https://github.com/anomalyco/blood). Set `BLOOD_THREADS` to match your worker count.

```sh
blood check && blood test && blood lint
blood build cli.main --opt 3 --lto thin -o ./bloodhound

./bloodhound info match.dem --convars --json
./bloodhound export match.dem --out ./out --preset awpy --format arrow --with-inventory
./bloodhound batch ./demos --out ./batch_out --preset awpy --format arrow --concurrency 4
./bloodhound find ./demos --event kill --weapon ak47 --format json
./bloodhound spatial areas de_mirage.nav --point 0,0,0 --format json

BLOOD_THREADS=18 ./bloodhound bench-cold match.dem 18
BLOOD_THREADS=18 ./bloodhound dump match.dem ./out 18
BLOOD_THREADS=18 ./bloodhound bench-spatial match.dem de_mirage.nav de_mirage.mesh
```

| Command | Purpose |
| --- | --- |
| `info <dem> [--convars] [--json]` | Inspect header, playback stats, `has_subtick_usercmds`, keyframes, rounds, roster, and optional convars. |
| `export <dem> --out <dir> [opts]` | Export selected or all 15 datasets as `arrow`, `tsv`, `csv`, `jsonl`, or `bhc` (alias: `parse`; supports `--preset awpy\|mechanics\|tactical`, `--datasets`, `--tick-step`, `--with-inventory`, `--workers`, `--no-stats`). |
| `batch <paths...> --out <dir> [opts]` | Parse many demos through a shared `SchemaCache` and bounded worker pool (`--preset`, `--concurrency`, error-isolated). |
| `find <paths...> [opts]` | Two-stage moment search returning clip windows and `demo_gototick` console commands (`--event kill\|weak-peek\|smoke\|info`, `--weapon`, `--player`, `--pre-sec`, `--post-sec`, `--format json\|tsv`, `--out`). |
| `spatial <subcmd> ...` | Query `areas`, `path`, `raycast`, `vision`, or `reachability` as JSON or TSV. |
| `bench-cold <dem> [w]` | Cold full-match parse timing (`bench` adds warm repeats). |
| `bench-single <dem> <set> [w]` | Single projection: `events`, `projectiles`, `items`, `snapshots`, or `all`. |
| `bench-query <dem> <mode>` | Snapshot query: `every1`, `every4`, `every64`, `midpoint`, or `keyframes`. |
| `dump <dem> <dir> [w]` | Legacy headerless 15-table TSV export used by the benchmark harness. |
| `bench-cache <dem> [file.bhc]` | Write a BHND v2 cache and time mapped scans and reloads. |

### Compatibility checkpoint and presets

Bloodhound pins `awpy 3.7.0` (`AWPY_TICK_SEGMENTS=1`) as its frozen 15-table regression oracle. It does not chase `awpy 3.8+` schema changes. Bloodhound-native 64 Hz/subtick and spatial primitives live behind opt-in `DatasetMask` flags (`1 << 16+`, excluded from `DS_ALL`) and Layer-2 post-processing modules. The library reports raw physical measurements and geometry only — no composite ratings or vendor-specific actuation heuristics.

- `--preset awpy` — frozen 15-table `awpy 3.7.0` output (`--tick-step 64` default).
- `--preset mechanics` — core tables plus `shot_contexts` (64 Hz + subtick) and `grenade_throws` (`--tick-step 64` default; pass `--tick-step 4` for 16 Hz snapshots).
- `--preset tactical` — `mechanics` plus `round_triggers`, and `engagements`/`tick_spatial` when `--nav`/`--mesh` are provided (`--tick-step 64` default; pass `--tick-step 4` for 16 Hz snapshots/engagements).

## Python and C ABI

Build the shared library and C header from the `cabi` workspace member:

```sh
blood build cabi --opt 3 --lto thin --emit cdylib --emit-header cabi/bloodhound.h -o cabi/libbloodhound.dylib
```

Use `.so` on Linux. The Python package under [`python/`](python/) wraps the C ABI with zero required runtime dependencies and optional `pyarrow` / `polars` extras (plus an optional `cli_fallback` mode calling `bloodhound export --format arrow`):

```python
import bloodhound

info = bloodhound.demo_info("match.dem")
tables = bloodhound.parse_match("match.dem", with_inventory=True, backend="pyarrow")
batch = bloodhound.parse_batch(["a.dem", "b.dem"], datasets=["rounds", "kills"])
```

Cross-platform checks run in GitHub Actions under [`.github/workflows/`](.github/workflows/) on `ubuntu-latest` (`linux-x86_64`) and `macos-15` (`macos-arm64`), covering `blood check`/`test`/`lint`, release CLI and `cabi` builds, Python tests, the standalone GitHub consumer test, and the `bench/` harness and `awpy-oracle` check.

## Use Bloodhound as a library

```sh
blood pkg add github:wcygan/bloodhound@700cc189fb936f81aed781fc6ebbfd463cfa40c8 \
  --path=lib --name=bloodhound --caps=Fs --caps=Scheduler
```

- Keep `package.blood` and `package.lock` together (`snappy` resolves automatically).
- See the [standalone example](examples/github/main.blood) (verified by [examples/README.md](examples/README.md)) or the local [CLI package](cli/package.blood).

## What you can query

| Area | Capabilities & entry points |
| --- | --- |
| **Match datasets** | All 15 tables via [`DatasetMask`](lib/datasets.blood): `rounds`, `players`, `kills`, `damages`, `bomb`, `blinds`, `shots`, `grenades`, `fires`, `smokes`, `item_events`, `chat`, `round_economy`, [`player_stats`](lib/stats.blood), `snapshots` (with opt-in dictionary-encoded `DS_SNAP_INVENTORY`). |
| **Metadata** | `list_messages_par` for command listing; `read_convars_par` for server settings. |
| **Sparse queries** | Opt-in `parse_match_selective` skips unrelated packets and stops early (does not validate skipped payloads—use the default parser for validation). |
| **Navigation** | [`Nav`](lib/nav.blood) area lookup (`find_areas_par`), shared-origin routing (`find_paths_par`), exact directed `NavAlt` pathfinding (`find_path_alt`, `find_paths_alt_par`, `travel_time_alt`), jump inference (`infer_jumps_par`), optional `AllPairsDist`, and `.blnav` caches (`save_cache`/`load_cache`). |
| **Visibility & control** | [`VisibilityMesh`](lib/geometry.blood) ray occlusion and `.blmesh` caches, plus [`map_control`](lib/map_control.blood) raycast, vision, reachability, and conservative volumetric `MapControlPvs` (`.blpvs` caches). |
| **Repeat scans** | [`CacheView`](lib/cache.blood) reads BHND v2 files directly without re-parsing (regenerate old caches for updated velocity/event ordering). |

## Roadmap and license

See [GitHub Issues](https://github.com/wcygan/bloodhound/issues) for planned work. Inspired by and tested against [awpy](https://github.com/pnxenopoulos/awpy). Released under the [MIT License](LICENSE).
