"""aicdo's own BAG generators (aicdo_bag_analog) on IHP SG13G2, run through real BAG.

Netlist topology, GDS generation, and (with KLayout) the IHP DRC deck, default and maximal, and
STRICT LVS of the GDS against BAG's netlist (no `implicit_nets`: the taps must reach the supply
rails with metal) plus a direct tap-connectivity check (`klayout_tap_check.py`).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from aicdo.backends.bag import DEFAULT_BAG_HOME, BagBackend, runenv
from aicdo.backends.base import BackendContext
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LayoutRefResult,
    NetlistFromTemplateRequest,
)

HOME = Path(DEFAULT_BAG_HOME)
PDK = "ihp-sg13g2"
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"

pytestmark = [
    pytest.mark.requires_bag,
    pytest.mark.skipif(not (HOME / "ws_ihp").is_dir(), reason="BAG IHP plugin not installed"),
]

#: template -> {instance: (bulk, drain, gate, source)} of the top subcircuit
TOPOLOGY: dict[str, dict[str, tuple[str, str, str, str]]] = {
    "cs_amp": {"XN": ("VSS", "out", "in", "VSS"), "XP": ("VDD", "out", "vb", "VDD")},
    "inv_analog": {"XN": ("VSS", "out", "in", "VSS"), "XP": ("VDD", "out", "in", "VDD")},
    "cs_amp_diode": {"XN": ("VSS", "out", "in", "VSS"), "XP": ("VDD", "out", "out", "VDD")},
    "ota_5t": {
        "XT": ("VSS", "tail", "vb", "VSS"),
        "XINP": ("VSS", "d1", "inp", "tail"),
        "XINN": ("VSS", "out", "inn", "tail"),
        "XLD": ("VDD", "d1", "d1", "VDD"),
        "XLO": ("VDD", "out", "d1", "VDD"),
    },
    "nmos_mirror": {"XR": ("VSS", "iin", "iin", "VSS"), "XO": ("VSS", "iout", "iin", "VSS")},
    "diff_pair": {
        "XT": ("VSS", "tail", "vb", "VSS"),
        "XINP": ("VSS", "outn", "inp", "tail"),
        "XINN": ("VSS", "outp", "inn", "tail"),
    },
    "sa_double_tail": {
        "XT1": ("VSS", "tail1", "clk", "VSS"),
        "XINP": ("VSS", "dip", "inp", "tail1"),
        "XINN": ("VSS", "din", "inn", "tail1"),
        "XRP1": ("VDD", "dip", "clk", "VDD"),
        "XRP2": ("VDD", "din", "clk", "VDD"),
        "XMP": ("VSS", "outp", "dip", "VSS"),
        "XMN": ("VSS", "outn", "din", "VSS"),
        "XLN1": ("VSS", "outp", "outn", "VSS"),
        "XLN2": ("VSS", "outn", "outp", "VSS"),
        "XRS1": ("VSS", "outp", "clkb", "VSS"),
        "XRS2": ("VSS", "outn", "clkb", "VSS"),
        "XT2": ("VDD", "tail2", "clkb", "VDD"),
        "XLP1": ("VDD", "outp", "outn", "tail2"),
        "XLP2": ("VDD", "outn", "outp", "tail2"),
    },
    "comp_strongarm": {
        "XT": ("VSS", "tail", "clk", "VSS"),
        "XINP": ("VSS", "dip", "inp", "tail"),
        "XINN": ("VSS", "din", "inn", "tail"),
        "XLN1": ("VSS", "outn", "outp", "dip"),
        "XLN2": ("VSS", "outp", "outn", "din"),
        "XLP1": ("VDD", "outn", "outp", "VDD"),
        "XLP2": ("VDD", "outp", "outn", "VDD"),
        "XRD1": ("VDD", "dip", "clk", "VDD"),
        "XRD2": ("VDD", "din", "clk", "VDD"),
        "XRO1": ("VDD", "outn", "clk", "VDD"),
        "XRO2": ("VDD", "outp", "clk", "VDD"),
    },
}


NMOS_ONLY = {"nmos_mirror", "diff_pair"}

#: template -> pin directions in the CDL/PININFO (inputs I, outputs O, supplies B)
PININFO: dict[str, dict[str, str]] = {
    "sa_double_tail": {
        "inp": "I", "inn": "I", "clk": "I", "clkb": "I", "outp": "O", "outn": "O",
        "VDD": "B", "VSS": "B",
    },
    "comp_strongarm": {
        "inp": "I", "inn": "I", "clk": "I", "outp": "O", "outn": "O", "VDD": "B", "VSS": "B",
    },
}  # fmt: skip


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    (tmp_path / "run").mkdir()
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK)


def top_instances(text: str, cell: str) -> dict[str, tuple[str, ...]]:
    body = re.search(rf"\.SUBCKT {cell} .*?\.ENDS", text, re.S | re.I)
    assert body, f"no top subcircuit {cell}"
    out: dict[str, tuple[str, ...]] = {}
    for line in body.group(0).splitlines():
        m = re.match(r"(X\w+)\s+(.*?)\s*/\s*\S+", line)
        if m:
            out[m.group(1)] = tuple(m.group(2).split())
    return out


@pytest.mark.parametrize("name", sorted(TOPOLOGY))
async def test_netlist_topology(ctx: BackendContext, name: str) -> None:
    """The picker label resolves to the bundled specs; BAG writes the expected topology."""
    req = NetlistFromTemplateRequest(template=name, name=f"t_{name}", format="cdl", pdk=PDK)
    res = await BagBackend().handle("netlist.from_template", req, ctx)
    assert res.ok, res.messages
    cdl = next(a for a in res.artifacts if a.kind.value == "cdl")
    text = Path(cdl.path).read_text()
    assert "sg13_lv_nmos" in text
    assert top_instances(text, f"t_{name}") == TOPOLOGY[name]
    if name in PININFO:
        sub = re.search(rf"\.SUBCKT t_{name} (.*)\n\*\.PININFO (.*)", text)
        assert sub, "no top subcircuit header"
        assert set(sub.group(1).split()) == set(PININFO[name])
        assert dict(p.split(":") for p in sub.group(2).split()) == PININFO[name]


@pytest.mark.parametrize("name", sorted(TOPOLOGY))
async def test_layout_gds(ctx: BackendContext, name: str) -> None:
    spec = runenv.BUNDLED_SPECS / name / "gen.yaml"
    req = CreateFromNetlistRequest(
        netlist_text=f".subckt t_{name}\n.ends", name=f"t_{name}",
        options={"specs_file": str(spec), "pdk": PDK},
    )  # fmt: skip
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx)
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert res.layout is not None and Path(str(res.layout.path)).stat().st_size > 0


@pytest.mark.parametrize("name", sorted(TOPOLOGY))
async def test_one_pin_label_per_port(ctx: BackendContext, name: str) -> None:
    """Every port of the default template is labelled exactly once (the supply rails were
    labelled twice: the tap wrapper's rail and the core's re-exported rail)."""
    from aicdo.ir import gdsread

    req = CreateFromNetlistRequest(
        netlist_text=f".subckt t_{name}\n.ends", name=f"t_{name}",
        options={"specs_file": name, "pdk": PDK},
    )  # fmt: skip
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx)
    assert isinstance(res, LayoutRefResult) and res.ok and res.layout is not None, res.messages
    lay = gdsread.read_gds(Path(str(res.layout.path)))
    texts = [e.text for els in lay.cells.values() for e in els if e.kind == "text"]
    assert len(texts) == len(set(texts)), f"a pin is labelled twice: {sorted(texts)}"
    expected = {"VSS"} | (set() if name in NMOS_ONLY else {"VDD"})
    assert expected <= set(texts), sorted(texts)


async def test_parameters_reach_the_netlist(ctx: BackendContext) -> None:
    req = NetlistFromTemplateRequest(
        template="ota_5t", name="t_ota_big", format="cdl", pdk=PDK,
        params={"params": {"seg_in": 2, "seg_tail": 6, "seg_load": 6}},
    )  # fmt: skip
    res = await BagBackend().handle("netlist.from_template", req, ctx)
    assert res.ok, res.messages
    text = Path(next(a.path for a in res.artifacts if a.kind.value == "cdl")).read_text()
    assert "nmos4_standard_w80_l26_seg6" in text and "pmos4_standard_w120_l26_seg6" in text
    assert "nmos4_standard_w80_l26_seg2" in text


needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None or not PDK_ROOT.is_dir(),
    reason="klayout or the IHP PDK is missing",
)


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize(
    ("name", "tap_side"),
    [(name, "both") for name in sorted(TOPOLOGY)]
    + [("inv_analog", side) for side in ("left", "right")],
)
async def test_drc_and_lvs(
    ctx: BackendContext, tmp_path: Path, name: str, tap_side: str
) -> None:
    """DRC 0 with the default and the maximal IHP deck; strict LVS against BAG's netlist matches."""
    from aicdo.backends.klayout.backend import KLayoutBackend
    from aicdo.ops.catalogue import DrcRequest, LvsRequest

    cell = f"t_{name}"
    be = BagBackend()
    nl = await be.handle(
        "netlist.from_template",
        NetlistFromTemplateRequest(template=name, name=cell, format="cdl", pdk=PDK),
        ctx,
    )
    assert nl.ok, nl.messages
    cdl = Path(next(a.path for a in nl.artifacts if a.kind.value == "cdl"))
    lay = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=f".subckt {cell}\n.ends",
            name=cell,
            options={"specs_file": name, "pdk": PDK, "params": json.dumps({"tap_side": tap_side})},
        ),  # fmt: skip
        ctx,
    )
    assert isinstance(lay, LayoutRefResult) and lay.ok and lay.layout is not None, lay.messages
    gds = Path(str(lay.layout.path))

    out = tmp_path / "chk"
    # strict: no `implicit_nets`, so same-named VDD / VSS labels are NOT joined by the checker
    kctx = BackendContext(project_root=out, run_dir=out, pdk=PDK, pdk_root=str(PDK_ROOT))
    kl = KLayoutBackend()
    for variant in ("default", "maximal"):
        drc = await kl.handle(
            "verify.drc",
            DrcRequest(layout_path=str(gds), cell=cell, options={"deck_variant": variant}),
            kctx,
        )
        assert getattr(drc, "violations", None) == 0, (variant, drc.messages)
    lvs = await kl.handle(
        "verify.lvs", LvsRequest(layout_path=str(gds), netlist_path=str(cdl), cell=cell), kctx
    )
    assert getattr(lvs, "match", None) is True, lvs.messages

    # taps drawn and tied to VSS / VDD by metal (not by label), independent of the LVS deck
    proc = subprocess.run(
        ["klayout", "-b", "-r", str(Path(__file__).with_name("klayout_tap_check.py")),
         "-rd", f"gds={gds}", "-rd", f"cell={cell}"],
        capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), "")
    assert line, proc.stdout + proc.stderr
    res = json.loads(line[len("RESULT ") :])
    assert res["errors"] == [], res
    count = 2 if tap_side == "both" else 1
    assert res["substrate_taps"] >= count, res
    if name not in NMOS_ONLY:  # the NMOS-only cells have no well taps
        assert res["well_taps"] >= count, res


