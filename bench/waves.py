#!/usr/bin/env python3
"""Measure parse_batch_profiled waves in isolated release builds on macOS."""

import argparse
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
WINDOW_SIZE = 6
PHASES = ("begin", "map", "prepare", "decode", "merge", "deliver", "unmap")
MARKER = r"""
priv fn wave_boundary(first: u64, phase: str, start: u64) -> u64 needs { std.sys.Stdio } fails { std.sys.IoError } {
    let elapsed = std.perf.now_ns() - start
    std.sys.Stdio.write_out("wave $first $phase $elapsed\n")?
    let ack = std.bytes.Bytes.new()
    if std.sys.Stdio.read_in(mut ack)? != 1 { return 0 }
    std.perf.now_ns()
}
"""


def instrument(source):
    """Insert boundaries into just the temporary profiled function."""
    start = source.index("pub fn parse_batch_profiled(")
    end = source.index("\n}", start)
    body = source[start:end]

    def replace(old, new):
        nonlocal body
        if body.count(old) != 1:
            raise ValueError(f"expected exactly one batch anchor: {old}")
        body = body.replace(old, new)

    replace("needs { std.sys.Fs, std.tasks.Tasks } {",
            "needs { std.sys.Fs, std.tasks.Tasks, std.sys.Stdio } {")
    anchors = [
        ("        let (maps, wave_meta, map_slots)", "begin"),
        ("            let wave = prepare_wave(", "map"),
        ("            let ordered_all = decode_wave_profiled(", "prepare"),
        ("            let slots = merge_wave_parallel(", "decode"),
        ("            deliver_slots_items(", "merge"),
        ("        close_maps_par(", "deliver"),
        ("        if stopped { break }", "unmap"),
    ]
    for anchor, phase in anchors:
        indent = anchor[:len(anchor) - len(anchor.lstrip())]
        lhs = "let stamp" if phase == "begin" else "let _" if phase == "unmap" else "stamp"
        arg = "std.perf.now_ns()" if phase == "begin" else "stamp"
        # A fallible exit here would abandon linear ReadMaps. The parent
        # rejects incomplete handshakes and mismatched clock totals.
        marker = f'wave_boundary(start, "{phase}", {arg})'
        line = f"{lhs} = try {{ {marker}? }} catch {{ std.sys.IoError {{ .. }} => 0 }}"
        replace(anchor, f"{indent}{line}\n{anchor}")
    return source[:start] + body + source[end:] + MARKER


def build(revision, binary, instrumented=True):
    sha = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"],
        text=True).strip()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        archive = subprocess.check_output([
            "git", "archive", sha, "--", "lib", "cli", "export", "cabi",
            "package.lock", "workspace.blood", "blood-lint.json"])
        subprocess.run(["tar", "-xf", "-", "-C", tmp], input=archive, check=True)
        if instrumented:
            batch = root / "lib/batch.blood"
            batch.write_text(instrument(batch.read_text()))
        shutil.copyfile(HERE / "waves.blood", root / "cli/main.blood")
        subprocess.run(["blood", "pkg", "fetch"], cwd=root, check=True)
        subprocess.run(["blood", "build", "cli.main", "--opt", "3", "--lto", "thin",
                        "-o", str(binary.resolve())], cwd=root, check=True)
    return sha


class RusageV4(ctypes.Structure):
    # sys/resource.h, rusage_info_v4. Keep unused fields in their ABI slots.
    _fields_ = [
        ("uuid", ctypes.c_uint8 * 16),
        ("user", ctypes.c_uint64),
        ("system", ctypes.c_uint64),
        ("wakeups", ctypes.c_uint64 * 2),
        ("pageins", ctypes.c_uint64),
        ("memory_lifetime_and_children", ctypes.c_uint64 * 11),
        ("disk_read", ctypes.c_uint64),
        ("writes_qos_and_footprint", ctypes.c_uint64 * 12),
        ("instructions", ctypes.c_uint64),
        ("cycles", ctypes.c_uint64),
        ("energy_footprint_and_runnable", ctypes.c_uint64 * 4),
    ]


