#!/usr/bin/env python3
"""Verify 100% row-by-row, column-by-column parity across all 15 awpy datasets."""
import argparse
import json
import math
import os
import struct
import sys

SCHEMAS = {
    "rounds": [
        "round_num", "start_tick", "freeze_end_tick", "end_tick", "official_end_tick",
        "winner", "winner_side", "reason", "reason_name", "is_knife_round",
    ],
    "players": ["steamid", "name", "side", "team_clan_name"],
    "kills": [
        "tick", "attacker_steamid", "victim_steamid", "assister_steamid", "weapon",
        "headshot", "assist_flash", "hitgroup", "is_trade", "victim_traded",
    ],
    "damages": [
        "tick", "attacker_steamid", "victim_steamid", "weapon", "dmg_health",
        "dmg_armor", "hitgroup", "health_pre", "health_post",
    ],
    "bomb": ["tick", "event", "steamid", "bombsite"],
    "blinds": ["tick", "attacker_steamid", "victim_steamid", "duration"],
    "shots": [
        "tick", "entity_id", "entity_serial", "steamid", "name", "side",
        "x", "y", "z", "pitch", "yaw", "weapon", "scoped", "inaccuracy",
        "num_bullets_remaining",
    ],
    "grenades": [
        "tick", "thrower_name", "thrower_steamid", "thrower_side", "type",
        "entity_id", "entity_serial", "x", "y", "z", "start_tick", "end_tick",
    ],
    "fires": ["start_tick", "end_tick", "entity_id", "entity_serial", "thrower_steamid"],
    "smokes": ["start_tick", "end_tick", "entity_id", "entity_serial", "thrower_steamid"],
    "item_events": ["tick", "action", "steamid", "item", "cost"],
    "chat": ["tick", "entity_index", "name", "message", "channel"],
    "round_economy": ["round_num", "side", "equipment_value", "buy_type", "n_players"],
    "player_stats": [
        "steamid", "name", "rounds_played", "kills", "deaths", "assists",
        "flash_assists", "headshot_kills", "opening_kills", "opening_deaths",
        "traded_deaths", "multikill_2k", "multikill_3k", "multikill_4k",
        "multikill_5k", "kast", "adr", "clutches_played", "clutches_won",
        "clutch_1v1", "clutch_1v2", "clutch_1v3", "clutch_1v4", "clutch_1v5",
        "utility_damage", "flashes_thrown", "enemies_flashed", "flash_duration_dealt",
    ],
    "snapshots_64": [
        "tick", "steamid", "name", "side", "x", "y", "z",
        "velocity_x", "velocity_y", "velocity_z", "velocity", "pitch", "yaw",
        "health", "armor", "has_helmet", "has_defuser", "has_bomb",
        "active_weapon", "primary_weapon", "secondary_weapon",
        "fire_grenades", "smoke_grenades", "he_grenades", "flashbangs",
        "decoy_grenades", "equipment_value", "equipment_value_round_start",
        "money", "is_crouched", "is_walking", "is_jumping", "is_in_bomb_zone",
        "is_scoped", "is_defusing", "is_blinded", "flash_duration",
    ],
}

FULL_SNAPSHOT_EXTRA_COLS = ["is_reloading", "is_silent_reloading", "inventory"]


def build_schemas(full_snapshots=False):
    schemas = {k: list(v) for k, v in SCHEMAS.items()}
    if full_snapshots:
        schemas["snapshots_64"].extend(FULL_SNAPSHOT_EXTRA_COLS)
    return schemas


def vals_eq(oval, bstr, exact_floats=False):
    if oval is None:
        return bstr in ("", "null")
    if isinstance(oval, bool):
        return bstr.lower() == ("true" if oval else "false")
    if isinstance(oval, float):
        if bstr in ("", "null"):
            return False
        bf = float(bstr)
        if math.isnan(oval) and math.isnan(bf):
            return True
        if exact_floats:
            return oval == bf
        return math.isclose(oval, bf, rel_tol=1e-4, abs_tol=1e-3)
    if isinstance(oval, int):
        if bstr in ("", "null"):
            return False
        return int(bstr) == oval
    return str(oval) == bstr


