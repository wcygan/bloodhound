#!/usr/bin/env python3
"""Build the four comparison binaries for revision 8759d24 in a new directory."""
from argparse import ArgumentParser
from pathlib import Path
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
REVISION = "8759d24"


def build(work, dest):
    subprocess.run(["blood", "build", "cli.main", "--opt", "3", "--lto", "thin", "-o", dest],
                   cwd=work, check=True)


def driver(work):
    for name in ("main.blood", "queries.blood"):
        source = (ROOT / "cli" / name).read_text()
        source = source.replace(".list_messages_par(", ".list_messages(")
        source = source.replace(".parse_match_selective(", ".parse_match_with_workers(")
        # The original public API only accepted a single point.
        source = source.replace("nav.find_areas_par(pview)",
                                "std.tasks.par_map_dynamic(pview, 128, { p => nav.find_area(p) })")
        (work / "cli" / name).write_text(source)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="directory to create outside the checkout")
    dest = parser.parse_args().output.resolve()
    dest.mkdir()
    with TemporaryDirectory() as folder:
        work = Path(folder)
        archive = subprocess.check_output(
            ["git", "archive", REVISION, "lib", "cli", "package.lock", "workspace.blood", "blood-lint.json"],
            cwd=ROOT,
        )
        subprocess.run(["tar", "-xf", "-"], cwd=work, input=archive, check=True)
        original = work / "original"
        copyfile(work / "cli/main.blood", original)
        build(work, dest / "stock")

        # Use the current measurement boundaries with the unmodified library.
        driver(work)
        build(work, dest / "cold")

        # Equalize the f32 rounding of output values for byte comparisons.
        copyfile(original, work / "cli/main.blood")
        (work / "cli/queries.blood").unlink()
        demo = work / "lib/demo.blood"
        old = "p.vx * p.vx + p.vy * p.vy + p.vz * p.vz"
        new = "std.f32.fma(p.vx, p.vx, std.f32.fma(p.vy, p.vy, p.vz * p.vz))"
        text = demo.read_text()
        if text.count(old) != 1:
            raise ValueError("unexpected velocity formula")
        demo.write_text(text.replace(old, new))
        build(work, dest / "export")

        # Supply identical area weights, centroids and Distance edges to the
        # original spatial algorithms. Keep their original route tie order.
        driver(work)
        patch = (ROOT / "bench/nav-rounding.patch").read_bytes()
        subprocess.run(["patch", "-s", "-p1"], cwd=work, input=patch, check=True)
        build(work, dest / "queries")


if __name__ == "__main__":
    main()
