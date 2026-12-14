from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends import magical as mg
from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.backends.magical import spectre
from aicdo.core.runner import ToolResult
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import CellSpec, Constraints, SymmetryPair
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import GenerateRequest, ListTemplatesRequest, ListTemplatesResult

FIX = Path(__file__).parent.parent / "fixtures" / "magical"

OTA5 = """.subckt ota5 inp inn out vbn vdd vss
M1 d1 inp tail vss nmos w=4u l=180n nf=4
M2 out inn tail vss nmos w=4u l=180n nf=4
M3 d1 d1 vdd vdd pmos w=8u l=180n nf=8
M4 out d1 vdd vdd pmos w=8u l=180n nf=8
M5 tail vbn vss vss nmos w=8u l=360n nf=8
.ends ota5
"""
PAIRS = [SymmetryPair(a="M1", b="M2"), SymmetryPair(a="M3", b="M4")]


def _spec(**kw: Any) -> CellSpec:
    return CellSpec(
        name="ota5",
        pdk="mock",
        netlist=Netlist.from_spice(OTA5),
        constraints=Constraints(symmetry_pairs=PAIRS),
        **kw,
    )


def _fake_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "src/examples/mockPDK").mkdir(parents=True)
    for n in ("mock.techfile", "techfile.simple", "mock.lef"):
        (home / "src/examples/mockPDK" / n).write_text("x")
    (home / "run_magical.sh").write_text("#!/bin/sh\n")
    (home / "venv/bin").mkdir(parents=True)
    (home / "venv/bin/python").write_text("")
    return home


def _ctx(tmp_path: Path, **settings: Any) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        settings={"magical_home": str(_fake_home(tmp_path)), **settings},
    )


def _patch_run(
    monkeypatch: pytest.MonkeyPatch, top: str, rc: int = 0, route: bool = True
) -> list[tuple[list[str], Any]]:
    calls: list[tuple[list[str], Any]] = []

    async def fake(argv: Any, cwd: Any = None, **kw: Any) -> ToolResult:
        calls.append((list(argv), cwd))
        if route:
            Path(cwd, f"{top}.route.gds").write_bytes(b"R")
            Path(cwd, f"{top}.place.gds").write_bytes(b"P")
        return ToolResult(argv=list(argv), returncode=rc, log_path=str(kw.get("log_path")))

    monkeypatch.setattr(mg, "run_tool", fake)
    return calls


# ---------------------------------------------------------------- writer


def test_write_spectre_golden() -> None:
    text, top = spectre.write_spectre(Netlist.from_spice(OTA5).subckts[0])
    assert top == "ota5"
    assert text == (FIX / "ota5.golden.sp").read_text()


def test_write_spectre_root_with_subckts_picks_top() -> None:
    nl = Netlist.from_spice(".subckt a x y\nM1 x y x x nmos w=1u l=1u\n.ends a\n" + OTA5)
    text, top = spectre.write_spectre(nl, top="ota5")
    assert top == "ota5"
    assert text.index("subckt a ") < text.index("topckt ota5")
    assert spectre.write_spectre(nl)[1] == "ota5"


def test_model_map() -> None:
    mm = {"my_n": "nch_lvt"}
    assert spectre.map_model("my_n", mm) == "nch_lvt"
    assert spectre.map_model("sg13_lv_nmos") == "nch"
    assert spectre.map_model("PMOS") == "pch"
    assert spectre.map_model("pch_lvt") == "pch"
    assert spectre.map_model("weird") == "weird"


def test_write_spectre_errors() -> None:
    with pytest.raises(spectre.SpectreError):
        spectre.write_spectre(Netlist())
    with pytest.raises(spectre.SpectreError):
        spectre.write_spectre(Netlist.from_spice(OTA5), top="nope")
    bad = Netlist.from_spice(".subckt t a b\nM1 a b a a nmos w=1u\n.ends t\n")
    bad.subckts[0].devices[0].terminals[0] = "a b"
    with pytest.raises(spectre.SpectreError):
        spectre.write_spectre(bad)