class ProcessCounters:
    """Darwin sys/resource.h rusage_info_v4. CPU counters use Mach ticks."""

    def __init__(self):
        lib = ctypes.CDLL(None, use_errno=True)
        self.read = lib.proc_pid_rusage
        self.read.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
        self.buf = RusageV4()
        scale = (ctypes.c_uint32 * 2)()
        if lib.mach_timebase_info(ctypes.byref(scale)) or not scale[1]:
            raise RuntimeError("cannot determine Mach timebase")
        self.numer, self.denom = scale

    def __call__(self, pid):
        if self.read(pid, 4, ctypes.byref(self.buf)):
            raise OSError(ctypes.get_errno(), "proc_pid_rusage failed")
        v = self.buf
        return dict(user_ns=v.user * self.numer // self.denom,
                    system_ns=v.system * self.numer // self.denom,
                    pageins=v.pageins, disk_read_bytes=v.disk_read,
                    instructions=v.instructions, cycles=v.cycles)


def parse_total(child):
    fields = child.stdout.readline().split()
    if len(fields) != 11 or fields[0] != b"total" or child.stdout.read():
        raise ValueError("invalid batch result")
    keys = ("wall_ns", "count", "bytes", "snapshots", "kills", "hits", "misses",
            "prep_ns", "parse_ns", "merge_ns")
    return dict(zip(keys, map(int, fields[1:])))


