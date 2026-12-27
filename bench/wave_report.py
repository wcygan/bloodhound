"""Compare matching waves or uninstrumented batch runs from waves.py.

Excludes the warmup pair (rep 0), validates complete wave series, separates
resident and partly-resident series, keeps high-page-in observations visible,
never discards slowdowns solely on effective core ratios, and emits calibrated
PASS / INVESTIGATE / INCONCLUSIVE outcomes without file paths or PII.
"""

import argparse
import json
from statistics import median

from waves import PHASES, WINDOW_SIZE

SCHEMA_VERSION = 1
DEFAULT_GAP_THRESHOLD = 0.25
DEFAULT_CPU_GAP_THRESHOLD = 0.10
DEFAULT_CORE_TOLERANCE = 0.05
DEFAULT_MAX_RESIDENT_PAGEINS = 2
DEFAULT_MIN_COMPARABLE_PAIRS = 5
DEFAULT_BATCH_GAP_THRESHOLD = 0.10
REQUIRED_PHASE_METRICS = ("ns", "user_ns", "system_ns", "pageins")


def _is_nonneg_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _is_pos_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _schedule_key(record):
    schedule = record.get("load_schedule")
    if schedule is None:
        return None
    if not isinstance(schedule, dict):
        raise ValueError("invalid load_schedule")
    return (schedule.get("competitors", 0), schedule.get("period", 0))


def _validate_waves(record, total_count, window_size, instrumented):
    waves = record.get("waves")
    if not isinstance(waves, list):
        raise ValueError("waves must be a list")
    if not instrumented:
        if waves:
            raise ValueError("uninstrumented record must not contain wave entries")
        return ()
    expected = [
        (first, min(window_size, total_count - first))
        for first in range(0, total_count, window_size)
    ]
    if not waves or len(waves) != len(expected):
        raise ValueError(
            f"incomplete wave series: expected {len(expected)} waves for {total_count} inputs, "
            f"got {len(waves)}"
        )
    layout = []
    for wave, (exp_first, exp_count) in zip(waves, expected):
        if not isinstance(wave, dict):
            raise ValueError("wave entry must be an object")
        first = wave.get("first")
        count = wave.get("count")
        competitors = wave.get("competitors")
        if (first, count) != (exp_first, exp_count):
            raise ValueError(
                f"invalid wave range: expected ({exp_first}, {exp_count}), got ({first}, {count})"
            )
        if not isinstance(competitors, int) or isinstance(competitors, bool) or competitors < 0:
            raise ValueError("invalid wave competitors count")
        phases = wave.get("phases")
        if not isinstance(phases, dict):
            raise ValueError(f"wave {first} missing phases")
        for phase_name in PHASES[1:]:
            phase = phases.get(phase_name)
            if not isinstance(phase, dict):
                raise ValueError(f"wave {first} missing phase {phase_name}")
            for metric in REQUIRED_PHASE_METRICS:
                if metric not in phase or not _is_nonneg_number(phase[metric]):
                    raise ValueError(f"wave {first} phase {phase_name} invalid metric {metric}")
        layout.append((first, count, competitors))
    return tuple(layout)


def pairs(records):
    """Validate records and return alternating measured (baseline, candidate) pairs."""
    records = list(records)
    if not records:
        raise ValueError("empty measurement log")
    groups = {}
    signature = None
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("record must be an object")
        rep = record["rep"]
        side = record["side"]
        total = record["total"]
        instrumented = record.get("instrumented", True)
        if not isinstance(instrumented, bool):
            raise ValueError("instrumented flag must be boolean")
        total_count = total.get("count")
        if not _is_pos_int(total_count):
            raise ValueError("total.count must be a positive integer")
        window_size = record.get("window_size", WINDOW_SIZE)
        if not _is_pos_int(window_size):
            raise ValueError("window_size must be a positive integer")
        if not instrumented:
            wall_ns = total.get("wall_ns")
            if not _is_nonneg_number(wall_ns) or wall_ns <= 0:
                raise ValueError("uninstrumented total.wall_ns must be positive")
        wave_layout = _validate_waves(record, total_count, window_size, instrumented)
        key = (
            instrumented,
            record["workers"],
            *(total[k] for k in ("count", "bytes", "snapshots", "kills", "hits", "misses")),
            _schedule_key(record),
            wave_layout,
        )
        if signature is None:
            signature = key
        if key != signature or side not in (0, 1) or side in groups.setdefault(rep, {}):
            raise ValueError("incompatible or duplicate runs")
        groups[rep][side] = record
    if len(groups) < 2 or set(groups) != set(range(len(groups))) or any(
            len(g) != 2 for g in groups.values()):
        raise ValueError("expected warmup and complete consecutive pairs")
    for side in (0, 1):
        if len({g[side]["revision"] for g in groups.values()}) != 1:
            raise ValueError("revision changed between pairs")
    return [(groups[i][0], groups[i][1]) for i in range(1, len(groups))]