def arrow_vals_eq(oval, aval, exact_floats=False, is_f32=False):
    if oval is None:
        return aval is None
    if aval is None:
        return False
    if isinstance(oval, bool):
        return isinstance(aval, bool) and aval == oval
    if isinstance(oval, float):
        if not isinstance(aval, (int, float)) or isinstance(aval, bool):
            return False
        af = float(aval)
        if math.isnan(oval) and math.isnan(af):
            return True
        if exact_floats:
            if is_f32:
                try:
                    return struct.pack("<f", oval) == struct.pack("<f", af)
                except OverflowError:
                    return False
            return oval == af
        return math.isclose(oval, af, rel_tol=1e-4, abs_tol=1e-3)
    if isinstance(oval, int):
        return isinstance(aval, int) and not isinstance(aval, bool) and aval == oval
    return str(oval) == str(aval)


def read_arrow_table(path):
    import pyarrow as pa
    with pa.memory_map(path, "r") as source:
        try:
            return pa.ipc.open_file(source).read_all()
        except pa.ArrowInvalid:
            source.seek(0)
            return pa.ipc.open_stream(source).read_all()


def find_arrow_file(arrow_dir, name):
    primary = os.path.join(arrow_dir, name + ".arrow")
    if os.path.exists(primary):
        return primary
    if name == "snapshots_64":
        alt = os.path.join(arrow_dir, "snapshots.arrow")
        if os.path.exists(alt):
            return alt
    return primary


def unescape_tsv(s):
    if "\\" not in s:
        return s
    out = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt == "t":
                out.append("\t")
                i += 2
                continue
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "r":
                out.append("\r")
                i += 2
                continue
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
        out.append(c)
        i += 1
    return "".join(out)


def verify_tsv(oracle_dir, d1_dir, dpar_dir, schemas, exact_floats=False):
    byte_diffs = 0
    for name in schemas:
        f = name + ".tsv"
        b1 = open(os.path.join(d1_dir, f), "rb").read()
        bp = open(os.path.join(dpar_dir, f), "rb").read()
        if b1 != bp:
            print(f"FAIL: 1w != par in {f} ({len(b1)} vs {len(bp)} bytes)")
            byte_diffs += 1
    print(f"1w == par byte-identical check: {len(schemas) - byte_diffs}/{len(schemas)} TSVs")

    grand_diffs = 0
    grand_rows = 0
    grand_fields = 0
    for name, cols in schemas.items():
        with open(os.path.join(oracle_dir, name + ".json"), "r", encoding="utf-8") as fh:
            o = json.load(fh)
        with open(os.path.join(dpar_dir, name + ".tsv"), "r", encoding="utf-8") as fh:
            lines = fh.readlines()
        if len(o) != len(lines):
            print(f"  LEN MISMATCH {name}: oracle={len(o)} bloodhound={len(lines)}")
            grand_diffs += abs(len(o) - len(lines)) + 1
            continue
        diffs = 0
        for i, (orow, line) in enumerate(zip(o, lines)):
            brow = line.rstrip("\n").split("\t")
            if len(brow) != len(cols):
                if diffs < 5:
                    print(f"  WIDTH MISMATCH {name}[{i}]: expected={len(cols)} actual={len(brow)}")
                diffs += 1
                continue
            for ci, col in enumerate(cols):
                ov = orow[col]
                bv = brow[ci]
                try:
                    equal = vals_eq(ov, bv, exact_floats)
                    if not equal and isinstance(ov, str) and "\\" in bv:
                        equal = ov == unescape_tsv(bv)
                except ValueError:
                    equal = False
                if not equal:
                    if diffs < 5:
                        print(f"  DIFF {name}[{i}].{col}: oracle={ov!r} bloodhound={bv!r}")
                    diffs += 1
        print(f"  {name:16s}: rows={len(lines):6d}  cols={len(cols):2d}  diffs={diffs}")
        grand_diffs += diffs
        grand_rows += len(lines)
        grand_fields += len(lines) * len(cols)

    print(f"PARITY TOTAL: {grand_rows} rows, {grand_fields} fields across {len(schemas)} datasets -> {grand_diffs} diffs")
    return grand_diffs, byte_diffs


