"""Benchmark matrix: placers x routers x designs -> one metrics table (CSV and markdown).

The runner is independent of how a combination is executed: `run_matrix` takes a "run one
combination" function (`RunOne`), so the native engine, an external script or a test fake can
all drive it. `RunOne` gets a `BenchCase` and returns a flat dict of metrics (it may be sync
or async). If it raises, or returns `{"error": "..."}`, the row is marked failed.
"""

from __future__ import annotations

import csv
import inspect
import io
import time
from collections.abc import Awaitable, Callable, Sequence
from itertools import product
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

Scalar = float | int | str | bool | None


class BenchCase(BaseModel):
    design: str
    placer: str | None = None
    router: str | None = None
    placer_options: dict[str, Any] = Field(default_factory=dict)
    router_options: dict[str, Any] = Field(default_factory=dict)


class BenchRow(BaseModel):
    design: str
    placer: str | None
    router: str | None
    ok: bool
    runtime_s: float
    error: str | None = None
    metrics: dict[str, Scalar] = Field(default_factory=dict)


RunOne = Callable[[BenchCase], dict[str, Any] | Awaitable[dict[str, Any]]]

FIXED_COLUMNS = ["design", "placer", "router", "ok", "runtime_s", "error"]


class BenchReport(BaseModel):
    rows: list[BenchRow] = Field(default_factory=list)

    def metric_columns(self) -> list[str]:
        cols: list[str] = []
        for r in self.rows:
            for k in r.metrics:
                if k not in cols:
                    cols.append(k)
        return cols

    def header(self) -> list[str]:
        return [*FIXED_COLUMNS, *self.metric_columns()]

    def _cells(self, r: BenchRow) -> list[Scalar]:
        fixed: list[Scalar] = [
            r.design,
            r.placer or "",
            r.router or "",
            r.ok,
            round(r.runtime_s, 3),
            r.error or "",
        ]
        return [*fixed, *(r.metrics.get(c) for c in self.metric_columns())]

    def to_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(self.header())
        for r in self.rows:
            w.writerow(["" if c is None else c for c in self._cells(r)])
        return buf.getvalue()

    def to_markdown(self) -> str:
        head = self.header()
        lines = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
        for r in self.rows:
            cells = ["" if c is None else str(c).replace("|", "\\|") for c in self._cells(r)]
            lines.append("| " + " | ".join(cells) + " |")
        if not self.rows:
            lines.append("| " + " | ".join(["(no runs)"] + [""] * (len(head) - 1)) + " |")
        return "\n".join(lines) + "\n"

    def write(self, out_dir: str | Path, stem: str = "bench") -> tuple[Path, Path]:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        csv_path, md_path = d / f"{stem}.csv", d / f"{stem}.md"
        csv_path.write_text(self.to_csv())
        md_path.write_text(self.to_markdown())
        return csv_path, md_path


def expand_matrix(
    placers: Sequence[str],
    routers: Sequence[str],
    designs: Sequence[str],
    placer_options: dict[str, dict[str, Any]] | None = None,
    router_options: dict[str, dict[str, Any]] | None = None,
) -> list[BenchCase]:
    """All combinations. No routers means placement only; no placers or no designs, nothing."""
    if not placers or not designs:
        return []
    po, ro = placer_options or {}, router_options or {}
    router_choices: list[str | None] = [*routers] if routers else [None]
    return [
        BenchCase(
            design=d,
            placer=p,
            router=r,
            placer_options=po.get(p, {}),
            router_options=ro.get(r, {}) if r else {},
        )
        for d, p, r in product(designs, placers, router_choices)
    ]


async def run_cases(cases: Sequence[BenchCase], run_one: RunOne) -> BenchReport:
    """Run the cases one after the other; a failing case becomes a failed row."""
    report = BenchReport()
    for case in cases:
        t0 = time.monotonic()
        error: str | None = None
        metrics: dict[str, Scalar] = {}
        try:
            res = run_one(case)
            if inspect.isawaitable(res):
                res = await res
            err = res.get("error")
            if err:
                error = str(err)
            metrics = {k: v for k, v in res.items() if k != "error"}
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        report.rows.append(
            BenchRow(
                design=case.design,
                placer=case.placer,
                router=case.router,
                ok=error is None,
                runtime_s=time.monotonic() - t0,
                error=error,
                metrics=metrics,
            )
        )
    return report


async def run_matrix(
    placers: Sequence[str],
    routers: Sequence[str],
    designs: Sequence[str],
    run_one: RunOne,
    placer_options: dict[str, dict[str, Any]] | None = None,
    router_options: dict[str, dict[str, Any]] | None = None,
) -> BenchReport:
    cases = expand_matrix(placers, routers, designs, placer_options, router_options)
    return await run_cases(cases, run_one)