def cpu(phase):
    return phase["user_ns"] + phase["system_ns"]


def cores(phase):
    if phase["ns"] <= 0:
        return 0.0
    return cpu(phase) / phase["ns"]


def _ratio_within(a, b, tolerance):
    hi, lo = max(a, b), min(a, b)
    if hi == 0:
        return True
    if lo == 0:
        return False
    return hi <= (1.0 + tolerance) * lo


def _rel_change(base, cand):
    if base == 0:
        return None
    return (cand - base) / base


def decode_pairs(runs):
    for left, right in runs:
        for a, b in zip(left["waves"], right["waves"]):
            yield left["rep"], a["first"], a["phases"]["decode"], b["phases"]["decode"]


def classify_residency(runs, max_resident_pageins=DEFAULT_MAX_RESIDENT_PAGEINS):
    """Classify a series as resident, partly_resident, or unknown."""
    instrumented = runs[0][0].get("instrumented", True)
    if not instrumented:
        pageins = [
            r["process"]["pageins"]
            for pair in runs for r in pair
            if isinstance(r.get("process"), dict) and "pageins" in r["process"]
        ]
        if len(pageins) != 2 * len(runs):
            return "unknown", None
        return ("resident" if max(pageins) <= max_resident_pageins else "partly_resident"), None
    max_phase_pageins = 0
    total_pageins = 0
    prepare_pageins = 0
    for pair in runs:
        for record in pair:
            for wave in record["waves"]:
                for phase_name in PHASES[1:]:
                    pi = wave["phases"][phase_name]["pageins"]
                    if pi > max_phase_pageins:
                        max_phase_pageins = pi
                    total_pageins += pi
                    if phase_name == "prepare":
                        prepare_pageins += pi
    share = (prepare_pageins / total_pageins) if total_pageins > 0 else 0.0
    residency = "resident" if max_phase_pageins <= max_resident_pageins else "partly_resident"
    return residency, share


