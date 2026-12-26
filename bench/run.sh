#!/usr/bin/env bash
set -euo pipefail

# Reproducible head-to-head parity & performance harness: bloodhound vs Rust awpy 3.7.0.
#
# Usage:
#   ./bench/run.sh <demo.dem> <map.nav> <map.mesh> [trials=5] [--native] [--pgo-train <train.dem> <train.nav> <train.mesh>]
#
# Defaults:
#   - Symmetrical non-PGO release builds:
#       bloodhound:      blood build cli.main --opt 3 --lto thin
#       awpy-oracle: cargo build --release
#   - Pass --native to also enable RUSTFLAGS="-C target-cpu=native" for awpy-oracle.
#   - Pass --pgo-train <other.dem> <other.nav> <other.mesh> to test cross-demo PGO
#     (trained strictly on a DIFFERENT demo so there is zero benchmark overfitting).

if [[ $# -lt 3 ]]; then
  echo "Usage: $0 <demo.dem> <map.nav> <map.mesh> [trials=5] [--native] [--pgo-train <train.dem> <train.nav> <train.mesh>]" >&2
  exit 2
fi

DEM="$1"
NAV="$2"
MESH="$3"
shift 3

TRIALS=5
USE_NATIVE="false"
PGO_DEM=""
PGO_NAV=""
PGO_MESH=""

if [[ $# -gt 0 && "$1" =~ ^[0-9]+$ ]]; then
  TRIALS="$1"
  shift
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --native)
      USE_NATIVE="true"
      shift
      ;;
    --pgo-train)
      if [[ $# -lt 4 ]]; then
        echo "Error: --pgo-train requires <train.dem> <train.nav> <train.mesh>" >&2
        exit 2
      fi
      PGO_DEM="$2"
      PGO_NAV="$3"
      PGO_MESH="$4"
      shift 4
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/bloodhound-bench.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

CORES="$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 1)"
CPU_MODEL="$(sysctl -n machdep.cpu.brand_string 2>/dev/null || lscpu 2>/dev/null | awk -F: '/Model name/{gsub(/^ +/,"",$2); print $2; exit}' || uname -m)"
OS_INFO="$(uname -srm)"
BLOOD_VER="$(blood --version 2>&1 | head -n 1)"
RUST_VER="$(rustc --version)"
SHA_CMD="shasum -a 256"
command -v shasum >/dev/null 2>&1 || SHA_CMD="sha256sum"

DEM_SHA="$($SHA_CMD "$DEM" | awk '{print $1}')"
NAV_SHA="$($SHA_CMD "$NAV" | awk '{print $1}')"
MESH_SHA="$($SHA_CMD "$MESH" | awk '{print $1}')"

PGO_MODE="off (symmetrical non-PGO)"
if [[ -n "$PGO_DEM" ]]; then
  PGO_SHA="$($SHA_CMD "$PGO_DEM" | awk '{print $1}')"
  if [[ "$PGO_SHA" == "$DEM_SHA" ]]; then
    echo "Error: --pgo-train demo must differ from benchmarked demo (no same-demo PGO)." >&2
    exit 2
  fi
  PGO_MODE="cross-demo ($(basename "$PGO_DEM"))"
fi

echo "=== Environment ==="
echo "OS:          $OS_INFO"
echo "CPU:         $CPU_MODEL ($CORES logical cores)"
echo "blood:       $BLOOD_VER"
echo "rustc:       $RUST_VER"
echo "rust_native: $USE_NATIVE"
echo "pgo:         $PGO_MODE"
echo "trials:      $TRIALS (warm page cache, interleaved)"
echo "demo:        $(basename "$DEM") ($(wc -c < "$DEM" | tr -d ' ') bytes, sha256=$DEM_SHA)"
echo "nav:         $(basename "$NAV") ($(wc -c < "$NAV" | tr -d ' ') bytes, sha256=$NAV_SHA)"
echo "mesh:        $(basename "$MESH") ($(wc -c < "$MESH" | tr -d ' ') bytes, sha256=$MESH_SHA)"
echo

echo "=== 1. Quality Gate & Release Builds ==="
(cd "$ROOT" && blood check && blood test && blood lint)
if [[ "$USE_NATIVE" == "true" ]]; then
  (cd "$ROOT/bench/awpy-oracle" && RUSTFLAGS="-C target-cpu=native" CARGO_TARGET_DIR="$ROOT/bench/awpy-oracle/target-native" cargo build --release --quiet)
  AWPY_BIN="$ROOT/bench/awpy-oracle/target-native/release/awpy-oracle"
else
  (cd "$ROOT/bench/awpy-oracle" && cargo build --release --quiet)
  AWPY_BIN="$ROOT/bench/awpy-oracle/target/release/awpy-oracle"
fi

BLOODHOUND_BIN="$WORK/bloodhound"
if [[ -n "$PGO_DEM" ]]; then
  mkdir -p "$WORK/pgo"
  (cd "$ROOT" && blood build cli.main --opt 3 --lto thin --pgo "generate=$WORK/pgo" -o "$WORK/pgo/bloodhound-gen")
  "$WORK/pgo/bloodhound-gen" bench "$PGO_DEM" "$CORES" 1 >/dev/null
  "$WORK/pgo/bloodhound-gen" bench-spatial "$PGO_DEM" "$PGO_NAV" "$PGO_MESH" >/dev/null
  if command -v xcrun >/dev/null 2>&1; then
    xcrun llvm-profdata merge -o "$WORK/pgo/bloodhound.profdata" "$WORK/pgo"/*.profraw
  else
    llvm-profdata merge -o "$WORK/pgo/bloodhound.profdata" "$WORK/pgo"/*.profraw
  fi
  (cd "$ROOT" && blood build cli.main --opt 3 --lto thin --pgo "use=$WORK/pgo/bloodhound.profdata" -o "$BLOODHOUND_BIN")
else
  (cd "$ROOT" && blood build cli.main --opt 3 --lto thin -o "$BLOODHOUND_BIN")
fi
echo "Built: bloodhound ($(ls -lh "$BLOODHOUND_BIN" | awk '{print $5}')) & awpy-oracle (native=$USE_NATIVE)"
echo

echo "=== 2. Full 15-Dataset Oracle Parity Gate (AWPY_TICK_SEGMENTS=1 ground truth) ==="
mkdir -p "$WORK/oracle" "$WORK/b1w" "$WORK/bpar"
AWPY_TICK_SEGMENTS=1 "$AWPY_BIN" dump "$DEM" "$NAV" "$MESH" "$WORK/oracle" >/dev/null
"$BLOODHOUND_BIN" dump "$DEM" "$WORK/b1w" 1 >/dev/null
"$BLOODHOUND_BIN" dump "$DEM" "$WORK/bpar" "$CORES" >/dev/null
python3 "$ROOT/bench/verify_parity.py" "$WORK/oracle" "$WORK/b1w" "$WORK/bpar"
echo

echo "=== 3. Interleaved Warm-Cache Benchmarks ($TRIALS trials) ==="
# Warm page cache
"$BLOODHOUND_BIN" bench "$DEM" "$CORES" 1 >/dev/null
"$BLOODHOUND_BIN" bench-spatial "$DEM" "$NAV" "$MESH" >/dev/null

mkdir -p "$WORK/runs"
for t in $(seq 1 "$TRIALS"); do
  echo "  trial $t/$TRIALS..."
  "$AWPY_BIN" bench "$DEM" "$NAV" "$MESH" > "$WORK/runs/awpy_$t.txt"
  "$BLOODHOUND_BIN" bench "$DEM" 1 1 > "$WORK/runs/b1w_$t.txt"
  "$BLOODHOUND_BIN" bench "$DEM" "$CORES" 1 > "$WORK/runs/bpar_$t.txt"
  {
    "$BLOODHOUND_BIN" bench-single "$DEM" events "$CORES"
    "$BLOODHOUND_BIN" bench-single "$DEM" projectiles "$CORES"
    "$BLOODHOUND_BIN" bench-single "$DEM" items "$CORES"
    "$BLOODHOUND_BIN" bench-single "$DEM" snapshots "$CORES"
  } > "$WORK/runs/bsingle_$t.txt"
  "$BLOODHOUND_BIN" bench-spatial "$DEM" "$NAV" "$MESH" > "$WORK/runs/bsp_$t.txt"
  "$BLOODHOUND_BIN" bench-cache "$DEM" "$WORK/match.bhc" > "$WORK/runs/bcache_$t.txt"
done

python3 - "$WORK/runs" "$TRIALS" "$CORES" <<'PY'
import os, re, statistics, sys

runs_dir, trials, cores = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])

def extract(prefix, pattern):
    vals = []
    for t in range(1, trials + 1):
        txt = open(os.path.join(runs_dir, f"{prefix}_{t}.txt")).read()
        m = re.search(pattern, txt)
        if m:
            vals.append(float(m.group(1)))
    return statistics.median(vals) if vals else None

aw_full = extract("awpy", r"FULL_MATCH_ALL\s+([0-9.]+)\s+ms")
aw_items = extract("awpy", r"item_events\s+([0-9.]+)\s+ms")
aw_proj = extract("awpy", r"projectiles\(ALL\)\s+([0-9.]+)\s+ms")
aw_evds = extract("awpy", r"event_datasets\(ALL\)\s+([0-9.]+)\s+ms")
aw_snaps = extract("awpy", r"snapshots_every_64\s+([0-9.]+)\s+ms")
aw_nav = extract("awpy", r"nav_from_file\s+([0-9.]+)\s+ms")
aw_vis = extract("awpy", r"vis_from_file\s+([0-9.]+)\s+ms")
aw_fa = extract("awpy", r"nav_find_area_all_snaps\s+([0-9.]+)\s+ms")
aw_fp = extract("awpy", r"nav_find_path_500\s+([0-9.]+)\s+ms")
aw_occ = extract("awpy", r"vis_occluded_100k\s+([0-9.]+)\s+ms")
aw_rc = extract("awpy", r"map_control_raycast_100t\s+([0-9.]+)\s+ms")
aw_vc = extract("awpy", r"map_control_vision_100t\s+([0-9.]+)\s+ms")
aw_rch = extract("awpy", r"map_control_reach_100t\s+([0-9.]+)\s+ms")

b1_tot = extract("b1w", r"TOTAL=([0-9.]+)\s+ms")
bp_prep = extract("bpar", r"iter 0: prep=([0-9.]+)\s+ms")
bp_parse = extract("bpar", r"iter 0: .*parse=([0-9.]+)\s+ms")
bp_tot = extract("bpar", r"TOTAL=([0-9.]+)\s+ms")

bsg_ev = extract("bsingle", r"single_event_datasets:\s+([0-9.]+)\s+ms")
bsg_pr = extract("bsingle", r"single_projectiles:\s+([0-9.]+)\s+ms")
bsg_it = extract("bsingle", r"single_item_events:\s+([0-9.]+)\s+ms")
bsg_sn = extract("bsingle", r"single_snapshots_64:\s+([0-9.]+)\s+ms")

bc_save = extract("bcache", r"cache_save:\s+([0-9.]+)\s+ms")
bc_view = extract("bcache", r"cache_view_scan_best:\s+([0-9.]+)\s+ms")
bc_full = extract("bcache", r"cache_load_full_best:\s+([0-9.]+)\s+ms")

bs_nav = extract("bsp", r"nav_from_file:\s+([0-9.]+)\s+ms")
bs_vis = extract("bsp", r"vis_from_file_par:\s+([0-9.]+)\s+ms")
bs_fa = extract("bsp", r"nav_find_area_all_snaps:\s+([0-9.]+)\s+ms")
bs_fp1 = extract("bsp", r"nav_find_path_500 \(1t\):\s+([0-9.]+)\s+ms")
bs_fpp = extract("bsp", r"nav_find_path_500 \(par\):\s+([0-9.]+)\s+ms")
bs_occ1 = extract("bsp", r"vis_occluded_100k \(1t\):\s+([0-9.]+)\s+ms")
bs_occp = extract("bsp", r"vis_occluded_100k \(par\):\s+([0-9.]+)\s+ms")
bs_rc = extract("bsp", r"map_control_raycast_100t \(par\):\s+([0-9.]+)\s+ms")
bs_vc = extract("bsp", r"map_control_vision_100t \(par\):\s+([0-9.]+)\s+ms")
bs_rch = extract("bsp", r"map_control_reach_100t \(par\):\s+([0-9.]+)\s+ms")
bs_apd = extract("bsp", r"all_pairs_dist_build \(par\):\s+([0-9.]+)\s+ms")
bs_rcha = extract("bsp", r"map_control_reach_100t \(allpair\):\s+([0-9.]+)\s+ms")

def row(name, a, b):
    sp = f"{a / b:.1f}x" if (a and b and b > 0) else "-"
    astr = f"{a:.2f} ms" if a is not None else "-"
    bstr = f"{b:.2f} ms" if b is not None else "-"
    print(f"| {name:<40s} | {astr:>11s} | {bstr:>11s} | {sp:>8s} |")

print(f"\n### Interleaved Median Results ({trials} trials, {cores} cores)\n")
print("| Benchmark | awpy 3.7.0 | bloodhound | Speedup |")
print("| --- | ---: | ---: | ---: |")
row("FULL_MATCH_ALL (1 worker, cold)", aw_full, b1_tot)
row(f"FULL_MATCH_ALL ({cores}w, cold: prep+parse)", aw_full, bp_tot)
row(f"single: event_datasets ({cores}w, cold)", aw_evds, bsg_ev)
row(f"single: projectiles ({cores}w, cold)", aw_proj, bsg_pr)
row(f"single: item_events ({cores}w, cold)", aw_items, bsg_it)
row(f"single: snapshots_64 ({cores}w, cold)", aw_snaps, bsg_sn)
row("CacheView mmap snapshot scan (cached)", aw_full, bc_view)
row("Cache full MatchData reload (cached)", aw_full, bc_full)
row("nav_from_file", aw_nav, bs_nav)
row("vis_from_file (par SAH BVH4)", aw_vis, bs_vis)
row("nav_find_area_all_snaps (1t)", aw_fa, bs_fa)
row("nav_find_path_500 (1t)", aw_fp, bs_fp1)
row(f"nav_find_path_500 ({cores}w par)", aw_fp, bs_fpp)
row("vis_occluded_100k (1t)", aw_occ, bs_occ1)
row(f"vis_occluded_100k ({cores}w par)", aw_occ, bs_occp)
row(f"map_control_raycast_100t ({cores}w par)", aw_rc, bs_rc)
row(f"map_control_vision_100t ({cores}w par)", aw_vc, bs_vc)
row(f"map_control_reach_100t ({cores}w par)", aw_rch, bs_rch)
row(f"map_control_reach_100t (AllPairs)", aw_rch, bs_rcha)
print(f"\nNotes: bloodhound cold breakdown = prep {bp_prep:.2f} ms + parse {bp_parse:.2f} ms; cache_save = {bc_save:.2f} ms; AllPairsDist build = {bs_apd:.2f} ms (one-time per map).")
PY