async def test_saved_user_copy_draws_a_cell(ctx: BackendContext, tmp_path: Path) -> None:
    """A user copy of inv_analog with tap_side=left (saved through the backend, outside the
    package) lists as a user template and draws a cell with its own defaults, by label and by id."""
    ctx.settings["user_template_dir"] = str(tmp_path / "user_templates")
    be = BagBackend()
    src = next(t for t in be.scan(ctx, "ihp") if t.label == "inv_analog")
    assert src.source == "bundled" and src.readonly
    new = be.save_template(ctx, src.name, "inv_left", {"tap_side": "left"})
    assert new.source == "user" and not new.readonly and new.params
    assert new.params["tap_side"] == "left"
    assert not str(new.path).startswith(str(runenv.GENERATORS_DIR))  # outside the package
    for ref in ("user/inv_left", new.name):
        res = await be.handle(
            "layout.create_from_netlist",
            CreateFromNetlistRequest(
                netlist_text=".subckt t_inv_left\n.ends", name="t_inv_left",
                options={"specs_file": ref, "pdk": PDK},
            ),
            ctx,
        )  # fmt: skip
        assert isinstance(res, LayoutRefResult) and res.ok, res.messages
        assert res.layout is not None and Path(str(res.layout.path)).stat().st_size > 0
        run_specs = yaml.safe_load((Path(ctx.run_dir) / "bag_specs.yaml").read_text())
        assert run_specs["params"]["tap_side"] == "left"