def screen(
    runs,
    gap_threshold=DEFAULT_GAP_THRESHOLD,
    cpu_gap_threshold=DEFAULT_CPU_GAP_THRESHOLD,
    core_tolerance=DEFAULT_CORE_TOLERANCE,
    max_resident_pageins=DEFAULT_MAX_RESIDENT_PAGEINS,
):
    """Classify every decode wave pair into visible buckets in both directions.

    Effective cores (CPU / wall) are a utilization proxy and can also fall
    during internal waits, so slowdowns with unmatched cores are never dropped.
    High-page-in observations are retained in their own distinct bucket.
    """
    buckets = {
        "low_pagein_core_matched": [],
        "low_pagein_cpu_shifted": [],
        "high_pagein": [],
    }
    stalls = []
    for rep, first, a, b in decode_pairs(runs):
        a_ns, b_ns = a["ns"], b["ns"]
        a_cpu, b_cpu = cpu(a), cpu(b)
        a_cores, b_cores = cores(a), cores(b)
        a_pi, b_pi = a["pageins"], b["pageins"]
        slow_ns, fast_ns = max(a_ns, b_ns), min(a_ns, b_ns)
        wall_ratio = (slow_ns / fast_ns) if fast_ns > 0 else (None if slow_ns == 0 else float("inf"))
        if b_ns > a_ns:
            direction = "candidate_slower"
        elif a_ns > b_ns:
            direction = "baseline_slower"
        else:
            direction = "equal"

        slow_cpu, fast_cpu = max(a_cpu, b_cpu), min(a_cpu, b_cpu)
        cpu_ratio = (slow_cpu / fast_cpu) if fast_cpu > 0 else (None if slow_cpu == 0 else float("inf"))
        if b_cpu > a_cpu:
            cpu_direction = "candidate_more_cpu"
        elif a_cpu > b_cpu:
            cpu_direction = "baseline_more_cpu"
        else:
            cpu_direction = "equal"

        core_matched = _ratio_within(a_cores, b_cores, core_tolerance)
        low_pagein = max(a_pi, b_pi) <= max_resident_pageins
        is_gap = slow_ns > fast_ns and (
            fast_ns == 0 or slow_ns >= (1.0 + gap_threshold) * fast_ns
        )
        is_cpu_work_increase = fast_cpu > 0 and slow_cpu >= (1.0 + cpu_gap_threshold) * fast_cpu

        if not low_pagein:
            bucket = "high_pagein"
        elif core_matched:
            bucket = "low_pagein_core_matched"
        else:
            bucket = "low_pagein_cpu_shifted"

        notes = []
        if not low_pagein and (is_gap or is_cpu_work_increase):
            notes.append("high_pagein_residency_stall")
        if low_pagein and is_gap and not core_matched:
            notes.append("unmatched_effective_cores_possible_wait")
        if is_cpu_work_increase:
            notes.append("cpu_work_increase")

        obs = {
            "rep": rep,
            "first": first,
            "bucket": bucket,
            "baseline_ns": a_ns,
            "candidate_ns": b_ns,
            "wall_delta_pct": _rel_change(a_ns, b_ns),
            "wall_ratio": None if wall_ratio == float("inf") else wall_ratio,
            "direction": direction,
            "baseline_cpu_ns": a_cpu,
            "candidate_cpu_ns": b_cpu,
            "cpu_delta_pct": _rel_change(a_cpu, b_cpu),
            "cpu_ratio": None if cpu_ratio == float("inf") else cpu_ratio,
            "cpu_direction": cpu_direction,
            "baseline_cores": round(a_cores, 4),
            "candidate_cores": round(b_cores, 4),
            "core_matched": core_matched,
            "baseline_pageins": a_pi,
            "candidate_pageins": b_pi,
            "low_pagein": low_pagein,
            "is_gap": is_gap,
            "is_cpu_work_increase": is_cpu_work_increase,
            "notes": notes,
        }
        buckets[bucket].append(obs)
        if is_gap or is_cpu_work_increase:
            stalls.append(obs)

    def count_gaps(name):
        return sum(1 for obs in buckets[name] if obs["is_gap"])

    low_obs = buckets["low_pagein_core_matched"] + buckets["low_pagein_cpu_shifted"]
    residency, prepare_share = classify_residency(runs, max_resident_pageins=max_resident_pageins)
    counts = {
        "total_decode_pairs": sum(len(v) for v in buckets.values()),
        "low_pagein": len(low_obs),
        "low_pagein_core_matched": len(buckets["low_pagein_core_matched"]),
        "low_pagein_cpu_shifted": len(buckets["low_pagein_cpu_shifted"]),
        "high_pagein": len(buckets["high_pagein"]),
        "low_pagein_core_matched_gaps": count_gaps("low_pagein_core_matched"),
        "low_pagein_cpu_shifted_gaps": count_gaps("low_pagein_cpu_shifted"),
        "high_pagein_gaps": count_gaps("high_pagein"),
        "total_gaps": sum(1 for obs in stalls if obs["is_gap"]),
        "low_pagein_cpu_work_increases": sum(1 for obs in low_obs if obs["is_cpu_work_increase"]),
        "high_pagein_cpu_work_increases": sum(
            1 for obs in buckets["high_pagein"] if obs["is_cpu_work_increase"]
        ),
        "gaps_candidate_slower": sum(
            1 for obs in stalls if obs["is_gap"] and obs["direction"] == "candidate_slower"
        ),
        "gaps_baseline_slower": sum(
            1 for obs in stalls if obs["is_gap"] and obs["direction"] == "baseline_slower"
        ),
    }
    return {
        "buckets": buckets,
        "counts": counts,
        "stalls": stalls,
        "residency": residency,
        "prepare_pagein_share": prepare_share,
        "thresholds": {
            "gap_threshold": gap_threshold,
            "cpu_gap_threshold": cpu_gap_threshold,
            "core_tolerance": core_tolerance,
            "max_resident_pageins": max_resident_pageins,
        },
    }


