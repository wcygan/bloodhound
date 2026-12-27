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

# Dataset flag bits matching cabi/lib.blood (ABI v2) and lib/datasets.blood.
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
DS_SHOT_CONTEXT = 1 << 16
DS_SUBTICK = 1 << 17
DS_GRENADE_THROWS = 1 << 18
DS_ROUND_TRIGGERS = 1 << 19
DS_DYNAMIC_OCCLUDERS = 1 << 20
DS_SMOKE_VOXELS = 1 << 21
DS_GRENADE_PHYSICS = 1 << 22
DS_INFERNO_DETAIL = 1 << 23
DS_VOICE = 1 << 24
DS_BULLET_EVENTS = 1 << 25
DS_CUSTOM_PROPS = 1 << 26
DS_MECHANICS = 1 << 28
DS_ENGAGEMENTS = 1 << 29
DS_SPATIAL_EVAL = 1 << 30
DS_PLAYER_STATS = 1 << 31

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

EXTENDED_DATASETS: tuple[str, ...] = (
    "shot_contexts",
    "grenade_throws",
    "round_triggers",
    "mechanics",
    "dynamic_occluders",
    "smoke_voxels",
    "grenade_physics",
    "inferno_details",
    "voice_packets",
    "fire_bullets",
    "bullet_hits",
    "player_pings",
    "player_radios",
    "custom_props",
)

