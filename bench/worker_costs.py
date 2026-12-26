"""Estimate the best possible schedule at fixed per-segment costs."""
import argparse
from pathlib import Path
from statistics import median


def read_trace(lines):
    jobs, phases = [], []
    current = {}
    for line in lines:
        tag, *numbers = line.split()
        values = tuple(map(int, numbers))
        if any(x < 0 for x in values):
            raise ValueError("negative index or time")
        if tag == "S" and len(values) == 2 and values[0] not in current:
            current[values[0]] = values[1]
        elif tag == "T" and len(values) == 5 and current:
            if set(current) != set(range(len(current))) or (jobs and len(current) != len(jobs[0])):
                raise ValueError("inconsistent segment indices")
            jobs.append([current[i] for i in range(len(current))])
            phases.append(values)
            current = {}
        else:
            raise ValueError(f"unexpected trace line {line!r}")
    if current or not jobs:
        raise ValueError("incomplete trace")
    costs = [median(samples) / 1e6 for samples in zip(*jobs)]
    return sorted(costs, reverse=True), [median(samples) / 1e6 for samples in zip(*phases)]


def lower_bound(costs, workers):
    """Lower bound in the units of costs, assuming identical independent cores."""
    costs = sorted(costs, reverse=True)
    bound = max(max(costs), sum(costs) / workers)
    for n in range(workers + 1, len(costs) + 1):
        # Among the n largest jobs, some core takes at least ceil(n / workers).
        width = (n + workers - 1) // workers
        bound = max(bound, sum(costs[n - width:n]))
        if workers < n <= 2 * workers:
            # Either one core runs three jobs or at least n - workers cores
            # run pairs. The lightest such pairs use the smallest eligible
            # jobs. Matching opposite ends minimizes the heaviest pair.
            light = costs[2 * workers - n:n]
            pairs = max(a + b for a, b in zip(light, reversed(light)))
            bound = max(bound, min(pairs, sum(costs[max(0, n - 3):n])))
    return bound


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial", type=Path, help="one-thread trace")
    parser.add_argument("parallel", type=Path, help="full-pool trace")
    parser.add_argument("--workers", type=int, default=18)
    parser.add_argument("--prep-ms", type=float, required=True)
    parser.add_argument("--stats-ms", type=float, required=True)
    args = parser.parse_args()
    costs, _ = read_trace(args.serial.read_text().splitlines())
    parallel, phases = read_trace(args.parallel.read_text().splitlines())
    if len(costs) != len(parallel) or args.workers < 1:
        parser.error("check the segment and worker counts")
    fixed = sum(phases[:3]) + phases[4] + args.prep_ms + args.stats_ms
    bound = lower_bound(costs, args.workers)
    print(f"{len(costs)} jobs on {args.workers} workers, all times in ms")
    print(f"work / workers {sum(costs) / args.workers:.4f}, scheduling lower bound {bound:.4f}")
    print(f"observed worker phase {phases[3]:.4f}, other phases {fixed:.4f}, modeled minimum {fixed + bound:.4f}")
    print(f"with full-pool job medians, work / workers {sum(parallel) / args.workers:.4f}, "
          f"scheduling lower bound {lower_bound(parallel, args.workers):.4f}")
    print("ranked costs", " ".join(f"{i}={x:.6f}" for i, x in enumerate(costs, 1)))


if __name__ == "__main__":
    main()
