from __future__ import annotations

import json
from pathlib import Path

import pytest

from aicdo.backends.align import AlignBackend
from aicdo.backends.align import constraints as cmap
from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.core.runner import ToolResult
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import (
    CellSpec,
    Constraints,
    MatchingGroup,
    PlacementStyle,
    SymmetryPair,
)
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    ListTemplatesRequest,
    PlaceRequest,
    RouteRequest,
)

FIX = Path(__file__).parent.parent / "fixtures" / "align"
NETLIST = Netlist.from_spice((FIX / "ota.sp").read_text())


def _golden(name: str) -> object:
    return json.loads((FIX / name).read_text())


def test_translate_golden() -> None:
    c = Constraints(
        symmetry_pairs=[
            SymmetryPair(a="mn2", b="mn3"),
            SymmetryPair(a="mp4", b="mp5"),
            SymmetryPair(a="mn1", b="mn1"),
            SymmetryPair(a="ma", b="mb", axis="horizontal"),
        ],
        matching_groups=[
            MatchingGroup(name="cm", devices=["mn1", "mn4"],
                          style=PlacementStyle.COMMON_CENTROID),
            MatchingGroup(name="id", devices=["mp4", "mp5"],
                          style=PlacementStyle.INTERDIGITATED),
        ],
        aspect_ratio=1.0,
    )  # fmt: skip
    got = cmap.translate(c, NETLIST.subckts[0])
    assert got == _golden("symmetric_ota.json")


def test_translate_supplies_only() -> None:
    assert cmap.translate(Constraints(), NETLIST.subckts[0]) == _golden("supplies_only.json")


def test_translate_explicit_supplies_override() -> None:
    got = cmap.translate(Constraints(), NETLIST, power_ports="a, b", ground_ports=["0"])
    assert got == [
        {"constraint": "PowerPorts", "ports": ["A", "B"]},
        {"constraint": "GroundPorts", "ports": ["0"]},
    ]


def test_infer_supply_ports() -> None:
    assert cmap.infer_supply_ports(["vdd", "0", "vin", "VSS"]) == (["vdd"], ["0", "VSS"])


def _ctx(tmp_path: Path, **settings: object) -> BackendContext:
    home = tmp_path / "align_home"
    pdk = home / "pdks" / "FinFET14nm_Mock_PDK"
    pdk.mkdir(parents=True, exist_ok=True)
    (pdk / "layers.json").write_text("{}")
    (pdk / "models.sp").write_text(".model n nmos\n.model p pmos\n")
    ex = home / "examples" / "ota1"
    ex.mkdir(parents=True, exist_ok=True)
    (ex / "ota1.sp").write_text((FIX / "ota.sp").read_text())
    (ex / "ota1.const.json").write_text("[]")
    fake = tmp_path / "schematic2layout.py"
    fake.write_text("")
    settings = {"binary": str(fake), "align_home": str(home), **settings}
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings=settings)


def _spec(**kw: object) -> CellSpec:
    return CellSpec(name="five_transistor_ota", pdk="FinFET14nm", netlist=NETLIST, **kw)


def _fake_run(
    monkeypatch: pytest.MonkeyPatch, returncode: int = 0, write: bool = True
) -> list[tuple[list[str], Path]]:
    calls: list[tuple[list[str], Path]] = []

    async def fake(argv, cwd=None, **kw):  # type: ignore[no-untyped-def]
        calls.append((list(argv), Path(cwd)))
        if write:
            (Path(cwd) / "FIVE_TRANSISTOR_OTA_0.gds").write_bytes(b"\x00\x06\x00\x02\x00\x07")
            (Path(cwd) / "FIVE_TRANSISTOR_OTA_0.lef").write_text("LEF")
            (Path(cwd) / "3_pnr").mkdir()
            (Path(cwd) / "3_pnr" / "FIVE_TRANSISTOR_OTA_0.json").write_text("{}")
        Path(kw["log_path"]).write_text("log line\n")
        return ToolResult(argv=list(argv), returncode=returncode, duration=1.0)

    monkeypatch.setattr("aicdo.backends.align.run_tool", fake)
    return calls


