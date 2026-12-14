"""The measurement evaluator against a live ngspice `.meas` on the same data: the cases recorded in
tests/fixtures/measure/ngspice_meas.json are re-run here (guards against a change of ngspice
behaviour; the unit test replays the recorded numbers without ngspice)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from aicdo.ops.catalogue import SimMeasure
from aicdo.sim import dataset_from_plot, parse_ascii_raw, parse_meas_log
from aicdo.sim.measure import evaluate_measures

FIX = Path(__file__).parent.parent / "fixtures" / "measure"
NGSPICE = Path.home() / "Workspace" / "tools" / "ngspice" / "bin" / "ngspice"
BIN = shutil.which("ngspice") or str(NGSPICE)

pytestmark = [
    pytest.mark.requires_ngspice,
    pytest.mark.skipif(not Path(BIN).is_file(), reason="ngspice not installed"),
]

DECK = """* meas semantics
V1 in 0 dc 0 ac 1 pulse(0 1 1u 1u 1u 2u 6u)
R1 in out 1k
C1 out 0 1n
Vdd dd 0 dc 0
R2 dd mid 1k
R3 mid 0 1k
B1 o2 0 V = 1.2 - v(dd)
R4 o2 0 1meg
"""
RUN = {"tran": "tran 50n 12u", "ac": "ac dec 20 1 1g", "dc": "dc Vdd 0 1.2 0.1"}


@pytest.mark.parametrize("analysis", list(RUN))
def test_evaluator_matches_a_live_ngspice(analysis: str, tmp_path: Path) -> None:
    cases = json.loads((FIX / "ngspice_meas.json").read_text())[analysis]["cases"]
    cards = "".join(f".meas {analysis} m{k} {c['expr']}\n" for k, c in enumerate(cases))
    deck = f"{DECK}{cards}.control\nset filetype=ascii\n{RUN[analysis]}\nwrite d.raw\n.endc\n.end\n"
    (tmp_path / "d.cir").write_text(deck)
    p = subprocess.run([BIN, "-b", "d.cir"], cwd=tmp_path, capture_output=True, text=True)
    ng = parse_meas_log(p.stdout + p.stderr, [f"m{k}" for k in range(len(cases))])
    ds = dataset_from_plot(parse_ascii_raw((tmp_path / "d.raw").read_text())[-1], analysis)
    for k, case in enumerate(cases):
        mine = evaluate_measures(
            [SimMeasure(name="m", analysis=analysis, expr=case["expr"])], {None: [ds]}
        )
        theirs = ng.get(f"m{k}")
        if isinstance(theirs, float):
            assert mine.values.get("m") == pytest.approx(theirs, rel=2e-5, abs=1e-18), case["expr"]
        else:
            assert "m" not in mine.values, (case["expr"], mine.values)
            assert mine.errors["m"]
