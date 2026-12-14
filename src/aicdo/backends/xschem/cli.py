"""xschem command-line construction (headless, batch)."""

from __future__ import annotations

from pathlib import Path


def base_argv(
    binary: str,
    rcfile: str | Path | None,
    netlist_dir: str | Path,
    *,
    no_x: bool = True,
) -> list[str]:
    """`xschem [-x] -q -r [--rcfile RC] -o DIR`.

    -x/--no_x: no X11 (netlist, svg, pdf); -q: quit when done; -r: no readline;
    -o/--netlist_path: output directory. (-b is --detach, not "batch".)
    """
    argv = [binary]
    if no_x:
        argv.append("-x")
    argv += ["-q", "-r"]
    if rcfile:
        argv += ["--rcfile", str(rcfile)]
    argv += ["-o", str(netlist_dir)]
    return argv


def netlist_argv(
    binary: str,
    sch: str | Path,
    netlist_dir: str | Path,
    rcfile: str | Path | None = None,
    lvs: bool = False,
    top_is_subckt: bool = False,
) -> list[str]:
    """Headless SPICE netlist: writes `<netlist_dir>/<sch stem>.spice`."""
    argv = base_argv(binary, rcfile, netlist_dir)
    tcl: list[str] = []
    if lvs or top_is_subckt:
        tcl.append("set top_is_subckt 1")
    if lvs:
        tcl.append("set lvs_netlist 1")
    if tcl:
        argv += ["--tcl", "; ".join(tcl)]
    argv += ["-n", "-s", str(sch)]
    return argv


def export_argv(
    binary: str,
    sch: str | Path,
    fmt: str,
    out_path: str | Path,
    netlist_dir: str | Path,
    rcfile: str | Path | None = None,
    size: tuple[int, int] = (1600, 1000),
) -> list[str]:
    """Image export via `xschem print FMT FILE W H` run as a post-load command.

    svg/pdf work with no X server (`-x`). png needs a reachable X display (`$DISPLAY`);
    the bare `--png` CLI flag is not used because it cannot render without X and, for
    svg, produces an empty drawing under `-x`.
    """
    if fmt not in {"svg", "png", "pdf"}:
        raise ValueError(f"unsupported xschem image format {fmt!r}")
    argv = base_argv(binary, rcfile, netlist_dir, no_x=fmt != "png")
    argv += ["--command", f"xschem print {fmt} {{{out_path}}} {size[0]} {size[1]}", str(sch)]
    return argv
