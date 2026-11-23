from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Sequence

from lattis.cli import main as lattis_main


def _strip_binsmith_flags(argv: list[str]) -> tuple[bool, list[str]]:
    init_project_bin = False
    forwarded: list[str] = []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            forwarded.extend(argv[idx:])
            break
        if arg == "--project":
            init_project_bin = True
            idx += 1
            continue
        forwarded.append(arg)
        idx += 1
    return init_project_bin, forwarded


def _wants_help(argv: list[str]) -> bool:
    for arg in argv:
        if arg == "--":
            break
        if arg in {"-h", "--help"}:
            return True
    return False


def _print_binsmith_help() -> None:
    print("Binsmith options:")
    print("  --project  Initialize a project-local .binsmith/bin/ layered ahead of the global toolkit")
    print("  --global   Attach to the Lattis global workspace instead of the current directory")
    print("")
    print("Binsmith connects to the shared Lattis daemon (~/.lattis/).")
    print("")


def main(argv: Sequence[str] | None = None) -> None:
    os.environ.setdefault("AGENT_DEFAULT", "binsmith")

    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    init_project_bin, forwarded = _strip_binsmith_flags(raw_argv)

    if init_project_bin:
        (Path.cwd() / ".binsmith" / "bin").mkdir(parents=True, exist_ok=True)

    if _wants_help(raw_argv):
        _print_binsmith_help()

    lattis_main(forwarded)
