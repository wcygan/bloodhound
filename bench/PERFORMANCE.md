# Bloodhound for CS2 performance

The standard release parsed three full matches in **18.972–25.209 ms** with 18 workers, down from **30.078–41.299 ms**. These are paired measurements against `8759d24` on an Apple M5 Max. The [benchmark guide](README.md) gives the commands, baseline adapters and correctness checks.

## Full matches

A trial starts on first access to a fresh mapping of a local `.dem` file. The OS page cache is warm. The result includes all 15 datasets, snapshots every 64 ticks and derived player statistics. The timer stops while the outputs are still live. The workload excludes process startup, opening the file, export, cleanup, precomputed data and profile training.

All durations below are in milliseconds. The first table gives medians and the current build's interquartile range over 13 alternating pairs per file and worker count. Throughput is input bytes divided by elapsed time in decimal GB/s. The modeled limit assumes the current jobs, fixed costs and 18 equally fast cores. The one-worker implementation uses a single stream.

| Demo | Workers | Before | Current | Current middle 50% | Speedup | GB/s | Modeled limit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Mirage | 18 | 30.078 | **18.972** | 18.69–20.22 | 1.59× | 11.2 | 15.87 |
| Anubis | 18 | 31.987 | **21.077** | 19.63–21.33 | 1.52× | 11.8 | 16.31 |
| Nuke | 18 | 41.299 | **25.209** | 24.42–26.23 | 1.64× | 11.2 | 19.51 |
| Mirage | 1 | 312.459 | **167.608** | 166.67–167.91 | 1.86× | 1.3 | — |
| Anubis | 1 | 344.286 | **183.599** | 181.14–185.09 | 1.88× | 1.4 | — |
| Nuke | 1 | 421.015 | **220.674** | 220.04–223.87 | 1.91× | 1.3 | — |