async def test_generate_argv_and_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_run(monkeypatch)
    ctx = _ctx(tmp_path)
    spec = _spec(constraints=Constraints(symmetry_pairs=[SymmetryPair(a="mn2", b="mn3")]))
    req = GenerateRequest(
        spec=spec, outputs=["gds", "lef"], options={"variants": 2, "seed": 3, "skip_gds": False}
    )
    res = await AlignBackend().handle("generator.generate", req, ctx)
    assert res.ok, res.messages
    argv, cwd = calls[0]
    run = tmp_path / "run"
    assert cwd == run / "work"
    assert argv[:8] == [
        str(tmp_path / "schematic2layout.py"), str(run / "netlist"), "-p",
        str(tmp_path / "align_home/pdks/FinFET14nm_Mock_PDK"), "-s", "five_transistor_ota",
        "-w", str(run / "work"),
    ]  # fmt: skip
    assert argv[8:] == ["-f", str(run / "netlist/five_transistor_ota.sp"), "-n", "2", "--seed", "3"]
    assert ".subckt five_transistor_ota" in (run / "netlist/five_transistor_ota.sp").read_text()
    consts = json.loads((run / "netlist/five_transistor_ota.const.json").read_text())
    assert consts[0] == {"constraint": "PowerPorts", "ports": ["VDD"]}
    assert {"constraint": "SymmetricBlocks", "pairs": [["MN2", "MN3"]], "direction": "V"} in consts
    kinds = {a.kind for a in res.artifacts}
    assert {ArtifactKind.GDS, ArtifactKind.LEF, ArtifactKind.LOG, ArtifactKind.OTHER} <= kinds


async def test_generate_out_dir_and_unproduced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_run(monkeypatch)
    out = tmp_path / "out"
    req = GenerateRequest(spec=_spec(), outputs=["gds", "spice"], out_dir=str(out))
    res = await AlignBackend().handle("generator.generate", req, _ctx(tmp_path))
    assert res.ok and (out / "FIVE_TRANSISTOR_OTA_0.gds").is_file()
    assert any("spice" in m for m in res.messages)


async def test_generate_fails_without_gds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, write=False)
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=_spec()), _ctx(tmp_path)
    )
    assert not res.ok and "no GDS" in " ".join(res.messages)


async def test_generate_nonzero_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, returncode=1)
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=_spec()), _ctx(tmp_path)
    )
    assert not res.ok


async def test_generate_unsupported_pdk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_run(monkeypatch)
    spec = CellSpec(name="x", pdk="gf180mcu", netlist=NETLIST)
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=spec), _ctx(tmp_path)
    )
    assert not res.ok and "mock PDKs" in res.messages[0] and not calls


async def test_generate_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_run(monkeypatch)
    ctx = _ctx(tmp_path)
    req = GenerateRequest(spec=_spec(), template="ota1")
    res = await AlignBackend().handle("generator.generate", req, ctx)
    assert res.ok
    assert (tmp_path / "run/netlist/ota1.sp").is_file()
    assert calls[0][0][8:] == ["-f", str(tmp_path / "run/netlist/ota1.sp")]


async def test_unknown_option_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch)
    req = GenerateRequest(spec=_spec(), options={"bogus": 1})
    res = await AlignBackend().handle("generator.generate", req, _ctx(tmp_path))
    assert any("bogus" in m for m in res.messages)


async def test_list_templates(tmp_path: Path) -> None:
    res = await AlignBackend().handle(
        "generator.list_templates", ListTemplatesRequest(), _ctx(tmp_path)
    )
    names = [t.name for t in res.templates]  # type: ignore[attr-defined]
    assert names == ["ota1"]
    assert res.templates[0].pdks == ["FinFET14nm_Mock_PDK"]  # type: ignore[attr-defined]


