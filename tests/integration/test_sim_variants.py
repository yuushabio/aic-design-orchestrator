"""Request variants and combined measures on every backend that implements them, on the RC
low-pass fixture (no PDK needed): the same request must give the same numbers."""

from __future__ import annotations

import csv
import math
import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import Backend, BackendContext
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.backends.vacask import VacaskBackend
from aicdo.backends.xyce import XyceBackend
from aicdo.ops.catalogue import SimRequest, SimResult

FIXTURES = Path(__file__).parent.parent / "fixtures"
TOOLS = Path.home() / "Workspace" / "tools"


def _have(name: str, path: Path) -> bool:
    return shutil.which(name) is not None or path.is_file()


def _xyce_ok() -> bool:
    return XyceBackend.binary(BackendContext(project_root=Path("."), run_dir=Path("."))) is not None


BACKENDS = [
    pytest.param(
        NgspiceBackend,
        id="ngspice",
        marks=[
            pytest.mark.requires_ngspice,
            pytest.mark.skipif(
                not _have("ngspice", TOOLS / "ngspice/bin/ngspice"), reason="ngspice not installed"
            ),
        ],
    ),
    pytest.param(
        XyceBackend,
        id="xyce",
        marks=[
            pytest.mark.requires_xyce,
            pytest.mark.skipif(not _xyce_ok(), reason="Xyce not installed"),
        ],
    ),
    pytest.param(
        VacaskBackend,
        id="vacask",
        marks=[
            pytest.mark.requires_vacask,
            pytest.mark.skipif(
                not _have("vacask", TOOLS / "vacask/bin/vacask"), reason="VACASK not installed"
            ),
        ],
    ),
]

AC = {"type": "ac", "sweep": "dec", "points": 10, "fstart": 1, "fstop": "100k"}


def request() -> SimRequest:
    """RC low-pass (1 k, 1 u; pole at 159 Hz). Two AC drives: `in` (1 V) and `aux` (off), and two
    variants: `half` (in = 0.5 V) and `swap` (in off, aux = 2 V, a different source value too)."""
    return SimRequest.model_validate(
        {
            "netlist_path": str(FIXTURES / "ngspice" / "rc_lowpass.sp"),
            "top": "rc",
            "analyses": [AC],
            "sources": [
                {"name": "in", "node": "in", "dc": 0, "ac": 1},
                {"name": "aux", "node": "aux", "dc": 0, "ac": 0},
            ],
            "elements": [{"kind": "r", "name": "coup", "node": "aux", "ref": "out", "value": "1k"}],
            "variants": [
                {"name": "half", "overrides": [{"source": "in", "ac": 0.5}], "analyses": [AC]},
                {
                    "name": "swap",
                    "overrides": [{"source": "in", "ac": 0}, {"source": "aux", "ac": 2}],
                    "analyses": [AC],
                },
            ],
            "measures": [
                {"name": "g", "analysis": "ac", "expr": "FIND vdb(out) AT=1k"},
                {
                    "name": "g_half",
                    "analysis": "ac",
                    "expr": "FIND vdb(out) AT=1k",
                    "variant": "half",
                },
                {
                    "name": "g_swap",
                    "analysis": "ac",
                    "expr": "FIND vdb(out) AT=1k",
                    "variant": "swap",
                },
                {"name": "d_half", "analysis": "ac", "expr": "PARAM='g-g_half'"},
                {"name": "d_swap", "analysis": "ac", "expr": "PARAM='g_swap-g'"},
                {"name": "twice", "analysis": "ac", "expr": "PARAM='2*d_half'"},
                {"name": "bw", "analysis": "ac", "expr": "WHEN vdb(out)=-9.0309 FALL=1"},
            ],
        }
    )


def _table(res: SimResult, variant: str) -> dict[str, list[float]]:
    art = next(
        a
        for a in res.artifacts
        if a.kind.value == "waveform"
        and a.metadata.get("analysis") == "ac"
        and a.metadata.get("variant", "") == variant
    )
    rows = list(csv.reader(Path(art.path).read_text().splitlines()))
    return {h: [float(r[k]) for r in rows[1:]] for k, h in enumerate(rows[0])}


