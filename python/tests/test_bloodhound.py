"""Unit and integration tests for the Bloodhound Python bindings."""

from __future__ import annotations

import os
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import bloodhound  # noqa: E402


class TestPurePythonHelpers(unittest.TestCase):
    def test_datasets_to_flags(self) -> None:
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
        inv = bloodhound.datasets_to_flags(["rounds"], with_inventory=True)
        self.assertTrue(inv & bloodhound.DS_SNAPSHOTS)
        self.assertTrue(inv & bloodhound.DS_SNAP_INVENTORY)
        with self.assertRaises(ValueError):
            bloodhound.datasets_to_flags(["not_a_dataset"])
        with self.assertRaises(ValueError):
            bloodhound.datasets_to_flags([])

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
        self.assertEqual(bloodhound.abi_version(), 1)
        with self.assertRaises(bloodhound.BloodhoundError) as ctx:
            bloodhound.demo_info("/nonexistent/bloodhound-missing.dem")
        self.assertIn("failed", str(ctx.exception).lower())
        with self.assertRaises(bloodhound.BloodhoundError):
            bloodhound.parse_match_bytes(b"")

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

        subset = bloodhound.parse_match(demo, datasets=["rounds", "kills"], backend="ipc")
        self.assertEqual(set(subset.keys()), {"rounds", "kills"})

        batch = bloodhound.parse_batch(
            [demo, "/nonexistent/missing.dem"],
            datasets=["rounds"],
            backend="ipc",
        )
        self.assertEqual(len(batch), 2)
        self.assertTrue(batch[0].ok)
        self.assertFalse(batch[1].ok)
        self.assertTrue(batch[1].error)

        # In-memory bytes API matches path-based API.
        raw_bytes = Path(demo).read_bytes()
        mem_tables = bloodhound.parse_match_bytes(raw_bytes, datasets=["rounds", "kills"], backend="ipc")
        self.assertEqual(mem_tables, subset)

        try:
            import pyarrow  # noqa: F401
        except ImportError:
            pass
        else:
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
            import polars  # noqa: F401
        except ImportError:
            pass
        else:
            pl_tables = bloodhound.parse_match(demo, backend="polars")
            self.assertEqual(pl_tables["rounds"].height, len(info["rounds"]))
            self.assertEqual(set(pl_tables.keys()), set(bloodhound.ALL_DATASETS))

    def test_zero_copy_gc_and_determinism(self) -> None:
        demo = os.environ.get("BLOODHOUND_TEST_DEMO")
        if not demo or self.lib_path is None:
            self.skipTest("set BLOODHOUND_TEST_DEMO and build cabi to run GC stress tests")

        import gc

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
        # Force validation read of retained zero-copy Arrow columns post-GC.
        _ = retained[0].column("tick").to_pylist()
        _ = retained[1].column("x").to_pylist()
        del retained
        gc.collect()

        # Verify batch zero-copy pyarrow tables remain valid after list slice drop.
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

        # Verify polars zero-copy path still valid after GC.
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
