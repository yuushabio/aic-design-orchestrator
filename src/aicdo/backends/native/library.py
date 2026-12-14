"""Native engine side of the device library: make a library's run data usable for placing."""

from __future__ import annotations

from pathlib import Path

from aicdo.backends.base import BackendContext
from aicdo.ir.devicelib import DeviceLibrary, LibraryError
from aicdo.ir.layoutref import LayoutRef


def consumer_dir(ctx: BackendContext, name: str | None, consumer: str) -> Path:
    """`<design dir>/<consumer>` when the design exists (like create), else the job run dir."""
    design_dir = Path(ctx.project_root) / ".aicdo" / "designs" / (name or "")
    return (design_dir if name and design_dir.is_dir() else Path(ctx.run_dir)) / consumer


def adopt_library(
    layout: LayoutRef, consumer: str, ctx: BackendContext, name: str | None
) -> LayoutRef | None:
    """A native run ref for placing ``layout``'s device library as ``consumer``; None when the
    layout needs no such step (no library, or already a run of ``consumer``).

    A library made by ``consumer`` itself is used in place (its run directory). A library of
    another backend is *copied* into the consumer's own run directory, so the producer's files
    (and the library, for the next consumer) stay as they were.
    """
    if not layout.device_lib:
        return None
    if (
        layout.kind == "native"
        and layout.backend == consumer
        and layout.run_dir
        and (Path(layout.run_dir) / "problem.json").is_file()
    ):
        return None
    lib = DeviceLibrary.load(layout.device_lib)
    lib.check()
    if lib.producer == consumer:
        run = Path(lib.dir or "")
    else:
        run = consumer_dir(ctx, name, consumer)
        if run.resolve() == Path(lib.dir or "").resolve():
            raise LibraryError(f"consumer run directory {run} is the library's own")
        lib.copy_to(run)
    return LayoutRef(
        kind="native", backend=consumer, run_dir=str(run), cell=lib.cell,
        device_lib=layout.device_lib,
    )  # fmt: skip
