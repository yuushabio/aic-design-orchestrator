#!/usr/bin/env python3
"""Write docs/backends/bag-templates.md, the option reference of the BAG templates.

A thin wrapper over `aicdo.backends.bag.template_docs` (static parsing, no BAG env needed). The
external sources are read from the BAG home (`--bag-home`, else `DEFAULT_BAG_HOME`); when they are
missing it warns and documents aicdo's own layers only. `--check` exits 1 when the file is stale.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from aicdo.backends.bag import DEFAULT_BAG_HOME, runenv
from aicdo.backends.bag.template_docs import render_reference

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "backends" / "bag-templates.md"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bag-home", default=DEFAULT_BAG_HOME)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--check", action="store_true", help="do not write, exit 1 when out of date")
    a = ap.parse_args()
    home = Path(a.bag_home).expanduser()
    warnings: list[str] = []
    text = render_reference([runenv.BUNDLED_SPECS], home if home.is_dir() else None, warnings)
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    out = Path(a.out)
    if a.check:
        return 0 if out.is_file() and out.read_text(encoding="utf-8") == text else 1
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
