"""BAG as a dialect of the generic converter: `netlist.from_template` writes standard SPICE, and
the `netlist.to_standard` op / "Convert to SPICE" stage action replace the design netlist."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends import bag as bagmod
from aicdo.backends.bag import BagBackend, load_specs
from aicdo.backends.bag.dialect import BAG_DIALECT
from aicdo.backends.core import CoreBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobState
from aicdo.core.runner import ToolResult
from aicdo.ir.netlist import parse_spice
from aicdo.ir.netlist_convert import all_dialects, detect_dialect, standardize
from aicdo.ops.catalogue import NetlistFromTemplateRequest
from tests.conftest import make_engine
from tests.unit.test_bag import FIX, ctx_for
from tests.unit.test_bag import make_home as make_sky_home


def make_home(tmp_path: Path) -> Path:
    """A BAG home with an IHP workspace holding the inverter specs."""
    home = make_sky_home(tmp_path)
    shutil.copytree(home / "ws", home / "ws_ihp")
    return home


def fake_run2(monkeypatch: pytest.MonkeyPatch, rc: int, writes: dict[str, str]) -> None:
    async def fake(argv, cwd=None, env=None, timeout=None, log_path=None, **kw):  # type: ignore[no-untyped-def]
        specs = load_specs(Path(next(a for a in argv if a.endswith(".yaml"))))
        for ext, text in writes.items():
            (Path(specs["root_dir"]) / f"{specs['impl_cell']}.{ext}").write_text(text)
        Path(log_path).write_text("")
        return ToolResult(argv=list(argv), returncode=rc)

    monkeypatch.setattr(bagmod, "run_tool", fake)


IHP_CDL = (FIX / "inv_ihp.cdl").read_text()
SKY_CDL = (FIX / "inv.cdl").read_text()


def test_dialect_is_registered_and_recognises_bag_netlists() -> None:
    assert BAG_DIALECT.name in [d.name for d in all_dialects()]
    assert detect_dialect(IHP_CDL) is not None and detect_dialect(IHP_CDL).name == "bag"  # type: ignore[union-attr]
    assert detect_dialect(".subckt a b\nR1 a b 1k\n.ends\n") is None


def test_ihp_bag_netlist_converts_to_the_ihp_card_form() -> None:
    res = standardize(IHP_CDL)
    assert res.dialect == "bag" and res.pdk == "ihp-sg13g2" and res.top == "aicdo_inv_ihp"
    assert res.warnings == []
    nl = parse_spice(res.text)
    assert [s.name for s in nl.subckts] == ["aicdo_inv_ihp"]
    xn, xp = nl.subckts[0].devices
    assert (xn.name, xn.model, xn.terminals) == ("XN", "sg13_lv_nmos", ["out", "in", "VSS", "VSS"])
    assert xn.params["w"] == pytest.approx(0.8e-6) and xn.params["ng"] == 2  # 0.4u * 2 fingers
    assert xp.params["w"] == pytest.approx(1.2e-6)
    assert "*.ipin in" in res.text and "*.opin out" in res.text


def test_sky130_bag_names_stand_for_the_pdk_devices() -> None:
    res = standardize(SKY_CDL)
    assert res.pdk == "sky130A" and res.warnings == []
    assert "XN out in VSS VSS sky130_fd_pr__nfet_01v8 w=0.42 l=0.15 nf=1 mult=2" in res.text


async def test_from_template_writes_standard_spice_and_keeps_the_cdl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    fake_run2(monkeypatch, 0, {"cdl": IHP_CDL})
    req = NetlistFromTemplateRequest(
        template="data/pkg/specs_gen/inv/gen.yaml", name="inv", pdk="ihp-sg13g2"
    )
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    spice = [a for a in res.artifacts if a.kind.value == "spice"]
    cdl = [a for a in res.artifacts if a.kind.value == "cdl"]
    assert len(spice) == 1 and spice[0].path.endswith("inv.sp")
    assert spice[0].metadata["role"] == "standard"
    assert len(cdl) == 1 and cdl[0].path.endswith("inv.cdl")
    assert cdl[0].metadata["role"] == "original"
    assert Path(cdl[0].path).read_text() == IHP_CDL
    assert "sg13_lv_nmos" in Path(spice[0].path).read_text()
    assert "nmos4_standard" not in Path(spice[0].path).read_text()
    assert any("kept as inv.cdl" in m for m in res.messages)


async def test_from_template_option_off_keeps_the_bag_netlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    fake_run2(monkeypatch, 0, {"cdl": IHP_CDL})
    req = NetlistFromTemplateRequest(
        template="data/pkg/specs_gen/inv/gen.yaml", name="inv", pdk="ihp-sg13g2",
        standard_spice=False,
    )
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    sp = next(a for a in res.artifacts if a.kind.value == "spice")
    assert Path(sp.path).read_text() == IHP_CDL
    assert not any(a.kind.value == "cdl" for a in res.artifacts)


async def test_from_template_conversion_failure_is_an_error_not_a_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    fake_run2(monkeypatch, 0, {"cdl": ".subckt top a b\nR1 a b 1k\n.ends\n"})
    req = NetlistFromTemplateRequest(
        template="data/pkg/specs_gen/inv/gen.yaml", name="inv", pdk="ihp-sg13g2"
    )
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert not res.ok and any("conversion failed" in m for m in res.messages)


def test_bag_declares_its_dialect_as_a_capability_feature() -> None:
    caps = BagBackend().capabilities()["netlist.from_template"]
    assert caps.features["netlist_dialect"] == "bag"


# ---------------------------------------------------------------- op and stage wiring


def make(tmp_path: Path, home: Path) -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    reg.register(BagBackend)
    return make_engine(tmp_path / "p", reg, f'[backends.bag]\nbag_home = "{home}"\n')


async def test_convert_spice_action_replaces_the_design_netlist_and_keeps_the_original(
    tmp_path: Path,
) -> None:
    eng = make(tmp_path, tmp_path / "bag")
    eng.designs.create("inv", pdk="ihp-sg13g2", netlist_text=IHP_CDL)
    job = await eng.flow.run_stage("inv", "netlist", "convert_spice", backend="core")
    job = await eng.jobs.wait(job.id)
    assert job.state == JobState.SUCCEEDED, job.result
    d = eng.designs.get("inv")
    text = eng.designs.read_netlist(d) or ""
    assert "sg13_lv_nmos" in text and "nmos4_standard" not in text
    assert [s.name for s in parse_spice(text).subckts] == ["aicdo_inv_ihp"]
    assert d.top == "aicdo_inv_ihp"
    names = [f.name for f in eng.designs.list_files("inv")]
    assert "inv_original.cdl" in names
    original = eng.designs.resolve_file("inv", "inv_original.cdl").read_text()
    assert original == IHP_CDL  # the CDL as it was, in the design files
    assert "original netlist kept as inv_original.cdl" in d.stages["netlist"].summary
    assert d.stages["netlist"].action == "convert_spice"


async def test_convert_spice_action_reports_what_it_cannot_convert(tmp_path: Path) -> None:
    eng = make(tmp_path, tmp_path / "bag")
    eng.designs.create("x", pdk="ihp-sg13g2", netlist_text=".subckt t a b\nR1 a b 1k\n.ends\n")
    job = await eng.flow.run_stage("x", "netlist", "convert_spice", backend="core")
    job = await eng.jobs.wait(job.id)
    assert job.state == JobState.FAILED or not (job.result or {}).get("ok", True)
    d = eng.designs.get("x")
    assert d.stages["netlist"].status == "failed"
    assert (eng.designs.read_netlist(d) or "").startswith(".subckt t")  # untouched


def test_from_template_result_stores_the_converted_netlist_and_the_cdl(tmp_path: Path) -> None:
    from aicdo.core.design import DesignStore
    from aicdo.core.stages import apply_result, get_stage

    store = DesignStore(tmp_path / "d")
    design = store.create("inv", pdk="ihp-sg13g2")
    sp, cdl = tmp_path / "inv.sp", tmp_path / "inv.cdl"
    sp.write_text(standardize(IHP_CDL).text)
    cdl.write_text(IHP_CDL)
    arts = [
        {"kind": "spice", "path": str(sp), "metadata": {"role": "standard"}},
        {"kind": "cdl", "path": str(cdl), "metadata": {"role": "original"}},
    ]
    action = get_stage("netlist").action("from_template")
    apply_result(
        store, design, "netlist", action, "j1", "bag", {}, {}, {"ok": True, "artifacts": arts}, None
    )
    assert "sg13_lv_nmos" in (store.read_netlist(design) or "")
    assert store.resolve_file("inv", "inv.cdl").read_text() == IHP_CDL
    assert "original netlist kept as inv.cdl" in design.stages["netlist"].summary
