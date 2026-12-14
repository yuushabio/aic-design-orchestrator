"""Tcl script generation for Magic. Pure functions, no I/O."""

from __future__ import annotations

from pathlib import Path

DONE = "AICDO_DONE"
ERROR = "AICDO_ERROR"
DRC_ROW = "AICDO_DRC"
CELLS = "AICDO_CELLS"
TOPS = "AICDO_TOPS"
TOP = "AICDO_TOP"
SPICE = "AICDO_SPICE"


def tcl_quote(value: str | Path) -> str:
    """Brace-quote a literal for Tcl; rejects characters that cannot be braced safely."""
    s = str(value)
    if any(c in s for c in "{}\\\n\r"):
        raise ValueError(f"unsupported character in Tcl literal: {s!r}")
    return "{" + s + "}"


def is_gds(path: str | Path) -> bool:
    return Path(path).suffix.lower() in {".gds", ".gdsii", ".gds2"}


def wrap(body: list[str]) -> str:
    """Wrap commands so Tcl errors are reported on a marker line and Magic always quits."""
    lines = [
        "if {[catch {",
        *body,
        "} aicdo_err]} {",
        f'  puts "{ERROR} $aicdo_err"',
        "  quit -noprompt",
        "}",
    ]
    lines += [f"puts {DONE}", "quit -noprompt", ""]
    return "\n".join(lines)


def load_layout(layout_path: str | Path, cell: str | None) -> list[str]:
    """Commands that leave `aicdo_top` set to the loaded top cell and edit it as current."""
    p = Path(layout_path)
    if is_gds(p):
        cmds = [f"gds read {tcl_quote(p)}"]
        if cell:
            cmds.append(f"set aicdo_top {tcl_quote(cell)}")
        else:
            cmds.append(
                "set aicdo_top [lindex [lsearch -all -inline -not -exact "
                "[cellname list top] (UNNAMED)] 0]"
            )
        cmds += [
            'if {$aicdo_top eq ""} {error "no top cell found in GDS"}',
            "load $aicdo_top",
        ]
    else:
        stem = p.with_suffix("")
        cmds = [
            f"load {tcl_quote(stem)}",
            f"set aicdo_top {tcl_quote(cell or p.stem)}",
        ]
    cmds += [f'puts "{TOP} $aicdo_top"', "select top cell"]
    return cmds


def import_gds_script(gds_path: str | Path, top_cell: str | None) -> str:
    body = [f"gds read {tcl_quote(gds_path)}"]
    body.append(
        f'puts "{CELLS} [lsearch -all -inline -not -exact [cellname list allcells] (UNNAMED)]"'
    )
    body.append(f'puts "{TOPS} [lsearch -all -inline -not -exact [cellname list top] (UNNAMED)]"')
    if top_cell:
        body += [f"set aicdo_top {tcl_quote(top_cell)}", "load $aicdo_top"]
    else:
        body += [
            "set aicdo_top [lindex [lsearch -all -inline -not -exact "
            "[cellname list top] (UNNAMED)] 0]",
            'if {$aicdo_top ne ""} {load $aicdo_top}',
        ]
    body += [f'puts "{TOP} $aicdo_top"', "writeall force"]
    return wrap(body)


def export_gds_script(layout_path: str | Path, cell: str | None, out_gds: str | Path) -> str:
    body = load_layout(layout_path, cell)
    body += [f"gds write {tcl_quote(out_gds)}"]
    return wrap(body)


def drc_script(layout_path: str | Path, cell: str | None) -> str:
    body = load_layout(layout_path, cell)
    body += [
        "drc on",
        "drc check",
        "drc catchup",
        "foreach {why rects} [drc listall why] {",
        '  puts "' + DRC_ROW + '\\t[llength $rects]\\t[string map [list \\n { }] $why]"',
        "}",
    ]
    return wrap(body)


def extract_script(
    layout_path: str | Path,
    cell: str | None,
    out_spice: str | Path,
    lvs_mode: bool = True,
    make_ports: bool = False,
) -> str:
    body = load_layout(layout_path, cell)
    if make_ports:
        body += ["port makeall"]
    body += ["extract all"]
    if lvs_mode:
        body += ["ext2spice lvs"]
    body += [f"ext2spice -o {tcl_quote(out_spice)}", f'puts "{SPICE} $aicdo_top"']
    return wrap(body)


def probe_script() -> str:
    return wrap(["puts [version]"])
