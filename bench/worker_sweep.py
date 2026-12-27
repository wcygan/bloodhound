#!/usr/bin/env python3
"""Fixed-worker-budget sweep and CPU contention evaluation harness (Bloodhound #78).

Evaluates fixed worker budgets across idle, steady, and toggled CPU contention
schedules while keeping host task-pool width (`BLOOD_THREADS`) strictly separate
from `BatchOptions.max_workers` and validating actual `ParseProfile.worker_count`
participation on every measurement.

Standard-library only (Python 3.9+). Never emits local file paths, demo
filenames, player names, or SteamIDs in plans, logs, JSON, or Markdown reports.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
import math
import multiprocessing
import os
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


DEFAULT_BUDGETS: Tuple[int, ...] = (4, 8, 12, 18)
DEFAULT_RESIDENT_COUNT = 12
DEFAULT_TOTAL_ENTRIES = 188
DEFAULT_WINDOW_SIZE = 6
DEFAULT_STEADY_COMPETITORS = 8
DEFAULT_TOGGLED_COMPETITORS = 12
DEFAULT_TOGGLE_PERIOD = 4
DEFAULT_WARMUP = 1
DEFAULT_TRIALS = 2
DEFAULT_HOST_POOL_WIDTH = 18

VALID_SCHEDULES = ("idle", "steady", "toggled")
VALID_CONTROL_MODES = ("host_pool", "max_workers_only")
VALID_CORPUS_MODES = ("resident", "distinct")

# Keys stripped unconditionally during privacy scrubbing.
FORBIDDEN_KEYS = frozenset({
    "path",
    "demo_path",
    "input_path",
    "filename",
    "file",
    "files",
    "nav",
    "mesh",
    "cache_path",
    "cwd",
    "player",
    "player_name",
    "steam_id",
    "steamid",
    "steam_id64",
    "username",
    "hostname",
})

_ABS_UNIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home|private|var|tmp|opt|Volumes|mnt|srv|etc|root)(?:/[^\s\"'`,;)]*)*")
_GENERIC_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:])~/(?:[^\s\"'`,;)]+)")
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\s\"'`,;)]+)")
_ASSET_NAME_RE = re.compile(r"\b[^\s/\\\"'`,;)]+\.(?:dem|bhc|nav|mesh|tsv)\b", re.IGNORECASE)
_STEAM_ID64_RE = re.compile(r"\b7656119\d{10}\b")


# ── Privacy scrubbing ──────────────────────────────────────────────────

def scrub_text(text: str) -> str:
    """Redact local paths, demo/asset filenames, and SteamID64 values."""
    if not text:
        return text
    out = _WIN_PATH_RE.sub("<path>", text)
    out = _ABS_UNIX_PATH_RE.sub("<path>", out)
    out = _GENERIC_PATH_RE.sub("<path>", out)
    out = _ASSET_NAME_RE.sub("<asset>", out)
    out = _STEAM_ID64_RE.sub("<steamid>", out)
    return out


def scrub_data(value: Any) -> Any:
    """Recursively remove forbidden keys and redact sensitive string patterns."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, Mapping):
        cleaned: Dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if key.lower() in FORBIDDEN_KEYS:
                continue
            cleaned[key] = scrub_data(v)
        return cleaned
    if isinstance(value, list):
        return [scrub_data(item) for item in value]
    if isinstance(value, tuple):
        return [scrub_data(item) for item in value]
    if isinstance(value, Path):
        return "<path>"
    return value


# ── Data models ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class WaveSpec:
    """One 6-file (default) batch window within a load schedule."""
    wave_index: int
    start_entry: int
    end_entry: int
    input_ids: Tuple[str, ...]
    competitors: int
    phase: str  # "baseline", "contended", or "recovery"


@dataclass(frozen=True)
class TrialPlanItem:
    """Single scheduled execution in the alternating sweep matrix."""
    trial_index: int
    order_position: int
    is_warmup: bool
    schedule: str
    control_mode: str
    budget: int
    host_pool_width: int
    batch_max_workers: int
    policy: str
    corpus_mode: str
    waves: Tuple[WaveSpec, ...]


@dataclass(frozen=True)
class WorkerValidation:
    """Result of checking observed `ParseProfile.worker_count` against controls."""
    host_pool_width: int
    batch_max_workers: int
    expected_cap: int
    observed_worker_count: int
    ok: bool
    mismatches: Tuple[str, ...]
    warnings: Tuple[str, ...]


@dataclass
class WaveRecord:
    """Sanitized telemetry for a single measured wave."""
    budget: int
    schedule: str
    control_mode: str
    host_pool_width: int
    batch_max_workers: int
    corpus_mode: str
    trial_index: int
    wave_index: int
    phase: str
    competitors: int
    bytes_total: int
    wall_ns: int
    decode_ns: int
    prep_ns: int = 0
    merge_ns: int = 0
    cpu_user_s: float = 0.0
    cpu_sys_s: float = 0.0
    peak_rss_bytes: int = 0
    page_ins: int = 0
    observed_worker_count: int = 0
    worker_min_ns: int = 0
    worker_p50_ns: int = 0
    worker_max_ns: int = 0
    segment_count: int = 0
    fallback_sequential: bool = False
    segment_heap_allocs: int = 0
    segment_heap_bytes: int = 0
    peak_scratch_bytes: int = 0
    output_order_ok: bool = True
    parity_ok: bool = True
    determinism_ok: bool = True
    alloc_budget_ok: bool = True
    is_warmup: bool = False
    policy: str = "fixed"
    order_position: int = 0

    @property
    def cpu_s(self) -> float:
        return self.cpu_user_s + self.cpu_sys_s

    @property
    def wall_s(self) -> float:
        return self.wall_ns / 1e9 if self.wall_ns > 0 else 0.0

    @property
    def decode_ms(self) -> float:
        return self.decode_ns / 1e6

    @property
    def throughput_gb_s(self) -> float:
        return self.bytes_total / self.wall_ns if self.wall_ns > 0 else 0.0

    @property
    def effective_cores(self) -> float:
        ws = self.wall_s
        return self.cpu_s / ws if ws > 0 else 0.0

    @property
    def straggler_ratio(self) -> float:
        return self.worker_max_ns / self.worker_p50_ns if self.worker_p50_ns > 0 else 0.0

    @property
    def checks_ok(self) -> bool:
        return (
            self.output_order_ok
            and self.parity_ok
            and self.determinism_ok
            and self.alloc_budget_ok
        )


