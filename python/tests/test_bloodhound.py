"""Unit and integration tests for the Bloodhound Python bindings."""

from __future__ import annotations

import gc
import json
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import bloodhound  # noqa: E402


def _make_synthetic_nav_v30() -> bytes:
    """Build a minimal valid Source 2 .nav v30 binary with 3 connected square areas (1 <-> 2 <-> 3)."""
    buf = bytearray()
    # Header: magic, version=30, sub_version=0, unk1=1 (is_analyzed)
    buf += struct.pack("<IIII", 0xFEEDFACE, 30, 0, 1)
    areas = [
        (1, 0.0, 0.0, 0.0, [2]),
        (2, 100.0, 0.0, 0.0, [1, 3]),
        (3, 200.0, 0.0, 0.0, [2]),
    ]
    buf += struct.pack("<I", len(areas))
    for area_id, x, y, z, conns in areas:
        corners = [
            (x, y, z),
            (x + 50.0, y, z),
            (x + 50.0, y + 50.0, z),
            (x, y + 50.0, z),
        ]
        # area_id (u32), dyn_flags (i64), hull_index (u8), corner_count (u32)
        buf += struct.pack("<IqBI", area_id, 0, 0, len(corners))
        for cx, cy, cz in corners:
            buf += struct.pack("<fff", cx, cy, cz)
        # 4 skipped bytes before connections
        buf += b"\x00" * 4
        # Per-corner connection lists: put all connections on corner 0, 0 on corners 1..3
        for ci in range(len(corners)):
            if ci == 0:
                buf += struct.pack("<I", len(conns))
                for target_id in conns:
                    buf += struct.pack("<II", target_id, 0)
            else:
                buf += struct.pack("<I", 0)
        # 5 skipped bytes, ladders_above count=0, ladders_below count=0
        buf += b"\x00" * 5
        buf += struct.pack("<II", 0, 0)
    return bytes(buf)


def _make_synthetic_mesh_wall(x0: float = 75.0) -> bytes:
    """Build a valid AWMH v1 .mesh binary containing a 2-triangle wall at x = x0."""
    verts = [
        (x0, -100.0, -100.0),
        (x0, 100.0, -100.0),
        (x0, 100.0, 100.0),
        (x0, -100.0, 100.0),
    ]
    tris = [(0, 1, 2), (0, 2, 3)]
    buf = bytearray(b"AWMH")
    buf += struct.pack("<III", 1, len(verts), len(tris))
    for vx, vy, vz in verts:
        buf += struct.pack("<fff", vx, vy, vz)
    for i0, i1, i2 in tris:
        buf += struct.pack("<III", i0, i1, i2)
    return bytes(buf)


def _make_synthetic_bhc_v2() -> bytes:
    """Build a valid BHND v2 .bhc file with 2 rounds, 2 players, and 2 snapshots."""
    def put_str(out: bytearray, s: str) -> None:
        raw = s.encode("utf-8")
        out += struct.pack("<I", len(raw)) + raw

    def put_opt_str(out: bytearray, s: str | None) -> None:
        if s is None:
            out.append(0)
        else:
            out.append(1)
            put_str(out, s)

    def put_opt_i32(out: bytearray, v: int | None) -> None:
        if v is None:
            out.append(0)
        else:
            out.append(1)
            out += struct.pack("<i", v)

    def put_opt_u64(out: bytearray, v: int | None) -> None:
        if v is None:
            out.append(0)
        else:
            out.append(1)
            out += struct.pack("<Q", v)

    header_bytes = 264
    snap_record_bytes = 112
    buf = bytearray(header_bytes)

    map_name_off = len(buf)
    map_bs = b"de_mirage"
    buf += map_bs

    sec_off = [0] * 15
    sec_cnt = [0] * 15

    # Section 0: Rounds (2 rows, with one nullable official_end_tick=None to test Arrow nulls)
    sec_off[0] = len(buf)
    sec_cnt[0] = 2
    rounds = [
        (1, 100, 200, 1200, 1264, 3, "ct", 7, "ct_win", False),
        (2, 1400, None, 2600, None, 2, "t", 1, "bomb_exploded", False),
    ]
    for rnum, st, ft, et, oet, win, wside, reason, rname, knife in rounds:
        buf += struct.pack("<i", rnum)
        put_opt_i32(buf, st)
        put_opt_i32(buf, ft)
        buf += struct.pack("<i", et)
        put_opt_i32(buf, oet)
        buf += struct.pack("<i", win)
        put_str(buf, wside)
        buf += struct.pack("<i", reason)
        put_str(buf, rname)
        buf.append(1 if knife else 0)

    # Section 1: Players (2 rows, including a None clan name)
    sec_off[1] = len(buf)
    sec_cnt[1] = 2
    players = [
        (76561198000000001, "alpha", "ct", "TeamA"),
        (76561198000000002, "bravo", "t", None),
    ]
    for sid, name, side, clan in players:
        put_opt_u64(buf, sid)
        put_opt_str(buf, name)
        put_opt_str(buf, side)
        put_opt_str(buf, clan)

    # Sections 2..12: empty
    for s in range(2, 13):
        sec_off[s] = len(buf)
        sec_cnt[s] = 0

    # Section 13: Player names dictionary
    sec_off[13] = len(buf)
    sec_cnt[13] = 2
    put_str(buf, "alpha")
    put_str(buf, "bravo")

    # Section 14: Snapshots (8-byte aligned, 112 bytes each)
    pad = (8 - (len(buf) & 7)) & 7
    buf += b"\x00" * pad
    sec_off[14] = len(buf)
    sec_cnt[14] = 2

    def pack_snap(
        tick: int,
        steamid: int,
        side: int,
        x: float,
        y: float,
        z: float,
        health: int,
        name_idx: int,
    ) -> bytes:
        rec = bytearray(snap_record_bytes)
        tags = 1 | 2 | 4 | (side << 8)
        struct.pack_into("<iQIfff", rec, 0, tick, steamid, tags, x, y, z)
        struct.pack_into("<ffffff", rec, 28, 1.0, 2.0, 0.0, 2.236, 0.0, 90.0)
        struct.pack_into("<iiiiiI", rec, 52, health, 100, 4700, 4700, 1200, 1 | (1 << 8) | (2 << 16))
        struct.pack_into("<iiiiifIQ", rec, 76, 1, 2, 1, 0, 0, 0.0, name_idx, 0)
        return bytes(rec)

    buf += pack_snap(256, 76561198000000001, 3, 10.0, 20.0, 30.0, 100, 0)
    buf += pack_snap(320, 76561198000000002, 2, 40.0, 50.0, 60.0, 0, 1)  # dead -> excluded from sum_alive_positions

    # Patch 264-byte header
    buf[0:4] = b"BHND"
    struct.pack_into("<IfIQ", buf, 4, 2, 64.0, len(map_bs), map_name_off)
    for s in range(15):
        h = 24 + s * 16
        stride = snap_record_bytes if s == 14 else 0
        struct.pack_into("<QII", buf, h, sec_off[s], sec_cnt[s], stride)

    return bytes(buf)