async def test_unsupported_op(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedOperation):
        await AlignBackend().handle("verify.drc", ListTemplatesRequest(), _ctx(tmp_path))


def _staged_fake(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], Path]]:
    """Fake ALIGN that writes what each flow step would leave behind."""
    calls: list[tuple[list[str], Path]] = []

    async def fake(argv, cwd=None, **kw):  # type: ignore[no-untyped-def]
        calls.append((list(argv), Path(cwd)))
        work = Path(cwd)
        if "--flow_stop" in argv and argv[argv.index("--flow_stop") + 1] == "3_pnr:gui":
            (work / "3_pnr").mkdir(exist_ok=True)
            dump = [
                "TOP", {}, [["TOP_0", {}], ["TOP_1", {}]],
                {"TOP_0": {"cost": 3.0, "hpwl": 1.5, "concrete_name": "TOP_0"},
                 "TOP_1": {"cost": 2.0, "hpwl": 1.0, "concrete_name": "TOP_1"}},
            ]  # fmt: skip
            (work / "3_pnr" / "__placer_dump__.json").write_text(json.dumps(dump))
            (work / "3_pnr" / "__placements_to_run__.json").write_text("null")
        if "--flow_start" in argv and argv[argv.index("--flow_start") + 1] == "3_pnr:route":
            (work / "FIVE_TRANSISTOR_OTA_0.gds").write_bytes(b"\x00\x06\x00\x02\x00\x07")
            (work / "FIVE_TRANSISTOR_OTA_0.lef").write_text("LEF")
        Path(kw["log_path"]).write_text("log\n")
        return ToolResult(argv=list(argv), returncode=0, duration=1.0)

    monkeypatch.setattr("aicdo.backends.align.run_tool", fake)
    return calls


def _flow(argv: list[str]) -> tuple[str | None, str | None]:
    def get(flag: str) -> str | None:
        return argv[argv.index(flag) + 1] if flag in argv else None

    return get("--flow_start"), get("--flow_stop")


async def test_staged_create_place_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _staged_fake(monkeypatch)
    ctx = _ctx(tmp_path)
    (tmp_path / ".aicdo" / "designs" / "five_transistor_ota").mkdir(parents=True)
    be = AlignBackend()

    created = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=(FIX / "ota.sp").read_text(),
            name="five_transistor_ota",
            options={"pdk": "FinFET14nm", "seed": 3},
        ),
        ctx,
    )
    assert created.ok, created.messages
    ref = created.layout  # type: ignore[attr-defined]
    base = tmp_path / ".aicdo/designs/five_transistor_ota/align"
    assert ref == LayoutRef(
        kind="align_run", backend="align", run_dir=str(base), cell="five_transistor_ota"
    )
    argv, cwd = calls[0]
    assert cwd == base / "work" and _flow(argv) == (None, "2_primitives")
    assert argv[1] == str(base / "netlist") and "--seed" in argv
    assert (base / "netlist/five_transistor_ota.sp").is_file()
    assert (base / "aicdo_align_run.json").is_file()

    placed = await be.handle("layout.place", PlaceRequest(layout=ref), ctx)
    assert placed.ok, placed.messages
    assert placed.layout == ref  # type: ignore[attr-defined]
    argv, cwd = calls[1]
    assert cwd == base / "work" and _flow(argv) == ("3_pnr:prep", "3_pnr:gui")
    assert "--seed" in argv  # options from create are remembered
    assert any("2 placement(s)" in m and "TOP_1" in m for m in placed.messages)

    routed = await be.handle("layout.route", RouteRequest(layout=ref), ctx)
    assert routed.ok, routed.messages
    argv, cwd = calls[2]
    assert _flow(argv) == ("3_pnr:route", None)
    assert argv[argv.index("--nroutings") + 1] == "1"
    out = routed.layout  # type: ignore[attr-defined]
    assert out.kind == "gds" and out.cell == "FIVE_TRANSISTOR_OTA_0"
    assert out.path == str(base / "work/FIVE_TRANSISTOR_OTA_0.gds")
    assert out.run_dir == str(base)  # the dir holding netlist_lvs.sp: Verification finds it
    assert {ArtifactKind.GDS, ArtifactKind.LEF} <= {a.kind for a in routed.artifacts}