# ── Schedule & corpus generation ───────────────────────────────────────

def build_anonymous_corpus(
    corpus_mode: str,
    total_entries: int = DEFAULT_TOTAL_ENTRIES,
    resident_count: int = DEFAULT_RESIDENT_COUNT,
) -> List[str]:
    """Return anonymized input IDs (never filenames or paths)."""
    if corpus_mode not in VALID_CORPUS_MODES:
        raise ValueError(f"unsupported corpus_mode {corpus_mode!r}")
    if total_entries < 1:
        raise ValueError("total_entries must be >= 1")
    if corpus_mode == "resident":
        if resident_count < 1:
            raise ValueError("resident_count must be >= 1")
        return [f"input_{i % resident_count:03d}" for i in range(total_entries)]
    return [f"input_{i:03d}" for i in range(total_entries)]


def generate_schedule(
    schedule: str,
    total_entries: int = DEFAULT_TOTAL_ENTRIES,
    window_size: int = DEFAULT_WINDOW_SIZE,
    corpus_mode: str = "resident",
    resident_count: int = DEFAULT_RESIDENT_COUNT,
    steady_competitors: int = DEFAULT_STEADY_COMPETITORS,
    toggled_competitors: int = DEFAULT_TOGGLED_COMPETITORS,
    toggle_period: int = DEFAULT_TOGGLE_PERIOD,
) -> List[WaveSpec]:
    """Generate wave specifications with explicit contention and recovery phases."""
    if schedule not in VALID_SCHEDULES:
        raise ValueError(f"unsupported schedule {schedule!r}")
    if window_size < 1:
        raise ValueError("window_size must be >= 1")
    if steady_competitors < 0 or toggled_competitors < 0:
        raise ValueError("competitor counts must be >= 0")
    if toggle_period < 1:
        raise ValueError("toggle_period must be >= 1")

    entries = build_anonymous_corpus(corpus_mode, total_entries, resident_count)
    waves: List[WaveSpec] = []
    seen_contention = False

    for wave_idx, start in enumerate(range(0, total_entries, window_size)):
        end = min(start + window_size, total_entries)
        if schedule == "idle":
            competitors = 0
        elif schedule == "steady":
            competitors = steady_competitors
        else:
            block = wave_idx // toggle_period
            competitors = toggled_competitors if (block % 2 == 1) else 0

        if competitors > 0:
            phase = "contended"
            seen_contention = True
        elif seen_contention:
            phase = "recovery"
        else:
            phase = "baseline"

        waves.append(WaveSpec(
            wave_index=wave_idx,
            start_entry=start,
            end_entry=end,
            input_ids=tuple(entries[start:end]),
            competitors=competitors,
            phase=phase,
        ))
    return waves


def resolve_worker_controls(
    budget: int,
    control_mode: str,
    fixed_host_pool: int = DEFAULT_HOST_POOL_WIDTH,
) -> Tuple[int, int]:
    """Return `(host_pool_width, batch_max_workers)` without conflating the two.

    - `host_pool`: sets `BLOOD_THREADS = budget` and `BatchOptions.max_workers = 0`
      (explicitly defers to the ambient pool width, the control that actually
      bounds `decode_wave` today).
    - `max_workers_only`: holds `BLOOD_THREADS = fixed_host_pool` constant and
      sets `BatchOptions.max_workers = budget` to test/verify whether an in-pool
      concurrency cap is enforced.
    """
    if budget < 1:
        raise ValueError("budget must be >= 1")
    if fixed_host_pool < 1:
        raise ValueError("fixed_host_pool must be >= 1")
    if control_mode == "host_pool":
        return (budget, 0)
    if control_mode == "max_workers_only":
        return (fixed_host_pool, budget)
    raise ValueError(f"unsupported control_mode {control_mode!r}")


def build_sweep_plan(
    budgets: Sequence[int] = DEFAULT_BUDGETS,
    schedules: Sequence[str] = VALID_SCHEDULES,
    warmup_trials: int = DEFAULT_WARMUP,
    measured_trials: int = DEFAULT_TRIALS,
    control_mode: str = "host_pool",
    fixed_host_pool: int = DEFAULT_HOST_POOL_WIDTH,
    corpus_mode: str = "resident",
    total_entries: int = DEFAULT_TOTAL_ENTRIES,
    resident_count: int = DEFAULT_RESIDENT_COUNT,
    window_size: int = DEFAULT_WINDOW_SIZE,
    steady_competitors: int = DEFAULT_STEADY_COMPETITORS,
    toggled_competitors: int = DEFAULT_TOGGLED_COMPETITORS,
    toggle_period: int = DEFAULT_TOGGLE_PERIOD,
) -> List[TrialPlanItem]:
    """Build warmup + alternating-order measured trials across budgets and schedules."""
    if not budgets or any(b < 1 for b in budgets):
        raise ValueError("budgets must contain positive integers")
    if warmup_trials < 0 or measured_trials < 1:
        raise ValueError("warmup_trials must be >= 0 and measured_trials must be >= 1")

    plan: List[TrialPlanItem] = []
    budget_list = list(budgets)

    for schedule in schedules:
        waves = tuple(generate_schedule(
            schedule=schedule,
            total_entries=total_entries,
            window_size=window_size,
            corpus_mode=corpus_mode,
            resident_count=resident_count,
            steady_competitors=steady_competitors,
            toggled_competitors=toggled_competitors,
            toggle_period=toggle_period,
        ))
        total_trials = warmup_trials + measured_trials
        for trial_idx in range(total_trials):
            is_warmup = trial_idx < warmup_trials
            if is_warmup:
                ordered = budget_list
            else:
                measured_idx = trial_idx - warmup_trials
                # Alternate forward/reverse order on every measured trial after warmup.
                ordered = budget_list if (measured_idx % 2 == 0) else list(reversed(budget_list))
            for pos, budget in enumerate(ordered):
                host_pool, max_workers = resolve_worker_controls(
                    budget, control_mode, fixed_host_pool
                )
                plan.append(TrialPlanItem(
                    trial_index=trial_idx,
                    order_position=pos,
                    is_warmup=is_warmup,
                    schedule=schedule,
                    control_mode=control_mode,
                    budget=budget,
                    host_pool_width=host_pool,
                    batch_max_workers=max_workers,
                    policy="fixed",
                    corpus_mode=corpus_mode,
                    waves=waves,
                ))
    return plan


