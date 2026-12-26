"""Optional subprocess CLI fallback invoking ``bloodhound export --format arrow``."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterable

from ._native import Backend, BloodhoundError, _convert_ipc_tables


def find_cli(cli_path: str | os.PathLike[str] | None = None) -> Path:
    """Locate the ``bloodhound`` CLI executable."""
    if cli_path is not None:
        p = Path(cli_path).expanduser().resolve()
        if p.is_file():
            return p
        raise FileNotFoundError(f"Configured CLI binary not found: {p}")
    env = os.environ.get("BLOODHOUND_CLI")
    if env:
        p = Path(env).expanduser().resolve()
        if p.is_file():
            return p
        raise FileNotFoundError(f"BLOODHOUND_CLI does not exist: {p}")
    found = shutil.which("bloodhound")
    if found:
        return Path(found)
    here = Path(__file__).resolve().parent
    repo_root = here.parent.parent.parent
    for candidate in (repo_root / "bloodhound", Path.cwd() / "bloodhound"):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Could not locate bloodhound CLI. Set BLOODHOUND_CLI or build with: "
        "blood build cli.main --opt 3 --lto thin -o ./bloodhound"
    )


def cli_parse_match(
    path: str | os.PathLike[str],
    *,
    datasets: str | Iterable[str] | None = None,
    tick_step: int = 64,
    with_inventory: bool = False,
    workers: int = 0,
    backend: Backend = "pyarrow",
    cli_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Parse a demo by running ``bloodhound export --format arrow`` into a temp directory."""
    exe = find_cli(cli_path)
    with tempfile.TemporaryDirectory(prefix="bloodhound-py-") as tmp:
        cmd = [
            str(exe),
            "export",
            os.fspath(path),
            "--out",
            tmp,
            "--format",
            "arrow",
            "--tick-step",
            str(int(tick_step)),
        ]
        if datasets is None or datasets == "all":
            cmd.extend(["--datasets", "all"])
        elif isinstance(datasets, str):
            cmd.extend(["--datasets", datasets])
        else:
            cmd.extend(["--datasets", ",".join(datasets)])
        if with_inventory:
            cmd.append("--with-inventory")
        if workers > 0:
            cmd.extend(["--workers", str(int(workers))])
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise BloodhoundError(
                f"CLI export failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )
        raw_tables: dict[str, bytes] = {}
        for arrow_file in sorted(Path(tmp).glob("*.arrow")):
            raw_tables[arrow_file.stem] = arrow_file.read_bytes()
    return _convert_ipc_tables(raw_tables, backend)
