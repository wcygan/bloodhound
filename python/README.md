# Bloodhound for CS2 — Python Bindings

Lightweight `ctypes` bindings over the Bloodhound for CS2 C ABI shared library (`libbloodhound.dylib` / `libbloodhound.so` / `bloodhound.dll`), with an optional CLI fallback (`bloodhound export --format arrow`).

## Build the native library

From the repository root:

```sh
# macOS (Apple Silicon)
blood build cabi --opt 3 --lto thin --emit cdylib --emit-header cabi/bloodhound.h -o cabi/libbloodhound.dylib

# Linux (x86-64-v3 / arm64)
blood build cabi --opt 3 --lto thin --emit cdylib --emit-header cabi/bloodhound.h -o cabi/libbloodhound.so
```

## Install

```sh
pip install -e ./python
# With DataFrame backends:
pip install -e "./python[pyarrow,polars]"
```

The loader searches for the shared library in this order:
1. Explicit `lib_path` argument (when provided)
2. `BLOODHOUND_LIB` environment variable
3. Alongside `bloodhound/_native.py` inside the installed package
4. `<repo>/cabi/libbloodhound.{dylib,so}` or `bloodhound.dll`
5. `<repo>/target/release/`

## Quick start

```python
import bloodhound

info = bloodhound.demo_info("match.dem")
print(info["header"]["map_name"], len(info["rounds"]), len(info["players"]))

# Parse all 15 datasets into Polars DataFrames (or backend="pyarrow" | "ipc")
tables = bloodhound.parse_match("match.dem", backend="polars")
print(tables["kills"].head())
print(tables["snapshots"].shape)

# Selective parsing (fast column/event subset)
kills_only = bloodhound.parse_match("match.dem", datasets=["kills"], backend="pyarrow")

# Batch parse multiple demos with per-demo error isolation
results = bloodhound.parse_batch(["a.dem", "b.dem"], datasets=["rounds", "kills"])
```

## Spatial queries

```python
nav = bloodhound.nav_info("de_mirage.nav")
areas = bloodhound.nav_find_areas("de_mirage.nav", [(0.0, 0.0, 0.0)])
path = bloodhound.nav_find_path("de_mirage.nav", start_area=1, end_area=2, weight="travel_time")
occluded = bloodhound.mesh_occluded("de_mirage.mesh", [((0, 0, 64), (500, 0, 64))])
ctrl = bloodhound.map_control(
    "de_mirage.nav",
    "de_mirage.mesh",
    mode="vision",
    observers=[{"x": 0.0, "y": 0.0, "z": 0.0, "team": "ct"}],
)
```

## Testing

```sh
python3 -B -m unittest discover -s python/tests -v
```

Set `BLOODHOUND_TEST_DEMO=/path/to/match.dem` to enable live demo tests against the compiled shared library.