# ── Worker participation validation ────────────────────────────────────

def validate_worker_participation(
    host_pool_width: int,
    batch_max_workers: int,
    observed_worker_count: int,
    segment_count: int = 0,
    fallback_sequential: bool = False,
) -> WorkerValidation:
    """Validate `ParseProfile.worker_count` against `BLOOD_THREADS` and `max_workers`.

    Explicitly catches the known Bloodhound `lib/batch.blood` seam gap where
    `BatchOptions.max_workers > 1` does not bound `std.tasks.par_map_dynamic`.
    """
    if host_pool_width < 1:
        raise ValueError("host_pool_width must be >= 1")
    if batch_max_workers < 0:
        raise ValueError("batch_max_workers must be >= 0")
    if observed_worker_count < 0:
        raise ValueError("observed_worker_count must be >= 0")

    expected_cap = host_pool_width if batch_max_workers == 0 else min(host_pool_width, batch_max_workers)
    mismatches: List[str] = []
    warnings: List[str] = []

    if observed_worker_count > host_pool_width:
        mismatches.append("exceeded_host_pool")

    if batch_max_workers > 0 and observed_worker_count > batch_max_workers:
        mismatches.append("max_workers_not_enforced")

    if (
        observed_worker_count == 0
        and segment_count > 0
        and not fallback_sequential
    ):
        mismatches.append("missing_worker_count")
    elif (
        expected_cap > 1
        and segment_count >= expected_cap
        and not fallback_sequential
        and observed_worker_count < expected_cap
    ):
        warnings.append("under_utilized_pool")

    if fallback_sequential and expected_cap > 1 and observed_worker_count > 1:
        warnings.append("unexpected_parallel_with_fallback_flag")

    return WorkerValidation(
        host_pool_width=host_pool_width,
        batch_max_workers=batch_max_workers,
        expected_cap=expected_cap,
        observed_worker_count=observed_worker_count,
        ok=len(mismatches) == 0,
        mismatches=tuple(mismatches),
        warnings=tuple(warnings),
    )


# ── Statistics & metrics ───────────────────────────────────────────────

def percentile(values: Sequence[float], q: float) -> float:
    """Compute percentile in [0, 100] using linear interpolation."""
    if not values:
        return 0.0
    if not (0.0 <= q <= 100.0):
        raise ValueError("q must be in [0, 100]")
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (q / 100.0) * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(ordered[lo])
    frac = pos - lo
    return float(ordered[lo] + frac * (ordered[hi] - ordered[lo]))


def rss_to_bytes(raw_value: int, platform: Optional[str] = None) -> int:
    """Normalize `ru_maxrss` to bytes (macOS returns bytes; Linux returns KiB)."""
    if raw_value < 0:
        raise ValueError("raw_value must be >= 0")
    plat = platform or sys.platform
    if plat == "darwin":
        return int(raw_value)
    return int(raw_value) * 1024


