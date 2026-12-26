#!/usr/bin/env python3
"""Verify 100% row-by-row, column-by-column parity across all 15 awpy datasets."""
import json
import math
import os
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


def main():
    if len(sys.argv) != 4 and not (len(sys.argv) == 5 and sys.argv[4] == "--exact-floats"):
        print("Usage: verify_parity.py <oracle_dir> <bloodhound_1w_dir> <bloodhound_par_dir> [--exact-floats]", file=sys.stderr)
        sys.exit(2)

    exact_floats = len(sys.argv) == 5
    oracle_dir, d1_dir, dpar_dir = sys.argv[1:4]
    byte_diffs = 0
    for name in SCHEMAS:
        f = name + ".tsv"
        b1 = open(os.path.join(d1_dir, f), "rb").read()
        bp = open(os.path.join(dpar_dir, f), "rb").read()
        if b1 != bp:
            print(f"FAIL: 1w != par in {f} ({len(b1)} vs {len(bp)} bytes)")
            byte_diffs += 1
    print(f"1w == par byte-identical check: {len(SCHEMAS) - byte_diffs}/{len(SCHEMAS)} TSVs")

    grand_diffs = 0
    grand_rows = 0
    grand_fields = 0
    for name, cols in SCHEMAS.items():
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

    print(f"PARITY TOTAL: {grand_rows} rows, {grand_fields} fields across 15 datasets -> {grand_diffs} diffs")
    sys.exit(0 if (grand_diffs == 0 and byte_diffs == 0) else 1)


if __name__ == "__main__":
    main()
