"""Assemble a `SimResult` from analysis datasets (shared by all simulator backends)."""

from __future__ import annotations

from pathlib import Path

from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ops.catalogue import SimResult, Trace
from aicdo.sim.data import MAX_PREVIEW_TRACES, Dataset, preview_traces, write_csv


def build_result(
    datasets: list[Dataset],
    run_dir: Path,
    *,
    measures: dict[str, float | str] | None = None,
    deck_path: Path | None = None,
    log_path: Path | None = None,
    messages: list[str] | None = None,
    save: list[str] | None = None,
    ok: bool = True,
) -> SimResult:
    """Preview traces (<= 8 in total, <= 400 points each; sweeps before op) of the base run, one
    waveform CSV per dataset (variant runs carry `variant` in their metadata), the deck as a
    `spice` artifact and the log."""
    artifacts: list[Artifact] = []
    if deck_path is not None:
        artifacts.append(Artifact(kind=ArtifactKind.SPICE, path=str(deck_path)))
    if log_path is not None:
        artifacts.append(Artifact(kind=ArtifactKind.LOG, path=str(log_path)))
    vectors: list[Trace] = []
    n_points = 0
    for i, ds in enumerate(datasets):
        stem = f"{i}_{ds.variant}_{ds.analysis}" if ds.variant else f"{i}_{ds.analysis}"
        csv_path = run_dir / f"waveform_{stem}.csv"
        rows = write_csv(ds, csv_path)
        n_points = max(n_points, rows)
        meta: dict[str, object] = {"analysis": ds.analysis, "x_label": ds.x_label, "points": rows}
        if ds.variant:
            meta["variant"] = ds.variant
        artifacts.append(Artifact(kind=ArtifactKind.WAVEFORM, path=str(csv_path), metadata=meta))
    base = [d for d in datasets if not d.variant]
    for ds in sorted(base, key=lambda d: d.analysis == "op"):
        room = MAX_PREVIEW_TRACES - len(vectors)
        if room > 0:
            vectors.extend(preview_traces(ds, save, max_traces=room))
    return SimResult(
        ok=ok,
        messages=messages or [],
        artifacts=artifacts,
        measures=measures or {},
        vectors=vectors,
        n_points=n_points,
    )