def compute_recovery_metrics(
    records: Sequence[WaveRecord],
    tolerance: float = 0.05,
) -> Dict[str, Any]:
    """Summarize slowdown under contention and recovery once pressure ends.

    Measures per-wave median decode wall time grouped by phase (`baseline`,
    `contended`, `recovery`) and counts consecutive recovery waves after a
    contended block until decode wall time returns within `1 + tolerance` of
    the baseline median.
    """
    measured = [r for r in records if not r.is_warmup]
    baseline_vals = [r.decode_ms for r in measured if r.phase == "baseline"]
    contended_vals = [r.decode_ms for r in measured if r.phase == "contended"]
    recovery_vals = [r.decode_ms for r in measured if r.phase == "recovery"]

    if not contended_vals or not recovery_vals:
        return {
            "applicable": False,
            "baseline_p50_ms": round(statistics.median(baseline_vals), 4) if baseline_vals else None,
            "contended_p50_ms": round(statistics.median(contended_vals), 4) if contended_vals else None,
            "contended_slowdown_pct": None,
            "recovery_first_wave_ms": None,
            "recovery_p50_ms": None,
            "recovery_tail_ratio": None,
            "waves_to_recover": None,
            "recovered": None,
        }

    if not baseline_vals:
        return {
            "applicable": False,
            "baseline_p50_ms": None,
            "contended_p50_ms": round(statistics.median(contended_vals), 4),
            "contended_slowdown_pct": None,
            "recovery_first_wave_ms": None,
            "recovery_p50_ms": round(statistics.median(recovery_vals), 4),
            "recovery_tail_ratio": None,
            "waves_to_recover": None,
            "recovered": None,
        }

    base_p50 = float(statistics.median(baseline_vals))
    cont_p50 = float(statistics.median(contended_vals))
    rec_p50 = float(statistics.median(recovery_vals))
    slowdown_pct = ((cont_p50 / base_p50) - 1.0) * 100.0 if base_p50 > 0 else None
    tail_ratio = (rec_p50 / base_p50) if base_p50 > 0 else None
    threshold = base_p50 * (1.0 + tolerance)

    # Identify each transition from contended -> recovery within each trial.
    by_trial: Dict[int, List[WaveRecord]] = {}
    for rec in measured:
        by_trial.setdefault(rec.trial_index, []).append(rec)

    first_wave_samples: List[float] = []
    recovery_counts: List[int] = []
    unrecovered_episodes = 0

    for trial_recs in by_trial.values():
        ordered = sorted(trial_recs, key=lambda r: r.wave_index)
        i = 0
        while i < len(ordered):
            if ordered[i].phase == "recovery" and i > 0 and ordered[i - 1].phase == "contended":
                episode: List[WaveRecord] = []
                j = i
                while j < len(ordered) and ordered[j].phase == "recovery":
                    episode.append(ordered[j])
                    j += 1
                if episode:
                    first_wave_samples.append(episode[0].decode_ms)
                    found_wave: Optional[int] = None
                    for offset, wrec in enumerate(episode, start=1):
                        if wrec.decode_ms <= threshold:
                            found_wave = offset
                            break
                    if found_wave is not None:
                        recovery_counts.append(found_wave)
                    else:
                        unrecovered_episodes += 1
                i = j
            else:
                i += 1

    recovered = bool(recovery_counts) and unrecovered_episodes == 0
    waves_to_recover = max(recovery_counts) if recovered else None
    first_wave_ms = float(statistics.median(first_wave_samples)) if first_wave_samples else None

    return {
        "applicable": True,
        "baseline_p50_ms": round(base_p50, 4),
        "contended_p50_ms": round(cont_p50, 4),
        "contended_slowdown_pct": round(slowdown_pct, 2) if slowdown_pct is not None else None,
        "recovery_first_wave_ms": round(first_wave_ms, 4) if first_wave_ms is not None else None,
        "recovery_p50_ms": round(rec_p50, 4),
        "recovery_tail_ratio": round(tail_ratio, 4) if tail_ratio is not None else None,
        "waves_to_recover": waves_to_recover,
        "recovered": recovered,
        "tolerance": tolerance,
    }


def summarize_group(records: Sequence[WaveRecord]) -> Dict[str, Any]:
    """Aggregate metrics for one `(policy, control_mode, corpus_mode, schedule, budget)` group."""
    measured = [r for r in records if not r.is_warmup]
    if not measured:
        raise ValueError("cannot summarize empty measured record group")

    first = measured[0]
    decode_ms_list = [r.decode_ms for r in measured]
    total_bytes = sum(r.bytes_total for r in measured)
    total_wall_ns = sum(r.wall_ns for r in measured)
    total_cpu_s = sum(r.cpu_s for r in measured)
    total_wall_s = total_wall_ns / 1e9 if total_wall_ns > 0 else 0.0
    peak_rss_bytes = max(r.peak_rss_bytes for r in measured)
    total_page_ins = sum(r.page_ins for r in measured)
    observed_counts = [r.observed_worker_count for r in measured]
    max_observed = max(observed_counts) if observed_counts else 0
    stragglers = [r.straggler_ratio for r in measured if r.straggler_ratio > 0]

    validations = [
        validate_worker_participation(
            host_pool_width=r.host_pool_width,
            batch_max_workers=r.batch_max_workers,
            observed_worker_count=r.observed_worker_count,
            segment_count=r.segment_count,
            fallback_sequential=r.fallback_sequential,
        )
        for r in measured
    ]
    mismatch_counts: Dict[str, int] = {}
    warning_counts: Dict[str, int] = {}
    for v in validations:
        for m in v.mismatches:
            mismatch_counts[m] = mismatch_counts.get(m, 0) + 1
        for w in v.warnings:
            warning_counts[w] = warning_counts.get(w, 0) + 1

    return {
        "policy": first.policy,
        "control_mode": first.control_mode,
        "corpus_mode": first.corpus_mode,
        "schedule": first.schedule,
        "budget": first.budget,
        "host_pool_width": first.host_pool_width,
        "batch_max_workers": first.batch_max_workers,
        "wave_count": len(measured),
        "bytes_total": total_bytes,
        "batch_gb_s": round(total_bytes / total_wall_ns, 4) if total_wall_ns > 0 else 0.0,
        "decode_p50_ms": round(percentile(decode_ms_list, 50.0), 4),
        "decode_p95_ms": round(percentile(decode_ms_list, 95.0), 4),
        "cpu_s": round(total_cpu_s, 4),
        "effective_cores": round(total_cpu_s / total_wall_s, 3) if total_wall_s > 0 else 0.0,
        "peak_rss_mib": round(peak_rss_bytes / (1024 * 1024), 2),
        "page_ins": total_page_ins,
        "worker_count_min": min(observed_counts) if observed_counts else 0,
        "worker_count_max": max_observed,
        "worker_count_valid": not mismatch_counts,
        "worker_mismatches": mismatch_counts,
        "worker_warnings": warning_counts,
        "straggler_ratio_p50": round(statistics.median(stragglers), 3) if stragglers else 0.0,
        "segment_heap_allocs": sum(r.segment_heap_allocs for r in measured),
        "segment_heap_bytes": sum(r.segment_heap_bytes for r in measured),
        "peak_scratch_bytes": max(r.peak_scratch_bytes for r in measured),
        "checks_ok": all(r.checks_ok for r in measured),
        "output_order_ok": all(r.output_order_ok for r in measured),
        "parity_ok": all(r.parity_ok for r in measured),
        "determinism_ok": all(r.determinism_ok for r in measured),
        "alloc_budget_ok": all(r.alloc_budget_ok for r in measured),
        "recovery": compute_recovery_metrics(measured),
    }


