"""ctypes loader and ergonomic wrappers around libbloodhound."""

from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Sequence

Backend = Literal["polars", "pyarrow", "ipc"]

# Dataset flag bits matching cabi/lib.blood and lib/datasets.blood.
DS_ROUNDS = 1 << 0
DS_PLAYERS = 1 << 1
DS_KILLS = 1 << 2
DS_DAMAGES = 1 << 3
DS_BOMB = 1 << 4
DS_BLINDS = 1 << 5
DS_SHOTS = 1 << 6
DS_SHOTS_LITE = 1 << 7
DS_GRENADES = 1 << 8
DS_FIRES = 1 << 9
DS_SMOKES = 1 << 10
DS_ITEM_EVENTS = 1 << 11
DS_CHAT = 1 << 12
DS_SNAPSHOTS = 1 << 13
DS_ECONOMY = 1 << 14
DS_SNAP_INVENTORY = 1 << 15
DS_PLAYER_STATS = 1 << 16

ALL_DATASETS: tuple[str, ...] = (
    "rounds",
    "players",
    "kills",
    "damages",
    "bomb",
    "blinds",
    "shots",
    "grenades",
    "fires",
    "smokes",
    "item_events",
    "chat",
    "round_economy",
    "player_stats",
    "snapshots",
)

DATASET_FLAGS: dict[str, int] = {
    "rounds": DS_ROUNDS,
    "players": DS_PLAYERS,
    "kills": DS_KILLS,
    "damages": DS_DAMAGES,
    "bomb": DS_BOMB,
    "blinds": DS_BLINDS,
    "shots": DS_SHOTS,
    "grenades": DS_GRENADES,
    "fires": DS_FIRES,
    "smokes": DS_SMOKES,
    "item_events": DS_ITEM_EVENTS,
    "chat": DS_CHAT,
    "round_economy": DS_ECONOMY,
    "player_stats": DS_PLAYER_STATS,
    "snapshots": DS_SNAPSHOTS,
}

DS_ALL = sum(DATASET_FLAGS.values())

_WEIGHT_MODES: dict[str, int] = {
    "hops": 0,
    "distance": 1,
    "size": 2,
    "travel_time": 3,
}

_CONTROL_MODES: dict[str, int] = {
    "raycast": 0,
    "vision": 1,
    "reachability": 2,
}


class BloodhoundError(RuntimeError):
    """Raised when the native Bloodhound library reports an error or trap."""


class LibraryNotFoundError(BloodhoundError):
    """Raised when the compiled libbloodhound shared library cannot be located."""


@dataclass
class BatchItem:
    """Result for a single demo in parse_batch."""

    path: str
    ok: bool
    tables: dict[str, Any] | None = None
    error: str | None = None


def _lib_filenames() -> tuple[str, ...]:
    if sys.platform == "darwin":
        return ("libbloodhound.dylib",)
    if sys.platform.startswith("win"):
        return ("bloodhound.dll", "libbloodhound.dll")
    return ("libbloodhound.so",)


def find_library(lib_path: str | os.PathLike[str] | None = None) -> Path:
    """Locate the compiled Bloodhound C ABI shared library."""
    if lib_path is not None:
        p = Path(lib_path).expanduser().resolve()
        if p.is_file():
            return p
        raise LibraryNotFoundError(f"Configured library not found: {p}")

    env = os.environ.get("BLOODHOUND_LIB")
    if env:
        p = Path(env).expanduser().resolve()
        if p.is_file():
            return p
        raise LibraryNotFoundError(f"BLOODHOUND_LIB does not exist: {p}")

    here = Path(__file__).resolve().parent
    # python/src/bloodhound -> repo root is 3 levels up when running from a checkout.
    repo_root = here.parent.parent.parent
    search_dirs = (
        here,
        repo_root / "cabi",
        repo_root / "target" / "release",
        Path.cwd() / "cabi",
        Path.cwd(),
    )
    for d in search_dirs:
        for name in _lib_filenames():
            candidate = d / name
            if candidate.is_file():
                return candidate

    names = ", ".join(_lib_filenames())
    raise LibraryNotFoundError(
        f"Could not locate {names}. Build with: "
        "blood build cabi --opt 3 --lto thin --emit cdylib "
        f"--emit-header cabi/bloodhound.h -o cabi/{_lib_filenames()[0]}"
    )