def verify_arrow(oracle_dir, arrow_dir, schemas, exact_floats=False):
    try:
        import pyarrow as pa
    except ImportError:
        print("FAIL: --arrow-dir requires pyarrow to be installed", file=sys.stderr)
        return 1

    pa_types = getattr(pa, "types", None)
    grand_diffs = 0
    grand_rows = 0
    grand_fields = 0
    print(f"Arrow IPC parity check: {arrow_dir}")
    for name, cols in schemas.items():
        with open(os.path.join(oracle_dir, name + ".json"), "r", encoding="utf-8") as fh:
            o = json.load(fh)
        apath = find_arrow_file(arrow_dir, name)
        if not os.path.exists(apath):
            print(f"  MISSING {name}: {apath}")
            grand_diffs += len(o) + 1
            continue
        table = read_arrow_table(apath)
        if table.num_rows != len(o):
            print(f"  LEN MISMATCH {name}: oracle={len(o)} arrow={table.num_rows}")
            grand_diffs += abs(len(o) - table.num_rows) + 1
            continue
        missing_cols = [c for c in cols if c not in table.column_names]
        if missing_cols:
            print(f"  MISSING COLS {name}: {missing_cols}")
            grand_diffs += len(missing_cols)
            continue
        diffs = 0
        col_data = {}
        col_is_f32 = {}
        for c in cols:
            col = table.column(c)
            col_data[c] = col.to_pylist()
            ctype = getattr(col, "type", None)
            col_is_f32[c] = bool(pa_types is not None and ctype is not None and pa_types.is_float32(ctype))
        for i, orow in enumerate(o):
            for c in cols:
                ov = orow[c]
                av = col_data[c][i]
                if not arrow_vals_eq(ov, av, exact_floats, is_f32=col_is_f32[c]):
                    if diffs < 5:
                        print(f"  DIFF {name}[{i}].{c}: oracle={ov!r} arrow={av!r}")
                    diffs += 1
        print(f"  {name:16s}: rows={table.num_rows:6d}  cols={len(cols):2d}  diffs={diffs}")
        grand_diffs += diffs
        grand_rows += table.num_rows
        grand_fields += table.num_rows * len(cols)

    print(f"ARROW PARITY TOTAL: {grand_rows} rows, {grand_fields} fields across {len(schemas)} datasets -> {grand_diffs} diffs")
    return grand_diffs


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Verify row-by-row, column-by-column parity across all 15 awpy datasets."
    )
    parser.add_argument("oracle_dir", help="Directory containing serial awpy JSON dumps")
    parser.add_argument("bloodhound_1w_dir", nargs="?", help="Directory containing 1-worker Bloodhound TSV dumps")
    parser.add_argument("bloodhound_par_dir", nargs="?", help="Directory containing parallel Bloodhound TSV dumps")
    parser.add_argument("--exact-floats", action="store_true", help="Require exact float equality")
    parser.add_argument(
        "--full-snapshots",
        action="store_true",
        help="Also verify is_reloading, is_silent_reloading, and inventory on snapshots_64",
    )
    parser.add_argument("--arrow-dir", help="Verify Arrow IPC (.arrow) exports in this directory")
    args = parser.parse_args(argv)

    has_1w = args.bloodhound_1w_dir is not None
    has_par = args.bloodhound_par_dir is not None
    if has_1w != has_par:
        parser.error("bloodhound_1w_dir and bloodhound_par_dir must be provided together")
    if not has_1w and not args.arrow_dir:
        parser.error("Provide <bloodhound_1w_dir> <bloodhound_par_dir> and/or --arrow-dir <dir>")
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    schemas = build_schemas(full_snapshots=args.full_snapshots)

    total_diffs = 0
    byte_diffs = 0
    if args.bloodhound_1w_dir and args.bloodhound_par_dir:
        d, b = verify_tsv(
            args.oracle_dir, args.bloodhound_1w_dir, args.bloodhound_par_dir, schemas, args.exact_floats
        )
        total_diffs += d
        byte_diffs += b
    if args.arrow_dir:
        total_diffs += verify_arrow(args.oracle_dir, args.arrow_dir, schemas, args.exact_floats)

    sys.exit(0 if (total_diffs == 0 and byte_diffs == 0) else 1)


if __name__ == "__main__":
    main()