def calibrate(runs, max_resident_pageins=DEFAULT_MAX_RESIDENT_PAGEINS):
    """Estimate empirical noise bounds from a same-binary control log."""
    base_rev, cand_rev = runs[0][0]["revision"], runs[0][1]["revision"]
    if base_rev != cand_rev:
        raise ValueError("calibration requires a same-binary control (baseline == candidate)")
    instrumented = runs[0][0].get("instrumented", True)
    if not instrumented:
        wall_deltas = [
            abs(b["total"]["wall_ns"] / a["total"]["wall_ns"] - 1.0)
            for a, b in runs
        ]
        max_wall = max(wall_deltas)
        return {
            "mode": "uninstrumented",
            "revision": base_rev[:12],
            "observed_pairs": len(runs),
            "observed_max_batch_wall_delta": round(max_wall, 4),
            "suggested_batch_gap_threshold": round(max(0.05, max_wall * 1.25), 3),
        }

    wall_deltas = []
    cpu_deltas = []
    core_deltas = []
    for _, _, a, b in decode_pairs(runs):
        if max(a["pageins"], b["pageins"]) > max_resident_pageins:
            continue
        fast_ns, slow_ns = min(a["ns"], b["ns"]), max(a["ns"], b["ns"])
        if fast_ns > 0:
            wall_deltas.append(slow_ns / fast_ns - 1.0)
        fast_cpu, slow_cpu = min(cpu(a), cpu(b)), max(cpu(a), cpu(b))
        if fast_cpu > 0:
            cpu_deltas.append(slow_cpu / fast_cpu - 1.0)
        ca, cb = cores(a), cores(b)
        fast_c, slow_c = min(ca, cb), max(ca, cb)
        if fast_c > 0:
            core_deltas.append(slow_c / fast_c - 1.0)

    if not wall_deltas:
        raise ValueError("no low-page-in decode pairs available for calibration")
    max_wall = max(wall_deltas)
    max_cpu = max(cpu_deltas) if cpu_deltas else 0.0
    max_core = max(core_deltas) if core_deltas else 0.0
    return {
        "mode": "instrumented",
        "revision": base_rev[:12],
        "observed_low_pagein_pairs": len(wall_deltas),
        "observed_max_wall_gap": round(max_wall, 4),
        "observed_max_cpu_delta": round(max_cpu, 4),
        "observed_max_core_delta": round(max_core, 4),
        "suggested_gap_threshold": round(max(0.05, max_wall * 1.25), 3),
        "suggested_cpu_gap_threshold": round(max(0.05, max_cpu * 1.25), 3),
        "suggested_core_tolerance": round(max(0.02, max_core * 1.25), 3),
    }


def _phase_medians(runs):
    rows = {}
    for name in PHASES[1:]:
        def measure(record, metric):
            return sum(metric(w["phases"][name]) for w in record["waves"])
        rows[name] = {
            "baseline_wall_ms": round(median(measure(p[0], lambda x: x["ns"] / 1e6) for p in runs), 3),
            "candidate_wall_ms": round(median(measure(p[1], lambda x: x["ns"] / 1e6) for p in runs), 3),
            "baseline_cpu_ms": round(median(measure(p[0], lambda x: cpu(x) / 1e6) for p in runs), 3),
            "candidate_cpu_ms": round(median(measure(p[1], lambda x: cpu(x) / 1e6) for p in runs), 3),
            "baseline_pageins": round(median(measure(p[0], lambda x: x["pageins"]) for p in runs), 2),
            "candidate_pageins": round(median(measure(p[1], lambda x: x["pageins"]) for p in runs), 2),
        }
    return rows