def _reference() -> dict[str, float]:
    """Closed form of the circuit: `in` -(1 k)- `out` -(1 u)- ground, and `aux` -(1 k)- `out`.
    With `in` driven and `aux` at AC ground, out/in = 1 / (2 + jwRC); with `aux` driven (2 V)
    and `in` off, out = 2 / (2 + jwRC). The DC gain is -6.02 dB, so the -3 dB point lies 3.01 dB
    lower."""
    rc = 1e3 * 1e-6
    w = 2 * math.pi * 1e3
    return {
        "g": 20 * math.log10(abs(1 / (2 + 1j * w * rc))),
        "g_swap": 20 * math.log10(abs(2 / (2 + 1j * w * rc))),
        "bw": 2 / (2 * math.pi * rc),  # |H| = 1/(2 sqrt 2) where wRC = 2
    }


@pytest.mark.parametrize("backend_cls", BACKENDS)
async def test_variants_and_combined_measures(backend_cls: type[Backend], tmp_path: Path) -> None:
    ctx = BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        settings={"model_roots": {}} if backend_cls is VacaskBackend else {},
    )
    res = await backend_cls().handle("sim.run", request(), ctx)
    assert isinstance(res, SimResult)
    assert res.ok, res.messages
    assert not res.messages, res.messages
    m = res.measures
    ref = _reference()
    assert all(isinstance(m[k], float) for k in ("g", "g_half", "g_swap", "d_half", "d_swap", "bw"))
    # the circuit is linear: every simulator agrees with the closed form to rounding
    assert m["g"] == pytest.approx(ref["g"], abs=1e-4)
    assert m["g_swap"] == pytest.approx(ref["g_swap"], abs=1e-4)
    assert m["g_half"] == pytest.approx(ref["g"] - 20 * math.log10(2), abs=1e-4)  # half the drive
    # the cut-off is interpolated linearly in frequency on a 10 points/decade grid: 0.5 %
    assert m["bw"] == pytest.approx(ref["bw"], rel=5e-3)
    # PARAMs over measures of different runs
    assert m["d_half"] == pytest.approx(20 * math.log10(2), abs=1e-4)
    assert m["d_swap"] == pytest.approx(m["g_swap"] - m["g"], abs=1e-9)  # type: ignore[operator]
    assert m["twice"] == pytest.approx(2 * m["d_half"], abs=1e-9)
    # the variant runs leave their own datasets, labelled; "half" is the base curve - 6.02 dB
    base, half, swap = _table(res, ""), _table(res, "half"), _table(res, "swap")
    assert half["frequency"] == pytest.approx(base["frequency"], rel=1e-9)
    assert swap["frequency"] == pytest.approx(base["frequency"], rel=1e-9)
    for a, b in zip(base["vdb(out)"], half["vdb(out)"], strict=True):
        assert a - b == pytest.approx(20 * math.log10(2), abs=1e-6)
    # the base measures are those of the base run, not of a variant that ran after it
    k = min(range(len(base["frequency"])), key=lambda i: abs(base["frequency"][i] - 1e3))
    assert m["g"] == pytest.approx(base["vdb(out)"][k], abs=1e-3)


@pytest.mark.parametrize("backend_cls", BACKENDS)
async def test_a_variant_can_override_a_dc_value_and_run_its_own_sweep(
    backend_cls: type[Backend], tmp_path: Path
) -> None:
    dc = {"type": "dc", "source": "in", "start": 0, "stop": 1, "step": 0.25}
    req = SimRequest.model_validate(
        {
            "netlist_path": str(FIXTURES / "ngspice" / "rc_lowpass.sp"),
            "top": "rc",
            "analyses": [dc],
            "sources": [
                {"name": "in", "node": "in", "dc": 0},
                {"name": "aux", "node": "aux", "dc": 0},
            ],
            "elements": [{"kind": "r", "name": "coup", "node": "aux", "ref": "out", "value": "1k"}],
            "variants": [
                {"name": "aux1", "overrides": [{"source": "aux", "dc": 1}], "analyses": [dc]}
            ],
            "measures": [
                {"name": "a", "analysis": "dc", "expr": "FIND v(out) AT=0.5"},
                {"name": "b", "analysis": "dc", "expr": "FIND v(out) AT=0.5", "variant": "aux1"},
                {"name": "c", "analysis": "dc", "expr": "PARAM='b-a'"},
            ],
        }
    )
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")
    res = await backend_cls().handle("sim.run", req, ctx)
    assert isinstance(res, SimResult) and res.ok, res.messages
    # out = (in + aux) / 2 (no DC load on the capacitor): 0.25 for in = 0.5, then 0.75
    assert res.measures["a"] == pytest.approx(0.25, abs=1e-6)
    assert res.measures["b"] == pytest.approx(0.75, abs=1e-6)
    assert res.measures["c"] == pytest.approx(0.5, abs=1e-6)
