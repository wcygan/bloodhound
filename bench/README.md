# Reproducing `bloodhound` vs `awpy 3.7.0` Benchmarks & Parity Checks

This directory contains a self-contained harness to verify **0-diff column-level parity** across all 15 datasets and run interleaved warm-cache benchmarks against pinned Rust `awpy = "=3.7.0"`.

## Contents

- [`run.sh`](run.sh) — End-to-end harness: runs `blood check && blood test && blood lint`, builds both `bloodhound` and `awpy-oracle`, runs the 15-dataset parity gate, and executes interleaved multi-trial benchmarks.
- [`awpy-oracle/`](awpy-oracle/) — Minimal Rust benchmark & TSV dumper pinned to `awpy = "=3.7.0"` (`Cargo.lock` committed).
- [`verify_parity.py`](verify_parity.py) — Verifies byte-identical `1w == parallel` TSVs for `bloodhound` and column-by-column equality across all 15 datasets against `awpy-oracle` (`AWPY_TICK_SEGMENTS=1`).

## Prerequisites

- [Blood](https://github.com/blood-lang/blood) toolchain (`blood` in `PATH`)
- Rust toolchain (`cargo` / `rustc`)
- Python 3 (standard library only)
- Any public CS2 `.dem` file (for example, any public tournament demo from [HLTV.org](https://www.hltv.org/results))
- Matching CS2 `.nav` and `.mesh` map files, obtainable via the [`awpy`](https://github.com/pnxenopoulos/awpy) CLI (cached under `~/.awpy/<patch>/navs/` and `~/.awpy/<patch>/geometry/`):

```bash
uvx awpy get navs
uvx awpy get tris
```

## Running the Harness

### 1. Symmetrical Non-PGO Benchmark (Default)

Builds `bloodhound` with `blood build cli.main --opt 3 --lto thin` and `awpy-oracle` with `cargo build --release`:

```bash
./bench/run.sh /path/to/match.dem /path/to/de_mirage.nav /path/to/de_mirage.mesh 5
```

### 2. Symmetrical Non-PGO with Native CPU Flags for Rust (`--native`)

Enables `RUSTFLAGS="-C target-cpu=native"` when building `awpy-oracle` (into a separate `target-native` directory so Cargo never mixes builds):

```bash
./bench/run.sh /path/to/match.dem /path/to/de_mirage.nav /path/to/de_mirage.mesh 5 --native
```

### 3. Cross-Demo PGO (`--pgo-train`)

Trains `bloodhound` PGO strictly on a **different** demo and map (the script rejects identical SHA-256 hashes to prevent overfitting):

```bash
./bench/run.sh \
  /path/to/mirage.dem /path/to/de_mirage.nav /path/to/de_mirage.mesh \
  5 --native \
  --pgo-train /path/to/nuke.dem /path/to/de_nuke.nav /path/to/de_nuke.mesh
```

## Notes on `AWPY_TICK_SEGMENTS=1` in the Parity Gate

`run.sh` generates the oracle TSV ground truth using `AWPY_TICK_SEGMENTS=1` (serial `awpy 3.7.0`), while timing `awpy 3.7.0` with its **default** parallel settings during benchmarks. Serial ground truth avoids a bug in `awpy 3.7.0`'s parallel `snapshots_query` where unchanged `instancebaseline` string tables are not carried across `DEM_FullPacket` boundaries (which can misclassify weapon variants such as `m4a1_silencer` as `m4a1` on matches that trigger that boundary condition).