def evaluate(
    runs,
    gap_threshold=DEFAULT_GAP_THRESHOLD,
    cpu_gap_threshold=DEFAULT_CPU_GAP_THRESHOLD,
    core_tolerance=DEFAULT_CORE_TOLERANCE,
    max_resident_pageins=DEFAULT_MAX_RESIDENT_PAGEINS,
    min_comparable_pairs=DEFAULT_MIN_COMPARABLE_PAIRS,
    batch_gap_threshold=DEFAULT_BATCH_GAP_THRESHOLD,
):
    """Evaluate paired runs and return a PII-free structured decision report."""
    first_a, first_b = runs[0]
    instrumented = first_a.get("instrumented", True)
    throughput_change = median(a["total"]["wall_ns"] / b["total"]["wall_ns"] - 1.0 for a, b in runs)
    wall_change = median(b["total"]["wall_ns"] / a["total"]["wall_ns"] - 1.0 for a, b in runs)

    process_summary = {}
    if all(isinstance(r.get("process"), dict) for pair in runs for r in pair):
        process_summary = {
            "baseline_cpu_ms": round(median(p[0]["process"]["cpu_ns"] / 1e6 for p in runs), 3),
            "candidate_cpu_ms": round(median(p[1]["process"]["cpu_ns"] / 1e6 for p in runs), 3),
            "baseline_pageins": round(median(p[0]["process"]["pageins"] for p in runs), 2),
            "candidate_pageins": round(median(p[1]["process"]["pageins"] for p in runs), 2),
        }

    base_info = {
        "schema_version": SCHEMA_VERSION,
        "mode": "instrumented" if instrumented else "uninstrumented",
        "revisions": {
            "baseline": first_a["revision"][:12],
            "candidate": first_b["revision"][:12],
        },
        "same_binary_control": first_a["revision"] == first_b["revision"],
        "workers": first_a["workers"],
        "measured_pairs": len(runs),
        "input_count": first_a["total"]["count"],
        "distinct_inputs": first_a.get("distinct_inputs"),
        "load_schedule": first_a.get("load_schedule"),
        "thresholds": {
            "gap_threshold": gap_threshold,
            "cpu_gap_threshold": cpu_gap_threshold,
            "core_tolerance": core_tolerance,
            "max_resident_pageins": max_resident_pageins,
            "min_comparable_pairs": min_comparable_pairs,
            "batch_gap_threshold": batch_gap_threshold,
        },
        "summary": {
            "median_paired_throughput_change": round(throughput_change, 6),
            "median_paired_wall_change": round(wall_change, 6),
            "baseline_median_wall_ms": round(median(p[0]["total"]["wall_ns"] / 1e6 for p in runs), 3),
            "candidate_median_wall_ms": round(median(p[1]["total"]["wall_ns"] / 1e6 for p in runs), 3),
            "process": process_summary,
        },
    }

    if not instrumented:
        residency, _ = classify_residency(runs, max_resident_pageins=max_resident_pageins)
        batch_phase_medians = {}
        for key in ("prep_ns", "parse_ns", "merge_ns"):
            if all(key in r["total"] for pair in runs for r in pair):
                batch_phase_medians[key] = {
                    "baseline_ms": round(median(p[0]["total"][key] / 1e6 for p in runs), 3),
                    "candidate_ms": round(median(p[1]["total"][key] / 1e6 for p in runs), 3),
                }
        base_info["residency"] = residency
        base_info["batch_phase_medians"] = batch_phase_medians
        pair_gaps = []
        for a, b in runs:
            a_ns, b_ns = a["total"]["wall_ns"], b["total"]["wall_ns"]
            slow, fast = max(a_ns, b_ns), min(a_ns, b_ns)
            if slow >= (1.0 + batch_gap_threshold) * fast:
                pair_gaps.append({
                    "rep": a["rep"],
                    "baseline_ns": a_ns,
                    "candidate_ns": b_ns,
                    "direction": "candidate_slower" if b_ns > a_ns else "baseline_slower",
                    "wall_delta_pct": _rel_change(a_ns, b_ns),
                })
        base_info["batch_pair_gaps"] = pair_gaps

        reasons = []
        if abs(wall_change) >= batch_gap_threshold:
            if residency == "partly_resident":
                outcome = "INCONCLUSIVE"
                reasons.append("partly_resident_batch_gap_rerun_resident")
            else:
                outcome = "INVESTIGATE"
                direction = "candidate_slower" if wall_change > 0 else "baseline_slower"
                reasons.append(f"batch_wall_gap_{direction}")
        elif len(runs) < min_comparable_pairs:
            outcome = "INCONCLUSIVE"
            reasons.append("insufficient_measured_pairs")
        elif residency == "partly_resident" and pair_gaps:
            outcome = "INCONCLUSIVE"
            reasons.append("partly_resident_batch_pair_gaps")
        else:
            outcome = "PASS"
            reasons.append("no_batch_gap_within_thresholds")
        base_info["outcome"] = outcome
        base_info["reasons"] = reasons
        return base_info

    screened = screen(
        runs,
        gap_threshold=gap_threshold,
        cpu_gap_threshold=cpu_gap_threshold,
        core_tolerance=core_tolerance,
        max_resident_pageins=max_resident_pageins,
    )
    counts = screened["counts"]
    residency = screened["residency"]

    investigate_reasons = []
    if counts["low_pagein_core_matched_gaps"] > 0:
        investigate_reasons.append("low_pagein_core_matched_wall_gap")
    if counts["low_pagein_cpu_shifted_gaps"] > 0:
        investigate_reasons.append("low_pagein_cpu_shifted_wall_gap_check_internal_wait")
    if counts["low_pagein_cpu_work_increases"] > 0:
        investigate_reasons.append("low_pagein_cpu_work_increase")

    inconclusive_reasons = []
    if counts["low_pagein_core_matched"] < min_comparable_pairs:
        inconclusive_reasons.append("insufficient_comparable_samples")
    if counts["high_pagein_gaps"] > 0:
        inconclusive_reasons.append("high_pagein_residency_gaps")
    if residency == "partly_resident" and counts["low_pagein_core_matched"] == 0:
        inconclusive_reasons.append("partly_resident_no_comparable_waves")

    if investigate_reasons:
        outcome = "INVESTIGATE"
        reasons = investigate_reasons + inconclusive_reasons
    elif inconclusive_reasons:
        outcome = "INCONCLUSIVE"
        reasons = inconclusive_reasons
    else:
        outcome = "PASS"
        reasons = ["no_gaps_within_thresholds"]

    base_info.update({
        "outcome": outcome,
        "reasons": reasons,
        "residency": residency,
        "prepare_pagein_share": screened["prepare_pagein_share"],
        "phase_medians": _phase_medians(runs),
        "counts": counts,
        "stalls": screened["stalls"],
        "buckets": screened["buckets"],
    })
    return base_info


