<p align="center">
  <img src="assets/brand/logo.png" alt="Bloodhound for CS2" width="564" />
</p>

<p align="center">
  <strong>Bloodhound for CS2 parses Counter-Strike 2 demos and answers spatial queries in <a href="https://github.com/anomalyco/blood">Blood</a>.</strong><br/>
  <a href="#benchmarks">Benchmarks</a> &nbsp;·&nbsp; <a href="#use-the-cli">CLI</a> &nbsp;·&nbsp; <a href="#use-bloodhound-as-a-library">Library</a> &nbsp;·&nbsp; <a href="bench/">Reproduce the results</a>
</p>

<p align="center">
  <a href="assets/bloodhound_intro.mp4">
    <img src="assets/bloodhound_intro.gif" alt="Bloodhound vs native awpy 3.7.0 — 138 full CS2 demos vs 1 demo in 2.92 seconds (1:1 real-time)" width="820" />
  </a><br/>
  <sub><a href="assets/bloodhound_intro.mp4">Watch 1080p60 with sound (MP4)</a> &nbsp;·&nbsp; 1:1 real-time on Apple M5 Max (18 cores)</sub>
</p>

On an 18-core Apple M5 Max, Bloodhound parsed a 248 MB Anubis demo into all 15 datasets in **21.1 ms**. That includes snapshots every 64 ticks and player statistics. A separate check against serial [awpy 3.7.0](https://docs.rs/awpy/3.7.0/awpy/) found **zero differences in 371,982,200 exported fields** across 189 demos.

## Benchmarks

Cold full-match medians in milliseconds from 13 interleaved pairs against [`8759d24`](https://github.com/wcygan/bloodhound/commit/8759d24). Both builds used Blood 0.0.19, `--opt 3 --lto thin` and 18 workers on macOS arm64. Each parse starts with a fresh memory mapping and a warm OS page cache. The timer includes first access to the pages. It excludes process startup, opening the file, writing results and cleanup. No profile training or parsed cache was used.

| Demo | Size | Before | Now | Speedup | Input throughput |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mirage | 212 MB | 30.078 ms | **18.972 ms** | 1.59× | 11.2 GB/s |
| Anubis | 248 MB | 31.987 ms | **21.077 ms** | 1.52× | 11.8 GB/s |
| Nuke | 282 MB | 41.299 ms | **25.209 ms** | 1.64× | 11.2 GB/s |

Across 185 additional matches, the median speedup over the earlier build was **1.60×**. In a separate comparison using the three matches above, full parses were **135–138×** faster than native awpy 3.7.0 with its default parallel settings.

The [performance report](bench/PERFORMANCE.md) covers one worker, the scheduling limit, standalone projections, prepared snapshot queries, spatial batches, cache costs and a separate comparison with native Rust. It also lists edge cases where the implementations disagree. The [benchmark guide](bench/README.md) explains how to repeat each measurement.

## Use the CLI

From the repository root with [Blood 0.0.19](https://github.com/anomalyco/blood) on your path, build the workspace CLI.

```sh
blood check && blood test && blood lint
blood build cli.main --opt 3 --lto thin -o ./bloodhound
```

Use `BLOOD_THREADS` to size the task pool. A worker argument of 1 requests a single stream for a full match. Set both to 1 for single-worker measurements.

```sh
demo=/path/to/match.dem
export BLOOD_THREADS=18
./bloodhound bench-cold "$demo" 18
./bloodhound bench "$demo" 18 3
./bloodhound bench-single "$demo" events 18
./bloodhound bench-query "$demo" midpoint
./bloodhound bench-spatial "$demo" /path/to/map.nav /path/to/map.mesh
out="$(mktemp -d)"
./bloodhound dump "$demo" "$out" 18
./bloodhound bench-cache "$demo" "$out/match.bhc"
```

- `bench-cold` times one full parse. `bench` lists messages first, then times repeated parses.
- `bench-single` accepts `events`, `projectiles`, `items`, `snapshots` or `all`. Run each projection separately for cold timings.
- `bench-query` separates preparation from a snapshot query. Select `every1`, `every4`, `every64`, `midpoint` or `keyframes`.
- `dump` writes 15 TSV files. `bench-cache` writes a BHND v2 file and measures mapped scans and full reloads. Use a dedicated output directory. These commands can replace existing results.

## Use Bloodhound as a library

From a standalone Blood package, add the library at a tested GitHub commit. Blood 0.0.19 resolves `snappy` automatically.

```sh
blood pkg add github:wcygan/bloodhound@decbcf718b75e3dfe0e8890469e4c755e40cb3fa \
  --path=lib --name=bloodhound --caps=Fs --caps=Scheduler
```

This pin tests the published API and predates the optimizations in this checkout. Keep `package.blood` and `package.lock` together. The [example application](examples/github/main.blood) supplies the task pool, maps a demo and calls `bloodhound.demo.parse_match`. The [GitHub integration test](examples/README.md) verifies the pin independently of the local workspace. For local development, use the [CLI package](cli/package.blood) as a path-dependency example.

## What you can query

- **Match data.** [Prepare the demo](lib/demo.blood) once to index full packets, then choose tables with [`DatasetMask`](lib/datasets.blood). The datasets are `rounds`, `players`, `kills`, `damages`, `bomb`, `blinds`, `shots`, `grenades`, `fires`, `smokes`, `item_events`, `chat`, `round_economy`, [`player_stats`](lib/stats.blood) and `snapshots`.
- **Metadata.** Use `list_messages_par` to list commands in file order. With a prepared demo, `read_convars_par` extracts server settings in parallel.
- **Sparse snapshots and chat.** The opt-in `parse_match_selective` accepts the same arguments as `parse_match_with_workers`. It can skip unrelated packets and stop after the last requested snapshot. Errors in skipped payloads go unreported. Keep the default parser when validating a demo.
- **Navigation.** [`Nav`](lib/nav.blood) loads a CS2 `.nav` file, locates points in areas, and finds paths. Use `find_areas_par` and `find_paths_par` for ordered batches. Queries that start in the same area can share one route search. Run `infer_jumps_par` before building an optional `AllPairsDist` matrix if you want to include inferred jumps in repeated reachability queries. Rebuild the matrix when the graph changes.
- **Visibility and map control.** [`VisibilityMesh`](lib/geometry.blood) builds a four-way bounding volume hierarchy over a `.mesh` file. [Map control](lib/map_control.blood) supports raycast, vision and reachability queries.
- **Repeated analysis.** [`CacheView`](lib/cache.blood) reads individual snapshots or scans mapped positions without reconstructing the match. BHND v2 remains compatible. Regenerate existing caches to pick up corrected velocities and event ordering.

## How it works

The indexer starts several independent walks through the demo. Each walk must land exactly at the start of the next one. If they disagree, the parser falls back to a sequential scan. Workers decode the largest full-packet intervals first, using compiled field descriptors to skip data outside the projection. Bloodhound then merges the results in file order and reconciles entities and rounds across interval boundaries.

The library is written in safe Blood with one dependency, `snappy`. Allocation budgets cover the inner decode and query loops. [Verification details](bench/PERFORMANCE.md#correctness-and-limits) explain what the TSV and spatial checks cover.

## Roadmap and license

See [GitHub Issues](https://github.com/wcygan/bloodhound/issues) for planned work. Inspired by and tested against [awpy](https://github.com/pnxenopoulos/awpy). Released under the [MIT License](LICENSE).