On [185 other demos](README.md#compare-a-collection) (64.95 GB), the 18-worker median speedup was **1.60×**. The 10th and 90th percentiles were 1.52× and 1.65×. Parsing was faster on all 185 files. Summing per-file medians gives 9.25 s before and 5.83 s now. Each file had a warmup pair and five alternating pairs in fresh processes. The three named reference files were excluded from this distribution.

Including startup and teardown, the median speedup was **1.46×** and 184 of 185 files were faster. One file went from 63.94 to 68.53 ms. In 25 additional pairs on that file, the median went from 59.87 to 41.61 ms. The original five pairs remain in the aggregate.

One additional demo failed the timing gate because the earlier build returned 19 rounds. A fresh serial Rust dump and both worker counts in this build returned 20. This demo contributes to the correctness totals only. The timing comparison checks row counts. The independent parity run checks the exported values.

### Where the time went

Each cell reads **before → current**. The fresh-mapping rows come from the cold trials above. The other rows use 11 alternating pairs with 18 workers. The subprocess measurements include startup and teardown. Individual phase medians need not sum to the median total.

| Workload | Mirage | Anubis | Nuke |
| --- | ---: | ---: | ---: |
| Full subprocess, 18 workers | 36.951 → 25.579 | 39.214 → 28.162 | 49.279 → 33.708 |
| Full subprocess, one worker | 318.562 → 173.755 | 351.240 → 190.479 | 428.150 → 227.891 |
| Index and signon, fresh mapping | 4.555 → 3.880 | 5.006 → 4.493 | 5.732 → 5.011 |
| Decode and merge, fresh mapping | 25.441 → 15.043 | 26.737 → 16.336 | 35.421 → 19.958 |
| Statistics, fresh mapping | 0.153 → 0.116 | 0.227 → 0.173 | 0.182 → 0.137 |
| List messages | 22.000 → 5.235 | 24.130 → 5.633 | 28.280 → 5.611 |
| Full match after listing messages | 29.900 → 17.352 | 28.630 → 16.456 | 38.770 → 21.136 |
| Events only | 25.691 → 15.888 | 25.154 → 16.813 | 34.269 → 20.708 |
| Projectiles only | 27.066 → 16.466 | 29.475 → 17.442 | 41.122 → 23.606 |
| Item events only | 23.631 → 14.688 | 26.301 → 16.188 | 34.903 → 21.514 |
| Snapshots only, every 64 ticks | 27.258 → 16.992 | 33.236 → 20.033 | 39.207 → 23.306 |

The indexer overlaps four command walks per task, verifies exact frame boundaries and keeps the sequential fallback. A checked Snappy path handles common small packets. An entity update can reuse an exact prefix from the same class, group unwatched byte fields, and skip unrequested payloads. These changes reduce work on both one and 18 workers. [`bench`](../cli/main.blood) lists messages before parsing, which warms the mapping. Use `bench-cold` for the first parse.

## How close is the parser to its limit?

The true hardware limit is unknown. A command header determines where the next command starts. Many packet fields depend on earlier entity state. Rows must retain tick order. Independent full packets give this implementation natural jobs. A different algorithm could overlap preparation, split jobs or reduce their instruction counts.

For a [reproducible estimate](README.md#measure-worker-costs), keep the current jobs and their costs fixed. Time the call to `decode_segment_worker` in the scheduled branch of [`parse_datasets`](../lib/demo.blood) with `std.perf.now_ns()`. Save the elapsed times by segment index and print them after merging. Use the release build with `BLOOD_THREADS=1 ./bloodhound bench "$demo" 18 12`. The deliberate difference between 1 and 18 keeps the same job boundaries and runs those jobs one at a time. Sort each job's median duration from longest to shortest, numbering from 1. Use a separate run with 18 threads to time planning and compilation before worker dispatch, and merging after the results return. Combine these two phases with the uninstrumented cold preparation and statistics medians.

Assume 18 equally fast cores, no scheduling overhead, no bandwidth contention and full knowledge of all durations. The following bounds are attainable under those assumptions.

| Map | Jobs | Sum of job times / 18 | Best possible schedule | Observed worker phase | Other phases | Modeled total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mirage | 31 | 9.08 | 10.72 | 13.21 | 5.15 | 15.87 |
| Anubis | 37 | 9.90 | 10.45 | 13.34 | 5.86 | 16.31 |
| Nuke | 41 | 11.91 | 12.94 | 18.58 | 6.57 | 19.51 |

<details>
<summary>Why the fastest schedules need at least this much time</summary>

- **Mirage.** Two of the 19 longest jobs must share a core. The shortest two cost 5.605 + 5.116 ms. Run jobs 1–5 alone and pair opposite ends of 6–31.
- **Anubis.** To finish below the sum of jobs 14 and 23 (5.607 + 4.842 ms), the first 14 jobs would each need a separate core among the longest 23. That leaves 9 jobs for 4 cores. At least three would share a core, costing at least 14.574 ms. Pair opposite ends of 1–36 and assign job 37 to the core running 1 and 36.
- **Nuke.** Of the first 37 jobs, at least three must share a core. The shortest three cost 4.413 + 4.359 + 4.173 ms. Pair opposite ends of 1–28, then assign one core to each of (29, 30, 40, 41), (31, 32, 39), (33, 34, 38) and (35, 36, 37).

These are fixed-cost calculations. Actual durations vary with core type, frequency and other work. The model combines medians from separate runs, so its phase times need not sum to an observed total.

</details>

Jobs took longer on a busy pool. Substituting the per-job medians from the 18-worker trace raises the scheduling lower bounds to 12.30, 11.83 and 15.52 ms. The gap between these numbers and the observed worker phase was 0.91, 1.51 and 3.07 ms. A scheduler alone cannot recover the whole difference between the serial cost model and the parallel run if job costs stay this high.

In a separate experiment with 37–42 nonempty jobs, the first workers to finish received shorter second assignments. The aim was to free them for a third job. This cut Nuke's median total time by 2.9%. On 32 other matches, 21 improved, with a median speedup of 1.0125× across the 32. A 95% bootstrap interval across matches included 1.0× (0.995–1.019×). The experiment used 13 alternating pairs per match and compared complete cache bytes at warmup. The release keeps the simpler longest-first order.

### Memory and instruction costs

The [streaming probe](README.md#measure-memory-throughput) touches one byte every 16 KiB on a fresh mapping, then reads every byte with four independent XOR accumulators. The serial and parallel reductions agreed on every pass. The table gives medians of five processes. Within each process the two scan times are medians of passes 1–15, with pass 0 excluded.

| Map | First touch, 18 workers | Resident scan, 1 worker | Resident scan, 18 workers | Parallel GB/s |
| --- | ---: | ---: | ---: | ---: |
| Mirage | 3.257 | 2.773 | 0.787 | 269.7 |
| Anubis | 3.786 | 3.232 | 0.928 | 267.8 |
| Nuke | 4.347 | 3.718 | 1.028 | 274.4 |

First access alone accounts for much of the preparation time. Resident scan speed estimates the cost of reading a contiguous file once. A parser can skip some bytes and must decode others, so this rate cannot establish a lower bound for parsing.

In [five alternating one-worker pairs](README.md#check-memory-and-instruction-counts), listing messages and parsing three times retired 16.16 → 8.73, 17.47 → 9.37 and 21.89 → 11.61 billion instructions respectively. A separate 16-iteration Mirage sample attributed roughly 15% to Snappy packet decoding and 12% to decoding runs of byte fields. The next largest costs were entity updates and Huffman field paths. Wider increment tables reduced some instruction counts but cost more cycles. Further gains depend mainly on shortening these loops and reducing the time the last worker spends on its final segment.

## Prepared snapshot queries

Each cell gives **old lookup → current lookup (current total including preparation)**. These are medians of seven pairs. The warmup matched the full BHND v2 output byte for byte. Every measured lookup also checked the row count. The first three modes use the tick-step sampler. A step of one takes every increasing tick. After a clock rollback the sampler waits until the tick exceeds the last sample. The midpoint is one tick in the middle of the index. The full-packet query samples each keyframe tick.

| Query | Workers | Mirage | Anubis | Nuke |
| --- | ---: | ---: | ---: | ---: |
| Every tick (step 1) | 18 | 55.59 → 19.38 (23.12) | 62.59 → 22.00 (26.68) | 80.87 → 29.51 (34.79) |
| Every 4 ticks | 18 | 30.91 → 14.07 (17.95) | 35.75 → 16.77 (21.27) | 46.13 → 21.32 (26.70) |
| Every 64 ticks | 18 | 22.82 → 13.10 (17.00) | 25.30 → 15.00 (19.97) | 33.73 → 17.94 (23.32) |
| One middle tick | 18 | 21.53 → 4.81 (8.57) | 24.82 → 4.86 (9.60) | 32.33 → 4.72 (10.07) |
| Full-packet ticks | 18 | 21.85 → 1.19 (5.09) | 28.21 → 1.44 (6.42) | 31.93 → 1.40 (6.52) |
| Every tick (step 1) | 1 | 418.47 → 204.35 (218.53) | 467.53 → 235.93 (248.78) | 703.47 → 331.76 (350.76) |
| Every 4 ticks | 1 | 319.19 → 162.84 (173.28) | 358.92 → 177.79 (190.44) | 499.80 → 243.96 (259.57) |
| Every 64 ticks | 1 | 282.17 → 147.23 (157.66) | 329.65 → 170.16 (185.30) | 410.60 → 218.76 (237.34) |
| One middle tick | 1 | 282.30 → 4.89 (14.89) | 337.21 → 4.83 (18.16) | 404.73 → 4.80 (19.95) |
| Full-packet ticks | 1 | 280.07 → 4.22 (14.78) | 318.93 → 5.36 (19.33) | 426.78 → 5.76 (21.57) |

Including preparation, the step-1 query improved by 2.50–2.58× and the full-packet query by 5.18–5.76× at 18 workers. Dense queries transpose blocks of 256 rows into 32 columns and can merge large outputs by column. Sparse queries can start at the relevant keyframe and finish immediately after the last requested tick in a segment. Only the opt-in [`parse_match_selective`](../lib/demo.blood) skips unrelated packet bodies. It returns the same rows for valid files but cannot report errors inside skipped bodies. The default API still processes those packets.

### Peak memory

The following values are peak process memory footprints in MiB from macOS `/usr/bin/time -l`. Each cell gives **before → current** across five pairs with 18 workers. This metric excludes much of the file-backed input. Maximum resident set sizes, which include mapped pages, appear separately.

| Workload | Mirage | Anubis | Nuke |
| --- | ---: | ---: | ---: |
| Full match, footprint | 40.0 → 37.4 | 44.2 → 40.6 | 46.1 → 42.1 |
| Step 1, footprint | 351.4 → 281.1 | 411.0 → 335.0 | 447.2 → 367.1 |
| Full match, resident | 244.2 → 241.6 | 282.8 → 279.2 | 316.6 → 312.7 |
| Step 1, resident | 555.1 → 485.1 | 649.2 → 573.4 | 717.2 → 637.4 |

## Spatial workloads

Each cell gives **before → current** across 11 alternating pairs. Parallel rows used 18 workers. The baseline driver applies the same centroid, weight and edge rounding as the current library. It batches the old single-point lookup in groups of 128 for the parallel comparison. On Anubis the old search chose different equal-cost routes for three of the 500 pairs. The comparison correctly rejected that run, so this table omits Anubis. The independent Rust comparison below covers all three maps.

| Workload | Mirage | Nuke |
| --- | ---: | ---: |
| Load navigation | 0.368 → 0.334 | 0.422 → 0.377 |
| Load mesh and build hierarchy | 3.124 → 2.167 | 3.854 → 2.610 |
| Locate points, serial | 0.851 → 0.563 | 1.776 → 1.130 |
| Locate points, parallel | 0.148 → 0.105 | 0.238 → 0.165 |
| 500 paths, serial | 12.190 → 8.811 | 15.215 → 11.054 |
| 500 paths, parallel | 1.424 → 0.866 | 1.742 → 1.098 |
| 100,000 rays, serial | 25.289 → 13.294 | 30.313 → 15.927 |
| 100,000 rays, parallel | 1.823 → 1.121 | 2.303 → 1.290 |
| Raycast, 100 ticks | 10.117 → 4.210 | 12.422 → 6.478 |
| Vision, 100 ticks | 4.445 → 2.148 | 7.033 → 3.654 |
| Reachability, 100 ticks | 1.024 → 0.591 | 1.333 → 0.698 |
| Build AllPairsDist | 15.121 → 5.075 | 21.526 → 6.896 |
| Reachability with AllPairsDist, 100 ticks | 0.308 → 0.305 | 0.357 → 0.303 |

The navigation grid adapts to area density. `Nav.find_areas_par` keeps input order, runs serially below 2,048 points and distributes larger queries in 128-point chunks. Route search reuses heap storage and preserves the reference tie order. The visibility traversal interleaves up to eight rays and tests four bounding boxes or triangles at a time. A cached blocker has to pass both geometric checks before it can end a query.

`AllPairsDist` is optional. It uses eight bytes per ordered pair of areas. The table reports its construction time separately. Use it for repeated reachability queries on the same unchanged navigation graph. Fire exclusions require a graph search.

### Routes from the same area

For 500 distance queries on the current library, each cell gives **independent searches → `find_paths_par`** in milliseconds. Both sides reuse scratch storage and run on the same pool. The [route benchmark](README.md#test-repeated-route-origins) compares every returned area ID outside the timer, for all four weights. It alternates 13 pairs after warmup. Mixed batches use five frequent origins and 250 other origins.

| Workers | Origins | Mirage | Anubis | Nuke |
| --- | ---: | ---: | ---: | ---: |
| 18 | 500 | 0.912 → 0.920 | 0.828 → 0.816 | 0.929 → 0.916 |
| 18 | 1 | 0.804 → 0.126 | 0.556 → 0.153 | 0.997 → 0.131 |
| 18 | 5 | 0.778 → 0.159 | 0.644 → 0.151 | 0.952 → 0.149 |
| 18 | 20 | 0.751 → 0.211 | 0.726 → 0.246 | 0.964 → 0.240 |
| 18 | 100 | 0.847 → 0.551 | 0.887 → 0.935 | 0.912 → 0.619 |
| 18 | Mixed | 1.001 → 0.649 | 0.779 → 0.537 | 0.879 → 0.534 |
| 18 | 20 repeated pairs | 0.662 → 0.173 | 0.873 → 0.171 | 0.701 → 0.162 |
| 1 | 500 | 8.703 → 8.703 | 9.210 → 9.174 | 10.788 → 10.750 |
| 1 | 1 | 7.883 → 0.110 | 5.127 → 0.117 | 11.677 → 0.127 |
| 1 | 20 | 7.967 → 1.437 | 7.534 → 1.598 | 10.977 → 1.734 |

For a single origin, one search can settle all requested destinations. The 18-worker batches completed in 0.13–0.15 ms, 3.6–7.6× faster than separate searches. With 500 different origins, the two methods differed by at most 0.014 ms. The batch only counts origins when at least 16 requests remain and the graph has at most 64 areas per request. It shares a search for four or more nontrivial queries from the same origin. The library retains no extra data between batches.

The 100-origin Anubis batch was slower in this run. In six more runs on each map at 18 workers, all six Anubis repeats favored batching. Across all seven runs, the median of the per-run medians for that case was 0.833 → 0.611 ms.

When every hop costs one, the first visit gives the shortest path. A compact heap preserves the reference order among tied paths. Both single and grouped searches stop as soon as they discover the last requested destination. With 20 origins, 500 hop-count queries took 0.15–0.17 ms in a batch, down from 0.67–0.78 ms independently. With 500 distinct origins, the batch took 0.01–0.06 ms longer.

## File output and repeated access

Each cell gives **before → current** across 11 pairs. The baseline uses identical velocity rounding for byte comparisons. The export row includes a fresh parse, statistics and writes to 15 files. The cache rows measure separate operations after parsing. The scan row reports medians of the best of ten attempts and the full load uses the best of five.

| Workload | Mirage | Anubis | Nuke |
| --- | ---: | ---: | ---: |
| Dump 15 TSVs, subprocess | 172.041 → 104.595 | 179.878 → 105.101 | 190.847 → 114.269 |
| Write BHND v2 | 11.740 → 10.608 | 11.040 → 9.538 | 12.990 → 11.966 |
| Open, scan and close a mapped view | 0.080 → 0.077 | 0.100 → 0.093 | 0.100 → 0.101 |
| Load all stored columns | 1.790 → 0.860 | 2.290 → 1.175 | 2.340 → 1.147 |

Loading the full cache took roughly half as long. Cache writes took 8–14% less time. Opening a mapping, summing live positions and closing it stayed near 0.1 ms. The original CLI truncates these readings to 0.01 ms, so a difference of a few microseconds is inconclusive. TSV output still pays for 15 durable file writes. Existing BHND v2 files remain readable and retain the values originally stored. Rebuild them to get the corrected velocities and row ordering. Player statistics are derived from the stored tables.

## Comparison with Rust

The next table gives **awpy 3.7.0 → Bloodhound** from a separate seven-trial interleaved run per map with `--native`. Neither build used profile feedback. Rust parsing uses awpy's default parallel execution. The worker count in the full-match rows applies to Bloodhound. Each projection starts with a fresh parser. The Rust loader builds its mesh serially and Bloodhound builds it in parallel. Parallel spatial queries use 18 workers on both sides, including a warmed Rayon pool around the Rust APIs. Area lookups use every snapshot position. Paths, rays and control ticks have identical inputs and result checks.

| Workload | Mirage | Anubis | Nuke | Speedup |
| --- | ---: | ---: | ---: | ---: |
| Full match, Bloodhound 1 worker | 2,921.43 → 184.241 | 3,122.97 → 189.912 | 3,581.42 → 243.294 | 14.7–16.4× |
| Full match, Bloodhound 18 workers | 2,921.43 → 21.159 | 3,122.97 → 23.004 | 3,581.42 → 26.562 | 134.8–138.1× |
| Event datasets | 204.38 → 17.122 | 214.81 → 19.897 | 261.59 → 21.299 | 10.8–12.3× |
| Projectiles | 736.73 → 16.326 | 810.03 → 18.076 | 879.67 → 21.274 | 41.3–45.1× |
| Item events | 811.09 → 15.751 | 914.69 → 19.659 | 1,006.40 → 21.598 | 46.5–51.5× |
| Snapshots every 64 ticks | 115.18 → 17.819 | 120.13 → 19.877 | 143.48 → 22.797 | 6.0–6.5× |
| Load navigation, serial | 0.29 → 0.347 | 0.32 → 0.347 | 0.36 → 0.404 | 0.8–0.9× |
| Load mesh and build hierarchy | 4.48 → 2.376 | 27.76 → 8.546 | 6.30 → 2.887 | 1.9–3.2× |
| Find areas for all snapshots, serial | 105.64 → 0.564 | 120.50 → 0.722 | 175.61 → 1.255 | 139.9–187.3× |
| Find areas for all snapshots, parallel | 8.75 → 0.131 | 10.53 → 0.132 | 14.75 → 0.158 | 66.8–93.4× |
| 500 paths, serial | 127.26 → 9.162 | 136.98 → 9.850 | 149.50 → 12.055 | 12.4–13.9× |
| 500 paths, parallel | 10.66 → 1.008 | 11.94 → 1.114 | 13.28 → 1.195 | 10.6–11.1× |
| 100,000 rays, serial | 61.39 → 14.030 | 64.95 → 18.867 | 63.08 → 17.613 | 3.4–4.4× |
| 100,000 rays, parallel | 4.79 → 1.246 | 5.33 → 1.597 | 5.21 → 1.546 | 3.3–3.8× |
| Raycast, 100 ticks, parallel | 48.48 → 4.651 | 62.05 → 4.288 | 67.90 → 6.517 | 10.4–14.5× |
| Vision, 100 ticks, parallel | 19.22 → 2.333 | 29.11 → 2.165 | 38.10 → 3.660 | 8.2–13.4× |
| Reachability, 100 ticks, parallel | 9.30 → 0.629 | 9.84 → 0.580 | 11.17 → 0.785 | 14.2–17.0× |

The navigation loader builds a search grid, area index and weighted graph. Its extra work makes loading slightly slower than Rust. The area and path rows include the benefit of those structures.

### Cross-demo profile-guided optimization

Only Bloodhound was trained, using a different Nuke match and its Nuke navigation and geometry files. The measured input was Mirage. Both columns are seven-trial medians from separate runs. The harness checks the three training inputs by SHA-256 before compiling. This experiment does not establish a general speedup from training.

| Mirage workload | No PGO | Trained on Nuke |
| --- | ---: | ---: |
| Full match, Bloodhound 1 worker | 184.241 | 171.568 |
| Full match, Bloodhound 18 workers | 21.159 | 18.472 |
| 100,000 rays, both parallel | 1.246 | 1.070 |
| Raycast, 100 ticks, both parallel | 4.651 | 4.301 |

## Correctness and limits

[The parity gate](verify_parity.py) checks 158 exported columns in row order across 15 tables. Reference JSON comes from serial Rust with `AWPY_TICK_SEGMENTS=1` because parallel awpy can lose unchanged weapon baselines ([issue 8](https://github.com/wcygan/bloodhound/issues/8)). `--exact-floats` compares parsed numbers without tolerance. The TSVs must also match byte for byte between one and 18 workers.

| Coverage | Rows | Exported fields | Identical tables | Differences |
| --- | ---: | ---: | ---: | ---: |
| Mirage | 64,582 | 1,214,917 | 15 | 0 |
| Anubis | 70,014 | 1,367,817 | 15 | 0 |
| Nuke | 82,010 | 1,566,937 | 15 | 0 |
| Other 186 demos | 19,571,158 | 367,832,529 | 2,790 | 0 |
| **Total** | **19,787,764** | **371,982,200** | **2,835** | **0** |

The files were distinct by SHA-256. They are private, so another corpus will give different counts. The earlier tolerance hid 1,485 velocity differences in the three named matches. The implementation now matches the reference's fused arithmetic. The larger corpus exposed round-boundary and tied item-event ordering differences, now covered by regression tests.

The [projection checks](README.md#verify-individual-queries) passed on the same 189 files with both one and 18 workers. Each worker count passed 10,206 checks across 23 dataset masks, selective chat and four sparse queries. The checks compared BHND v2 section bytes with full records and selective results with the default decoder.

The TSV format has no escaping for embedded tabs or newlines. Real chat tables were empty in a separate 188-file audit. Synthetic fixtures covered direct and wrapped chat messages. The audit compared 17,591,765 additional scalar values from 89 columns. The inventory mask preserves membership for weapon IDs 1–64. It loses slot order and cannot represent higher IDs, which appeared in 163,938 snapshots.

On Mirage, Anubis and Nuke, runs with 1, 2, 3, 6, 12 and 18 workers produced identical TSVs and matched every checked Rust spatial answer, including paths and raw f32 control summaries. Additional local checks covered 90,946,963 ordered visibility pairs on 15 maps and 387,415,747 distance entries on 22 maps. Across the three reference maps, another 48,000 individual routes matched Rust for all four weights. Batches matched serial search on 96,000 routes with one worker and again with 18. These checks do not establish equivalence for all floating-point inputs.

- On synthetic corner rays, 363 of 30,000 differed from Rust. Exact rational checks favored Bloodhound on 184 and Rust on 179. Matching Rust's midpoint splits improved build time but reduced ordinary ray throughput by about 17% and map-control throughput by 12–13%.
- Of three million floor and three million box probes, 13 Dust2 boxes differed from Rust. Exact separating-axis checks confirmed misses for all 13, consistent with both Bloodhound builds. All floor results matched on the tested coordinates.
- Field-of-view checks disagreed on 20 of 131,074 directions constructed exactly at the cone edge, down from 4,830. Native f32 trigonometric rounding varies by implementation.
- Preserving equal-cost path choices can cost time. On a synthetic 50 × 50 grid with many ties, distance searches took 2.5× as long as the original implementation. The real-map route timings above include tie handling.

## Machine and method

All 105 Blood tests passed in development and release builds, with both memory guard modes, and under AddressSanitizer, UndefinedBehaviorSanitizer and ThreadSanitizer. The suite includes 19 tests that require zero heap allocations.

Apple M5 Max, 18 CPU cores, 128 GiB, macOS 26.5.2 arm64. Blood 0.0.19 used `--opt 3 --lto thin`. The Rust harness used rustc 1.95.0 with Cargo's release profile, locked awpy 3.7.0 and `-C target-cpu=native`. The comparisons used local files and alternating order after warmup. The machine was in ordinary use. The worker model and hardware counter runs were separate from the timing comparisons. Numeric tables report ratios of medians. No demo, trained profile, cache or map file is included in the repository.