def build_decision_summary(
    records: Sequence[WaveRecord],
    min_adaptive_gain_pct: float = 5.0,
    max_idle_loss_pct: float = 2.0,
) -> Dict[str, Any]:
    """Compare fixed worker budgets (and any adaptive policy) and emit a decision.

    Separates host pool sizing (`BLOOD_THREADS`) from in-pool concurrency caps
    (`BatchOptions.max_workers`) and refuses to recommend any configuration that
    fails parity/order/determinism/allocation checks.
    """
    measured = [r for r in records if not r.is_warmup]
    if not measured:
        raise ValueError("no measured records supplied")

    grouped: Dict[Tuple[str, str, str, str, int], List[WaveRecord]] = {}
    for rec in measured:
        key = (rec.policy, rec.control_mode, rec.corpus_mode, rec.schedule, rec.budget)
        grouped.setdefault(key, []).append(rec)

    summaries = [summarize_group(grouped[k]) for k in sorted(grouped)]

    fixed_summaries = [s for s in summaries if s["policy"] == "fixed"]
    adaptive_summaries = [s for s in summaries if s["policy"] == "adaptive"]

    control_violations = [
        {
            "schedule": s["schedule"],
            "control_mode": s["control_mode"],
            "corpus_mode": s["corpus_mode"],
            "budget": s["budget"],
            "host_pool_width": s["host_pool_width"],
            "batch_max_workers": s["batch_max_workers"],
            "worker_count_max": s["worker_count_max"],
            "mismatches": s["worker_mismatches"],
        }
        for s in summaries
        if not s["worker_count_valid"]
    ]

    disqualified = [
        {
            "policy": s["policy"],
            "schedule": s["schedule"],
            "corpus_mode": s["corpus_mode"],
            "budget": s["budget"],
        }
        for s in summaries
        if not s["checks_ok"]
    ]

    # Score valid fixed budgets per schedule.
    best_fixed_by_schedule: Dict[str, Dict[str, Any]] = {}
    for schedule in sorted({s["schedule"] for s in fixed_summaries}):
        candidates = [
            s for s in fixed_summaries
            if s["schedule"] == schedule and s["checks_ok"] and s["worker_count_valid"]
        ]
        if candidates:
            # Highest batch GB/s, tie-broken by lower decode_p95_ms then smaller budget.
            best = max(
                candidates,
                key=lambda s: (s["batch_gb_s"], -s["decode_p95_ms"], -s["budget"]),
            )
            best_fixed_by_schedule[schedule] = {
                "budget": best["budget"],
                "control_mode": best["control_mode"],
                "corpus_mode": best["corpus_mode"],
                "batch_gb_s": best["batch_gb_s"],
                "decode_p50_ms": best["decode_p50_ms"],
                "decode_p95_ms": best["decode_p95_ms"],
                "effective_cores": best["effective_cores"],
            }

    # Overall best fixed budget: maximizes mean throughput across schedules it validly completed.
    fixed_budgets = sorted({s["budget"] for s in fixed_summaries})
    best_fixed_overall: Optional[int] = None
    best_fixed_score: Tuple[int, float, float] = (-1, -1.0, -1.0)
    for b in fixed_budgets:
        rows = [
            s for s in fixed_summaries
            if s["budget"] == b and s["checks_ok"] and s["worker_count_valid"]
        ]
        if not rows:
            continue
        sched_count = len({r["schedule"] for r in rows})
        mean_gb_s = statistics.mean(r["batch_gb_s"] for r in rows)
        neg_p95 = -statistics.mean(r["decode_p95_ms"] for r in rows)
        score = (sched_count, mean_gb_s, neg_p95)
        if score > best_fixed_score:
            best_fixed_score = score
            best_fixed_overall = b

    # Optional adaptive policy comparison against best fixed budget.
    adaptive_eval: Dict[str, Any] = {
        "evaluated": bool(adaptive_summaries),
        "beats_fixed": False,
        "reason": "no adaptive policy records supplied; fixed-budget evaluation only",
        "comparisons": {},
    }
    if adaptive_summaries and best_fixed_overall is not None:
        comparisons: Dict[str, Any] = {}
        all_checks_ok = all(s["checks_ok"] and s["worker_count_valid"] for s in adaptive_summaries)
        contended_gains: List[float] = []
        idle_ok = True
        for sched in sorted({s["schedule"] for s in adaptive_summaries}):
            a_rows = [s for s in adaptive_summaries if s["schedule"] == sched and s["checks_ok"]]
            f_row = best_fixed_by_schedule.get(sched)
            if not a_rows or not f_row or f_row["batch_gb_s"] <= 0:
                continue
            a_gb_s = statistics.mean(r["batch_gb_s"] for r in a_rows)
            delta_pct = ((a_gb_s / f_row["batch_gb_s"]) - 1.0) * 100.0
            comparisons[sched] = {
                "adaptive_gb_s": round(a_gb_s, 4),
                "best_fixed_budget": f_row["budget"],
                "best_fixed_gb_s": f_row["batch_gb_s"],
                "delta_pct": round(delta_pct, 2),
            }
            if sched == "idle":
                if delta_pct < -max_idle_loss_pct:
                    idle_ok = False
            else:
                contended_gains.append(delta_pct)

        if not all_checks_ok:
            adaptive_eval["reason"] = "adaptive policy failed correctness or worker-count validation"
        elif not idle_ok:
            adaptive_eval["reason"] = (
                f"adaptive policy regressed idle throughput beyond {max_idle_loss_pct:.1f}%"
            )
        elif contended_gains and min(contended_gains) >= min_adaptive_gain_pct:
            adaptive_eval["beats_fixed"] = True
            adaptive_eval["reason"] = (
                f"adaptive policy cleared +{min_adaptive_gain_pct:.1f}% on contended schedules "
                f"within {max_idle_loss_pct:.1f}% idle tolerance"
            )
        else:
            adaptive_eval["reason"] = (
                f"adaptive policy did not clear +{min_adaptive_gain_pct:.1f}% over the best fixed budget"
            )
        adaptive_eval["comparisons"] = comparisons

    # Decide host-control sufficiency vs required in-pool cap seam.
    has_max_workers_gap = any(
        "max_workers_not_enforced" in v["mismatches"] for v in control_violations
    )
    if adaptive_eval["beats_fixed"]:
        recommendation = "evaluate_in_pool_cap_seam"
        seam_note = (
            "Adaptive policy beat fixed budgets; coordinate with Deadeye #16 on replay latency "
            "and consider a bounded par_map_dynamic cap in lib/batch.blood."
        )
    elif has_max_workers_gap:
        recommendation = "use_host_pool_controls_keep_defaults"
        seam_note = (
            "Observed BatchOptions.max_workers > 1 was NOT enforced inside the ambient pool. "
            "Use BLOOD_THREADS / host task-pool width to bound decode workers; an in-pool cap "
            "seam in lib/batch.blood (decode_wave, decode_wave_profiled, parse_match_cached) is "
            "only needed if a caller must share one wide pool while capping batch concurrency."
        )
    else:
        recommendation = "use_host_pool_controls_keep_defaults"
        seam_note = (
            "Existing host controls (BLOOD_THREADS / task-pool width) suffice; keep Bloodhound "
            "defaults unchanged and avoid adding a speculative concurrency API."
        )

    return scrub_data({
        "recommendation": recommendation,
        "seam_note": seam_note,
        "best_fixed_overall": best_fixed_overall,
        "best_fixed_by_schedule": best_fixed_by_schedule,
        "adaptive": adaptive_eval,
        "has_max_workers_not_enforced_gap": has_max_workers_gap,
        "control_violations": control_violations,
        "disqualified": disqualified,
        "groups": summaries,
    })