def test_read_ota1_and_roundtrip() -> None:
    nl = spectre.read_spectre((FIX / "ota1.sp").read_text())
    top = nl.subckts[0]
    assert top.name == "Core_test_flow"
    assert len(top.ports) == 8
    assert len(top.devices) == 25
    c1 = next(d for d in top.devices if d.name == "C1")
    assert c1.model == "cfmom_2t" and c1.terminals == ["OUTM", "net037"] and c1.params["nr"] == 210
    m0 = next(d for d in top.devices if d.name == "M0")
    assert m0.params["w"] == pytest.approx(60e-6) and m0.model == "nch_25ud18_mac"
    # IR -> text -> IR keeps connectivity (model names pass through the map)
    ident = {d.model: d.model for d in top.devices if d.model}
    text, name = spectre.write_spectre(nl, model_map=ident)
    back = spectre.read_spectre(text).subckts[0]
    assert name == "Core_test_flow"
    assert [(d.name, d.terminals, d.model) for d in back.devices] == [
        (d.name, d.terminals, d.model) for d in top.devices
    ]


def test_sym_symnet_golden() -> None:
    top = Netlist.from_spice(OTA5).subckts[0]
    pairs = [("M1", "M2"), ("M3", "M4")]
    nets = spectre.derive_net_pairs(top, pairs)
    assert nets == [("d1", "out"), ("inp", "inn")]
    sym, symnet = spectre.write_sym(top, "ota5", pairs, nets, ("vdd", "vss"))
    assert sym == (FIX / "ota5.golden.sym").read_text()
    assert symnet == (FIX / "ota5.golden.symnet").read_text()


# ---------------------------------------------------------------- flow


def test_build_flow() -> None:
    tech = {"techfile": "/t", "simple_tech_file": "/s", "lef": "/l"}
    flow = mg.MagicalBackend.build_flow("a.sp", tech, vdd=["VDD"])
    assert flow == {
        "spectre_netlist": "a.sp",
        "resultDir": "./",
        "techfile": "/t",
        "simple_tech_file": "/s",
        "lef": "/l",
        "vddNetNames": ["VDD"],
    }
    assert "hspice_netlist" in mg.MagicalBackend.build_flow("a.sp", tech, hspice=True)


# ---------------------------------------------------------------- probe / templates


async def test_probe_missing(tmp_path: Path) -> None:
    ctx = BackendContext(
        project_root=tmp_path, run_dir=tmp_path, settings={"magical_home": str(tmp_path / "no")}
    )
    res = await mg.MagicalBackend().probe(ctx)
    assert not res.available and res.details["missing"]


async def test_probe_ok_version_unknown(tmp_path: Path) -> None:
    res = await mg.MagicalBackend().probe(_ctx(tmp_path))
    assert res.available and res.version == "unknown"