def _fmt_pct(value):
    return "n/a" if value is None else f"{value:+.2%}"


def format_report(result):
    lines = []
    rev = result["revisions"]
    control_tag = " (same-binary control)" if result["same_binary_control"] else ""
    lines.append(
        f"outcome: {result['outcome']} ({', '.join(result['reasons'])})"
    )
    lines.append(
        f"mode: {result['mode']} | residency: {result['residency']} | "
        f"baseline: {rev['baseline'][:7]} | candidate: {rev['candidate'][:7]}{control_tag}"
    )
    sched = result.get("load_schedule")
    sched_text = (
        f"competitors={sched.get('competitors', 0)}, period={sched.get('period', 0)}"
        if isinstance(sched, dict) else "unspecified"
    )
    distinct = result.get("distinct_inputs")
    distinct_text = f" ({distinct} distinct)" if distinct is not None else ""
    lines.append(
        f"workers: {result['workers']} | measured_pairs: {result['measured_pairs']} | "
        f"inputs: {result['input_count']}{distinct_text} | load: {sched_text}"
    )
    s = result["summary"]
    lines.append(
        f"median paired throughput: {s['median_paired_throughput_change']:+.2%} "
        f"(wall: {s['median_paired_wall_change']:+.2%}, "
        f"{s['baseline_median_wall_ms']:.2f} -> {s['candidate_median_wall_ms']:.2f} ms)"
    )
    proc = s.get("process") or {}
    if proc:
        lines.append(
            f"process median CPU: {proc['baseline_cpu_ms']:.2f} -> {proc['candidate_cpu_ms']:.2f} ms | "
            f"page-ins: {proc['baseline_pageins']:.2f} -> {proc['candidate_pageins']:.2f}"
        )

    if result["mode"] == "uninstrumented":
        bpm = result.get("batch_phase_medians") or {}
        if bpm:
            lines.append("Batch timer  baseline ms  candidate ms")
            for key, vals in bpm.items():
                lines.append(f"{key:11} {vals['baseline_ms']:11.2f} {vals['candidate_ms']:12.2f}")
        gaps = result.get("batch_pair_gaps") or []
        if gaps:
            lines.append(f"batch pair gaps >= {result['thresholds']['batch_gap_threshold']:.0%}: {len(gaps)}")
            for g in gaps:
                lines.append(
                    f"  pair {g['rep']}: {g['baseline_ns']/1e6:.1f} -> {g['candidate_ns']/1e6:.1f} ms "
                    f"({_fmt_pct(g['wall_delta_pct'])}, {g['direction']})"
                )
        return "\n".join(lines)

    th = result["thresholds"]
    if result.get("prepare_pagein_share") is not None:
        lines.append(f"prepare page-in share: {result['prepare_pagein_share']:.2%}")
    lines.append("Phase       median wall ms    median CPU ms    median page-ins")
    for name in PHASES[1:]:
        pm = result["phase_medians"][name]
        lines.append(
            f"{name:9} {pm['baseline_wall_ms']:9.2f} {pm['candidate_wall_ms']:9.2f} "
            f"{pm['baseline_cpu_ms']:9.2f} {pm['candidate_cpu_ms']:9.2f} "
            f"{pm['baseline_pageins']:9.2f} {pm['candidate_pageins']:9.2f}"
        )

    c = result["counts"]
    lines.append(
        f"decode pairs: {c['total_decode_pairs']} total | "
        f"{c['low_pagein_core_matched']} low-page-in core-matched "
        f"(within {th['core_tolerance']:.0%} cores, <= {th['max_resident_pageins']} page-ins) | "
        f"{c['low_pagein_cpu_shifted']} low-page-in core-shifted | "
        f"{c['high_pagein']} high-page-in"
    )
    lines.append(
        f"gaps >= {th['gap_threshold']:.0%}: {c['total_gaps']} total "
        f"(core-matched: {c['low_pagein_core_matched_gaps']}, "
        f"core-shifted: {c['low_pagein_cpu_shifted_gaps']}, "
        f"high-page-in: {c['high_pagein_gaps']}) | "
        f"directions: candidate_slower={c['gaps_candidate_slower']}, "
        f"baseline_slower={c['gaps_baseline_slower']}"
    )
    lines.append(
        f"CPU work increases >= {th['cpu_gap_threshold']:.0%}: "
        f"low-page-in={c['low_pagein_cpu_work_increases']}, "
        f"high-page-in={c['high_pagein_cpu_work_increases']}"
    )

    for bucket_name, label in (
        ("low_pagein_core_matched", "low-page-in core-matched"),
        ("low_pagein_cpu_shifted", "low-page-in core-shifted (internal waits also reduce cores)"),
        ("high_pagein", "high-page-in residency bucket"),
    ):
        flagged = [
            obs for obs in result["buckets"][bucket_name]
            if obs["is_gap"] or obs["is_cpu_work_increase"]
        ]
        if not flagged:
            continue
        lines.append(f"[{label}] ({len(flagged)} flagged)")
        for obs in flagged:
            note_text = f" [{', '.join(obs['notes'])}]" if obs["notes"] else ""
            lines.append(
                f"  pair {obs['rep']} first {obs['first']}: "
                f"{obs['baseline_ns']/1e6:.1f} -> {obs['candidate_ns']/1e6:.1f} ms "
                f"({_fmt_pct(obs['wall_delta_pct'])}, {obs['direction']}), "
                f"cpu {_fmt_pct(obs['cpu_delta_pct'])}, "
                f"{obs['baseline_cores']:.2f} -> {obs['candidate_cores']:.2f} cores, "
                f"page-ins {obs['baseline_pageins']} -> {obs['candidate_pageins']}{note_text}"
            )
    return "\n".join(lines)


