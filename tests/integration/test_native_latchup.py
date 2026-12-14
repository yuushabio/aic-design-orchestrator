"""Latch-up ties of the native IHP MOS cells (rules LU.a / LU.b: every diffusion point within
20 um of a tie).

A MOS cell has one bulk tie beside its diffusion. When the diffusion runs more than 20 um from it
(wide multi-finger devices) the cell also gets a tie strip along the diffusion, strapped to the
end tie; every other cell is drawn as before. Measured with KLayout and the IHP deck, density off.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from aicdo.backends.native.scripts import build_script

from .test_native_devices import PDK_ROOT, build, drc_counts, lvs_match

pytestmark = [pytest.mark.requires_klayout]

# finger widths on the PCell grid (the engine's W snap is a separate matter): w / ng = 5 um
TRIGGERED = [
    # (model, w, l, ng)
    ("sg13_hv_nmos", "150u", "1.8u", 30),
    ("sg13_hv_pmos", "150u", "1.6u", 30),
    ("sg13_hv_nmos", "45u", "2.7u", 9),
    ("sg13_hv_pmos", "100u", "1.6u", 20),
]
SMALL = [
    ("sg13_hv_nmos", "22.05u", "1.8u", 5),
    ("sg13_hv_pmos", "47.1u", "0.8u", 10),
    ("sg13_lv_nmos", "40u", "0.5u", 8),
]

PROBE_PY = """
# Activ pieces of the MOS cell: those that carry a gate are the diffusion, the others the ties;
# prints the farthest distance (um) from a diffusion point to the nearest tie piece (euclidean)
import json
import pya
ly = pya.Layout()
ly.read(gds)
cell = [c for c in ly.each_cell() if c.name.startswith(("nmos", "pmos"))][0]
act = pya.Region(cell.begin_shapes_rec(ly.find_layer(1, 0))).merged()
poly = pya.Region(cell.begin_shapes_rec(ly.find_layer(5, 0)))
diff, ties = pya.Region(), pya.Region()
for p in act.each():
    r = pya.Region(p)
    (diff if not (r & poly).is_empty() else ties).insert(p)
far = 0
for p in diff.each():
    for pt in p.each_point_hull():
        # the diffusion corners are its farthest points from any tie piece
        best = min(
            max(0, max(t.bbox().left - pt.x, pt.x - t.bbox().right)) ** 2
            + max(0, max(t.bbox().bottom - pt.y, pt.y - t.bbox().top)) ** 2
            for t in ties.each()
        )
        far = max(far, best ** 0.5)
bb = cell.bbox()
print("PROBE " + json.dumps({"cell": cell.name, "ties": ties.count(), "far_um": far / 1000.0,
                             "w": bb.width(), "h": bb.height()}))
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


def one_device(model: str, w: str, length: str, ng: int, tied: bool) -> str:
    b = "s" if tied else "b"
    return (
        f".subckt one d g s b\nXM1 d g s {b} {model} w={w} l={length} ng={ng} m=1\n.ends one\n"
    )


async def flow(tmp: Path, text: str) -> tuple[Path, Path, Path]:
    gds, run, _ = await build(tmp, text, "one", "rows")
    return gds, run, run / "devices.gds"


@pytest.mark.parametrize("tied", [True, False])
@pytest.mark.parametrize(("model", "w", "length", "ng"), TRIGGERED)
async def test_wide_device_has_ties_within_20_um_and_is_drc_clean_and_lvs_matches(
    tmp_path: Path, model: str, w: str, length: str, ng: int, tied: bool
) -> None:
    gds, run, devs = await flow(tmp_path, one_device(model, w, length, ng, tied))
    got = probe(tmp_path, devs)
    assert got["ties"] == 2  # the end tie and the tie strip
    assert float(str(got["far_um"])) <= 20.0, got
    block = str(got["cell"])
    for variant in ("default", "maximal"):
        for tag, layout, top in (("cell", devs, block), ("top", gds, "one")):
            sub = tmp_path / f"{tag}_{variant}"
            sub.mkdir()
            assert await drc_counts(layout, top, sub, variant) == {}
    assert await lvs_match(gds, run / "netlist_lvs.sp", "one", tmp_path) is True


@pytest.mark.parametrize(("model", "w", "length", "ng"), SMALL)
async def test_narrow_device_is_drawn_as_before(
    tmp_path: Path, model: str, w: str, length: str, ng: int
) -> None:
    """One end tie only: no tie strip."""
    _, _, devs = await flow(tmp_path, one_device(model, w, length, ng, True))
    got = probe(tmp_path, devs)
    assert got["ties"] == 1
    assert float(str(got["far_um"])) <= 20.0


def test_the_script_text_holds_the_trigger() -> None:
    src = build_script("devices")
    assert re.search(r"lu_needs_strip\(act\.left, act\.right, ax1, ax2\)", src)