async def test_list_templates(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    for n in ("ota1", "comp"):
        (Path(ctx.settings["magical_home"]) / "src/examples" / n).mkdir()
    res = await mg.MagicalBackend().handle("generator.list_templates", ListTemplatesRequest(), ctx)
    assert isinstance(res, ListTemplatesResult)
    assert [t.name for t in res.templates] == ["ota1", "comp"]
    with pytest.raises(UnsupportedOperation):
        await mg.MagicalBackend().handle("generator.nope", ListTemplatesRequest(), ctx)


# ---------------------------------------------------------------- generate


async def test_generate_netlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_run(monkeypatch, "ota5")
    ctx = _ctx(tmp_path, timeout=5)
    res = await mg.MagicalBackend().handle("generator.generate", GenerateRequest(spec=_spec()), ctx)
    assert res.ok, res.messages
    run = tmp_path / "run"
    assert calls[0][0] == [str(Path(ctx.settings["magical_home"]) / "run_magical.sh"),
                           str(run / "flow.json")]  # fmt: skip
    assert Path(calls[0][1]) == run.resolve()
    assert (run / "ota5.sp").read_text() == (FIX / "ota5.golden.sp").read_text()
    assert (run / "ota5.sym").read_text() == (FIX / "ota5.golden.sym").read_text()
    assert (run / "ota5.symnet").read_text() == (FIX / "ota5.golden.symnet").read_text()
    flow = json.loads((run / "flow.json").read_text())
    home = ctx.settings["magical_home"]
    assert flow["spectre_netlist"] == "ota5.sp"
    assert flow["techfile"] == f"{home}/src/examples/mockPDK/mock.techfile"
    assert flow["lef"].endswith("mock.lef") and "vddNetNames" not in flow
    gds = [a for a in res.artifacts if a.kind == ArtifactKind.GDS]
    assert [a.metadata["stage"] for a in gds] == ["route", "place"]
    assert gds[0].path.endswith("ota5.route.gds") and gds[0].metadata["main"]
    assert any("mock" in m for m in res.messages)


async def test_generate_options_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_run(monkeypatch, "ota5")
    ctx = _ctx(tmp_path, model_map={"nmos": "nch_lvt"})
    req = GenerateRequest(
        spec=_spec(),
        options={
            "lef": "/abs/my.lef",
            "vdd_nets": "vdd",
            "vss_nets": "vss",
            "model_map": "pmos=pch_lvt",
        },
        outputs=["gds", "oasis"],
    )
    res = await mg.MagicalBackend().handle("generator.generate", req, ctx)
    assert res.ok and any("oasis" in m for m in res.messages)
    flow = json.loads((tmp_path / "run/flow.json").read_text())
    assert flow["lef"] == "/abs/my.lef" and flow["vddNetNames"] == ["vdd"]
    sp = (tmp_path / "run/ota5.sp").read_text()
    assert "nch_lvt" in sp and "pch_lvt" in sp  # option map merges over settings map


async def test_generate_failure_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_run(monkeypatch, "ota5", rc=1)
    res = await mg.MagicalBackend().handle(
        "generator.generate", GenerateRequest(spec=_spec()), _ctx(tmp_path)
    )
    assert not res.ok and any("exited with 1" in m for m in res.messages)
    _patch_run(monkeypatch, "ota5", route=False)
    res = await mg.MagicalBackend().handle(
        "generator.generate", GenerateRequest(spec=_spec()), _ctx(tmp_path / "b")
    )
    assert not res.ok and any("no route.gds" in m for m in res.messages)


async def test_generate_bad_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_run(monkeypatch, "x")
    b = mg.MagicalBackend()
    bad_pair = CellSpec(
        name="ota5",
        pdk="m",
        netlist=Netlist.from_spice(OTA5),
        constraints=Constraints(symmetry_pairs=[SymmetryPair(a="M1", b="MX")]),
    )
    res = await b.handle("generator.generate", GenerateRequest(spec=bad_pair), _ctx(tmp_path))
    assert not res.ok and "MX" in res.messages[0]
    empty = CellSpec(name="n", pdk="m")
    res = await b.handle("generator.generate", GenerateRequest(spec=empty), _ctx(tmp_path / "b"))
    assert not res.ok
    res = await b.handle(
        "generator.generate", GenerateRequest(spec=empty, template="zzz"), _ctx(tmp_path / "c")
    )
    assert not res.ok and "unknown" in res.messages[0]


async def test_generate_template_copies_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    home = Path(ctx.settings["magical_home"])
    ex = home / "src/examples/ota1"
    ex.mkdir()
    (ex / "ota1.sp").write_text("topckt Core a b\nends Core\n")
    (ex / "ota1.json").write_text(
        json.dumps(
            {
                "spectre_netlist": "ota1.sp",
                "resultDir": "./",
                "techfile": "../mockPDK/mock.techfile",
                "simple_tech_file": "../mockPDK/techfile.simple",
                "lef": "../mockPDK/mock.lef",
            }
        )  # fmt: skip
    )
    calls = _patch_run(monkeypatch, "Core")
    res = await mg.MagicalBackend().handle(
        "generator.generate",
        GenerateRequest(spec=CellSpec(name="x", pdk="m"), template="ota1"),
        ctx,
    )
    assert res.ok, res.messages
    run = tmp_path / "run"
    flow = json.loads((run / "flow.json").read_text())
    assert flow["techfile"] == str((home / "src/examples/mockPDK/mock.techfile").resolve())
    assert (run / "ota1.sp").is_file() and (ex / "ota1.sp").is_file()
    assert calls[0][0][1] == str(run / "flow.json")
    assert not list(ex.glob("*.gds"))  # example dir untouched
