<p align="center">
  <img src="assets/brand/logo.png" alt="Bloodhound for CS2" width="564" />
</p>

<p align="center">
  <strong>Bloodhound for CS2 parses Counter-Strike 2 demos and answers spatial queries in <a href="https://github.com/anomalyco/blood">Blood</a>.</strong><br/>
  <a href="#benchmarks">Benchmarks</a> &nbsp;·&nbsp; <a href="#how-it-works">How it works</a> &nbsp;·&nbsp; <a href="#use-the-cli">CLI</a> &nbsp;·&nbsp; <a href="#use-bloodhound-as-a-library">Library</a> &nbsp;·&nbsp; <a href="bench/">Reproduce the results</a>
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
- **Columnar memory & zero-copy cache ([`datasets.blood`](lib/datasets.blood), [`cache.blood`](lib/cache.blood))** — Stores snapshots in columnar `SoA` blocks (cutting peak memory by 70–80 MiB on every-tick runs) and supports a memory-mapped `BHND` v2 cache (~0.1 ms scans).
- **SIMD 4-wide ray tracing ([`geometry.blood`](lib/geometry.blood))** — Builds a parallel 4-way BVH over `.mesh` triangles, tests 4 boxes or triangles at a time, and uses an exact blocker cache with zero approximation.
- **Fast nav queries ([`nav.blood`](lib/nav.blood))** — Uses an adaptive spatial grid for point lookup, shares one graph search across routes from the same origin, and supports an optional precomputed distance matrix.

## Use the CLI

Requires [Blood 0.0.19](https://github.com/anomalyco/blood). Set `BLOOD_THREADS` to match your worker count.

```sh
blood check && blood test && blood lint
blood build cli.main --opt 3 --lto thin -o ./bloodhound

BLOOD_THREADS=18 ./bloodhound bench-cold match.dem 18
BLOOD_THREADS=18 ./bloodhound dump match.dem ./out 18
BLOOD_THREADS=18 ./bloodhound bench-spatial match.dem de_mirage.nav de_mirage.mesh
```

| Command | Purpose |
| --- | --- |
| `bench-cold <dem> [w]` | Cold full-match parse timing (`bench` adds warm repeats). |
| `bench-single <dem> <set> [w]` | Single projection: `events`, `projectiles`, `items`, `snapshots`, or `all`. |
| `bench-query <dem> <mode>` | Snapshot query: `every1`, `every4`, `every64`, `midpoint`, or `keyframes`. |
| `dump <dem> <dir> [w]` | Export all 15 TSVs (overwrites existing files in `<dir>`). |
| `bench-cache <dem> [file.bhc]` | Write a BHND v2 cache and time mapped scans and reloads. |

## Use Bloodhound as a library

```sh
blood pkg add github:wcygan/bloodhound@decbcf718b75e3dfe0e8890469e4c755e40cb3fa \
  --path=lib --name=bloodhound --caps=Fs --caps=Scheduler
```

- Keep `package.blood` and `package.lock` together (`snappy` resolves automatically). This pin predates the latest optimizations.
- See the [standalone example](examples/github/main.blood) (verified by [examples/README.md](examples/README.md)) or the local [CLI package](cli/package.blood).

## What you can query

| Area | Capabilities & entry points |
| --- | --- |
| **Match datasets** | All 15 tables via [`DatasetMask`](lib/datasets.blood): `rounds`, `players`, `kills`, `damages`, `bomb`, `blinds`, `shots`, `grenades`, `fires`, `smokes`, `item_events`, `chat`, `round_economy`, [`player_stats`](lib/stats.blood), `snapshots`. |
| **Metadata** | `list_messages_par` for command listing; `read_convars_par` for server settings. |
| **Sparse queries** | Opt-in `parse_match_selective` skips unrelated packets and stops early (does not validate skipped payloads—use the default parser for validation). |
| **Navigation** | [`Nav`](lib/nav.blood) area lookup (`find_areas_par`), shared-origin routing (`find_paths_par`), jump inference (`infer_jumps_par`), and optional `AllPairsDist`. |
| **Visibility & control** | [`VisibilityMesh`](lib/geometry.blood) ray occlusion and [`map_control`](lib/map_control.blood) raycast, vision, and reachability. |
| **Repeat scans** | [`CacheView`](lib/cache.blood) reads BHND v2 files directly without re-parsing (regenerate old caches for updated velocity/event ordering). |

## Roadmap and license

See [GitHub Issues](https://github.com/wcygan/bloodhound/issues) for planned work. Inspired by and tested against [awpy](https://github.com/pnxenopoulos/awpy). Released under the [MIT License](LICENSE).