class _NativeLib:
    """Thin typed binding over a loaded libbloodhound CDLL."""

    def __init__(self, path: Path) -> None:
        self.path = path
        lib = ctypes.CDLL(str(path))
        self._lib = lib

        u8_p = ctypes.c_void_p
        c_size = ctypes.c_size_t
        c_u32 = ctypes.c_uint32
        c_i32 = ctypes.c_int32
        c_u64 = ctypes.c_uint64
        c_u8 = ctypes.c_uint8
        c_f32_p = ctypes.POINTER(ctypes.c_float)

        lib.bh_abi_version.argtypes = []
        lib.bh_abi_version.restype = c_u32

        lib.bh_free_buffer.argtypes = [u8_p, c_size]
        lib.bh_free_buffer.restype = None

        lib.bh_last_error.argtypes = [u8_p, c_size]
        lib.bh_last_error.restype = c_u64

        lib.bh_parse_info_json.argtypes = [
            ctypes.c_char_p, c_size, c_u8, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_parse_info_json.restype = u8_p

        lib.bh_parse_match_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_parse_match_ipc.restype = u8_p

        lib.bh_parse_match_ipc_bytes.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_parse_match_ipc_bytes.restype = u8_p

        lib.bh_batch_parse_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_batch_parse_ipc.restype = u8_p

        lib.bh_nav_info_json.argtypes = [
            ctypes.c_char_p, c_size, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_nav_info_json.restype = u8_p

        lib.bh_nav_find_areas.argtypes = [
            ctypes.c_char_p, c_size, c_f32_p, c_size, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_nav_find_areas.restype = u8_p

        lib.bh_nav_find_path.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_u32, c_u32, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_nav_find_path.restype = u8_p

        lib.bh_mesh_occluded_batch.argtypes = [
            ctypes.c_char_p, c_size, c_f32_p, c_size, ctypes.POINTER(c_u64), ctypes.POINTER(c_i32)
        ]
        lib.bh_mesh_occluded_batch.restype = u8_p

        lib.bh_map_control_json.argtypes = [
            ctypes.c_char_p, c_size,
            ctypes.c_char_p, c_size,
            c_u32,
            ctypes.c_char_p, c_size,
            ctypes.c_char_p, c_size,
            ctypes.POINTER(c_u64), ctypes.POINTER(c_i32),
        ]
        lib.bh_map_control_json.restype = u8_p

        # Optional Blood cdylib trap diagnostics.
        self._has_trap_syms = hasattr(lib, "blood_last_trap_code") and hasattr(
            lib, "blood_last_trap_msg"
        )
        if self._has_trap_syms:
            lib.blood_last_trap_code.argtypes = []
            lib.blood_last_trap_code.restype = c_i32
            lib.blood_last_trap_msg.argtypes = []
            lib.blood_last_trap_msg.restype = ctypes.c_char_p

    def last_error(self) -> str:
        n = int(self._lib.bh_last_error(None, 0))
        if n > 0:
            buf = ctypes.create_string_buffer(n)
            self._lib.bh_last_error(buf, n)
            return buf.raw[:n].decode("utf-8", "replace")
        if self._has_trap_syms:
            code = int(self._lib.blood_last_trap_code())
            if code != 0:
                msg = self._lib.blood_last_trap_msg()
                if msg:
                    return msg.decode("utf-8", "replace")
                return f"Blood runtime trap (code={code})"
        return ""

    def take_buffer(self, ptr: int | None, out_len: int, status: int, ctx: str) -> bytes:
        if not ptr or status != 0:
            if ptr:
                self._lib.bh_free_buffer(ptr, out_len)
            err = self.last_error()
            detail = f": {err}" if err else f" (status={status})"
            raise BloodhoundError(f"{ctx} failed{detail}")
        try:
            if out_len == 0:
                return b""
            return ctypes.string_at(ptr, out_len)
        finally:
            self._lib.bh_free_buffer(ptr, out_len)

    def take_owned_buffer(
        self, ptr: int | None, out_len: int, status: int, ctx: str
    ) -> _NativeBufferOwner | None:
        if not ptr or status != 0:
            if ptr:
                self._lib.bh_free_buffer(ptr, out_len)
            err = self.last_error()
            detail = f": {err}" if err else f" (status={status})"
            raise BloodhoundError(f"{ctx} failed{detail}")
        if out_len == 0:
            self._lib.bh_free_buffer(ptr, 0)
            return None
        return _NativeBufferOwner(self, ptr, out_len)


class _NativeBufferOwner:
    """Owns a native malloc'd buffer returned by libbloodhound and frees it at most once."""

    __slots__ = ("_lib", "_ptr", "_len")

    def __init__(self, native_lib: _NativeLib, ptr: int, length: int) -> None:
        self._lib = native_lib
        self._ptr = ptr
        self._len = length

    @property
    def address(self) -> int:
        return self._ptr

    @property
    def length(self) -> int:
        return self._len

    def as_memoryview(self) -> memoryview:
        # Caller must keep `self` alive for as long as the returned view is used.
        arr_t = ctypes.c_uint8 * self._len
        return memoryview(arr_t.from_address(self._ptr))

    def close(self) -> None:
        ptr = self._ptr
        if ptr:
            self._ptr = 0
            self._lib._lib.bh_free_buffer(ptr, self._len)

    def __del__(self) -> None:
        self.close()


_PA: Any = None
_PA_IPC: Any = None
_PA_CHECKED = False
_PL: Any = None


def _get_pyarrow() -> tuple[Any, Any] | None:
    global _PA, _PA_IPC, _PA_CHECKED
    if not _PA_CHECKED:
        _PA_CHECKED = True
        try:
            import pyarrow as pa
            import pyarrow.ipc as pa_ipc
        except ImportError:
            _PA = None
            _PA_IPC = None
        else:
            _PA = pa
            _PA_IPC = pa_ipc
    if _PA is None:
        return None
    return _PA, _PA_IPC


def _require_pyarrow() -> tuple[Any, Any]:
    pair = _get_pyarrow()
    if pair is None:
        raise ImportError(
            "backend='pyarrow' requires pyarrow. Install with: pip install pyarrow"
        )
    return pair


def _require_polars() -> Any:
    global _PL
    if _PL is None:
        try:
            import polars as pl
        except ImportError as exc:
            raise ImportError(
                "backend='polars' requires polars. Install with: pip install polars"
            ) from exc
        _PL = pl
    return _PL


_CACHED_LIBS: dict[Path, _NativeLib] = {}


def _load(lib_path: str | os.PathLike[str] | None = None) -> _NativeLib:
    resolved = find_library(lib_path)
    inst = _CACHED_LIBS.get(resolved)
    if inst is None:
        inst = _NativeLib(resolved)
        _CACHED_LIBS[resolved] = inst
    return inst


def _encode_path(path: str | os.PathLike[str]) -> bytes:
    return os.fspath(path).encode("utf-8") if isinstance(path, str) else os.fsencode(path)


def datasets_to_flags(
    datasets: str | Iterable[str] | None = None,
    *,
    with_inventory: bool = False,
) -> int:
    """Convert dataset names (or ``"all"`` / ``None``) into the C ABI bitmask."""
    if datasets is None or datasets == "all":
        flags = DS_ALL
    elif isinstance(datasets, str):
        parts = [p.strip() for p in datasets.split(",") if p.strip()]
        flags = _names_to_flags(parts)
    else:
        flags = _names_to_flags(datasets)
    if with_inventory:
        flags |= DS_SNAPSHOTS | DS_SNAP_INVENTORY
    return flags


def _names_to_flags(names: Iterable[str]) -> int:
    flags = 0
    for name in names:
        key = name.strip().lower()
        if key == "all":
            flags |= DS_ALL
        elif key in DATASET_FLAGS:
            flags |= DATASET_FLAGS[key]
        else:
            valid = ", ".join(ALL_DATASETS)
            raise ValueError(f"Unknown dataset {name!r}. Valid names: {valid}")
    if flags == 0:
        raise ValueError("At least one dataset must be selected")
    return flags


def _unpack_ipc_entries(mv: memoryview) -> list[tuple[str, int, int]]:
    """Parse ``BHIPC1`` or ``BHIP\\x01`` bundle headers into ``(name, off, length)`` tuples."""
    total = len(mv)
    if total >= 16 and mv[:8].tobytes() == b"BHIPC1\0\0":
        ver, count = struct.unpack_from("<II", mv, 8)
        if ver != 1:
            raise BloodhoundError(f"Unsupported BHIPC1 bundle version: {ver}")
        pos = 16
        entries: list[tuple[str, int, int]] = []
        for _ in range(count):
            if pos + 12 > total:
                raise BloodhoundError("Truncated BHIPC1 table header")
            nlen, plen = struct.unpack_from("<IQ", mv, pos)
            pos += 12
            if pos + nlen + plen > total:
                raise BloodhoundError("Truncated BHIPC1 table payload")
            name = mv[pos : pos + nlen].tobytes().decode("utf-8")
            pos += nlen
            entries.append((name, pos, plen))
            pos += plen
        if pos != total:
            raise BloodhoundError("Trailing bytes in BHIPC1 bundle")
        return entries

    if total >= 16 and mv[:4].tobytes() == b"BHIP":
        # export.arrow format:
        #   magic:      "BHIP" (4B)
        #   version:    u32_le = 1 (4B)
        #   count:      u32_le (4B)
        #   reserved:   u32_le = 0 (4B)
        #   entries[count]:
        #     name_len: u32_le (4B)
        #     data_off: u64_le (8B, offset from bundle start)
        #     data_len: u64_le (8B)
        #     name:     utf8 bytes[name_len]
        ver, count, _reserved = struct.unpack_from("<III", mv, 4)
        if ver != 1:
            raise BloodhoundError(f"Unsupported BHIP bundle version: {ver}")
        pos = 16
        entries = []
        for _ in range(count):
            if pos + 20 > total:
                raise BloodhoundError("Truncated BHIP entry header")
            nlen, data_off, data_len = struct.unpack_from("<IQQ", mv, pos)
            pos += 20
            if pos + nlen > total:
                raise BloodhoundError("Truncated BHIP entry name")
            name = mv[pos : pos + nlen].tobytes().decode("utf-8")
            pos += nlen
            if data_off + data_len > total:
                raise BloodhoundError("Truncated BHIP table payload")
            entries.append((name, data_off, data_len))
        return entries

    raise BloodhoundError("Unrecognized Arrow IPC bundle magic")


def unpack_ipc_bundle(data: bytes) -> dict[str, bytes]:
    """Unpack a Bloodhound multi-table Arrow IPC bundle (``BHIPC1`` or ``BHIP\\x01``)."""
    mv = memoryview(data)
    return {name: mv[off : off + length].tobytes() for name, off, length in _unpack_ipc_entries(mv)}


def _unpack_batch_entries(mv: memoryview) -> list[tuple[bool, int, int]]:
    """Parse a ``BHBAT1`` header into ``(ok, off, length)`` tuples with zero payload copies."""
    total = len(mv)
    if total < 16 or mv[:8].tobytes() != b"BHBAT1\0\0":
        raise BloodhoundError("Unrecognized batch bundle magic")
    ver, count = struct.unpack_from("<II", mv, 8)
    if ver != 1:
        raise BloodhoundError(f"Unsupported BHBAT1 bundle version: {ver}")
    pos = 16
    items: list[tuple[bool, int, int]] = []
    for _ in range(count):
        if pos + 12 > total:
            raise BloodhoundError("Truncated BHBAT1 item header")
        status, plen = struct.unpack_from("<iQ", mv, pos)
        pos += 12
        if pos + plen > total:
            raise BloodhoundError("Truncated BHBAT1 item payload")
        items.append((status == 0, pos, plen))
        pos += plen
    if pos != total:
        raise BloodhoundError("Trailing bytes in BHBAT1 bundle")
    return items


def unpack_batch_bundle(data: bytes) -> list[tuple[bool, bytes]]:
    """Unpack a ``BHBAT1`` batch response into ``(ok, payload_or_utf8_err)`` items."""
    mv = memoryview(data)
    return [(ok, mv[off : off + length].tobytes()) for ok, off, length in _unpack_batch_entries(mv)]


def _convert_ipc_entries(
    mv: memoryview,
    entries: list[tuple[str, int, int]],
    owner: _NativeBufferOwner | None,
    base_offset: int,
    backend: Backend,
) -> dict[str, Any]:
    if backend == "ipc":
        return {name: mv[off : off + length].tobytes() for name, off, length in entries}
    if backend == "pyarrow":
        pa, pa_ipc = _require_pyarrow()
        if owner is not None:
            base_addr = owner.address + base_offset
            return {
                name: pa_ipc.open_file(pa.foreign_buffer(base_addr + off, length, base=owner)).read_all()
                for name, off, length in entries
            }
        return {
            name: pa_ipc.open_file(pa.py_buffer(mv[off : off + length])).read_all()
            for name, off, length in entries
        }
    if backend == "polars":
        pl = _require_polars()
        pa_pair = _get_pyarrow()
        if pa_pair is not None:
            pa, pa_ipc = pa_pair
            if owner is not None:
                base_addr = owner.address + base_offset
                return {
                    name: pl.from_arrow(
                        pa_ipc.open_file(pa.foreign_buffer(base_addr + off, length, base=owner)).read_all()
                    )
                    for name, off, length in entries
                }
            return {
                name: pl.from_arrow(
                    pa_ipc.open_file(pa.py_buffer(mv[off : off + length])).read_all()
                )
                for name, off, length in entries
            }
        return {
            name: pl.read_ipc(mv[off : off + length].tobytes())
            for name, off, length in entries
        }
    raise ValueError(f"Unknown backend {backend!r}. Expected 'polars', 'pyarrow', or 'ipc'.")


def _convert_ipc_tables(raw_tables: Mapping[str, bytes], backend: Backend) -> dict[str, Any]:
    if backend == "ipc":
        return dict(raw_tables)
    if backend == "pyarrow":
        pa, pa_ipc = _require_pyarrow()
        return {
            name: pa_ipc.open_file(pa.py_buffer(buf)).read_all()
            for name, buf in raw_tables.items()
        }
    if backend == "polars":
        pl = _require_polars()
        pa_pair = _get_pyarrow()
        if pa_pair is not None:
            pa, pa_ipc = pa_pair
            return {
                name: pl.from_arrow(pa_ipc.open_file(pa.py_buffer(buf)).read_all())
                for name, buf in raw_tables.items()
            }
        return {
            name: pl.read_ipc(buf)
            for name, buf in raw_tables.items()
        }
    raise ValueError(f"Unknown backend {backend!r}. Expected 'polars', 'pyarrow', or 'ipc'.")


def _decode_owned_ipc_bundle(owner: _NativeBufferOwner | None, backend: Backend) -> dict[str, Any]:
    if owner is None:
        return {}
    keep_owner = backend == "pyarrow" or (backend == "polars" and _get_pyarrow() is not None)
    try:
        mv = owner.as_memoryview()
        entries = _unpack_ipc_entries(mv)
        return _convert_ipc_entries(mv, entries, owner, 0, backend)
    finally:
        if not keep_owner:
            owner.close()


def abi_version(lib_path: str | os.PathLike[str] | None = None) -> int:
    """Return the C ABI version number exported by libbloodhound."""
    return int(_load(lib_path)._lib.bh_abi_version())


def demo_info(
    path: str | os.PathLike[str],
    *,
    convars: bool = False,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read header, file info, keyframes, rounds, players, and optional convars."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_parse_info_json(
        pbytes, len(pbytes), 1 if convars else 0, ctypes.byref(out_len), ctypes.byref(out_status)
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_parse_info_json")
    return json.loads(raw.decode("utf-8"))


def parse_match(
    path: str | os.PathLike[str],
    *,
    datasets: str | Iterable[str] | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
    cli_fallback: bool = False,
) -> dict[str, Any]:
    """Parse a CS2 ``.dem`` file and return datasets as Arrow/Polars/IPC tables."""
    flags = datasets_to_flags(datasets, with_inventory=with_inventory)
    try:
        lib = _load(lib_path)
    except LibraryNotFoundError:
        if not cli_fallback:
            raise
        from ._cli import cli_parse_match

        return cli_parse_match(
            path,
            datasets=datasets,
            tick_step=tick_step,
            with_inventory=with_inventory,
            workers=workers,
            backend=backend,
        )

    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_parse_match_ipc(
        pbytes,
        len(pbytes),
        flags,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_parse_match_ipc")
    return _decode_owned_ipc_bundle(owner, backend)


def parse_match_bytes(
    data: bytes | bytearray | memoryview,
    *,
    datasets: str | Iterable[str] | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Parse an in-memory CS2 ``.dem`` buffer and return requested datasets."""
    flags = datasets_to_flags(datasets, with_inventory=with_inventory)
    buf = bytes(data) if not isinstance(data, bytes) else data
    lib = _load(lib_path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_parse_match_ipc_bytes(
        buf,
        len(buf),
        flags,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_parse_match_ipc_bytes")
    return _decode_owned_ipc_bundle(owner, backend)


def parse_batch(
    paths: Sequence[str | os.PathLike[str]],
    *,
    datasets: str | Iterable[str] | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> list[BatchItem]:
    """Parse multiple CS2 ``.dem`` files with per-demo error isolation."""
    str_paths = [os.fspath(p) for p in paths]
    if not str_paths:
        return []
    flags = datasets_to_flags(datasets, with_inventory=with_inventory)
    payload = "\n".join(str_paths).encode("utf-8")
    lib = _load(lib_path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_batch_parse_ipc(
        payload,
        len(payload),
        flags,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_batch_parse_ipc")
    if owner is None:
        raise BloodhoundError("Empty batch bundle response")
    keep_owner = backend == "pyarrow" or (backend == "polars" and _get_pyarrow() is not None)
    try:
        mv = owner.as_memoryview()
        unpacked = _unpack_batch_entries(mv)
        if len(unpacked) != len(str_paths):
            raise BloodhoundError(
                f"Batch result count mismatch: expected {len(str_paths)}, got {len(unpacked)}"
            )
        results: list[BatchItem] = []
        for path_s, (ok, off, length) in zip(str_paths, unpacked):
            if ok:
                sub_mv = mv[off : off + length]
                entries = _unpack_ipc_entries(sub_mv)
                tables = _convert_ipc_entries(sub_mv, entries, owner, off, backend)
                results.append(BatchItem(path=path_s, ok=True, tables=tables))
            else:
                err_msg = mv[off : off + length].tobytes().decode("utf-8", "replace")
                results.append(BatchItem(path=path_s, ok=False, error=err_msg))
        return results
    finally:
        if not keep_owner:
            owner.close()


def nav_info(
    nav_path: str | os.PathLike[str],
    *,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return summary metadata for a CS2 ``.nav`` file."""
    lib = _load(lib_path)
    pbytes = _encode_path(nav_path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_nav_info_json(pbytes, len(pbytes), ctypes.byref(out_len), ctypes.byref(out_status))
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_nav_info_json")
    return json.loads(raw.decode("utf-8"))


def nav_find_areas(
    nav_path: str | os.PathLike[str],
    points: Sequence[tuple[float, float, float]],
    *,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[int | None]:
    """Map 3D points ``(x, y, z)`` to nav area IDs (or ``None`` if outside the mesh)."""
    lib = _load(lib_path)
    pbytes = _encode_path(nav_path)
    flat = (ctypes.c_float * (len(points) * 3))()
    for i, (x, y, z) in enumerate(points):
        flat[i * 3] = x
        flat[i * 3 + 1] = y
        flat[i * 3 + 2] = z
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_nav_find_areas(
        pbytes, len(pbytes), flat, len(points) * 3, ctypes.byref(out_len), ctypes.byref(out_status)
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_nav_find_areas")
    ids = struct.unpack(f"<{len(raw) // 4}I", raw)
    return [None if v == 0xFFFFFFFF else v for v in ids]


def nav_find_path(
    nav_path: str | os.PathLike[str],
    start_area: int,
    end_area: int,
    *,
    weight: str = "distance",
    lib_path: str | os.PathLike[str] | None = None,
) -> list[int]:
    """Compute a path of nav area IDs between ``start_area`` and ``end_area``."""
    mode = _WEIGHT_MODES.get(weight.lower())
    if mode is None:
        raise ValueError(f"Unknown weight {weight!r}. Expected one of: {list(_WEIGHT_MODES)}")
    lib = _load(lib_path)
    pbytes = _encode_path(nav_path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_nav_find_path(
        pbytes, len(pbytes), int(start_area), int(end_area), mode, ctypes.byref(out_len), ctypes.byref(out_status)
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_nav_find_path")
    return list(struct.unpack(f"<{len(raw) // 4}I", raw)) if raw else []


def mesh_occluded(
    mesh_path: str | os.PathLike[str],
    segments: Sequence[tuple[tuple[float, float, float], tuple[float, float, float]]],
    *,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[bool]:
    """Test line-of-sight occlusion for a batch of ``((ax, ay, az), (bx, by, bz))`` rays."""
    lib = _load(lib_path)
    pbytes = _encode_path(mesh_path)
    flat = (ctypes.c_float * (len(segments) * 6))()
    for i, ((ax, ay, az), (bx, by, bz)) in enumerate(segments):
        off = i * 6
        flat[off] = ax
        flat[off + 1] = ay
        flat[off + 2] = az
        flat[off + 3] = bx
        flat[off + 4] = by
        flat[off + 5] = bz
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_mesh_occluded_batch(
        pbytes, len(pbytes), flat, len(segments) * 6, ctypes.byref(out_len), ctypes.byref(out_status)
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_mesh_occluded_batch")
    return [b != 0 for b in raw]


def map_control(
    nav_path: str | os.PathLike[str],
    mesh_path: str | os.PathLike[str] | None = None,
    *,
    mode: str = "raycast",
    observers: Sequence[Mapping[str, Any]] = (),
    occluders: Sequence[Mapping[str, Any]] = (),
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compute exact ``raycast``, ``vision``, or ``reachability`` map control."""
    mode_id = _CONTROL_MODES.get(mode.lower())
    if mode_id is None:
        raise ValueError(f"Unknown mode {mode!r}. Expected one of: {list(_CONTROL_MODES)}")
    if mode_id != 2 and mesh_path is None:
        raise ValueError(f"mode={mode!r} requires mesh_path")
    lib = _load(lib_path)
    nav_b = _encode_path(nav_path)
    mesh_b = _encode_path(mesh_path) if mesh_path is not None else b""
    obs_b = json.dumps(list(observers)).encode("utf-8")
    occ_b = json.dumps(list(occluders)).encode("utf-8")
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_map_control_json(
        nav_b, len(nav_b),
        mesh_b, len(mesh_b),
        mode_id,
        obs_b, len(obs_b),
        occ_b, len(occ_b),
        ctypes.byref(out_len), ctypes.byref(out_status),
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_map_control_json")
    return json.loads(raw.decode("utf-8"))