async def test_create_falls_back_to_run_dir_and_out_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _staged_fake(monkeypatch)
    ctx = _ctx(tmp_path)
    req = CreateFromNetlistRequest(
        netlist_path=str(FIX / "ota.sp"), name="x", top="five_transistor_ota",
        options={"pdk": "FinFET14nm"},
    )  # fmt: skip
    res = await AlignBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.layout.run_dir == str(tmp_path / "run/align")  # type: ignore[attr-defined]
    req2 = req.model_copy(update={"out_dir": str(tmp_path / "elsewhere")})
    res2 = await AlignBackend().handle("layout.create_from_netlist", req2, ctx)
    assert res2.layout.run_dir == str(tmp_path / "elsewhere")  # type: ignore[attr-defined]


async def test_place_route_need_align_run_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _staged_fake(monkeypatch)
    ctx = _ctx(tmp_path)
    gds = LayoutRef(kind="gds", path="/x.gds")
    res = await AlignBackend().handle(
        "layout.place", PlaceRequest(layout=gds, netlist_path="/n.sp"), ctx
    )
    assert not res.ok and "align_run" in res.messages[0]
    res = await AlignBackend().handle("layout.route", RouteRequest(layout=gds), ctx)
    assert not res.ok and "align_run" in res.messages[0]
    ref = LayoutRef(kind="align_run", run_dir=str(tmp_path / "missing"))
    res = await AlignBackend().handle("layout.place", PlaceRequest(layout=ref), ctx)
    assert not res.ok and "create_from_netlist" in res.messages[0]
    assert calls == []


async def test_route_requires_placement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _staged_fake(monkeypatch)
    ctx = _ctx(tmp_path)
    be = AlignBackend()
    created = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=(FIX / "ota.sp").read_text(), name="five_transistor_ota",
            options={"pdk": "FinFET14nm"},
        ),
        ctx,
    )  # fmt: skip
    res = await be.handle(
        "layout.route",
        RouteRequest(layout=created.layout, options={"nroutings": 4}),  # type: ignore[attr-defined]
        ctx,
    )
    assert not res.ok and "layout.place first" in res.messages[0]


def test_capabilities_list_staged_ops() -> None:
    caps = AlignBackend().capabilities()
    assert {"layout.create_from_netlist", "layout.place", "layout.route"} <= set(caps)
    assert "generator.generate" in caps


async def test_staged_create_writes_given_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _staged_fake(monkeypatch)
    ctx = _ctx(tmp_path)
    req = CreateFromNetlistRequest(
        netlist_path=str(FIX / "ota.sp"), name="x", top="five_transistor_ota",
        constraints=Constraints(symmetry_pairs=[SymmetryPair(a="mn2", b="mn3")]),
        options={"pdk": "FinFET14nm"},
    )  # fmt: skip
    res = await AlignBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.ok, res.messages
    path = tmp_path / "run/align/netlist/five_transistor_ota.const.json"
    consts = json.loads(path.read_text())
    assert consts[0] == {"constraint": "PowerPorts", "ports": ["VDD"]}
    assert {"constraint": "SymmetricBlocks", "pairs": [["MN2", "MN3"]], "direction": "V"} in consts
    # no constraints: only the supply ports, as before
    await AlignBackend().handle(
        "layout.create_from_netlist", req.model_copy(update={"constraints": None}), ctx
    )
    consts = json.loads(path.read_text())
    assert all(c["constraint"] in {"PowerPorts", "GroundPorts"} for c in consts)
