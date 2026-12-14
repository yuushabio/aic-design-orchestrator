"""Native engine on IHP SG13G2 with real KLayout: ota5 create, place, route, DRC and LVS."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LvsRequest,
    PlaceRequest,
    RouteRequest,
)

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
NETLIST = Path(__file__).parent.parent / "fixtures" / "xschem" / "ota5t.spice"

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root, run_dir=root / "runs" / name, pdk="ihp-sg13g2", pdk_root=str(PDK_ROOT)
    )


@pytest.fixture
async def created(tmp_path: Path) -> LayoutRef:
    res = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(NETLIST), name="ota5t", top="ota5t"),
        ctx(tmp_path, "create"),
    )
    assert res.ok, res.messages
    ref = res.model_dump()["layout"]
    assert ref["kind"] == "native"
    return LayoutRef.model_validate(ref)


async def test_create_writes_problem_and_device_library(created: LayoutRef) -> None:
    run = Path(str(created.run_dir))
    assert (run / "problem.json").is_file() and (run / "devices.gds").is_file()
    assert created.preview_path == str(run / "devices_preview.gds")
    assert created.preview_cell == "ota5t_devices" and Path(created.preview_path).stat().st_size > 0
    import json

    prob = json.loads((run / "problem.json").read_text())["problem"]
    assert len(prob["instances"]) == 5 and len(prob["blocks"]) == 3
    for blk in prob["blocks"].values():
        assert {p["name"] for p in blk["pins"]} >= {"S", "D", "G"}
        assert blk["width"] > 0 and blk["height"] > 0


@pytest.mark.parametrize("placer", ["rows", "anneal"])
async def test_place_route_drc_lvs(created: LayoutRef, tmp_path: Path, placer: str) -> None:
    nb, kb = NativeBackend(), KLayoutBackend()
    res = await nb.handle(
        "layout.place", PlaceRequest(layout=created, placer=placer), ctx(tmp_path, "p")
    )
    assert res.ok, res.messages
    out = res.model_dump()
    assert out["layout"]["kind"] == "native" and out["layout"]["preview_path"]
    assert out["metrics"]["overlap_pairs"] == 0
    assert Path(out["layout"]["preview_path"]).is_file()

    res = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(out["layout"]), router="maze"),
        ctx(tmp_path, "r"),
    )
    assert res.ok, res.messages
    out = res.model_dump()
    m = out["metrics"]
    print(f"[{placer}+maze] metrics: {m}")  # noqa: T201
    assert out["layout"]["kind"] == "gds"
    assert m["unrouted"] == 0 and m["shorts"] == 0, res.messages
    gds = out["layout"]["path"]
    assert (Path(gds).parent / "routing.json").is_file()

    run = Path(gds).parent
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=gds, cell="ota5t", pdk="ihp-sg13g2", out_dir=str(tmp_path / "v")),
        ctx(tmp_path, "d"),
    )
    print(f"[{placer}+maze] DRC violations: {drc.model_dump()['violations']} {drc.messages}")  # noqa: T201
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds,
            cell="ota5t",
            pdk="ihp-sg13g2",
            netlist_path=str(run / "netlist_lvs.sp"),
            out_dir=str(tmp_path / "v"),
        ),
        ctx(tmp_path, "l"),
    )
    print(f"[{placer}+maze] LVS: {lvs.messages}")  # noqa: T201
    assert lvs.model_dump()["match"] is True, lvs.messages
    assert drc.model_dump()["violations"] == 0, drc.messages


async def test_route_after_gds_ref_and_plugin_io(created: LayoutRef, tmp_path: Path) -> None:
    """A routed GDS ref continues the native run; load_solution replaces the plugin."""
    nb = NativeBackend()
    placed = (
        await nb.handle("layout.place", PlaceRequest(layout=created), ctx(tmp_path, "p"))
    ).model_dump()
    routed = (
        await nb.handle(
            "layout.route",
            RouteRequest(layout=LayoutRef.model_validate(placed["layout"])),
            ctx(tmp_path, "r"),
        )
    ).model_dump()
    gds_ref = LayoutRef.model_validate(routed["layout"])
    run = Path(str(gds_ref.path)).parent
    again = await nb.handle(
        "layout.route",
        RouteRequest(layout=gds_ref, load_solution=str(run / "routing.json")),
        ctx(tmp_path, "r2"),
    )
    assert again.ok, again.messages
    assert "file:routing.json" in again.messages[0]


async def test_native_runs_project_plugins_end_to_end(created: LayoutRef, tmp_path: Path) -> None:
    """The engine hosts any registered plugin: a project placer and router (made by `plugin new`)
    run on the native problem exactly like the reference ones."""
    from aicdo.plugins.templates import write_template

    write_template(tmp_path, "placer", "myrow")
    write_template(tmp_path, "router", "mystar")
    nb = NativeBackend()
    placed = await nb.handle(
        "layout.place", PlaceRequest(layout=created, placer="myrow"), ctx(tmp_path, "p")
    )
    assert placed.ok, placed.messages
    assert "placer myrow" in placed.messages[0]
    routed = await nb.handle(
        "layout.route",
        RouteRequest(
            layout=LayoutRef.model_validate(placed.model_dump()["layout"]), router="mystar"
        ),
        ctx(tmp_path, "r"),
    )
    assert routed.ok, routed.messages
    assert any("router mystar" in m for m in routed.messages)


# ---------------------------------------------------------------- odd fingers, no-subckt netlists

ODD_FINGERS = """\
.subckt oddfing vdd vss a b outa outb
M1 outa a vss vss sg13_lv_nmos w=1.44u l=0.13u ng=3 m=1
M2 outb b vss vss sg13_lv_nmos w=1.44u l=0.13u ng=3 m=1
M3 outa a vdd vdd sg13_lv_pmos w=2.88u l=0.13u ng=3 m=1
M4 outb b vdd vdd sg13_lv_pmos w=2.88u l=0.13u ng=3 m=1
.ends
"""


def _finger_netlist() -> str:
    lines = [".subckt fingers vdd vss"]
    for ng in range(1, 6):
        lines.append(f"MN{ng} d{ng} g{ng} vss vss sg13_lv_nmos w=1.44u l=0.13u ng={ng} m=1")
        lines.append(f"MP{ng} e{ng} g{ng} vdd vdd sg13_lv_pmos w=2.88u l=0.13u ng={ng} m=1")
        lines.append(f"MB{ng} f{ng} g{ng} vss b{ng} sg13_lv_nmos w=1.44u l=0.13u ng={ng} m=1")
        lines.append(f"MQ{ng} h{ng} g{ng} vdd q{ng} sg13_lv_pmos w=2.88u l=0.13u ng={ng} m=1")
    lines.append(".ends")
    return "\n".join(lines) + "\n"


async def test_device_cells_ng1_to_5_are_drc_clean(tmp_path: Path) -> None:
    """Every finger count, n and p, tied and with a separate bulk, passes DRC in isolation."""
    nb, kb = NativeBackend(), KLayoutBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=_finger_netlist(), name="fingers", top="fingers"),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    run = Path(str(res.model_dump()["layout"]["run_dir"]))
    import json

    blocks = json.loads((run / "problem.json").read_text())["problem"]["blocks"]
    assert len(blocks) == 20
    for name in sorted(blocks):
        drc = await kb.handle(
            "verify.drc",
            DrcRequest(
                layout_path=str(run / "devices.gds"),
                cell=name,
                pdk="ihp-sg13g2",
                out_dir=str(tmp_path / "v" / name),
            ),
            ctx(tmp_path, "d"),
        )
        assert drc.model_dump()["violations"] == 0, (name, drc.messages)


async def test_odd_finger_pair_routes_with_maze(tmp_path: Path) -> None:
    nb = NativeBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=ODD_FINGERS, name="oddfing", top="oddfing"),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle(
        "layout.route", RouteRequest(layout=ref, router="maze"), ctx(tmp_path, "r")
    )
    assert res.ok, res.messages
    m = res.model_dump()["metrics"]
    assert m["unrouted"] == 0 and m["shorts"] == 0, res.messages


# A real IHP comparator (xschem style): top-level devices, the `.subckt` line commented,
# `-` and `+` in port names
COMPARATOR = """\
** sch_path: /x/magic_comparator.sch
**.subckt magic_comparator VDD CLK OUTP OUTN VSS VIN- VIN+
*.iopin VDD
*.ipin CLK
*.opin OUTP
*.opin OUTN
*.iopin VSS
*.ipin VIN-
*.ipin VIN+
M1 net2 VIN+ net1 VSS sg13_lv_nmos w=9.6u l=0.13u ng=10 m=1 mm_ok=1
M6 net3 net4 VDD VDD sg13_lv_pmos w=3.84u l=0.13u ng=4 m=1 mm_ok=1
M2 net5 VIN- net1 VSS sg13_lv_nmos w=9.6u l=0.13u ng=10 m=1 mm_ok=1
M7 net1 CLK VSS VSS sg13_lv_nmos w=8.6u l=0.13u ng=18 m=1 mm_ok=1
M5 net4 net3 VDD VDD sg13_lv_pmos w=3.84u l=0.13u ng=4 m=1 mm_ok=1
M4 net3 net4 net5 VSS sg13_lv_nmos w=9.6u l=0.13u ng=10 m=1 mm_ok=1
M3 net4 net3 net2 VSS sg13_lv_nmos w=9.6u l=0.13u ng=10 m=1 mm_ok=1
M8 VSS net2 VSS VSS sg13_lv_nmos w=1.05u l=1u ng=1 m=1 mm_ok=1
M9 VSS net5 VSS VSS sg13_lv_nmos w=1.05u l=1u ng=1 m=1 mm_ok=1
M10 OUTN net4 VSS VSS sg13_lv_nmos w=1.44u l=0.13u ng=3 m=1 mm_ok=1
M11 OUTP net3 VSS VSS sg13_lv_nmos w=1.44u l=0.13u ng=3 m=1 mm_ok=1
M12 OUTN net4 VDD VDD sg13_lv_pmos w=2.88u l=0.13u ng=3 m=1 mm_ok=1
M13 OUTP net3 VDD VDD sg13_lv_pmos w=2.88u l=0.13u ng=3 m=1 mm_ok=1
M14 net2 CLK VDD VDD sg13_lv_pmos w=1.92u l=0.13u ng=2 m=1 mm_ok=1
M15 net4 CLK VDD VDD sg13_lv_pmos w=1.92u l=0.13u ng=2 m=1 mm_ok=1
M16 net5 CLK VDD VDD sg13_lv_pmos w=1.92u l=0.13u ng=2 m=1 mm_ok=1
M17 net3 CLK VDD VDD sg13_lv_pmos w=1.92u l=0.13u ng=2 m=1 mm_ok=1
**.ends
.end"""


async def test_netlist_without_subckt_gets_lvs_wrapper_and_matches(tmp_path: Path) -> None:
    nb, kb = NativeBackend(), KLayoutBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=COMPARATOR, name="comparator", options={"lvs_drawn_w": True}
        ),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    assert ref.cell == "magic_comparator"  # the commented `**.subckt` name, not the design name
    lvs_text = (Path(str(ref.run_dir)) / "netlist_lvs.sp").read_text()
    assert lvs_text.startswith(".subckt magic_comparator VDD CLK OUTP OUTN VSS VIN- VIN+")
    assert "w=8.55u" in lvs_text  # M7: the PCell snaps 8.6u / 18 fingers onto its grid
    res = await nb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle(
        "layout.route", RouteRequest(layout=ref, router="maze"), ctx(tmp_path, "r")
    )
    out = res.model_dump()
    assert res.ok and out["metrics"]["unrouted"] == 0, res.messages
    gds = out["layout"]["path"]
    run = Path(gds).parent
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(
            layout_path=gds, cell="magic_comparator", pdk="ihp-sg13g2", out_dir=str(tmp_path / "v")
        ),
        ctx(tmp_path, "d"),
    )
    assert drc.model_dump()["violations"] == 0, drc.messages
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds,
            cell="magic_comparator",
            pdk="ihp-sg13g2",
            netlist_path=str(run / "netlist_lvs.sp"),
            out_dir=str(tmp_path / "v"),
        ),
        ctx(tmp_path, "l"),
    )
    assert lvs.model_dump()["match"] is True, lvs.messages