CORE_DATASET_FLAGS: dict[str, int] = {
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

DATASET_FLAGS: dict[str, int] = {
    **CORE_DATASET_FLAGS,
    "shot_contexts": DS_SHOT_CONTEXT | DS_SUBTICK,
    "subtick": DS_SUBTICK,
    "grenade_throws": DS_GRENADE_THROWS,
    "round_triggers": DS_ROUND_TRIGGERS,
    "mechanics": DS_MECHANICS | DS_SUBTICK,
    "dynamic_occluders": DS_DYNAMIC_OCCLUDERS,
    "smoke_voxels": DS_SMOKE_VOXELS,
    "grenade_physics": DS_GRENADE_PHYSICS,
    "inferno_details": DS_INFERNO_DETAIL,
    "voice_packets": DS_VOICE,
    "voice": DS_VOICE,
    "fire_bullets": DS_BULLET_EVENTS,
    "bullet_hits": DS_BULLET_EVENTS,
    "player_pings": DS_BULLET_EVENTS,
    "player_radios": DS_BULLET_EVENTS,
    "bullet_events": DS_BULLET_EVENTS,
    "custom_props": DS_CUSTOM_PROPS,
}

DS_ALL = sum(CORE_DATASET_FLAGS.values())
DS_PRESET_AWPY = DS_ALL
DS_PRESET_MECHANICS = DS_ALL | DS_SHOT_CONTEXT | DS_SUBTICK | DS_GRENADE_THROWS
DS_PRESET_TACTICAL = DS_PRESET_MECHANICS | DS_ROUND_TRIGGERS

PRESET_FLAGS: dict[str, int] = {
    "awpy": DS_PRESET_AWPY,
    "mechanics": DS_PRESET_MECHANICS,
    "tactical": DS_PRESET_TACTICAL,
}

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

_ARROW_STREAM_CAPSULE_NAME = b"arrow_array_stream"
_PYCAPSULE_DESTRUCTOR = ctypes.CFUNCTYPE(None, ctypes.c_void_p)
_PyCapsule_New = ctypes.pythonapi.PyCapsule_New
_PyCapsule_New.argtypes = [ctypes.c_void_p, ctypes.c_char_p, _PYCAPSULE_DESTRUCTOR]
_PyCapsule_New.restype = ctypes.py_object
_PyCapsule_GetPointer = ctypes.pythonapi.PyCapsule_GetPointer
_PyCapsule_GetPointer.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
_PyCapsule_GetPointer.restype = ctypes.c_void_p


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
        c_u32_p = ctypes.POINTER(ctypes.c_uint32)
        c_u64_p = ctypes.POINTER(c_u64)
        c_i32_p = ctypes.POINTER(c_i32)

        lib.bh_abi_version.argtypes = []
        lib.bh_abi_version.restype = c_u32

        lib.bh_free_buffer.argtypes = [u8_p, c_size]
        lib.bh_free_buffer.restype = None

        lib.bh_last_error.argtypes = [u8_p, c_size]
        lib.bh_last_error.restype = c_u64

        lib.bh_parse_info_json.argtypes = [ctypes.c_char_p, c_size, c_u8, c_u64_p, c_i32_p]
        lib.bh_parse_info_json.restype = u8_p

        lib.bh_parse_match_ipc.argtypes = [ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, c_u64_p, c_i32_p]
        lib.bh_parse_match_ipc.restype = u8_p

        lib.bh_parse_match_ipc_bytes.argtypes = [ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, c_u64_p, c_i32_p]
        lib.bh_parse_match_ipc_bytes.restype = u8_p

        lib.bh_batch_parse_ipc.argtypes = [ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, c_u64_p, c_i32_p]
        lib.bh_batch_parse_ipc.restype = u8_p

        lib.bh_batch_parse_ipc_cached.argtypes = [
            c_u64, ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_batch_parse_ipc_cached.restype = u8_p

        lib.bh_read_events_json.argtypes = [ctypes.c_char_p, c_size, ctypes.c_char_p, c_size, c_u64_p, c_i32_p]
        lib.bh_read_events_json.restype = u8_p

        lib.bh_extract_clips_json.argtypes = [
            ctypes.c_char_p, c_size, ctypes.c_char_p, c_size, c_i32, c_u64_p, c_i32_p
        ]
        lib.bh_extract_clips_json.restype = u8_p

        # Arrow C Data Interface stream bridge
        lib.bh_arrow_dataset_stream.argtypes = [
            ctypes.c_char_p, c_size, ctypes.c_char_p, c_size, c_i32, c_u32, c_u8, c_i32_p
        ]
        lib.bh_arrow_dataset_stream.restype = c_u64

        lib.bh_arrow_dataset_stream_bytes.argtypes = [
            ctypes.c_char_p, c_size, ctypes.c_char_p, c_size, c_i32, c_u32, c_u8, c_i32_p
        ]
        lib.bh_arrow_dataset_stream_bytes.restype = c_u64

        lib.bh_cache_view_arrow_stream.argtypes = [c_u64, ctypes.c_char_p, c_size, c_u8, c_i32_p]
        lib.bh_cache_view_arrow_stream.restype = c_u64

        lib.bh_arrow_stream_free.argtypes = [c_u64]
        lib.bh_arrow_stream_free.restype = c_u8

        # Path-based spatial helpers
        lib.bh_nav_info_json.argtypes = [ctypes.c_char_p, c_size, c_u64_p, c_i32_p]
        lib.bh_nav_info_json.restype = u8_p

        lib.bh_nav_find_areas.argtypes = [ctypes.c_char_p, c_size, c_f32_p, c_size, c_u64_p, c_i32_p]
        lib.bh_nav_find_areas.restype = u8_p

        lib.bh_nav_find_path.argtypes = [ctypes.c_char_p, c_size, c_u32, c_u32, c_u32, c_u64_p, c_i32_p]
        lib.bh_nav_find_path.restype = u8_p

        lib.bh_mesh_occluded_batch.argtypes = [ctypes.c_char_p, c_size, c_f32_p, c_size, c_u64_p, c_i32_p]
        lib.bh_mesh_occluded_batch.restype = u8_p

        lib.bh_map_control_json.argtypes = [
            ctypes.c_char_p, c_size,
            ctypes.c_char_p, c_size,
            c_u32,
            ctypes.c_char_p, c_size,
            ctypes.c_char_p, c_size,
            c_u64_p, c_i32_p,
        ]
        lib.bh_map_control_json.restype = u8_p

        # Opaque persistent handles: Nav, VisibilityMesh, MapControlPvs, NavAlt, AllPairsDist
        lib.bh_nav_open.argtypes = [ctypes.c_char_p, c_size]
        lib.bh_nav_open.restype = c_u64
        lib.bh_nav_open_cache.argtypes = [ctypes.c_char_p, c_size]
        lib.bh_nav_open_cache.restype = c_u64
        lib.bh_nav_save_cache.argtypes = [c_u64, ctypes.c_char_p, c_size]
        lib.bh_nav_save_cache.restype = c_u8
        lib.bh_nav_free.argtypes = [c_u64]
        lib.bh_nav_free.restype = c_u8
        lib.bh_nav_handle_info_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_nav_handle_info_json.restype = u8_p
        lib.bh_nav_handle_find_areas.argtypes = [c_u64, c_f32_p, c_size, c_u64_p, c_i32_p]
        lib.bh_nav_handle_find_areas.restype = u8_p
        lib.bh_nav_handle_find_path.argtypes = [c_u64, c_u32, c_u32, c_u32, c_u64_p, c_i32_p]
        lib.bh_nav_handle_find_path.restype = u8_p
        lib.bh_nav_handle_find_path_alt.argtypes = [c_u64, c_u64, c_u32, c_u32, c_u32, c_u64_p, c_i32_p]
        lib.bh_nav_handle_find_path_alt.restype = u8_p

        lib.bh_mesh_open.argtypes = [ctypes.c_char_p, c_size]
        lib.bh_mesh_open.restype = c_u64
        lib.bh_mesh_open_cache.argtypes = [ctypes.c_char_p, c_size]
        lib.bh_mesh_open_cache.restype = c_u64
        lib.bh_mesh_save_cache.argtypes = [c_u64, ctypes.c_char_p, c_size]
        lib.bh_mesh_save_cache.restype = c_u8
        lib.bh_mesh_free.argtypes = [c_u64]
        lib.bh_mesh_free.restype = c_u8
        lib.bh_mesh_handle_info_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_mesh_handle_info_json.restype = u8_p
        lib.bh_mesh_handle_occluded_batch.argtypes = [c_u64, c_f32_p, c_size, c_u64_p, c_i32_p]
        lib.bh_mesh_handle_occluded_batch.restype = u8_p

        lib.bh_pvs_open_cache.argtypes = [ctypes.c_char_p, c_size]
        lib.bh_pvs_open_cache.restype = c_u64
        lib.bh_pvs_build.argtypes = [c_u64, c_u64]
        lib.bh_pvs_build.restype = c_u64
        lib.bh_pvs_save_cache.argtypes = [c_u64, ctypes.c_char_p, c_size]
        lib.bh_pvs_save_cache.restype = c_u8
        lib.bh_pvs_free.argtypes = [c_u64]
        lib.bh_pvs_free.restype = c_u8
        lib.bh_pvs_handle_info_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_pvs_handle_info_json.restype = u8_p

        lib.bh_alt_build.argtypes = [c_u64]
        lib.bh_alt_build.restype = c_u64
        lib.bh_alt_free.argtypes = [c_u64]
        lib.bh_alt_free.restype = c_u8
        lib.bh_alt_handle_info_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_alt_handle_info_json.restype = u8_p

        lib.bh_all_pairs_build.argtypes = [c_u64]
        lib.bh_all_pairs_build.restype = c_u64
        lib.bh_all_pairs_free.argtypes = [c_u64]
        lib.bh_all_pairs_free.restype = c_u8
        lib.bh_all_pairs_handle_info_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_all_pairs_handle_info_json.restype = u8_p
        lib.bh_all_pairs_distances.argtypes = [c_u64, c_u64, c_u32_p, c_size, c_u64_p, c_i32_p]
        lib.bh_all_pairs_distances.restype = u8_p

        lib.bh_map_control_handle_json.argtypes = [
            c_u64, c_u64, c_u64, c_u64, c_u32,
            ctypes.c_char_p, c_size,
            ctypes.c_char_p, c_size,
            c_u64_p, c_i32_p,
        ]
        lib.bh_map_control_handle_json.restype = u8_p

        lib.bh_engagements_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_u64, c_u64, c_u64, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_engagements_ipc.restype = u8_p

        lib.bh_spatial_eval_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_u64, c_u64, c_u64, c_u64, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_spatial_eval_ipc.restype = u8_p

        # Tier 2-4 analytics & geometry entrypoints
        c_f32 = ctypes.c_float

        lib.bh_round_state_timeline_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_round_state_timeline_ipc.restype = u8_p

        lib.bh_credit_graph_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_u64, c_u64, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_credit_graph_ipc.restype = u8_p

        lib.bh_round_buy_states_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_round_buy_states_ipc.restype = u8_p

        lib.bh_shot_outcome_ledger_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_shot_outcome_ledger_ipc.restype = u8_p

        lib.bh_spotted_intervals_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_u64, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_spotted_intervals_ipc.restype = u8_p

        lib.bh_utility_effect_ledger_ipc.argtypes = [
            ctypes.c_char_p, c_size, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_utility_effect_ledger_ipc.restype = u8_p

        lib.bh_map_space_info_json.argtypes = [
            ctypes.c_char_p, c_size, c_u8,
            c_f32, c_f32, c_f32,
            c_f32, c_f32, c_f32,
            c_f32, c_i32,
            c_u64_p, c_i32_p,
        ]
        lib.bh_map_space_info_json.restype = u8_p

        lib.bh_director_plan_json.argtypes = [
            ctypes.c_char_p, c_size, c_i32, c_i32, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_director_plan_json.restype = u8_p

        lib.bh_raycast_field.argtypes = [
            c_u64,
            c_f32, c_f32, c_f32,
            c_f32, c_f32,
            c_u32, c_u32,
            c_f32, c_f32, c_f32,
            c_u64_p, c_i32_p,
        ]
        lib.bh_raycast_field.restype = u8_p

        # SchemaCache & CacheView handles
        lib.bh_schema_cache_new.argtypes = []
        lib.bh_schema_cache_new.restype = c_u64
        lib.bh_schema_cache_free.argtypes = [c_u64]
        lib.bh_schema_cache_free.restype = c_u8
        lib.bh_schema_cache_len.argtypes = [c_u64]
        lib.bh_schema_cache_len.restype = c_u64
        lib.bh_schema_cache_clear.argtypes = [c_u64]
        lib.bh_schema_cache_clear.restype = c_u8

        lib.bh_cache_view_open.argtypes = [ctypes.c_char_p, c_size]
        lib.bh_cache_view_open.restype = c_u64
        lib.bh_cache_view_free.argtypes = [c_u64]
        lib.bh_cache_view_free.restype = c_u8
        lib.bh_cache_view_info_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_cache_view_info_json.restype = u8_p
        lib.bh_cache_view_snapshot_json.argtypes = [c_u64, c_u64, c_u64_p, c_i32_p]
        lib.bh_cache_view_snapshot_json.restype = u8_p
        lib.bh_cache_view_sum_positions_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_cache_view_sum_positions_json.restype = u8_p
        lib.bh_cache_view_decode_ipc.argtypes = [c_u64, c_u32, c_u32, c_u64_p, c_i32_p]
        lib.bh_cache_view_decode_ipc.restype = u8_p

        # Zero-alloc PII-free profiling & Chrome Trace exports
        lib.bh_parse_profile_json.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_parse_profile_json.restype = u8_p
        lib.bh_parse_profile_bytes_json.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_parse_profile_bytes_json.restype = u8_p
        lib.bh_parse_trace_json.argtypes = [
            ctypes.c_char_p, c_size, c_u32, c_i32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_parse_trace_json.restype = u8_p
        lib.bh_schema_cache_profile_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_schema_cache_profile_json.restype = u8_p
        lib.bh_cache_view_profile_json.argtypes = [c_u64, c_u64_p, c_i32_p]
        lib.bh_cache_view_profile_json.restype = u8_p
        lib.bh_mesh_handle_occluded_profile_json.argtypes = [c_u64, c_f32_p, c_size, c_u64_p, c_i32_p]
        lib.bh_mesh_handle_occluded_profile_json.restype = u8_p
        lib.bh_nav_handle_path_profile_json.argtypes = [
            c_u64, c_u64, c_u32, c_u32, c_u32, c_u64_p, c_i32_p
        ]
        lib.bh_nav_handle_path_profile_json.restype = u8_p

        # Keep the PyCapsule destructor callback alive for the lifetime of this _NativeLib.
        # Uses c_void_p (raw PyObject*) so ctypes does not INCREF/DECREF a dying capsule.
        def _destroy_arrow_stream_capsule(capsule_ptr: int) -> None:
            if not capsule_ptr:
                return
            ptr = _PyCapsule_GetPointer(capsule_ptr, _ARROW_STREAM_CAPSULE_NAME)
            if ptr:
                lib.bh_arrow_stream_free(int(ptr))

        self._arrow_stream_capsule_dtor = _PYCAPSULE_DESTRUCTOR(_destroy_arrow_stream_capsule)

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

    def raise_last_error(self, ctx: str, status: int | None = None) -> None:
        err = self.last_error()
        if err:
            raise BloodhoundError(f"{ctx} failed: {err}")
        if status is not None:
            raise BloodhoundError(f"{ctx} failed (status={status})")
        raise BloodhoundError(f"{ctx} failed")

    def take_buffer(self, ptr: int | None, out_len: int, status: int, ctx: str) -> bytes:
        if not ptr or status != 0:
            if ptr:
                self._lib.bh_free_buffer(ptr, out_len)
            self.raise_last_error(ctx, status)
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
            self.raise_last_error(ctx, status)
        if out_len == 0:
            self._lib.bh_free_buffer(ptr, 0)
            return None
        return _NativeBufferOwner(self, ptr, out_len)

    def make_arrow_stream_capsule(self, ptr: int) -> Any:
        return _PyCapsule_New(
            ctypes.c_void_p(ptr),
            _ARROW_STREAM_CAPSULE_NAME,
            self._arrow_stream_capsule_dtor,
        )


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
    preset: str | None = None,
    with_inventory: bool = False,
) -> int:
    """Convert dataset names (or a preset / ``"all"`` / ``None``) into the C ABI bitmask."""
    if preset is not None and datasets is not None:
        raise ValueError("Pass either datasets or preset, not both")
    if preset is not None:
        key = preset.strip().lower()
        if key not in PRESET_FLAGS:
            valid = ", ".join(PRESET_FLAGS)
            raise ValueError(f"Unknown preset {preset!r}. Valid presets: {valid}")
        flags = PRESET_FLAGS[key]
    elif datasets is None or datasets == "all":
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
            valid = ", ".join((*ALL_DATASETS, *EXTENDED_DATASETS))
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


def _decode_owned_ipc_single(owner: _NativeBufferOwner | None, backend: Backend) -> Any:
    if owner is None:
        raise BloodhoundError("Empty Arrow IPC buffer")
    keep_owner = backend == "pyarrow" or (backend == "polars" and _get_pyarrow() is not None)
    try:
        if backend == "ipc":
            return owner.as_memoryview().tobytes()
        if backend == "pyarrow":
            pa, pa_ipc = _require_pyarrow()
            return pa_ipc.open_file(pa.foreign_buffer(owner.address, owner.length, base=owner)).read_all()
        if backend == "polars":
            pl = _require_polars()
            pa_pair = _get_pyarrow()
            if pa_pair is not None:
                pa, pa_ipc = pa_pair
                return pl.from_arrow(
                    pa_ipc.open_file(pa.foreign_buffer(owner.address, owner.length, base=owner)).read_all()
                )
            return pl.read_ipc(owner.as_memoryview().tobytes())
        raise ValueError(f"Unknown backend {backend!r}. Expected 'polars', 'pyarrow', or 'ipc'.")
    finally:
        if not keep_owner:
            owner.close()


# ── Arrow C Data Interface wrapper ───────────────────────────────────────


class ArrowStream:
    """Zero-copy Arrow C Data Interface stream (`__arrow_c_stream__`) from libbloodhound."""

    __slots__ = ("_lib", "_ptr")

    def __init__(self, native_lib: _NativeLib, ptr: int) -> None:
        self._lib = native_lib
        self._ptr = int(ptr)

    @property
    def closed(self) -> bool:
        return self._ptr == 0

    def __enter__(self) -> ArrowStream:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        ptr = self._ptr
        if ptr:
            self._ptr = 0
            self._lib._lib.bh_arrow_stream_free(ptr)

    def __del__(self) -> None:
        self.close()

    def __arrow_c_stream__(self, requested_schema: Any = None) -> Any:
        if requested_schema is not None:
            raise NotImplementedError("Bloodhound ArrowStream does not support requested_schema casting")
        ptr = self._ptr
        if ptr == 0:
            raise ValueError("ArrowStream has already been consumed or closed")
        # Transfer ownership of `ptr` to the PyCapsule destructor.
        self._ptr = 0
        return self._lib.make_arrow_stream_capsule(ptr)

    def to_pyarrow(self) -> Any:
        pa, _ = _require_pyarrow()
        return pa.table(self)

    def to_polars(self) -> Any:
        pl = _require_polars()
        return pl.DataFrame(self)


# ── Opaque persistent handles ────────────────────────────────────────────


class _BaseHandle:
    """Base lifecycle manager for opaque uint64 handles in libbloodhound."""

    __slots__ = ("_lib", "_handle")
    _FREE_FN: str = ""
    _KIND: str = "handle"

    def __init__(self, native_lib: _NativeLib, handle: int) -> None:
        if not handle:
            raise BloodhoundError(f"Invalid null {self._KIND} handle")
        self._lib = native_lib
        self._handle = int(handle)

    @property
    def closed(self) -> bool:
        return self._handle == 0

    def _require_handle(self) -> int:
        h = self._handle
        if h == 0:
            raise BloodhoundError(f"{self._KIND} handle is closed")
        return h

    def __enter__(self) -> Any:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        h = self._handle
        if h:
            self._handle = 0
            getattr(self._lib._lib, self._FREE_FN)(h)

    def __del__(self) -> None:
        self.close()


class NavAlt(_BaseHandle):
    """Persistent ALT landmark heuristics handle for accelerated A* pathfinding."""

    _FREE_FN = "bh_alt_free"
    _KIND = "NavAlt"

    @classmethod
    def build(cls, nav: Nav) -> NavAlt:
        nav_h = nav._require_handle()
        h = int(nav._lib._lib.bh_alt_build(nav_h))
        if not h:
            nav._lib.raise_last_error("bh_alt_build")
        return cls(nav._lib, h)

    def info(self) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_alt_handle_info_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_alt_handle_info_json")
        return json.loads(raw.decode("utf-8"))

    def find_path(
        self,
        nav: Nav,
        start_area: int,
        end_area: int,
        *,
        weight: str = "distance",
    ) -> list[int]:
        return nav.find_path(start_area, end_area, weight=weight, alt=self)


class AllPairsDist(_BaseHandle):
    """Persistent all-pairs shortest-path distance matrix handle."""

    _FREE_FN = "bh_all_pairs_free"
    _KIND = "AllPairsDist"

    @classmethod
    def build(cls, nav: Nav) -> AllPairsDist:
        nav_h = nav._require_handle()
        h = int(nav._lib._lib.bh_all_pairs_build(nav_h))
        if not h:
            nav._lib.raise_last_error("bh_all_pairs_build")
        return cls(nav._lib, h)

    def info(self) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_all_pairs_handle_info_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_all_pairs_handle_info_json")
        return json.loads(raw.decode("utf-8"))

    def distances(self, nav: Nav, pairs: Sequence[tuple[int, int]]) -> list[float]:
        h = self._require_handle()
        nav_h = nav._require_handle()
        flat = (ctypes.c_uint32 * (len(pairs) * 2))()
        for i, (src, dst) in enumerate(pairs):
            flat[i * 2] = int(src)
            flat[i * 2 + 1] = int(dst)
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_all_pairs_distances(
            h, nav_h, flat, len(pairs) * 2, ctypes.byref(out_len), ctypes.byref(out_status)
        )
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_all_pairs_distances")
        return list(struct.unpack(f"<{len(raw) // 8}d", raw)) if raw else []

    def distance(self, nav: Nav, start_area: int, end_area: int) -> float:
        return self.distances(nav, [(start_area, end_area)])[0]


class Nav(_BaseHandle):
    """Persistent loaded CS2 navigation mesh handle (supports `.nav` and `.blnav`)."""

    _FREE_FN = "bh_nav_free"
    _KIND = "Nav"

    @classmethod
    def open(
        cls,
        path: str | os.PathLike[str],
        *,
        cache: bool = False,
        lib_path: str | os.PathLike[str] | None = None,
    ) -> Nav:
        lib = _load(lib_path)
        pbytes = _encode_path(path)
        fn = lib._lib.bh_nav_open_cache if cache else lib._lib.bh_nav_open
        h = int(fn(pbytes, len(pbytes)))
        if not h:
            lib.raise_last_error("bh_nav_open_cache" if cache else "bh_nav_open")
        return cls(lib, h)

    def info(self) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_nav_handle_info_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_nav_handle_info_json")
        return json.loads(raw.decode("utf-8"))

    def save_cache(self, path: str | os.PathLike[str]) -> None:
        h = self._require_handle()
        pbytes = _encode_path(path)
        ok = int(self._lib._lib.bh_nav_save_cache(h, pbytes, len(pbytes)))
        if not ok:
            self._lib.raise_last_error("bh_nav_save_cache")

    def find_areas(self, points: Sequence[tuple[float, float, float]]) -> list[int | None]:
        h = self._require_handle()
        flat = (ctypes.c_float * (len(points) * 3))()
        for i, (x, y, z) in enumerate(points):
            flat[i * 3] = x
            flat[i * 3 + 1] = y
            flat[i * 3 + 2] = z
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_nav_handle_find_areas(
            h, flat, len(points) * 3, ctypes.byref(out_len), ctypes.byref(out_status)
        )
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_nav_handle_find_areas")
        ids = struct.unpack(f"<{len(raw) // 4}I", raw) if raw else ()
        return [None if v == 0xFFFFFFFF else v for v in ids]

    def find_path(
        self,
        start_area: int,
        end_area: int,
        *,
        weight: str = "distance",
        alt: NavAlt | None = None,
    ) -> list[int]:
        h = self._require_handle()
        mode = _WEIGHT_MODES.get(weight.lower())
        if mode is None:
            raise ValueError(f"Unknown weight {weight!r}. Expected one of: {list(_WEIGHT_MODES)}")
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        if alt is not None:
            alt_h = alt._require_handle()
            ptr = self._lib._lib.bh_nav_handle_find_path_alt(
                h, alt_h, int(start_area), int(end_area), mode, ctypes.byref(out_len), ctypes.byref(out_status)
            )
            ctx = "bh_nav_handle_find_path_alt"
        else:
            ptr = self._lib._lib.bh_nav_handle_find_path(
                h, int(start_area), int(end_area), mode, ctypes.byref(out_len), ctypes.byref(out_status)
            )
            ctx = "bh_nav_handle_find_path"
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, ctx)
        return list(struct.unpack(f"<{len(raw) // 4}I", raw)) if raw else []

    def build_alt(self) -> NavAlt:
        return NavAlt.build(self)

    def build_all_pairs(self) -> AllPairsDist:
        return AllPairsDist.build(self)

    def find_path_profile(
        self,
        start_area: int,
        end_area: int,
        *,
        weight: str = "distance",
        alt: NavAlt | None = None,
    ) -> dict[str, Any]:
        """Run profiled pathfinding (Dijkstra or ALT) and return SpatialProfile counters."""
        h = self._require_handle()
        mode = _WEIGHT_MODES.get(weight.lower())
        if mode is None:
            raise ValueError(f"Unknown weight {weight!r}. Expected one of: {list(_WEIGHT_MODES)}")
        alt_h = alt._require_handle() if alt is not None else 0
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_nav_handle_path_profile_json(
            h, alt_h, int(start_area), int(end_area), mode, ctypes.byref(out_len), ctypes.byref(out_status)
        )
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_nav_handle_path_profile_json")
        return json.loads(raw.decode("utf-8"))


class VisibilityMesh(_BaseHandle):
    """Persistent loaded CS2 visibility BVH4 handle (supports `.mesh` and `.blmesh`)."""

    _FREE_FN = "bh_mesh_free"
    _KIND = "VisibilityMesh"

    @classmethod
    def open(
        cls,
        path: str | os.PathLike[str],
        *,
        cache: bool = False,
        lib_path: str | os.PathLike[str] | None = None,
    ) -> VisibilityMesh:
        lib = _load(lib_path)
        pbytes = _encode_path(path)
        fn = lib._lib.bh_mesh_open_cache if cache else lib._lib.bh_mesh_open
        h = int(fn(pbytes, len(pbytes)))
        if not h:
            lib.raise_last_error("bh_mesh_open_cache" if cache else "bh_mesh_open")
        return cls(lib, h)

    def info(self) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_mesh_handle_info_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_mesh_handle_info_json")
        return json.loads(raw.decode("utf-8"))

    def save_cache(self, path: str | os.PathLike[str]) -> None:
        h = self._require_handle()
        pbytes = _encode_path(path)
        ok = int(self._lib._lib.bh_mesh_save_cache(h, pbytes, len(pbytes)))
        if not ok:
            self._lib.raise_last_error("bh_mesh_save_cache")

    def occluded(
        self,
        segments: Sequence[tuple[tuple[float, float, float], tuple[float, float, float]]],
    ) -> list[bool]:
        h = self._require_handle()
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
        ptr = self._lib._lib.bh_mesh_handle_occluded_batch(
            h, flat, len(segments) * 6, ctypes.byref(out_len), ctypes.byref(out_status)
        )
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_mesh_handle_occluded_batch")
        return [b != 0 for b in raw]

    def occluded_profile(
        self,
        segments: Sequence[tuple[tuple[float, float, float], tuple[float, float, float]]],
    ) -> dict[str, Any]:
        """Run profiled ray occlusion and return SpatialProfile counters."""
        h = self._require_handle()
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
        ptr = self._lib._lib.bh_mesh_handle_occluded_profile_json(
            h, flat, len(segments) * 6, ctypes.byref(out_len), ctypes.byref(out_status)
        )
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_mesh_handle_occluded_profile_json")
        return json.loads(raw.decode("utf-8"))

    def raycast_field(
        self,
        eye: tuple[float, float, float],
        yaw: float,
        pitch: float,
        *,
        n_az: int = 16,
        n_el: int = 8,
        fov_h: float = 90.0,
        fov_v: float = 60.0,
        max_dist: float = 4096.0,
        raw: bool = False,
    ) -> list[float] | bytes:
        """Cast an egocentric BVH4 lidar grid; returns row-major float depths (or raw f32 bytes)."""
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_raycast_field(
            h,
            float(eye[0]),
            float(eye[1]),
            float(eye[2]),
            float(yaw),
            float(pitch),
            int(n_az),
            int(n_el),
            float(fov_h),
            float(fov_v),
            float(max_dist),
            ctypes.byref(out_len),
            ctypes.byref(out_status),
        )
        buf = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_raycast_field")
        if raw:
            return buf
        return list(struct.unpack(f"<{len(buf) // 4}f", buf)) if buf else []


class MapControlPvs(_BaseHandle):
    """Persistent exact volumetric Potentially Visible Set handle (supports `.blpvs`)."""

    _FREE_FN = "bh_pvs_free"
    _KIND = "MapControlPvs"

    @classmethod
    def open_cache(
        cls,
        path: str | os.PathLike[str],
        *,
        lib_path: str | os.PathLike[str] | None = None,
    ) -> MapControlPvs:
        lib = _load(lib_path)
        pbytes = _encode_path(path)
        h = int(lib._lib.bh_pvs_open_cache(pbytes, len(pbytes)))
        if not h:
            lib.raise_last_error("bh_pvs_open_cache")
        return cls(lib, h)

    @classmethod
    def build(cls, nav: Nav, mesh: VisibilityMesh) -> MapControlPvs:
        nav_h = nav._require_handle()
        mesh_h = mesh._require_handle()
        h = int(nav._lib._lib.bh_pvs_build(nav_h, mesh_h))
        if not h:
            nav._lib.raise_last_error("bh_pvs_build")
        return cls(nav._lib, h)

    def info(self) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_pvs_handle_info_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_pvs_handle_info_json")
        return json.loads(raw.decode("utf-8"))

    def save_cache(self, path: str | os.PathLike[str]) -> None:
        h = self._require_handle()
        pbytes = _encode_path(path)
        ok = int(self._lib._lib.bh_pvs_save_cache(h, pbytes, len(pbytes)))
        if not ok:
            self._lib.raise_last_error("bh_pvs_save_cache")


class SchemaCache(_BaseHandle):
    """Persistent cross-demo Source 2 schema cache handle for multi-demo batch parsing."""

    _FREE_FN = "bh_schema_cache_free"
    _KIND = "SchemaCache"

    def __init__(
        self,
        *,
        lib_path: str | os.PathLike[str] | None = None,
        _native_lib: _NativeLib | None = None,
        _handle: int | None = None,
    ) -> None:
        if _native_lib is not None and _handle is not None:
            super().__init__(_native_lib, _handle)
            return
        lib = _load(lib_path)
        h = int(lib._lib.bh_schema_cache_new())
        if not h:
            lib.raise_last_error("bh_schema_cache_new")
        super().__init__(lib, h)

    @classmethod
    def new(cls, *, lib_path: str | os.PathLike[str] | None = None) -> SchemaCache:
        return cls(lib_path=lib_path)

    def __len__(self) -> int:
        h = self._require_handle()
        return int(self._lib._lib.bh_schema_cache_len(h))

    def clear(self) -> None:
        h = self._require_handle()
        ok = int(self._lib._lib.bh_schema_cache_clear(h))
        if not ok:
            self._lib.raise_last_error("bh_schema_cache_clear")

    def profile(self) -> dict[str, Any]:
        """Return compact PII-free CacheProfile counters for this SchemaCache."""
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_schema_cache_profile_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_schema_cache_profile_json")
        return json.loads(raw.decode("utf-8"))

    def parse_batch(
        self,
        paths: Sequence[str | os.PathLike[str]],
        *,
        datasets: str | Iterable[str] | None = None,
        preset: str | None = None,
        tick_step: int = 64,
        with_inventory: bool = False,
        workers: int = 0,
        backend: Backend = "pyarrow",
    ) -> list[BatchItem]:
        return parse_batch(
            paths,
            datasets=datasets,
            preset=preset,
            tick_step=tick_step,
            with_inventory=with_inventory,
            workers=workers,
            backend=backend,
            schema_cache=self,
        )


class CacheView(_BaseHandle):
    """Persistent zero-copy mmap handle for a BHND v2 `.bhc` binary cache file."""

    _FREE_FN = "bh_cache_view_free"
    _KIND = "CacheView"

    @classmethod
    def open(
        cls,
        path: str | os.PathLike[str],
        *,
        lib_path: str | os.PathLike[str] | None = None,
    ) -> CacheView:
        lib = _load(lib_path)
        pbytes = _encode_path(path)
        h = int(lib._lib.bh_cache_view_open(pbytes, len(pbytes)))
        if not h:
            lib.raise_last_error("bh_cache_view_open")
        return cls(lib, h)

    def info(self) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_cache_view_info_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_cache_view_info_json")
        return json.loads(raw.decode("utf-8"))

    def profile(self) -> dict[str, Any]:
        """Return compact PII-free CacheProfile summary for this open CacheView."""
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_cache_view_profile_json(h, ctypes.byref(out_len), ctypes.byref(out_status))
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_cache_view_profile_json")
        return json.loads(raw.decode("utf-8"))

    def snapshot_at(self, index: int) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_cache_view_snapshot_json(
            h, int(index), ctypes.byref(out_len), ctypes.byref(out_status)
        )
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_cache_view_snapshot_json")
        return json.loads(raw.decode("utf-8"))

    def sum_positions(self) -> dict[str, Any]:
        h = self._require_handle()
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_cache_view_sum_positions_json(
            h, ctypes.byref(out_len), ctypes.byref(out_status)
        )
        raw = self._lib.take_buffer(ptr, out_len.value, out_status.value, "bh_cache_view_sum_positions_json")
        return json.loads(raw.decode("utf-8"))

    def decode(
        self,
        datasets: str | Iterable[str] | None = None,
        *,
        preset: str | None = None,
        with_inventory: bool = False,
        workers: int = 0,
        backend: Backend = "pyarrow",
    ) -> dict[str, Any]:
        h = self._require_handle()
        flags = datasets_to_flags(datasets, preset=preset, with_inventory=with_inventory)
        out_len = ctypes.c_uint64(0)
        out_status = ctypes.c_int32(0)
        ptr = self._lib._lib.bh_cache_view_decode_ipc(
            h, flags, int(workers), ctypes.byref(out_len), ctypes.byref(out_status)
        )
        owner = self._lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_cache_view_decode_ipc")
        return _decode_owned_ipc_bundle(owner, backend)

    def arrow_stream(self, dataset: str, *, with_inventory: bool = False) -> ArrowStream:
        h = self._require_handle()
        name_b = dataset.encode("utf-8")
        out_status = ctypes.c_int32(0)
        ptr = int(
            self._lib._lib.bh_cache_view_arrow_stream(
                h, name_b, len(name_b), 1 if with_inventory else 0, ctypes.byref(out_status)
            )
        )
        if not ptr or out_status.value != 0:
            if ptr:
                self._lib._lib.bh_arrow_stream_free(ptr)
            self._lib.raise_last_error("bh_cache_view_arrow_stream", out_status.value)
        return ArrowStream(self._lib, ptr)


# ── Top-level functional entrypoints ─────────────────────────────────────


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
    preset: str | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
    cli_fallback: bool = False,
) -> dict[str, Any]:
    """Parse a CS2 ``.dem`` file and return datasets as Arrow/Polars/IPC tables."""
    flags = datasets_to_flags(datasets, preset=preset, with_inventory=with_inventory)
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
    preset: str | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Parse an in-memory CS2 ``.dem`` buffer and return requested datasets."""
    flags = datasets_to_flags(datasets, preset=preset, with_inventory=with_inventory)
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


def parse_profile(
    path: str | os.PathLike[str],
    *,
    datasets: str | Iterable[str] | None = None,
    preset: str | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Parse a CS2 ``.dem`` file with profiling enabled and return PII-free ParseProfile JSON."""
    flags = datasets_to_flags(datasets, preset=preset, with_inventory=with_inventory)
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_parse_profile_json(
        pbytes,
        len(pbytes),
        flags,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_parse_profile_json")
    return json.loads(raw.decode("utf-8"))


def parse_profile_bytes(
    data: bytes | bytearray | memoryview,
    *,
    datasets: str | Iterable[str] | None = None,
    preset: str | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Parse an in-memory CS2 ``.dem`` buffer with profiling enabled and return PII-free ParseProfile JSON."""
    flags = datasets_to_flags(datasets, preset=preset, with_inventory=with_inventory)
    buf = bytes(data) if not isinstance(data, bytes) else data
    lib = _load(lib_path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_parse_profile_bytes_json(
        buf,
        len(buf),
        flags,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_parse_profile_bytes_json")
    return json.loads(raw.decode("utf-8"))


def parse_trace(
    path: str | os.PathLike[str],
    *,
    datasets: str | Iterable[str] | None = None,
    preset: str | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Parse a CS2 ``.dem`` file and return a PII-free Perfetto / Chrome Trace JSON dict."""
    flags = datasets_to_flags(datasets, preset=preset, with_inventory=with_inventory)
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_parse_trace_json(
        pbytes,
        len(pbytes),
        flags,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_parse_trace_json")
    return json.loads(raw.decode("utf-8"))


def parse_batch(
    paths: Sequence[str | os.PathLike[str]],
    *,
    datasets: str | Iterable[str] | None = None,
    preset: str | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    backend: Backend = "pyarrow",
    schema_cache: SchemaCache | None = None,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[BatchItem]:
    """Parse multiple CS2 ``.dem`` files with per-demo error isolation."""
    str_paths = [os.fspath(p) for p in paths]
    if not str_paths:
        return []
    flags = datasets_to_flags(datasets, preset=preset, with_inventory=with_inventory)
    payload = "\n".join(str_paths).encode("utf-8")
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    if schema_cache is not None:
        lib = schema_cache._lib
        cache_h = schema_cache._require_handle()
        ptr = lib._lib.bh_batch_parse_ipc_cached(
            cache_h,
            payload,
            len(payload),
            flags,
            int(tick_step),
            int(workers),
            ctypes.byref(out_len),
            ctypes.byref(out_status),
        )
        ctx = "bh_batch_parse_ipc_cached"
    else:
        lib = _load(lib_path)
        ptr = lib._lib.bh_batch_parse_ipc(
            payload,
            len(payload),
            flags,
            int(tick_step),
            int(workers),
            ctypes.byref(out_len),
            ctypes.byref(out_status),
        )
        ctx = "bh_batch_parse_ipc"
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, ctx)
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


def arrow_stream(
    path: str | os.PathLike[str],
    dataset: str,
    *,
    tick_step: int = 64,
    workers: int = 0,
    with_inventory: bool = False,
    lib_path: str | os.PathLike[str] | None = None,
) -> ArrowStream:
    """Parse one dataset from a CS2 ``.dem`` file and return an Arrow C Stream (`__arrow_c_stream__`)."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    name_b = dataset.encode("utf-8")
    out_status = ctypes.c_int32(0)
    ptr = int(
        lib._lib.bh_arrow_dataset_stream(
            pbytes,
            len(pbytes),
            name_b,
            len(name_b),
            int(tick_step),
            int(workers),
            1 if with_inventory else 0,
            ctypes.byref(out_status),
        )
    )
    if not ptr or out_status.value != 0:
        if ptr:
            lib._lib.bh_arrow_stream_free(ptr)
        lib.raise_last_error("bh_arrow_dataset_stream", out_status.value)
    return ArrowStream(lib, ptr)


def arrow_stream_bytes(
    data: bytes | bytearray | memoryview,
    dataset: str,
    *,
    tick_step: int = 64,
    workers: int = 0,
    with_inventory: bool = False,
    lib_path: str | os.PathLike[str] | None = None,
) -> ArrowStream:
    """Parse one dataset from an in-memory ``.dem`` buffer and return an ``ArrowStream``."""
    lib = _load(lib_path)
    buf = bytes(data) if not isinstance(data, bytes) else data
    name_b = dataset.encode("utf-8")
    out_status = ctypes.c_int32(0)
    ptr = int(
        lib._lib.bh_arrow_dataset_stream_bytes(
            buf,
            len(buf),
            name_b,
            len(name_b),
            int(tick_step),
            int(workers),
            1 if with_inventory else 0,
            ctypes.byref(out_status),
        )
    )
    if not ptr or out_status.value != 0:
        if ptr:
            lib._lib.bh_arrow_stream_free(ptr)
        lib.raise_last_error("bh_arrow_dataset_stream_bytes", out_status.value)
    return ArrowStream(lib, ptr)


def read_events(
    path: str | os.PathLike[str],
    *,
    filter: str | Iterable[str] | None = None,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Read raw Source 2 game events from a ``.dem`` file, optionally filtered by event names."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    if filter is None:
        filter_b = b""
    elif isinstance(filter, str):
        filter_b = filter.encode("utf-8")
    else:
        filter_b = ",".join(filter).encode("utf-8")
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_read_events_json(
        pbytes, len(pbytes), filter_b, len(filter_b), ctypes.byref(out_len), ctypes.byref(out_status)
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_read_events_json")
    return json.loads(raw.decode("utf-8"))


def extract_clips(
    path: str | os.PathLike[str],
    specs: Sequence[Mapping[str, Any]],
    *,
    tick_step: int = 64,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Extract replay clip windows around trigger ticks from a ``.dem`` file."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    specs_b = json.dumps(list(specs)).encode("utf-8")
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_extract_clips_json(
        pbytes, len(pbytes), specs_b, len(specs_b), int(tick_step), ctypes.byref(out_len), ctypes.byref(out_status)
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_extract_clips_json")
    return json.loads(raw.decode("utf-8"))


def engagements(
    path: str | os.PathLike[str],
    nav: Nav,
    mesh: VisibilityMesh,
    *,
    pvs: MapControlPvs | None = None,
    tick_step: int = 64,
    workers: int = 0,
    backend: Backend = "pyarrow",
) -> Any:
    """Compute Layer-2 engagements table for a demo using persistent spatial handles."""
    lib = nav._lib
    nav_h = nav._require_handle()
    mesh_h = mesh._require_handle()
    pvs_h = pvs._require_handle() if pvs is not None else 0
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_engagements_ipc(
        pbytes,
        len(pbytes),
        nav_h,
        mesh_h,
        pvs_h,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_engagements_ipc")
    return _decode_owned_ipc_single(owner, backend)


def spatial_eval(
    path: str | os.PathLike[str],
    nav: Nav,
    mesh: VisibilityMesh,
    *,
    pvs: MapControlPvs | None = None,
    all_pairs: AllPairsDist | None = None,
    tick_step: int = 64,
    workers: int = 0,
    backend: Backend = "pyarrow",
) -> Any:
    """Compute Layer-2 tick-level spatial evaluation summary using persistent spatial handles."""
    lib = nav._lib
    nav_h = nav._require_handle()
    mesh_h = mesh._require_handle()
    pvs_h = pvs._require_handle() if pvs is not None else 0
    apd_h = all_pairs._require_handle() if all_pairs is not None else 0
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_spatial_eval_ipc(
        pbytes,
        len(pbytes),
        nav_h,
        mesh_h,
        pvs_h,
        apd_h,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_spatial_eval_ipc")
    return _decode_owned_ipc_single(owner, backend)


def nav_info(
    nav_path: str | os.PathLike[str] | Nav,
    *,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return summary metadata for a CS2 ``.nav`` file or open ``Nav`` handle."""
    if isinstance(nav_path, Nav):
        return nav_path.info()
    lib = _load(lib_path)
    pbytes = _encode_path(nav_path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_nav_info_json(pbytes, len(pbytes), ctypes.byref(out_len), ctypes.byref(out_status))
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_nav_info_json")
    return json.loads(raw.decode("utf-8"))


def nav_find_areas(
    nav_path: str | os.PathLike[str] | Nav,
    points: Sequence[tuple[float, float, float]],
    *,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[int | None]:
    """Map 3D points ``(x, y, z)`` to nav area IDs (or ``None`` if outside the mesh)."""
    if isinstance(nav_path, Nav):
        return nav_path.find_areas(points)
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
    ids = struct.unpack(f"<{len(raw) // 4}I", raw) if raw else ()
    return [None if v == 0xFFFFFFFF else v for v in ids]


def nav_find_path(
    nav_path: str | os.PathLike[str] | Nav,
    start_area: int,
    end_area: int,
    *,
    weight: str = "distance",
    alt: NavAlt | None = None,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[int]:
    """Compute a path of nav area IDs between ``start_area`` and ``end_area``."""
    if isinstance(nav_path, Nav):
        return nav_path.find_path(start_area, end_area, weight=weight, alt=alt)
    if alt is not None:
        raise ValueError("alt handle requires a persistent Nav handle")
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
    mesh_path: str | os.PathLike[str] | VisibilityMesh,
    segments: Sequence[tuple[tuple[float, float, float], tuple[float, float, float]]],
    *,
    lib_path: str | os.PathLike[str] | None = None,
) -> list[bool]:
    """Test line-of-sight occlusion for a batch of ``((ax, ay, az), (bx, by, bz))`` rays."""
    if isinstance(mesh_path, VisibilityMesh):
        return mesh_path.occluded(segments)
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
    nav_path: str | os.PathLike[str] | Nav,
    mesh_path: str | os.PathLike[str] | VisibilityMesh | None = None,
    *,
    mode: str = "raycast",
    observers: Sequence[Mapping[str, Any]] = (),
    occluders: Sequence[Mapping[str, Any]] = (),
    pvs: MapControlPvs | None = None,
    all_pairs: AllPairsDist | None = None,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compute exact ``raycast``, ``vision``, or ``reachability`` map control."""
    mode_id = _CONTROL_MODES.get(mode.lower())
    if mode_id is None:
        raise ValueError(f"Unknown mode {mode!r}. Expected one of: {list(_CONTROL_MODES)}")
    if mode_id != 2 and mesh_path is None:
        raise ValueError(f"mode={mode!r} requires mesh_path")

    obs_b = json.dumps(list(observers)).encode("utf-8")
    occ_b = json.dumps(list(occluders)).encode("utf-8")
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)

    if isinstance(nav_path, Nav):
        lib = nav_path._lib
        nav_h = nav_path._require_handle()
        if mode_id != 2:
            if not isinstance(mesh_path, VisibilityMesh):
                raise TypeError("When passing a Nav handle, mesh_path must be a VisibilityMesh handle")
            mesh_h = mesh_path._require_handle()
        else:
            mesh_h = mesh_path._require_handle() if isinstance(mesh_path, VisibilityMesh) else 0
        pvs_h = pvs._require_handle() if pvs is not None else 0
        apd_h = all_pairs._require_handle() if all_pairs is not None else 0
        ptr = lib._lib.bh_map_control_handle_json(
            nav_h,
            mesh_h,
            pvs_h,
            apd_h,
            mode_id,
            obs_b,
            len(obs_b),
            occ_b,
            len(occ_b),
            ctypes.byref(out_len),
            ctypes.byref(out_status),
        )
        raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_map_control_handle_json")
        return json.loads(raw.decode("utf-8"))

    if pvs is not None or all_pairs is not None:
        raise ValueError("pvs/all_pairs handles require persistent Nav/VisibilityMesh handles")
    if isinstance(mesh_path, VisibilityMesh):
        raise TypeError("VisibilityMesh handle requires a Nav handle")

    lib = _load(lib_path)
    nav_b = _encode_path(nav_path)
    mesh_b = _encode_path(mesh_path) if mesh_path is not None else b""
    ptr = lib._lib.bh_map_control_json(
        nav_b,
        len(nav_b),
        mesh_b,
        len(mesh_b),
        mode_id,
        obs_b,
        len(obs_b),
        occ_b,
        len(occ_b),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_map_control_json")
    return json.loads(raw.decode("utf-8"))


# ── Tier 2-4 analytics & geometry wrappers ───────────────────────────────


def round_state_timeline(
    path: str | os.PathLike[str],
    *,
    tick_step: int = 64,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compute exact per-round phase/man-count intervals and 1vX clutches (``intervals``, ``clutches``)."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_round_state_timeline_ipc(
        pbytes,
        len(pbytes),
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_round_state_timeline_ipc")
    return _decode_owned_ipc_bundle(owner, backend)


def credit_graph(
    path: str | os.PathLike[str],
    *,
    nav: Nav | None = None,
    mesh: VisibilityMesh | None = None,
    tick_step: int = 64,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compute causal kill credits and death responses (optional persistent ``Nav`` + ``VisibilityMesh``)."""
    if (nav is None) != (mesh is None):
        raise ValueError("Pass both nav and mesh handles, or neither")
    if nav is not None and mesh is not None:
        lib = nav._lib
        nav_h = nav._require_handle()
        mesh_h = mesh._require_handle()
    else:
        lib = _load(lib_path)
        nav_h = 0
        mesh_h = 0
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_credit_graph_ipc(
        pbytes,
        len(pbytes),
        nav_h,
        mesh_h,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_credit_graph_ipc")
    return _decode_owned_ipc_bundle(owner, backend)


def round_buy_states(
    path: str | os.PathLike[str],
    *,
    tick_step: int = 64,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compute per-player/team round buy states and teammate weapon drops (``player_buys``, ``team_buys``, ``drop_edges``)."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_round_buy_states_ipc(
        pbytes,
        len(pbytes),
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_round_buy_states_ipc")
    return _decode_owned_ipc_bundle(owner, backend)


def shot_outcome_ledger(
    path: str | os.PathLike[str],
    *,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compute per-shot outcomes and weapon-cadence bursts (``outcomes``, ``bursts``)."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_shot_outcome_ledger_ipc(
        pbytes,
        len(pbytes),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_shot_outcome_ledger_ipc")
    return _decode_owned_ipc_bundle(owner, backend)


def spotted_intervals(
    path: str | os.PathLike[str],
    mesh: VisibilityMesh,
    *,
    tick_step: int = 64,
    workers: int = 0,
    backend: Backend = "pyarrow",
) -> Any:
    """Compute sparse observer -> target visibility intervals using a persistent ``VisibilityMesh``."""
    lib = mesh._lib
    mesh_h = mesh._require_handle()
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_spotted_intervals_ipc(
        pbytes,
        len(pbytes),
        mesh_h,
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_spotted_intervals_ipc")
    return _decode_owned_ipc_single(owner, backend)


def utility_effect_ledger(
    path: str | os.PathLike[str],
    *,
    tick_step: int = 64,
    workers: int = 0,
    backend: Backend = "pyarrow",
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compute utility throw effects and N x N player pairwise matrix (``effects``, ``pairwise_matrix``)."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_utility_effect_ledger_ipc(
        pbytes,
        len(pbytes),
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    owner = lib.take_owned_buffer(ptr, out_len.value, out_status.value, "bh_utility_effect_ledger_ipc")
    return _decode_owned_ipc_bundle(owner, backend)


def map_space_info(
    map_name: str = "",
    *,
    pos: tuple[float, float, float] | None = None,
    blast_origin: tuple[float, float, float] | None = None,
    c4_radius: float = 500.0,
    armor: int = 0,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return built-in map overview transform, vertical sections, callouts, and optional point/C4 query."""
    lib = _load(lib_path)
    name_b = map_name.encode("utf-8")
    has_query = 1 if pos is not None else 0
    px, py, pz = (float(pos[0]), float(pos[1]), float(pos[2])) if pos is not None else (0.0, 0.0, 0.0)
    bx, by, bz = (
        (float(blast_origin[0]), float(blast_origin[1]), float(blast_origin[2]))
        if blast_origin is not None
        else (0.0, 0.0, 0.0)
    )
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_map_space_info_json(
        name_b,
        len(name_b),
        has_query,
        px,
        py,
        pz,
        bx,
        by,
        bz,
        float(c4_radius),
        int(armor),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_map_space_info_json")
    return json.loads(raw.decode("utf-8"))


def director_plan(
    path: str | os.PathLike[str],
    *,
    lookahead_ticks: int = 0,
    min_dwell_ticks: int = 128,
    tick_step: int = 64,
    workers: int = 0,
    lib_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Build causal/lookahead auto-observer camera cuts plus CS2 console and HLAE scripts."""
    lib = _load(lib_path)
    pbytes = _encode_path(path)
    out_len = ctypes.c_uint64(0)
    out_status = ctypes.c_int32(0)
    ptr = lib._lib.bh_director_plan_json(
        pbytes,
        len(pbytes),
        int(lookahead_ticks),
        int(min_dwell_ticks),
        int(tick_step),
        int(workers),
        ctypes.byref(out_len),
        ctypes.byref(out_status),
    )
    raw = lib.take_buffer(ptr, out_len.value, out_status.value, "bh_director_plan_json")
    return json.loads(raw.decode("utf-8"))


def raycast_field(
    mesh: VisibilityMesh,
    eye: tuple[float, float, float],
    yaw: float,
    pitch: float,
    *,
    n_az: int = 16,
    n_el: int = 8,
    fov_h: float = 90.0,
    fov_v: float = 60.0,
    max_dist: float = 4096.0,
    raw: bool = False,
) -> list[float] | bytes:
    """Cast an egocentric BVH4 lidar grid against a persistent ``VisibilityMesh`` handle."""
    return mesh.raycast_field(
        eye,
        yaw,
        pitch,
        n_az=n_az,
        n_el=n_el,
        fov_h=fov_h,
        fov_v=fov_v,
        max_dist=max_dist,
        raw=raw,
    )
