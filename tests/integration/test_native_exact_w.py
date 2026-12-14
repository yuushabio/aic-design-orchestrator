"""Exact W of the native IHP MOS cells (user ruling: a layout generator draws the netlist exactly).

The PCell draws one finger width on its 5 nm grid and caps ng at 100. A MOS that it cannot draw
exactly (W / ng off the grid, or ng above 100) is drawn as parallel PCell instances with the
netlist's total finger count and exact total W; the instances share G / D / S / B in Metal1.
Every other device is drawn as before. Measured with KLayout and the IHP deck, density off.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from .test_native_devices import PDK_ROOT, build, drc_counts, lvs_match

pytestmark = [pytest.mark.requires_klayout]

# devices that the PCell cannot draw exactly:
# (model, w, l, ng, W in nm)
TRIGGERED = [
    ("sg13_hv_nmos", "187u", "1.8u", 38, 187000),  # 186.96u as one PCell
    ("sg13_hv_nmos", "747.8u", "1.8u", 152, 747800),  # ng 100, 747.5u as one PCell
    ("sg13_hv_nmos", "119.5u", "1.8u", 24, 119500),  # 119.4u as one PCell
    ("sg13_hv_pmos", "341.5u", "1.6u", 69, 341500),  # 341.205u as one PCell
]
UNTRIGGERED = [
    ("sg13_hv_nmos", "12.5u", "1.8u", 5),  # 2.5 um per finger: on the grid
    ("sg13_hv_pmos", "6u", "0.45u", 2),
]


def one_device(model: str, w: str, length: str, ng: int, tied: bool) -> str:
    b = "s" if tied else "b"
    return (
        f".subckt one d g s b\nXM1 d g s {b} {model} w={w} l={length} ng={ng} m=1\n.ends one\n"
    )


def extracted_devices(lvs_dir: Path) -> list[int]:
    """W (nm) of every device of the layout netlist KLayout extracted: `M$1 ... W=187u ...`."""
    cir = [p for p in lvs_dir.rglob("*_extracted.cir")]
    assert len(cir) == 1, list(lvs_dir.rglob("*"))
    text = re.sub(r"\n\+", " ", cir[0].read_text())  # continuation lines
    out = []
    for line in text.splitlines():
        if line.startswith("M"):
            m = re.search(r"\bW=([0-9.]+)u\b", line)
            assert m, line
            out.append(round(float(m.group(1)) * 1000))
    return out


PROBE_PY = """
import json
import pya
ly = pya.Layout()
ly.read(gds)
cell = [c for c in ly.each_cell() if c.name.startswith(("nmos", "pmos"))][0]
act = pya.Region(cell.begin_shapes_rec(ly.find_layer(1, 0))).merged()
poly = pya.Region(cell.begin_shapes_rec(ly.find_layer(5, 0)))
print("PROBE " + json.dumps({"cell": cell.name, "act": act.count(),
                             "gates": (poly & act).count()}))
"""


def probe(tmp: Path, gds: Path) -> dict[str, object]:
    (tmp / "probe.py").write_text(PROBE_PY)
    env = dict(os.environ, KLAYOUT_PATH=str(PDK_ROOT / "libs.tech/klayout"))
    r = subprocess.run(
        ["klayout", "-b", "-r", str(tmp / "probe.py"), "-rd", f"gds={gds}"],
        env=env, capture_output=True, text=True,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr[-800:]
    line = next(ln for ln in r.stdout.splitlines() if ln.startswith("PROBE "))
    out: dict[str, object] = json.loads(line[6:])
    return out


@pytest.mark.parametrize("tied", [True, False])
@pytest.mark.parametrize(("model", "w", "length", "ng", "w_nm"), TRIGGERED)
async def test_inexact_device_is_drawn_exactly_drc_clean_and_lvs_matches(
    tmp_path: Path, model: str, w: str, length: str, ng: int, w_nm: int, tied: bool
) -> None:
    text = one_device(model, w, length, ng, tied)
    gds, run, _ = await build(tmp_path, text, "one", "rows")
    devs = run / "devices.gds"
    # the LVS netlist is the netlist's: no drawn-W substitution, one device of the exact W
    assert f"w={w} " in (run / "netlist_lvs.sp").read_text()
    got = probe(tmp_path, devs)
    cell = str(got["cell"])
    assert got["gates"] == ng  # the netlist's total finger count, also above the PCell cap
    for variant in ("default", "maximal"):
        for tag, layout, top in (("cell", devs, cell), ("top", gds, "one")):
            sub = tmp_path / f"{tag}_{variant}"
            sub.mkdir()
            assert await drc_counts(layout, top, sub, variant) == {}
    assert await lvs_match(gds, run / "netlist_lvs.sp", "one", tmp_path) is True
    # the extracted layout netlist: ONE device (the parallel instances are merged), exact W
    assert extracted_devices(tmp_path / "lvs") == [w_nm]


@pytest.mark.parametrize(("model", "w", "length", "ng"), UNTRIGGERED)
async def test_exact_device_is_one_pcell(
    tmp_path: Path, model: str, w: str, length: str, ng: int
) -> None:
    """An on-grid device with ng <= 100 is drawn as before: one PCell, one set of Activ strips."""
    gds, run, _ = await build(tmp_path, one_device(model, w, length, ng, True), "one", "rows")
    got = probe(tmp_path, run / "devices.gds")
    assert got["gates"] == ng
    assert got["act"] == 2  # the finger Activ is one piece, plus the end tie
    assert await lvs_match(gds, run / "netlist_lvs.sp", "one", tmp_path) is True