def collect(child, count, counters, load, instrumented=True):
    if not instrumented:
        return parse_total(child), []
    rows = []
    for first in range(0, count, WINDOW_SIZE):
        row = dict(first=first, count=min(count-first, WINDOW_SIZE), phases={})
        for phase in PHASES:
            fields = child.stdout.readline().split()
            if len(fields) != 4 or fields[:3] != [b"wave", str(first).encode(), phase.encode()]:
                raise ValueError(f"missing boundary {first} {phase}")
            if phase == "begin":
                row["competitors"] = load(first // WINDOW_SIZE)
            now = counters(child.pid)
            if phase != "begin":
                delta = {k: now[k] - previous[k] for k in now}
                if min(delta.values()) < 0:
                    raise ValueError("process counter moved backwards")
                row["phases"][phase] = dict(ns=int(fields[3]), **delta)
            previous = now
            child.stdin.write(b".")
            child.stdin.flush()
        rows.append(row)
    return parse_total(child), rows


def measure(binary, files, workers, counters, load, instrumented=True):
    size = sum(p.stat().st_size for p in files)
    if not instrumented:
        load(0)
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic_ns()
    with subprocess.Popen([binary, *files], env=dict(os.environ, BLOOD_THREADS=str(workers)),
                          stdin=subprocess.PIPE if instrumented else subprocess.DEVNULL,
                          stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as child:
        try:
            total, rows = collect(child, len(files), counters, load, instrumented=instrumented)
        except BaseException:
            child.kill()
            raise
        if child.wait():
            raise RuntimeError("batch client failed")
    elapsed = time.monotonic_ns() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if total["bytes"] != size or total["count"] != len(files):
        raise ValueError("incomplete batch")
    cpu = round(1e9 * ((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)))
    outer = dict(ns=elapsed, cpu_ns=cpu, pageins=after.ru_majflt-before.ru_majflt,
                 reclaims=after.ru_minflt-before.ru_minflt)
    if instrumented:
        phases = [p for row in rows for p in row["phases"].values()]
        total["unmeasured_ns"] = total["wall_ns"] - sum(p["ns"] for p in phases)
        for phase, timer in (("prepare", "prep_ns"), ("decode", "parse_ns"), ("merge", "merge_ns")):
            if sum(row["phases"][phase]["ns"] for row in rows) < total[timer]:
                raise ValueError(f"{phase} markers do not enclose the library timer")
        if total["unmeasured_ns"] < 0 or sum(p["user_ns"]+p["system_ns"] for p in phases) > cpu*1.01:
            raise ValueError("inconsistent time counters")
    return dict(total=total, process=outer, waves=rows)


def inputs(directory, subset, count):
    files = sorted(directory.glob("*.dem"))
    if not files or subset < 0 or count < 0 or subset > len(files):
        raise ValueError("insufficient demo files")
    if subset:
        files = files[::len(files)//subset][:subset]
    return [files[i % len(files)] for i in range(count or len(files))]


def run(binaries, files, output, pairs, workers, load, instrumented=True, load_count=0, period=0):
    counters = ProcessCounters() if instrumented else None
    uname = os.uname()
    platform_info = dict(system=uname.sysname, release=uname.release, machine=uname.machine)
    schedule = dict(competitors=load_count, period=period)
    signature = None
    with output.open("x") as log:
        for rep in range(pairs + 1):
            for side in ([0, 1] if rep % 2 else [1, 0]):
                binary, sha = binaries[side]
                result = measure(binary, files, workers, counters, load, instrumented=instrumented)
                t = result["total"]
                key = tuple(t[k] for k in ("count", "bytes", "snapshots", "kills", "hits", "misses"))
                if signature is None:
                    signature = key
                if key != signature:
                    raise ValueError("batch totals or schema lookups changed")
                record = dict(rep=rep, side=side, revision=sha, workers=workers,
                              distinct_inputs=len(set(files)), window_size=WINDOW_SIZE,
                              instrumented=instrumented,
                              mode="instrumented" if instrumented else "uninstrumented",
                              load_schedule=schedule, platform=platform_info, **result)
                print(json.dumps(record), file=log, flush=True)
                print(rep, side, round(t["bytes"]/t["wall_ns"], 3), "GB/s",
                      result["process"]["pageins"], "page-ins", flush=True)


@contextmanager
def pressure(count, period):
    """Use a fixed number of competitors or switch them every period waves."""
    jobs = []
    burn = ("import time\nend = time.monotonic() + 1400\n"
            "while time.monotonic() < end: sum(range(20000))")

    def set_load(wave):
        busy = not period or (wave // period) % 2
        for job in jobs:
            if job.poll() is not None:
                raise RuntimeError("load process exited before measurement ended")
            job.send_signal(signal.SIGCONT if busy else signal.SIGSTOP)
        return count if busy else 0

    try:
        for _ in range(count):
            jobs.append(subprocess.Popen([sys.executable, "-c", burn]))
        if jobs:
            time.sleep(0.25)
        yield set_load
    finally:
        for job in jobs:
            job.kill()
        for job in jobs:
            job.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path, help="new JSONL file outside the checkout")
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--subset", type=int, default=0, help="stride-sample N inputs")
    parser.add_argument("--count", type=int, default=0, help="cycle inputs to N entries")
    parser.add_argument("--load", type=int, default=0, help="opt-in competing CPU processes")
    parser.add_argument("--period", type=int, default=0, help="toggle load every N waves, starting off")
    parser.add_argument("--uninstrumented", action="store_true",
                        help="compare unmodified lib/batch.blood builds without wave boundary markers")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("process counters require macOS")
    if args.pairs < 1 or args.workers < 1 or args.load < 0 or args.period < 0:
        parser.error("positive pairs and workers, nonnegative load and period required")
    if args.period and not args.load:
        parser.error("--period requires --load")
    if args.uninstrumented and args.period:
        parser.error("--period requires instrumented wave boundaries")
    if args.output.exists():
        parser.error("choose a new output file")
    instrumented = not args.uninstrumented
    files = inputs(args.directory, args.subset, args.count)
    with tempfile.TemporaryDirectory() as tmp:
        binaries = {}
        for revision in dict.fromkeys((args.baseline, args.candidate)):
            path = Path(tmp) / f"client{len(binaries)}"
            binaries[revision] = path, build(revision, path, instrumented=instrumented)
        with pressure(args.load, args.period) as load:
            run([binaries[args.baseline], binaries[args.candidate]], files,
                args.output, args.pairs, args.workers, load,
                instrumented=instrumented, load_count=args.load, period=args.period)


if __name__ == "__main__":
    main()