class TestPurePythonHelpers(unittest.TestCase):
    def test_flag_alignment_and_zero_collision(self) -> None:
        self.assertEqual(bloodhound.DS_SNAP_INVENTORY, 1 << 15)
        self.assertEqual(bloodhound.DS_SHOT_CONTEXT, 1 << 16)
        self.assertEqual(bloodhound.DS_SUBTICK, 1 << 17)
        self.assertEqual(bloodhound.DS_GRENADE_THROWS, 1 << 18)
        self.assertEqual(bloodhound.DS_ROUND_TRIGGERS, 1 << 19)
        self.assertEqual(bloodhound.DS_DYNAMIC_OCCLUDERS, 1 << 20)
        self.assertEqual(bloodhound.DS_SMOKE_VOXELS, 1 << 21)
        self.assertEqual(bloodhound.DS_GRENADE_PHYSICS, 1 << 22)
        self.assertEqual(bloodhound.DS_INFERNO_DETAIL, 1 << 23)
        self.assertEqual(bloodhound.DS_VOICE, 1 << 24)
        self.assertEqual(bloodhound.DS_BULLET_EVENTS, 1 << 25)
        self.assertEqual(bloodhound.DS_CUSTOM_PROPS, 1 << 26)
        self.assertEqual(bloodhound.DS_MECHANICS, 1 << 28)
        self.assertEqual(bloodhound.DS_ENGAGEMENTS, 1 << 29)
        self.assertEqual(bloodhound.DS_SPATIAL_EVAL, 1 << 30)
        self.assertEqual(bloodhound.DS_PLAYER_STATS, 1 << 31)
        self.assertEqual(bloodhound.DS_PLAYER_STATS & bloodhound.DS_SHOT_CONTEXT, 0)
        self.assertEqual(bloodhound.DS_ALL & bloodhound.DS_SHOT_CONTEXT, 0)
        self.assertEqual(bloodhound.DS_ALL & bloodhound.DS_MECHANICS, 0)
        tier1_all = (
            bloodhound.DS_DYNAMIC_OCCLUDERS
            | bloodhound.DS_SMOKE_VOXELS
            | bloodhound.DS_GRENADE_PHYSICS
            | bloodhound.DS_INFERNO_DETAIL
            | bloodhound.DS_VOICE
            | bloodhound.DS_BULLET_EVENTS
            | bloodhound.DS_CUSTOM_PROPS
        )
        self.assertEqual(bloodhound.DS_ALL & tier1_all, 0)
        self.assertEqual(
            bloodhound.datasets_to_flags(
                [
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
                ]
            ),
            tier1_all,
        )

    def test_datasets_to_flags_and_presets(self) -> None:
        self.assertEqual(bloodhound.datasets_to_flags(None), bloodhound.DS_ALL)
        self.assertEqual(bloodhound.datasets_to_flags("all"), bloodhound.DS_ALL)
        self.assertEqual(
            bloodhound.datasets_to_flags(["rounds", "kills"]),
            bloodhound.DS_ROUNDS | bloodhound.DS_KILLS,
        )
        self.assertEqual(
            bloodhound.datasets_to_flags("kills,damages"),
            bloodhound.DS_KILLS | bloodhound.DS_DAMAGES,
        )
        self.assertEqual(
            bloodhound.datasets_to_flags(["shot_contexts", "grenade_throws", "round_triggers", "mechanics"]),
            bloodhound.DS_SHOT_CONTEXT
            | bloodhound.DS_SUBTICK
            | bloodhound.DS_GRENADE_THROWS
            | bloodhound.DS_ROUND_TRIGGERS
            | bloodhound.DS_MECHANICS,
        )
        self.assertEqual(bloodhound.datasets_to_flags(preset="awpy"), bloodhound.DS_PRESET_AWPY)
        self.assertEqual(bloodhound.datasets_to_flags(preset="mechanics"), bloodhound.DS_PRESET_MECHANICS)
        self.assertEqual(bloodhound.datasets_to_flags(preset="tactical"), bloodhound.DS_PRESET_TACTICAL)

        inv = bloodhound.datasets_to_flags(["rounds"], with_inventory=True)
        self.assertTrue(inv & bloodhound.DS_SNAPSHOTS)
        self.assertTrue(inv & bloodhound.DS_SNAP_INVENTORY)
        with self.assertRaises(ValueError):
            bloodhound.datasets_to_flags(["not_a_dataset"])
        with self.assertRaises(ValueError):
            bloodhound.datasets_to_flags([])
        with self.assertRaises(ValueError):
            bloodhound.datasets_to_flags(["rounds"], preset="awpy")
        with self.assertRaises(ValueError):
            bloodhound.datasets_to_flags(preset="invalid_preset")

    def test_unpack_bhipc1_bundle(self) -> None:
        payload_a = b"AAA"
        payload_b = b"BBBBB"
        buf = bytearray(b"BHIPC1\0\0")
        buf += struct.pack("<II", 1, 2)
        buf += struct.pack("<IQ", 6, len(payload_a)) + b"rounds" + payload_a
        buf += struct.pack("<IQ", 5, len(payload_b)) + b"kills" + payload_b
        tables = bloodhound.unpack_ipc_bundle(bytes(buf))
        self.assertEqual(tables, {"rounds": payload_a, "kills": payload_b})

    def test_unpack_bhip_v1_bundle(self) -> None:
        payload_a = b"AAA"
        payload_b = b"BBBBB"
        header_len = 16 + (20 + 6) + (20 + 5)
        pad_hdr = (8 - (header_len & 7)) & 7
        off_a = header_len + pad_hdr
        pad_a = (8 - (len(payload_a) & 7)) & 7
        off_b = off_a + len(payload_a) + pad_a
        buf = bytearray(b"BHIP")
        buf += struct.pack("<III", 1, 2, 0)
        buf += struct.pack("<IQQ", 6, off_a, len(payload_a)) + b"rounds"
        buf += struct.pack("<IQQ", 5, off_b, len(payload_b)) + b"kills"
        buf += b"\0" * pad_hdr
        buf += payload_a + (b"\0" * pad_a)
        buf += payload_b
        tables = bloodhound.unpack_ipc_bundle(bytes(buf))
        self.assertEqual(tables, {"rounds": payload_a, "kills": payload_b})

    def test_unpack_batch_bundle(self) -> None:
        ok_body = b"OKDATA"
        err_body = b"boom"
        buf = bytearray(b"BHBAT1\0\0")
        buf += struct.pack("<II", 1, 2)
        buf += struct.pack("<iQ", 0, len(ok_body)) + ok_body
        buf += struct.pack("<iQ", -1, len(err_body)) + err_body
        items = bloodhound.unpack_batch_bundle(bytes(buf))
        self.assertEqual(items, [(True, ok_body), (False, err_body)])

    def test_unpack_rejects_bad_magic(self) -> None:
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.unpack_ipc_bundle(b"NOPE000000000000")
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.unpack_batch_bundle(b"NOPE000000000000")


class TestNativeLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.lib_path = bloodhound.find_library()
        except bloodhound.LibraryNotFoundError:
            cls.lib_path = None

    def test_abi_version_and_errors(self) -> None:
        if self.lib_path is None:
            self.skipTest("libbloodhound shared library not built")
        self.assertEqual(bloodhound.abi_version(), 2)
        with self.assertRaises(bloodhound.BloodhoundError) as ctx:
            bloodhound.demo_info("/nonexistent/bloodhound-missing.dem")
        self.assertIn("failed", str(ctx.exception).lower())
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.parse_match_bytes(b"")
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.arrow_stream("/nonexistent/missing.dem", "rounds")
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.arrow_stream_bytes(b"", "rounds")
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.read_events("/nonexistent/missing.dem")
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.extract_clips(
                "/nonexistent/missing.dem",
                [{"round_num": 1, "trigger_tick": 100, "pre_ticks": 64, "post_ticks": 64}],
            )

    def test_spatial_handles_and_caches(self) -> None:
        if self.lib_path is None:
            self.skipTest("libbloodhound shared library not built")

        with tempfile.TemporaryDirectory(prefix="bh-py-spatial-") as td:
            tmp = Path(td)
            nav_path = tmp / "test.nav"
            blnav_path = tmp / "test.blnav"
            mesh_path = tmp / "test.mesh"
            blmesh_path = tmp / "test.blmesh"
            blpvs_path = tmp / "test.blpvs"

            nav_path.write_bytes(_make_synthetic_nav_v30())
            mesh_path.write_bytes(_make_synthetic_mesh_wall(75.0))

            # Open persistent Nav, save .blnav, reopen via cache
            with bloodhound.Nav.open(nav_path) as nav:
                self.assertFalse(nav.closed)
                self.assertEqual(nav.info(), {"area_count": 3})
                self.assertEqual(bloodhound.nav_info(nav), {"area_count": 3})

                areas = nav.find_areas([(25.0, 25.0, 0.0), (125.0, 25.0, 0.0), (999.0, 999.0, 0.0)])
                self.assertEqual(areas, [1, 2, None])
                self.assertEqual(bloodhound.nav_find_areas(nav, [(225.0, 25.0, 0.0)]), [3])

                path = nav.find_path(1, 3, weight="distance")
                self.assertEqual(path, [1, 2, 3])

                nav.save_cache(blnav_path)
                self.assertTrue(blnav_path.is_file())

                with bloodhound.Nav.open(blnav_path, cache=True) as nav_cached:
                    self.assertEqual(nav_cached.info(), {"area_count": 3})
                    self.assertEqual(nav_cached.find_path(1, 3, weight="hops"), [1, 2, 3])

                # NavAlt handle
                with nav.build_alt() as alt:
                    self.assertEqual(alt.info(), {"n": 3})
                    self.assertEqual(nav.find_path(1, 3, weight="distance", alt=alt), [1, 2, 3])
                    self.assertEqual(alt.find_path(nav, 3, 1, weight="travel_time"), [3, 2, 1])

                # AllPairsDist handle
                with nav.build_all_pairs() as apd:
                    self.assertEqual(apd.info(), {"n": 3})
                    dists = apd.distances(nav, [(1, 3), (2, 2), (1, 9999)])
                    self.assertAlmostEqual(dists[0], 200.0, places=3)
                    self.assertAlmostEqual(dists[1], 0.0, places=6)
                    self.assertTrue(math.isinf(dists[2]))
                    self.assertAlmostEqual(apd.distance(nav, 1, 2), 100.0, places=3)

                    # Reachability map control via handle + AllPairsDist
                    observers = [{"x": 25.0, "y": 25.0, "z": 0.0, "team": "ct"}]
                    mc_reach_path = bloodhound.map_control(nav_path, mode="reachability", observers=observers)
                    mc_reach_handle = bloodhound.map_control(nav, mode="reachability", observers=observers)
                    mc_reach_apd = bloodhound.map_control(
                        nav, mode="reachability", observers=observers, all_pairs=apd
                    )
                    self.assertEqual(mc_reach_handle, mc_reach_path)
                    self.assertEqual(mc_reach_apd, mc_reach_path)

                # VisibilityMesh + MapControlPvs handles
                with bloodhound.VisibilityMesh.open(mesh_path) as mesh:
                    self.assertEqual(mesh.info(), {"tri_count": 2})
                    rays = [
                        ((25.0, 25.0, 0.0), (125.0, 25.0, 0.0)),   # blocked by wall at x=75
                        ((125.0, 25.0, 0.0), (225.0, 25.0, 0.0)),  # clear
                    ]
                    self.assertEqual(mesh.occluded(rays), [True, False])
                    self.assertEqual(bloodhound.mesh_occluded(mesh, rays), [True, False])

                    mesh.save_cache(blmesh_path)
                    with bloodhound.VisibilityMesh.open(blmesh_path, cache=True) as mesh_cached:
                        self.assertEqual(mesh_cached.info(), {"tri_count": 2})
                        self.assertEqual(mesh_cached.occluded(rays), [True, False])

                    with bloodhound.MapControlPvs.build(nav, mesh) as pvs:
                        pvs_info = pvs.info()
                        self.assertEqual(pvs_info["area_count"], 3)
                        self.assertGreater(pvs_info["total_pairs"], 0)
                        pvs.save_cache(blpvs_path)

                        with bloodhound.MapControlPvs.open_cache(blpvs_path) as pvs_cached:
                            self.assertEqual(pvs_cached.info()["area_count"], 3)
                            observers = [{"x": 25.0, "y": 25.0, "z": 0.0, "team": "ct", "yaw": 0.0}]
                            mc_ray_path = bloodhound.map_control(
                                nav_path, mesh_path, mode="raycast", observers=observers
                            )
                            mc_ray_h = bloodhound.map_control(nav, mesh, mode="raycast", observers=observers)
                            mc_ray_pvs = bloodhound.map_control(
                                nav, mesh, mode="raycast", observers=observers, pvs=pvs_cached
                            )
                            self.assertEqual(mc_ray_h, mc_ray_path)
                            self.assertEqual(mc_ray_pvs, mc_ray_path)

                            mc_vis_h = bloodhound.map_control(nav, mesh, mode="vision", observers=observers)
                            mc_vis_pvs = bloodhound.map_control(
                                nav, mesh, mode="vision", observers=observers, pvs=pvs_cached
                            )
                            self.assertEqual(mc_vis_pvs, mc_vis_h)

            # Context-manager close & use-after-close safety
            self.assertTrue(nav.closed)
            nav.close()  # idempotent
            with self.assertRaises(bloodhound.BloodhoundError):
                nav.info()

    def test_schema_cache_handle(self) -> None:
        if self.lib_path is None:
            self.skipTest("libbloodhound shared library not built")

        with bloodhound.SchemaCache() as sc:
            self.assertFalse(sc.closed)
            self.assertEqual(len(sc), 0)
            sc.clear()
            batch = sc.parse_batch(["/nonexistent/missing.dem"], datasets=["rounds"], backend="ipc")
            self.assertEqual(len(batch), 1)
            self.assertFalse(batch[0].ok)
            self.assertTrue(batch[0].error)

        self.assertTrue(sc.closed)
        sc.close()
        with self.assertRaises(bloodhound.BloodhoundError):
            _ = len(sc)

    def test_cache_view_and_arrow_c_stream_interop(self) -> None:
        if self.lib_path is None:
            self.skipTest("libbloodhound shared library not built")

        with tempfile.TemporaryDirectory(prefix="bh-py-cache-") as td:
            bhc_path = Path(td) / "synthetic.bhc"
            bhc_path.write_bytes(_make_synthetic_bhc_v2())

            with bloodhound.CacheView.open(bhc_path) as view:
                info = view.info()
                self.assertEqual(info["map_name"], "de_mirage")
                self.assertEqual(info["rounds"], 2)
                self.assertEqual(info["players"], 2)
                self.assertEqual(info["snapshots"], 2)

                snap0 = view.snapshot_at(0)
                self.assertEqual(snap0["tick"], 256)
                self.assertEqual(snap0["health"], 100)
                self.assertEqual(snap0["steamid"], 76561198000000001)

                with self.assertRaises(bloodhound.BloodhoundError):
                    view.snapshot_at(99)

                pos_sum = view.sum_positions()
                self.assertEqual(pos_sum["alive"], 1)
                self.assertAlmostEqual(pos_sum["pos_sum"], 60.0, places=5)

                # Decode via IPC bundle
                ipc_tables = view.decode(["rounds", "players", "snapshots"], backend="ipc")
                self.assertEqual(set(ipc_tables.keys()), {"rounds", "players", "snapshots"})
                self.assertTrue(all(len(v) > 0 for v in ipc_tables.values()))

                # ArrowStream error handling + unconsumed close/GC safety
                with self.assertRaises(bloodhound.BloodhoundError):
                    view.arrow_stream("not_a_dataset")

                for _ in range(4):
                    s_unconsumed = view.arrow_stream("rounds")
                    self.assertFalse(s_unconsumed.closed)
                    cap = s_unconsumed.__arrow_c_stream__()
                    self.assertTrue(s_unconsumed.closed)
                    with self.assertRaises(ValueError):
                        s_unconsumed.__arrow_c_stream__()
                    del cap
                    del s_unconsumed
                gc.collect()

                # Zero-copy Arrow C Data Interface interop with PyArrow
                try:
                    import pyarrow as pa
                except ImportError:
                    pa = None
                if pa is not None:
                    with view.arrow_stream("rounds") as r_stream:
                        pa_rounds = pa.table(r_stream)
                    self.assertEqual(pa_rounds.num_rows, 2)
                    self.assertEqual(pa_rounds.column("round_num").to_pylist(), [1, 2])
                    self.assertEqual(pa_rounds.column("winner_side").to_pylist(), ["ct", "t"])
                    self.assertEqual(pa_rounds.column("official_end_tick").to_pylist(), [1264, None])
                    self.assertEqual(pa_rounds.column("is_knife_round").to_pylist(), [False, False])

                    with view.arrow_stream("players") as p_stream:
                        reader = pa.RecordBatchReader.from_stream(p_stream)
                        pa_players = reader.read_all()
                    self.assertEqual(pa_players.num_rows, 2)
                    self.assertEqual(pa_players.column("name").to_pylist(), ["alpha", "bravo"])
                    self.assertEqual(pa_players.column("team_clan_name").to_pylist(), ["TeamA", None])

                    with view.arrow_stream("snapshots") as s_stream:
                        pa_snaps = s_stream.to_pyarrow()
                    self.assertEqual(pa_snaps.num_rows, 2)
                    self.assertEqual(pa_snaps.column("tick").to_pylist(), [256, 320])
                    self.assertEqual(pa_snaps.column("health").to_pylist(), [100, 0])

                # Zero-copy Arrow C Data Interface interop with Polars
                try:
                    import polars as pl
                except ImportError:
                    pl = None
                if pl is not None:
                    with view.arrow_stream("rounds") as r_stream:
                        pl_rounds = r_stream.to_polars()
                    self.assertEqual(pl_rounds.height, 2)
                    self.assertEqual(pl_rounds["winner_side"].to_list(), ["ct", "t"])
                    self.assertEqual(pl_rounds["official_end_tick"].to_list(), [1264, None])

                    with view.arrow_stream("players") as p_stream:
                        pl_players = pl.DataFrame(p_stream)
                    self.assertEqual(pl_players.height, 2)
                    self.assertEqual(pl_players["name"].to_list(), ["alpha", "bravo"])
                    self.assertEqual(pl_players["team_clan_name"].to_list(), ["TeamA", None])

            # Verify exported Arrow/Polars data survives CacheView.close() + GC
            gc.collect()
            if "pa_rounds" in locals():
                self.assertEqual(pa_rounds.column("winner_side").to_pylist(), ["ct", "t"])
            if "pl_rounds" in locals():
                self.assertEqual(pl_rounds["winner_side"].to_list(), ["ct", "t"])

            self.assertTrue(view.closed)
            with self.assertRaises(bloodhound.BloodhoundError):
                view.info()

    def test_tier1_v3_and_tier2_to_4_analytics_end_to_end(self) -> None:
        if self.lib_path is None:
            self.skipTest("libbloodhound shared library not built")

        def put_str(out: bytearray, s: str) -> None:
            raw = s.encode("utf-8")
            out += struct.pack("<I", len(raw)) + raw

        def put_opt_str(out: bytearray, s: str | None) -> None:
            if s is None:
                out.append(0)
            else:
                out.append(1)
                put_str(out, s)

        def put_opt_i32(out: bytearray, v: int | None) -> None:
            if v is None:
                out.append(0)
            else:
                out.append(1)
                out += struct.pack("<i", v)

        def put_opt_u32(out: bytearray, v: int | None) -> None:
            if v is None:
                out.append(0)
            else:
                out.append(1)
                out += struct.pack("<I", v)

        def put_opt_u64(out: bytearray, v: int | None) -> None:
            if v is None:
                out.append(0)
            else:
                out.append(1)
                out += struct.pack("<Q", v)

        def put_opt_f32(out: bytearray, v: float | None) -> None:
            if v is None:
                out.append(0)
            else:
                out.append(1)
                out += struct.pack("<f", v)

        def put_opt_bool(out: bytearray, v: bool | None) -> None:
            if v is None:
                out.append(0)
            else:
                out.append(1)
                out.append(1 if v else 0)

        def make_synthetic_bhc_v3_rich() -> bytes:
            header_bytes = 280  # v3 header (264 + 16)
            snap_record_bytes = 112
            buf = bytearray(header_bytes)
            map_off = len(buf)
            map_bs = b"de_mirage"
            buf += map_bs

            sec_off = [0] * 15
            sec_cnt = [0] * 15

            # 0. Rounds
            sec_off[0] = len(buf)
            sec_cnt[0] = 1
            buf += struct.pack("<i", 1)
            put_opt_i32(buf, 100)
            put_opt_i32(buf, 200)
            buf += struct.pack("<i", 1200)
            put_opt_i32(buf, 1264)
            buf += struct.pack("<i", 3)
            put_str(buf, "counter-terrorist")
            buf += struct.pack("<i", 7)
            put_str(buf, "ct_win")
            buf.append(0)

            # 1. Players
            sec_off[1] = len(buf)
            sec_cnt[1] = 2
            for sid, nm, side in (
                (76561198000000001, "alpha", "counter-terrorist"),
                (76561198000000002, "bravo", "terrorist"),
            ):
                put_opt_u64(buf, sid)
                put_opt_str(buf, nm)
                put_opt_str(buf, side)
                put_opt_str(buf, None)

            # 2. Kills (1 headshot kill at tick 500)
            sec_off[2] = len(buf)
            sec_cnt[2] = 1
            buf += struct.pack("<i", 500)
            put_opt_i32(buf, 1); put_opt_u32(buf, 1); put_opt_u64(buf, 76561198000000001)
            put_opt_str(buf, "alpha"); put_opt_str(buf, "counter-terrorist")
            put_opt_f32(buf, 125.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            put_opt_i32(buf, 2); put_opt_u32(buf, 2); put_opt_u64(buf, 76561198000000002)
            put_opt_str(buf, "bravo"); put_opt_str(buf, "terrorist")
            put_opt_f32(buf, 225.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            put_opt_i32(buf, None); put_opt_u32(buf, None); put_opt_u64(buf, None)
            put_opt_str(buf, None); put_opt_str(buf, None)
            put_opt_f32(buf, None); put_opt_f32(buf, None); put_opt_f32(buf, None)
            put_str(buf, "ak47")
            buf.append(1); buf.append(0)  # headshot, assist_flash
            buf += struct.pack("<i", 0)
            buf.append(0)  # noscope
            buf += struct.pack("<ii", 0, 0)
            buf.append(0)  # thrusmoke
            buf += struct.pack("<i", 1)
            put_str(buf, "head")
            buf.append(0)  # is_trade
            put_opt_i32(buf, None); put_opt_u64(buf, None)
            buf.append(0)  # victim_traded

            # 3. Damages (matching kill at tick 500)
            sec_off[3] = len(buf)
            sec_cnt[3] = 1
            buf += struct.pack("<i", 500)
            put_opt_i32(buf, 1); put_opt_u32(buf, 1); put_opt_u64(buf, 76561198000000001)
            put_opt_str(buf, "alpha"); put_opt_str(buf, "counter-terrorist")
            put_opt_f32(buf, 125.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            put_opt_i32(buf, 2); put_opt_u32(buf, 2); put_opt_u64(buf, 76561198000000002)
            put_opt_str(buf, "bravo"); put_opt_str(buf, "terrorist")
            put_opt_f32(buf, 225.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            put_str(buf, "ak47")
            buf += struct.pack("<iii", 109, 0, 1)
            put_str(buf, "head")
            buf += struct.pack("<iiii", 100, 0, 100, 100)

            # 4. Bomb (empty)
            sec_off[4] = len(buf); sec_cnt[4] = 0

            # 5. Blinds (1 blind at tick 450)
            sec_off[5] = len(buf); sec_cnt[5] = 1
            buf += struct.pack("<i", 450)
            put_opt_i32(buf, 1); put_opt_u32(buf, 1); put_opt_u64(buf, 76561198000000001)
            put_opt_str(buf, "alpha"); put_opt_str(buf, "counter-terrorist")
            put_opt_f32(buf, 125.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            put_opt_i32(buf, 2); put_opt_u32(buf, 2); put_opt_u64(buf, 76561198000000002)
            put_opt_str(buf, "bravo"); put_opt_str(buf, "terrorist")
            put_opt_f32(buf, 225.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            buf += struct.pack("<f", 2.0)

            # 6. Shots (1 shot at tick 500)
            sec_off[6] = len(buf); sec_cnt[6] = 1
            buf += struct.pack("<i", 500)
            put_opt_i32(buf, 1); put_opt_u32(buf, 1); put_opt_u64(buf, 76561198000000001)
            put_opt_str(buf, "alpha"); put_opt_str(buf, "counter-terrorist")
            put_opt_f32(buf, 125.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            put_opt_f32(buf, 0.0); put_opt_f32(buf, 0.0)
            put_str(buf, "ak47")
            put_opt_bool(buf, False); put_opt_f32(buf, 0.01); put_opt_i32(buf, 29)

            # 7..9: grenades, fires, smokes empty
            for s in (7, 8, 9):
                sec_off[s] = len(buf); sec_cnt[s] = 0

            # 10. Item events (1 purchase)
            sec_off[10] = len(buf); sec_cnt[10] = 1
            buf += struct.pack("<i", 150)
            put_opt_i32(buf, 1); put_opt_u32(buf, 1)
            put_str(buf, "purchase")
            put_opt_u64(buf, 76561198000000001); put_opt_str(buf, "alpha"); put_opt_str(buf, "counter-terrorist")
            put_str(buf, "ak47")
            put_opt_f32(buf, 125.0); put_opt_f32(buf, 25.0); put_opt_f32(buf, 0.0)
            put_opt_u64(buf, 76561198000000001); put_opt_i32(buf, 2700); put_opt_bool(buf, True)

            # 11. Chat (empty)
            sec_off[11] = len(buf); sec_cnt[11] = 0

            # 12. Round economy
            sec_off[12] = len(buf); sec_cnt[12] = 1
            buf += struct.pack("<i", 1)
            put_str(buf, "counter-terrorist")
            buf += struct.pack("<i", 4700)
            put_str(buf, "full")
            buf += struct.pack("<i", 1)

            # 13. Player names
            sec_off[13] = len(buf); sec_cnt[13] = 2
            put_str(buf, "alpha"); put_str(buf, "bravo")

            # 14. Snapshots (two ticks: 320 and 448; alpha at x=125 yaw=0 looking at bravo at x=225 yaw=180)
            pad = (8 - (len(buf) & 7)) & 7
            buf += b"\x00" * pad
            sec_off[14] = len(buf); sec_cnt[14] = 4

            def pack_snap(tick: int, sid: int, side: int, x: float, yaw: float, hp: int, nidx: int) -> bytes:
                rec = bytearray(snap_record_bytes)
                tags = 1 | 2 | 4 | (side << 8)
                struct.pack_into("<iQIfff", rec, 0, tick, sid, tags, x, 25.0, 0.0)
                struct.pack_into("<ffffff", rec, 28, 0.0, 0.0, 0.0, 0.0, 0.0, yaw)
                struct.pack_into("<iiiiiI", rec, 52, hp, 100, 4700, 4700, 1200, 1 | (1 << 8) | (2 << 16))
                struct.pack_into("<iiiiifIQ", rec, 76, 0, 1, 0, 0, 0, 0.0, nidx, 0)
                return bytes(rec)

            buf += pack_snap(320, 76561198000000001, 3, 125.0, 0.0, 100, 0)
            buf += pack_snap(320, 76561198000000002, 2, 225.0, 180.0, 100, 1)
            buf += pack_snap(448, 76561198000000001, 3, 125.0, 0.0, 100, 0)
            buf += pack_snap(448, 76561198000000002, 2, 225.0, 180.0, 100, 1)

            # Append BHND v3 TLV tags 6 (dynamic_occluders), 7 (smoke_voxels), 10 (voice)
            ext_entries: list[tuple[int, int, int]] = []

            off6 = len(buf)
            buf += struct.pack("<I", 1)
            buf += struct.pack("<iiIBffffffIiffB", 320, 42, 7, 1, 10.0, 20.0, 30.0, 0.0, 90.0, 0.0, 1, 100, 0.0, 0.0, 0)
            ext_entries.append((6, off6, len(buf) - off6))

            off7 = len(buf)
            buf += struct.pack("<I", 1)
            rle = bytes([16, 0, 4, 1])
            buf += struct.pack("<iiIii3fI", 330, 50, 9, 2, 777, 100.0, 200.0, 0.0, len(rle)) + rle
            ext_entries.append((7, off7, len(buf) - off7))

            off10 = len(buf)
            voice_blob = b"\xde\xad\xbe\xef"
            buf += struct.pack("<IBB", 1, 1, 1)
            put_str(buf, "steam")
            buf += struct.pack("<iiQ", 5, 3, len(voice_blob)) + voice_blob
            buf += struct.pack("<iQi", 340, 76561198000000001, 1)
            put_opt_u64(buf, 76561198000000001); put_opt_str(buf, "alpha"); put_opt_str(buf, "counter-terrorist")
            buf += struct.pack("<BIIIiQIIIBi", 2, 48000, 0, 1, 4, 0, 4, 1, 0, 0, 1)
            ext_entries.append((10, off10, len(buf) - off10))

            ext_dir_off = len(buf)
            for tag, eoff, elen in ext_entries:
                buf += struct.pack("<IIQQ", tag, 0, eoff, elen)

            # Patch 280-byte v3 header
            buf[0:4] = b"BHND"
            struct.pack_into("<IfIQ", buf, 4, 3, 64.0, len(map_bs), map_off)
            for s in range(15):
                h = 24 + s * 16
                stride = snap_record_bytes if s == 14 else 0
                struct.pack_into("<QII", buf, h, sec_off[s], sec_cnt[s], stride)
            struct.pack_into("<QII", buf, 264, ext_dir_off, len(ext_entries), 0)
            return bytes(buf)

        with tempfile.TemporaryDirectory(prefix="bh-py-t14-") as td:
            tmp = Path(td)
            bhc_path = tmp / "rich_v3.bhc"
            nav_path = tmp / "test.nav"
            mesh_path = tmp / "test.mesh"
            bhc_path.write_bytes(make_synthetic_bhc_v3_rich())
            nav_path.write_bytes(_make_synthetic_nav_v30())
            mesh_path.write_bytes(_make_synthetic_mesh_wall(75.0))

            # 1. Tier 1 v3 CacheView decode + Arrow C Data Interface streams (including Binary columns!)
            with bloodhound.CacheView.open(bhc_path) as view:
                t1_tables = view.decode(
                    ["dynamic_occluders", "smoke_voxels", "voice_packets", "fire_bullets", "bullet_hits", "player_pings", "custom_props"],
                    backend="pyarrow",
                )
                self.assertEqual(t1_tables["dynamic_occluders"].num_rows, 1)
                self.assertEqual(t1_tables["smoke_voxels"].num_rows, 1)
                self.assertEqual(
                    t1_tables["smoke_voxels"].column("rle_voxels").to_pylist(),
                    [b"\x10\x00\x04\x01"],
                )
                self.assertEqual(t1_tables["voice_packets"].num_rows, 1)
                self.assertEqual(
                    t1_tables["voice_packets"].column("payload").to_pylist(),
                    [b"\xde\xad\xbe\xef"],
                )
                self.assertEqual(t1_tables["fire_bullets"].num_rows, 0)
                self.assertTrue({"damage", "killed"}.issubset(set(t1_tables["bullet_hits"].column_names)))
                self.assertTrue({"x", "y", "z", "urgent"}.issubset(set(t1_tables["player_pings"].column_names)))
                self.assertEqual(t1_tables["custom_props"].num_rows, 0)

                with view.arrow_stream("smoke_voxels") as sv_stream:
                    sv_tbl = sv_stream.to_pyarrow()
                self.assertEqual(sv_tbl.num_rows, 1)
                self.assertEqual(sv_tbl.column("rle_voxels").to_pylist(), [b"\x10\x00\x04\x01"])

                with view.arrow_stream("voice_packets") as vp_stream:
                    vp_df = vp_stream.to_polars()
                self.assertEqual(vp_df.height, 1)
                self.assertEqual(vp_df["payload"].to_list(), [b"\xde\xad\xbe\xef"])

            # 2. round_state_timeline
            rs = bloodhound.round_state_timeline(bhc_path, backend="pyarrow")
            self.assertEqual(set(rs.keys()), {"intervals", "clutches"})
            self.assertGreater(rs["intervals"].num_rows, 0)

            # 3. credit_graph (geometry-free AND spatial with Nav + VisibilityMesh handles)
            cg_plain = bloodhound.credit_graph(bhc_path, backend="pyarrow")
            self.assertEqual(set(cg_plain.keys()), {"kill_credits", "death_responses"})
            self.assertEqual(cg_plain["kill_credits"].num_rows, 1)

            with bloodhound.Nav.open(nav_path) as nav, bloodhound.VisibilityMesh.open(mesh_path) as mesh:
                cg_spatial = bloodhound.credit_graph(bhc_path, nav=nav, mesh=mesh, backend="polars")
                self.assertEqual(cg_spatial["kill_credits"].height, 1)

                # 4. spotted_intervals using persistent VisibilityMesh handle
                # alpha (x=125, yaw=0) and bravo (x=225, yaw=180) have clear LOS (wall is at x=75)
                spots = bloodhound.spotted_intervals(bhc_path, mesh, backend="pyarrow")
                self.assertGreater(spots.num_rows, 0)
                self.assertTrue({"x", "y", "z"}.issubset(set(spots.column_names)))

                # 5. raycast_field using persistent VisibilityMesh handle (looking +X toward wall at x=75 from x=25)
                depths = mesh.raycast_field((25.0, 0.0, 0.0), yaw=0.0, pitch=0.0, n_az=4, n_el=2, fov_h=40.0, fov_v=20.0, max_dist=500.0)
                self.assertEqual(len(depths), 8)
                self.assertTrue(all(45.0 < d < 65.0 for d in depths))
                raw_depths = bloodhound.raycast_field(mesh, (25.0, 0.0, 0.0), yaw=0.0, pitch=0.0, n_az=4, n_el=2, fov_h=40.0, fov_v=20.0, max_dist=500.0, raw=True)
                self.assertIsInstance(raw_depths, bytes)
                self.assertEqual(len(raw_depths), 32)

            # 6. round_buy_states
            buys = bloodhound.round_buy_states(bhc_path, backend="pyarrow")
            self.assertEqual(set(buys.keys()), {"player_buys", "team_buys", "drop_edges"})
            self.assertGreater(buys["player_buys"].num_rows, 0)

            # 7. shot_outcome_ledger
            shots = bloodhound.shot_outcome_ledger(bhc_path, backend="pyarrow")
            self.assertEqual(set(shots.keys()), {"outcomes", "bursts"})
            self.assertEqual(shots["outcomes"].num_rows, 1)
            self.assertEqual(shots["outcomes"].column("kill").to_pylist(), [True])
            self.assertEqual(shots["bursts"].num_rows, 1)

            # 8. utility_effect_ledger
            util = bloodhound.utility_effect_ledger(bhc_path, backend="pyarrow")
            self.assertEqual(set(util.keys()), {"effects", "pairwise_matrix"})
            self.assertGreaterEqual(util["effects"].num_rows, 1)
            self.assertGreater(util["pairwise_matrix"].num_rows, 0)

            # 9. map_space_info
            builtins = bloodhound.map_space_info("")
            self.assertIn("de_mirage", builtins["builtin_maps"])
            ms = bloodhound.map_space_info(
                "de_mirage",
                pos=(0.0, 0.0, 0.0),
                blast_origin=(100.0, 0.0, 0.0),
                c4_radius=500.0,
                armor=100,
            )
            self.assertEqual(ms["map_name"], "de_mirage")
            self.assertIn("query", ms)
            self.assertEqual(len(ms["query"]["radar"]), 2)
            expected_c4 = 0.5 * 450.7 * math.exp(-(((100.0 - 75.68) / 789.2) ** 2))
            self.assertAlmostEqual(ms["query"]["c4_damage"], expected_c4, places=3)
            with self.assertRaises(bloodhound.BloodhoundError):
                bloodhound.map_space_info("de_nonexistent_map")

            # 10. director_plan (causal and lookahead)
            plan_causal = bloodhound.director_plan(bhc_path, lookahead_ticks=0)
            self.assertEqual(plan_causal["map_name"], "de_mirage")
            self.assertEqual(plan_causal["lookahead_ticks"], 0)
            self.assertGreater(len(plan_causal["cuts"]), 0)
            self.assertIn("demo_gototick", plan_causal["cs2_console"])
            self.assertIn("mirv_cmd clear", plan_causal["hlae_script"])
            plan_la = bloodhound.director_plan(bhc_path, lookahead_ticks=128)
            self.assertEqual(plan_la["lookahead_ticks"], 128)

    def test_profile_and_trace_apis_are_pii_free(self) -> None:
        if self.lib_path is None:
            self.skipTest("libbloodhound shared library not built")

        def pb_varint(out: bytearray, v: int) -> None:
            while v >= 128:
                out.append((v & 0x7F) | 0x80)
                v >>= 7
            out.append(v)

        def pb_bytes(out: bytearray, field_num: int, payload: bytes) -> None:
            pb_varint(out, (field_num << 3) | 2)
            pb_varint(out, len(payload))
            out += payload

        def pb_u64(out: bytearray, field_num: int, v: int) -> None:
            pb_varint(out, field_num << 3)
            pb_varint(out, v)

        def push_cmd(out: bytearray, cmd: int, tick: int, body: bytes) -> None:
            pb_varint(out, cmd)
            pb_varint(out, tick)
            pb_varint(out, len(body))
            out += body

        def make_synthetic_demo() -> bytes:
            d = bytearray(b"PBDEMS2\x00" + b"\x00" * 8)
            fh = bytearray()
            pb_bytes(fh, 1, b"PBDEMS2")
            pb_bytes(fh, 5, b"de_mirage")
            pb_u64(fh, 8, 14001)
            push_cmd(d, 1, 0, bytes(fh))

            st = bytearray()
            pb_bytes(st, 2, b"CBaseEntity")
            pb_bytes(st, 2, b"int32")
            pb_bytes(st, 2, b"m_iHealth")
            fld = bytearray()
            pb_u64(fld, 1, 1)
            pb_u64(fld, 2, 2)
            pb_bytes(st, 3, bytes(fld))
            ser = bytearray()
            pb_u64(ser, 1, 0)
            pb_u64(ser, 3, 0)
            pb_bytes(st, 1, bytes(ser))
            st_inner = bytearray()
            pb_varint(st_inner, len(st))
            st_inner += st
            st_wrap = bytearray()
            pb_bytes(st_wrap, 1, bytes(st_inner))
            push_cmd(d, 4, 0, bytes(st_wrap))

            entry = bytearray()
            pb_u64(entry, 1, 7)
            pb_bytes(entry, 2, b"CBaseEntity")
            pb_bytes(entry, 3, b"CBaseEntity")
            ci = bytearray()
            pb_bytes(ci, 1, bytes(entry))
            push_cmd(d, 5, 0, bytes(ci))

            push_cmd(d, 3, 0, b"")  # DEM_SYNC_TICK
            push_cmd(d, 13, 20, b"")  # DEM_FULL_PACKET
            push_cmd(d, 0, 20, b"")  # DEM_STOP
            return bytes(d)

        demo_bytes = make_synthetic_demo()
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.parse_profile_bytes(b"")

        p_prof = bloodhound.parse_profile_bytes(demo_bytes, datasets="all", workers=2)
        for key in (
            "prep_ns",
            "keyframe_scan_ns",
            "parse_ns",
            "merge_ns",
            "stats_ns",
            "l2_ns",
            "worker_count",
            "worker_min_ns",
            "worker_p50_ns",
            "worker_max_ns",
            "straggler_ratio",
            "fallback_sequential",
            "input_bytes",
            "decompressed_bytes",
            "entity_updates",
            "fast_skips_limit0",
            "peak_scratch_bytes",
        ):
            self.assertIn(key, p_prof)
        self.assertEqual(p_prof["input_bytes"], len(demo_bytes))
        self.assertTrue(p_prof["fallback_sequential"])
        for forbidden in ("path", "demo", "steamid", "player", "de_mirage"):
            self.assertNotIn(forbidden, json.dumps(p_prof))

        with tempfile.TemporaryDirectory(prefix="bh-py-prof-") as td:
            td_p = Path(td)
            dem_path = td_p / "secret_match_name.dem"
            dem_path.write_bytes(demo_bytes)
            nav_path = td_p / "test.nav"
            nav_path.write_bytes(_make_synthetic_nav_v30())
            mesh_path = td_p / "test.mesh"
            mesh_path.write_bytes(_make_synthetic_mesh_wall(75.0))
            bhc_path = td_p / "test.bhc"
            bhc_raw = _make_synthetic_bhc_v2()
            bhc_path.write_bytes(bhc_raw)

            p_file = bloodhound.parse_profile(dem_path, datasets="all", workers=2)
            self.assertEqual(p_file["input_bytes"], len(demo_bytes))
            self.assertNotIn("secret_match_name", json.dumps(p_file))

            trace = bloodhound.parse_trace(dem_path, datasets="all", workers=2)
            self.assertIn("traceEvents", trace)
            self.assertGreater(len(trace["traceEvents"]), 0)
            self.assertNotIn("secret_match_name", json.dumps(trace))

            with bloodhound.SchemaCache() as sc:
                sc_prof = sc.profile()
                self.assertEqual(sc_prof["schema_cache_hits"], 0)
                self.assertEqual(sc_prof["schema_cache_misses"], 0)
                self.assertEqual(len(sc_prof["ext_bytes_by_tag"]), 12)

            with bloodhound.CacheView.open(bhc_path) as view:
                cv_prof = view.profile()
                self.assertEqual(cv_prof["total_bytes"], len(bhc_raw))
                self.assertEqual(len(cv_prof["ext_bytes_by_tag"]), 12)
                self.assertNotIn("test.bhc", json.dumps(cv_prof))

            with bloodhound.VisibilityMesh.open(mesh_path) as mesh:
                rays = [((0.0, 0.0, 0.0), (150.0, 0.0, 0.0)), ((0.0, 0.0, 0.0), (50.0, 0.0, 0.0))]
                mp = mesh.occluded_profile(rays)
                self.assertGreater(mp["tri_quads_tested"], 0)

            with bloodhound.Nav.open(nav_path) as nav:
                np_dijk = nav.find_path_profile(1, 3, weight="distance")
                self.assertGreater(np_dijk["dijkstra_pops"], 0)
                with nav.build_alt() as alt:
                    np_alt = nav.find_path_profile(1, 3, weight="distance", alt=alt)
                    self.assertGreater(np_alt["dijkstra_pops"], 0)
                    self.assertGreaterEqual(np_alt["alt_pruned_count"], 0)

    def test_live_demo_if_configured(self) -> None:
        demo = os.environ.get("BLOODHOUND_TEST_DEMO")
        if not demo or self.lib_path is None:
            self.skipTest("set BLOODHOUND_TEST_DEMO and build cabi to run live demo tests")

        info = bloodhound.demo_info(demo)
        self.assertIn("header", info)
        self.assertIn("map_name", info["header"])
        self.assertGreater(len(info["rounds"]), 0)
        self.assertGreater(len(info["players"]), 0)

        ipc_tables = bloodhound.parse_match(demo, backend="ipc")
        self.assertEqual(set(ipc_tables.keys()), set(bloodhound.ALL_DATASETS))

        mech_tables = bloodhound.parse_match(demo, preset="mechanics", backend="ipc")
        self.assertIn("shot_contexts", mech_tables)
        self.assertIn("grenade_throws", mech_tables)

        subset = bloodhound.parse_match(demo, datasets=["rounds", "kills"], backend="ipc")
        self.assertEqual(set(subset.keys()), {"rounds", "kills"})

        with bloodhound.SchemaCache() as sc:
            batch = bloodhound.parse_batch(
                [demo, "/nonexistent/missing.dem"],
                datasets=["rounds"],
                backend="ipc",
                schema_cache=sc,
            )
            self.assertEqual(len(batch), 2)
            self.assertTrue(batch[0].ok)
            self.assertFalse(batch[1].ok)
            self.assertTrue(batch[1].error)
            self.assertGreater(len(sc), 0)

        # In-memory bytes API matches path-based API.
        raw_bytes = Path(demo).read_bytes()
        mem_tables = bloodhound.parse_match_bytes(raw_bytes, datasets=["rounds", "kills"], backend="ipc")
        self.assertEqual(mem_tables, subset)

        events = bloodhound.read_events(demo, filter=["round_start", "player_death"])
        self.assertIsInstance(events, list)

        try:
            import pyarrow as pa
        except ImportError:
            pass
        else:
            with bloodhound.arrow_stream(demo, "rounds") as r_stream:
                pa_rounds_stream = pa.table(r_stream)
            self.assertEqual(pa_rounds_stream.num_rows, len(info["rounds"]))

            pa_tables = bloodhound.parse_match(demo, backend="pyarrow")
            self.assertEqual(pa_tables["rounds"].num_rows, len(info["rounds"]))
            self.assertEqual(set(pa_tables.keys()), set(bloodhound.ALL_DATASETS))
            self.assertEqual(pa_tables["snapshots"].num_columns, 40)
            self.assertIn("inventory", pa_tables["snapshots"].column_names)
            pa_inv = bloodhound.parse_match(
                demo, datasets=["snapshots"], with_inventory=True, backend="pyarrow"
            )
            inv_col = pa_inv["snapshots"].column("inventory")
            self.assertGreater(inv_col.length() - inv_col.null_count, 0)

        try:
            import polars as pl
        except ImportError:
            pass
        else:
            with bloodhound.arrow_stream(demo, "rounds") as r_stream:
                pl_rounds_stream = r_stream.to_polars()
            self.assertEqual(pl_rounds_stream.height, len(info["rounds"]))

            pl_tables = bloodhound.parse_match(demo, backend="polars")
            self.assertEqual(pl_tables["rounds"].height, len(info["rounds"]))
            self.assertEqual(set(pl_tables.keys()), set(bloodhound.ALL_DATASETS))

    def test_zero_copy_gc_and_determinism(self) -> None:
        demo = os.environ.get("BLOODHOUND_TEST_DEMO")
        if not demo or self.lib_path is None:
            self.skipTest("set BLOODHOUND_TEST_DEMO and build cabi to run GC stress tests")

        # Verify 1w and default-worker IPC bundles are byte-identical.
        t_1w = bloodhound.parse_match(demo, workers=1, backend="ipc")
        t_par = bloodhound.parse_match(demo, workers=0, backend="ipc")
        self.assertEqual(t_1w, t_par)

        # Verify repeated parse + GC cycles have zero leaks/double-frees,
        # and retained Arrow tables remain readable after other references drop.
        try:
            import pyarrow  # noqa: F401
        except ImportError:
            return
        retained = []
        for i in range(6):
            tbls = bloodhound.parse_match(demo, backend="pyarrow")
            if i == 0:
                retained.append(tbls["snapshots"])
                retained.append(tbls["grenades"])
            del tbls
            gc.collect()
        self.assertGreater(retained[0].num_rows, 0)
        self.assertGreater(retained[1].num_rows, 0)
        _ = retained[0].column("tick").to_pylist()
        _ = retained[1].column("x").to_pylist()
        del retained
        gc.collect()

        batch = bloodhound.parse_batch([demo, "/nonexistent/missing.dem"], backend="pyarrow")
        self.assertTrue(batch[0].ok)
        self.assertFalse(batch[1].ok)
        snaps = batch[0].tables["snapshots"]
        del batch
        gc.collect()
        self.assertGreater(snaps.num_rows, 0)
        _ = snaps.column("health").to_pylist()
        del snaps
        gc.collect()

        try:
            import polars  # noqa: F401
        except ImportError:
            return
        df_snaps = bloodhound.parse_match(demo, datasets=["snapshots"], backend="polars")["snapshots"]
        gc.collect()
        self.assertGreater(df_snaps.height, 0)
        self.assertEqual(len(df_snaps["health"]), df_snaps.height)


if __name__ == "__main__":
    unittest.main()