# ── Formatting ─────────────────────────────────────────────────────────

def format_markdown(summary: Mapping[str, Any]) -> str:
    """Render a scrubbed Markdown report from `build_decision_summary`."""
    lines = [
        "# BH #78 Worker-Budget Sweep Summary",
        "",
        f"- **Recommendation:** `{summary['recommendation']}`",
        f"- **Best fixed budget (overall):** `{summary['best_fixed_overall']}`",
        f"- **`max_workers` not enforced gap detected:** `{summary['has_max_workers_not_enforced_gap']}`",
        f"- **Note:** {summary['seam_note']}",
        "",
        "| Policy | Control | Corpus | Schedule | Budget | Pool (`BLOOD_THREADS`) | `max_workers` | Obs. Workers | GB/s | Decode p50 (ms) | Decode p95 (ms) | CPU (s) | Eff. Cores | Peak RSS (MiB) | Page-ins | Checks |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for g in summary["groups"]:
        obs = f"{g['worker_count_min']}..{g['worker_count_max']}"
        if not g["worker_count_valid"]:
            obs += " MISMATCH"
        checks = "ok" if g["checks_ok"] else "FAIL"
        lines.append(
            f"| {g['policy']} | {g['control_mode']} | {g['corpus_mode']} | {g['schedule']} "
            f"| {g['budget']} | {g['host_pool_width']} | {g['batch_max_workers']} | {obs} "
            f"| {g['batch_gb_s']:.4f} | {g['decode_p50_ms']:.3f} | {g['decode_p95_ms']:.3f} "
            f"| {g['cpu_s']:.3f} | {g['effective_cores']:.2f} | {g['peak_rss_mib']:.1f} "
            f"| {g['page_ins']} | {checks} |"
        )

    recovery_rows = [g for g in summary["groups"] if g["recovery"]["applicable"]]
    if recovery_rows:
        lines.extend([
            "",
            "## Post-Contention Recovery",
            "",
            "| Schedule | Budget | Baseline p50 (ms) | Contended p50 (ms) | Slowdown % | 1st Recovery Wave (ms) | Recovery p50 (ms) | Tail Ratio | Waves to Recover | Recovered |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ])
        for g in recovery_rows:
            rec = g["recovery"]
            lines.append(
                f"| {g['schedule']} | {g['budget']} | {rec['baseline_p50_ms']} "
                f"| {rec['contended_p50_ms']} | {rec['contended_slowdown_pct']} "
                f"| {rec['recovery_first_wave_ms']} | {rec['recovery_p50_ms']} "
                f"| {rec['recovery_tail_ratio']} | {rec['waves_to_recover']} | {rec['recovered']} |"
            )

    if summary["control_violations"]:
        lines.extend(["", "## Worker Control Mismatches", ""])
        for v in summary["control_violations"]:
            lines.append(
                f"- schedule=`{v['schedule']}` control=`{v['control_mode']}` "
                f"budget={v['budget']} pool={v['host_pool_width']} "
                f"max_workers={v['batch_max_workers']} observed_max={v['worker_count_max']} "
                f"mismatches=`{v['mismatches']}`"
            )

    lines.append("")
    lines.append(f"Adaptive policy verdict: {summary['adaptive']['reason']}")
    return scrub_text("\n".join(lines)) + "\n"


# ── Competitor process management ──────────────────────────────────────

def _cpu_burn_loop(stop_event: Any) -> None:
    """Deterministic integer CPU burner for contention tests."""
    x = 0x9E3779B97F4A7C15
    mask = (1 << 64) - 1
    while not stop_event.is_set():
        for _ in range(10000):
            x = ((x ^ (x >> 12)) + 0xBF58476D1CE4E5B9) & mask


class CompetitorPool:
    """Context manager maintaining `count` CPU-bound competitor processes."""

    def __init__(self, count: int) -> None:
        if count < 0:
            raise ValueError("competitor count must be >= 0")
        self.count = count
        self._stop_event: Any = None
        self._procs: List[multiprocessing.Process] = []

    def __enter__(self) -> "CompetitorPool":
        if self.count == 0:
            return self
        ctx = multiprocessing.get_context("spawn")
        self._stop_event = ctx.Event()
        for _ in range(self.count):
            proc = ctx.Process(target=_cpu_burn_loop, args=(self._stop_event,), daemon=True)
            proc.start()
            self._procs.append(proc)
        # Brief yield so competitors are runnable before timed wave starts.
        time.sleep(0.05)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        for proc in self._procs:
            proc.join(timeout=2.0)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=1.0)
        self._procs.clear()
        self._stop_event = None


# ── Telemetry I/O & execution ──────────────────────────────────────────

def load_records_jsonl(path: Path) -> List[WaveRecord]:
    """Load wave telemetry records from a JSONL file, ignoring blank/comment lines."""
    records: List[WaveRecord] = []
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        data = json.loads(line)
        if not isinstance(data, dict):
            raise ValueError(f"line {line_no}: expected JSON object")
        records.append(record_from_dict(data))
    return records


def record_from_dict(data: Mapping[str, Any]) -> WaveRecord:
    """Construct a `WaveRecord` from a JSON object (ignores unknown/private keys)."""
    return WaveRecord(
        budget=int(data["budget"]),
        schedule=str(data["schedule"]),
        control_mode=str(data.get("control_mode", "host_pool")),
        host_pool_width=int(data.get("host_pool_width", data["budget"])),
        batch_max_workers=int(data.get("batch_max_workers", 0)),
        corpus_mode=str(data.get("corpus_mode", "resident")),
        trial_index=int(data.get("trial_index", 0)),
        wave_index=int(data.get("wave_index", 0)),
        phase=str(data.get("phase", "baseline")),
        competitors=int(data.get("competitors", 0)),
        bytes_total=int(data["bytes_total"]),
        wall_ns=int(data["wall_ns"]),
        decode_ns=int(data.get("decode_ns", data["wall_ns"])),
        prep_ns=int(data.get("prep_ns", 0)),
        merge_ns=int(data.get("merge_ns", 0)),
        cpu_user_s=float(data.get("cpu_user_s", 0.0)),
        cpu_sys_s=float(data.get("cpu_sys_s", 0.0)),
        peak_rss_bytes=int(data.get("peak_rss_bytes", 0)),
        page_ins=int(data.get("page_ins", 0)),
        observed_worker_count=int(data.get("observed_worker_count", data.get("worker_count", 0))),
        worker_min_ns=int(data.get("worker_min_ns", 0)),
        worker_p50_ns=int(data.get("worker_p50_ns", 0)),
        worker_max_ns=int(data.get("worker_max_ns", 0)),
        segment_count=int(data.get("segment_count", 0)),
        fallback_sequential=bool(data.get("fallback_sequential", False)),
        segment_heap_allocs=int(data.get("segment_heap_allocs", 0)),
        segment_heap_bytes=int(data.get("segment_heap_bytes", 0)),
        peak_scratch_bytes=int(data.get("peak_scratch_bytes", 0)),
        output_order_ok=bool(data.get("output_order_ok", True)),
        parity_ok=bool(data.get("parity_ok", True)),
        determinism_ok=bool(data.get("determinism_ok", True)),
        alloc_budget_ok=bool(data.get("alloc_budget_ok", True)),
        is_warmup=bool(data.get("is_warmup", False)),
        policy=str(data.get("policy", "fixed")),
        order_position=int(data.get("order_position", 0)),
    )


def execute_wave_command(
    command_template: str,
    item: TrialPlanItem,
    wave: WaveSpec,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> WaveRecord:
    """Run one wave using an external runner command emitting a JSON telemetry line."""
    formatted = command_template.format(
        pool_width=item.host_pool_width,
        max_workers=item.batch_max_workers,
        window_size=len(wave.input_ids),
        wave_index=wave.wave_index,
        input_ids=",".join(wave.input_ids),
        competitors=wave.competitors,
        schedule=item.schedule,
        corpus_mode=item.corpus_mode,
    )
    argv = shlex.split(formatted)
    env = dict(os.environ)
    env["BLOOD_THREADS"] = str(item.host_pool_width)

    proc = runner(argv, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"wave command failed (rc={proc.returncode}): {scrub_text(proc.stderr.strip())}"
        )

    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("wave command emitted no JSON telemetry")
    payload = json.loads(lines[-1])
    if not isinstance(payload, dict):
        raise ValueError("wave command telemetry must be a JSON object")

    merged = dict(payload)
    merged.update({
        "budget": item.budget,
        "schedule": item.schedule,
        "control_mode": item.control_mode,
        "host_pool_width": item.host_pool_width,
        "batch_max_workers": item.batch_max_workers,
        "corpus_mode": item.corpus_mode,
        "trial_index": item.trial_index,
        "wave_index": wave.wave_index,
        "phase": wave.phase,
        "competitors": wave.competitors,
        "is_warmup": item.is_warmup,
        "policy": item.policy,
        "order_position": item.order_position,
    })
    return record_from_dict(merged)


def run_sweep(
    plan: Sequence[TrialPlanItem],
    command_template: str,
    out_jsonl: Optional[Path] = None,
) -> List[WaveRecord]:
    """Execute a full sweep plan with managed competitor contention."""
    records: List[WaveRecord] = []
    out_handle = out_jsonl.open("w", encoding="utf-8") if out_jsonl else None
    try:
        for item in plan:
            # Group consecutive waves sharing the same competitor count to avoid
            # respawn churn while preserving exact toggle boundaries.
            idx = 0
            while idx < len(item.waves):
                comp = item.waves[idx].competitors
                end = idx + 1
                while end < len(item.waves) and item.waves[end].competitors == comp:
                    end += 1
                with CompetitorPool(comp):
                    for wave in item.waves[idx:end]:
                        rec = execute_wave_command(command_template, item, wave)
                        records.append(rec)
                        if out_handle is not None:
                            out_handle.write(json.dumps(scrub_data(asdict(rec))) + "\n")
                            out_handle.flush()
                idx = end
    finally:
        if out_handle is not None:
            out_handle.close()
    return records


# ── CLI ────────────────────────────────────────────────────────────────

def _parse_int_list(raw: str) -> List[int]:
    vals = [int(part.strip()) for part in raw.split(",") if part.strip()]
    if not vals or any(v < 1 for v in vals):
        raise argparse.ArgumentTypeError("expected comma-separated positive integers")
    return vals


def _parse_schedules(raw: str) -> List[str]:
    vals = [part.strip() for part in raw.split(",") if part.strip()]
    for v in vals:
        if v not in VALID_SCHEDULES:
            raise argparse.ArgumentTypeError(f"invalid schedule {v!r}; choose from {VALID_SCHEDULES}")
    if not vals:
        raise argparse.ArgumentTypeError("at least one schedule is required")
    return vals


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="Print the scrubbed execution plan.")
    mode.add_argument("--analyze", type=Path, help="Analyze an existing JSONL telemetry file.")
    mode.add_argument("--command", type=str, help="Run waves using a command template emitting JSON.")

    parser.add_argument("--budgets", type=_parse_int_list, default=list(DEFAULT_BUDGETS))
    parser.add_argument("--schedules", type=_parse_schedules, default=list(VALID_SCHEDULES))
    parser.add_argument("--control-mode", choices=VALID_CONTROL_MODES, default="host_pool")
    parser.add_argument("--host-pool-width", type=int, default=DEFAULT_HOST_POOL_WIDTH)
    parser.add_argument("--corpus-mode", choices=VALID_CORPUS_MODES, default="resident")
    parser.add_argument("--resident-count", type=int, default=DEFAULT_RESIDENT_COUNT)
    parser.add_argument("--total-entries", type=int, default=DEFAULT_TOTAL_ENTRIES)
    parser.add_argument("--window-size", type=int, default=DEFAULT_WINDOW_SIZE)
    parser.add_argument("--steady-competitors", type=int, default=DEFAULT_STEADY_COMPETITORS)
    parser.add_argument("--toggled-competitors", type=int, default=DEFAULT_TOGGLED_COMPETITORS)
    parser.add_argument("--toggle-period", type=int, default=DEFAULT_TOGGLE_PERIOD)
    parser.add_argument("--warmup", type=int, default=DEFAULT_WARMUP)
    parser.add_argument("--trials", type=int, default=DEFAULT_TRIALS)
    parser.add_argument("--min-adaptive-gain-pct", type=float, default=5.0)
    parser.add_argument("--max-idle-loss-pct", type=float, default=2.0)
    parser.add_argument("--out-jsonl", type=Path, default=None)
    parser.add_argument("--format", choices=("md", "json"), default="md")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.plan:
        plan = build_sweep_plan(
            budgets=args.budgets,
            schedules=args.schedules,
            warmup_trials=args.warmup,
            measured_trials=args.trials,
            control_mode=args.control_mode,
            fixed_host_pool=args.host_pool_width,
            corpus_mode=args.corpus_mode,
            total_entries=args.total_entries,
            resident_count=args.resident_count,
            window_size=args.window_size,
            steady_competitors=args.steady_competitors,
            toggled_competitors=args.toggled_competitors,
            toggle_period=args.toggle_period,
        )
        payload = scrub_data({
            "control_mode": args.control_mode,
            "corpus_mode": args.corpus_mode,
            "budgets": list(args.budgets),
            "schedules": list(args.schedules),
            "total_trials_planned": len(plan),
            "entries": [
                {
                    "trial_index": item.trial_index,
                    "order_position": item.order_position,
                    "is_warmup": item.is_warmup,
                    "schedule": item.schedule,
                    "budget": item.budget,
                    "host_pool_width": item.host_pool_width,
                    "batch_max_workers": item.batch_max_workers,
                    "wave_count": len(item.waves),
                    "contended_waves": sum(1 for w in item.waves if w.competitors > 0),
                    "recovery_waves": sum(1 for w in item.waves if w.phase == "recovery"),
                }
                for item in plan
            ],
        })
        if args.format == "json":
            print(json.dumps(payload, indent=2))
        else:
            print(f"# BH #78 Sweep Plan ({args.control_mode}, {args.corpus_mode})")
            print()
            print("| Trial | Warmup | Pos | Schedule | Budget | Pool (`BLOOD_THREADS`) | `max_workers` | Waves | Contended | Recovery |")
            print("| ---: | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
            for row in payload["entries"]:
                print(
                    f"| {row['trial_index']} | {row['is_warmup']} | {row['order_position']} "
                    f"| {row['schedule']} | {row['budget']} | {row['host_pool_width']} "
                    f"| {row['batch_max_workers']} | {row['wave_count']} "
                    f"| {row['contended_waves']} | {row['recovery_waves']} |"
                )
        return 0

    if args.analyze is not None:
        records = load_records_jsonl(args.analyze)
    else:
        plan = build_sweep_plan(
            budgets=args.budgets,
            schedules=args.schedules,
            warmup_trials=args.warmup,
            measured_trials=args.trials,
            control_mode=args.control_mode,
            fixed_host_pool=args.host_pool_width,
            corpus_mode=args.corpus_mode,
            total_entries=args.total_entries,
            resident_count=args.resident_count,
            window_size=args.window_size,
            steady_competitors=args.steady_competitors,
            toggled_competitors=args.toggled_competitors,
            toggle_period=args.toggle_period,
        )
        records = run_sweep(plan, args.command, out_jsonl=args.out_jsonl)

    summary = build_decision_summary(
        records,
        min_adaptive_gain_pct=args.min_adaptive_gain_pct,
        max_idle_loss_pct=args.max_idle_loss_pct,
    )
    if args.format == "json":
        print(json.dumps(summary, indent=2))
    else:
        print(format_markdown(summary), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