def format_multi_report(results):
    if len(results) == 1:
        return format_report(results[0])
    sections = []
    for key, title in (
        ("resident", "=== Resident series ==="),
        ("partly_resident", "=== Partly resident series ==="),
        ("unknown", "=== Unknown residency series ==="),
    ):
        group = [(i, r) for i, r in enumerate(results) if r["residency"] == key]
        if not group:
            continue
        sections.append(title)
        for idx, res in group:
            sections.append(f"--- series {idx} ---")
            sections.append(format_report(res))
    return "\n".join(sections)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=argparse.FileType("r"))
    parser.add_argument("--gap-threshold", type=float, default=DEFAULT_GAP_THRESHOLD)
    parser.add_argument("--cpu-gap-threshold", type=float, default=DEFAULT_CPU_GAP_THRESHOLD)
    parser.add_argument("--core-tolerance", type=float, default=DEFAULT_CORE_TOLERANCE)
    parser.add_argument("--max-resident-pageins", type=int, default=DEFAULT_MAX_RESIDENT_PAGEINS)
    parser.add_argument("--min-comparable-pairs", type=int, default=DEFAULT_MIN_COMPARABLE_PAIRS)
    parser.add_argument("--batch-gap-threshold", type=float, default=DEFAULT_BATCH_GAP_THRESHOLD)
    parser.add_argument("--calibrate", action="store_true",
                        help="estimate noise bounds from same-binary control log(s)")
    parser.add_argument("--json", action="store_true", help="emit structured JSON")
    args = parser.parse_args(argv)

    if args.gap_threshold < 0 or args.cpu_gap_threshold < 0 or args.core_tolerance < 0:
        parser.error("thresholds must be nonnegative")
    if args.max_resident_pageins < 0 or args.min_comparable_pairs < 1 or args.batch_gap_threshold < 0:
        parser.error("max-resident-pageins/batch-gap-threshold must be nonnegative and min-comparable-pairs >= 1")

    parsed_logs = []
    for fh in args.logs:
        try:
            parsed_logs.append(pairs(map(json.loads, fh)))
        finally:
            fh.close()

    if args.calibrate:
        cal_results = [calibrate(runs, max_resident_pageins=args.max_resident_pageins) for runs in parsed_logs]
        payload = cal_results[0] if len(cal_results) == 1 else {"calibrations": cal_results}
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            for idx, cal in enumerate(cal_results):
                if len(cal_results) > 1:
                    print(f"--- series {idx} ---")
                print(json.dumps(cal, indent=2))
        return 0

    results = [
        evaluate(
            runs,
            gap_threshold=args.gap_threshold,
            cpu_gap_threshold=args.cpu_gap_threshold,
            core_tolerance=args.core_tolerance,
            max_resident_pageins=args.max_resident_pageins,
            min_comparable_pairs=args.min_comparable_pairs,
            batch_gap_threshold=args.batch_gap_threshold,
        )
        for runs in parsed_logs
    ]
    if args.json:
        payload = (
            results[0]
            if len(results) == 1
            else {"schema_version": SCHEMA_VERSION, "series": results}
        )
        print(json.dumps(payload, indent=2))
    else:
        print(format_multi_report(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
