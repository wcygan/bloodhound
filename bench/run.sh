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
#   - Pass --pgo-train <other.dem> <other.nav> <other.mesh> for cross-demo PGO.
#     Both the match and the map assets must be distinct from the measured inputs.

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

if [[ ! "$TRIALS" =~ ^[1-9][0-9]*$ ]]; then
  echo "Trial count must be positive." >&2
  exit 2
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/bloodhound-bench.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

CORES="$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 1)"
# A serial oracle setting inherited from the shell would bias every timing.
unset AWPY_TICK_SEGMENTS RAYON_NUM_THREADS RAYON_RS_NUM_CPUS LLVM_PROFILE_FILE RUSTFLAGS CARGO_ENCODED_RUSTFLAGS
export BLOOD_THREADS="$CORES"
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
  PGO_NAV_SHA="$($SHA_CMD "$PGO_NAV" | awk '{print $1}')"
  PGO_MESH_SHA="$($SHA_CMD "$PGO_MESH" | awk '{print $1}')"
  if [[ "$PGO_NAV_SHA" == "$NAV_SHA" || "$PGO_MESH_SHA" == "$MESH_SHA" ]]; then
    echo "Error: --pgo-train requires distinct map assets to avoid training on the measured spatial queries." >&2
    exit 2
  fi
  PGO_MODE="cross-demo (demo=$PGO_SHA nav=$PGO_NAV_SHA mesh=$PGO_MESH_SHA)"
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
  (cd "$ROOT/bench/awpy-oracle" && RUSTFLAGS="-C target-cpu=native" CARGO_TARGET_DIR="$ROOT/bench/awpy-oracle/target-native" cargo build --locked --release --quiet)
  AWPY_BIN="$ROOT/bench/awpy-oracle/target-native/release/awpy-oracle"
else
  (cd "$ROOT/bench/awpy-oracle" && CARGO_TARGET_DIR="$ROOT/bench/awpy-oracle/target" cargo build --locked --release --quiet)
  AWPY_BIN="$ROOT/bench/awpy-oracle/target/release/awpy-oracle"
fi

BLOODHOUND_BIN="$WORK/bloodhound"
if [[ -n "$PGO_DEM" ]]; then
  mkdir -p "$WORK/pgo"
  (cd "$ROOT" && blood build cli.main --opt 3 --lto thin --pgo "generate=$WORK/pgo" -o "$WORK/pgo/bloodhound-gen")
  "$WORK/pgo/bloodhound-gen" bench-cold "$PGO_DEM" "$CORES" >/dev/null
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

echo "=== 2. Full 15-Dataset Oracle Parity Gate (AWPY_TICK_SEGMENTS=1, exact float comparison) ==="
mkdir -p "$WORK/oracle" "$WORK/b1w" "$WORK/bpar"
AWPY_TICK_SEGMENTS=1 "$AWPY_BIN" dump "$DEM" "$NAV" "$MESH" "$WORK/oracle" >/dev/null
BLOOD_THREADS=1 "$BLOODHOUND_BIN" dump "$DEM" "$WORK/b1w" 1 >/dev/null
"$BLOODHOUND_BIN" dump "$DEM" "$WORK/bpar" "$CORES" >/dev/null
python3 "$ROOT/bench/verify_parity.py" "$WORK/oracle" "$WORK/b1w" "$WORK/bpar" --exact-floats
echo

echo "=== 3. Interleaved benchmarks on a warm page cache ($TRIALS trials) ==="
# Warmups also compare each spatial answer outside all timed regions.
"$AWPY_BIN" bench "$DEM" "$NAV" "$MESH" "$WORK/rust.bin" >/dev/null
"$BLOODHOUND_BIN" bench-cold "$DEM" "$CORES" >/dev/null
"$BLOODHOUND_BIN" bench-spatial "$DEM" "$NAV" "$MESH" "$WORK/blood.bin" >/dev/null
test -s "$WORK/rust.bin"
cmp "$WORK/rust.bin" "$WORK/blood.bin"
echo "Spatial answers match for area lookups, routes, occlusion and map control."

run_bloodhound_trial() {
  local t="$1"
  BLOOD_THREADS=1 "$BLOODHOUND_BIN" bench-cold "$DEM" 1 > "$WORK/runs/b1w_$t.txt"
  "$BLOODHOUND_BIN" bench-cold "$DEM" "$CORES" > "$WORK/runs/bpar_$t.txt"
  {
    "$BLOODHOUND_BIN" bench-single "$DEM" events "$CORES"
    "$BLOODHOUND_BIN" bench-single "$DEM" projectiles "$CORES"
    "$BLOODHOUND_BIN" bench-single "$DEM" items "$CORES"
    "$BLOODHOUND_BIN" bench-single "$DEM" snapshots "$CORES"
  } > "$WORK/runs/bsingle_$t.txt"
  "$BLOODHOUND_BIN" bench-spatial "$DEM" "$NAV" "$MESH" > "$WORK/runs/bsp_$t.txt"
  "$BLOODHOUND_BIN" bench-cache "$DEM" "$WORK/match.bhc" > "$WORK/runs/bcache_$t.txt"
}

mkdir -p "$WORK/runs"
for t in $(seq 1 "$TRIALS"); do
  echo "  trial $t/$TRIALS..."
  if (( t % 2 == 0 )); then run_bloodhound_trial "$t"; fi
  "$AWPY_BIN" bench "$DEM" "$NAV" "$MESH" > "$WORK/runs/awpy_$t.txt"
  if (( t % 2 == 1 )); then run_bloodhound_trial "$t"; fi
done

python3 -B "$ROOT/bench/report.py" "$WORK/runs" "$TRIALS" "$CORES"
