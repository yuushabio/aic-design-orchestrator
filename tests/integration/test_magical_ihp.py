"""MAGICAL placer and router on IHP SG13G2 (ota5t), checked by the real KLayout DRC and LVS."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.magical import MagicalBackend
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
#: DRC violations achieved (default IHP deck, density off) and LVS result per flow.
ACHIEVED_DRC = 0

_ctx0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE_MAGICAL = (
    MagicalBackend.wrapper(_ctx0).is_file() and MagicalBackend.venv_python(_ctx0).is_file()
)

pytestmark = [
    pytest.mark.requires_magical,
    pytest.mark.requires_klayout,
    pytest.mark.slow,
    pytest.mark.skipif(not HAVE_MAGICAL, reason="MAGICAL not installed"),
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]


@pytest.fixture(autouse=True)
def _magical_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test HOME is a temp dir: point the plugins at the real install."""
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(MagicalBackend.home(_ctx0)))


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root,
        run_dir=root / "runs" / name,
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
    )


async def check(root: Path, gds: str, cell: str = "ota5t") -> tuple[int, bool]:
    """KLayout DRC violation count and LVS match against native's netlist_lvs.sp."""
    kb = KLayoutBackend()
    run = Path(gds).parent
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=gds, cell=cell, pdk="ihp-sg13g2", out_dir=str(root / "v")),
        ctx(root, "d"),
    )
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds,
            cell=cell,
            pdk="ihp-sg13g2",
            netlist_path=str(run / "netlist_lvs.sp"),
            out_dir=str(root / "v"),
        ),
        ctx(root, "l"),
    )
    violations = drc.model_dump()["violations"]
    print(f"DRC {violations} {drc.messages}; LVS {lvs.messages}")  # noqa: T201
    assert violations is not None, drc.messages
    return int(violations), bool(lvs.model_dump()["match"])


async def test_magical_stages_on_ihp(tmp_path: Path) -> None:
    """create (native IHP devices), place (IdeaPlaceEx), route (Anaroute): DRC/LVS on the GDS."""
    mb = MagicalBackend()
    res = await mb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(NETLIST), name="ota5t", top="ota5t"),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    assert "mock-PDK flow was not used" in res.messages[0]
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    assert ref.kind == "native" and ref.backend == "magical"

    res = await mb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    assert res.ok, res.messages
    out = res.model_dump()
    assert "placer magical.ideaplace" in " ".join(res.messages)
    assert out["metrics"]["overlap_pairs"] == 0
    ref = LayoutRef.model_validate(out["layout"])

    res = await mb.handle("layout.route", RouteRequest(layout=ref), ctx(tmp_path, "r"))
    assert res.ok, res.messages
    out = res.model_dump()
    print(f"[ideaplace+anaroute] {out['metrics']}")  # noqa: T201
    assert out["metrics"]["unrouted"] == 0, res.messages
    assert "router magical.anaroute" in " ".join(res.messages)
    gds = out["layout"]["path"]
    assert out["layout"]["backend"] == "magical"

    violations, match = await check(tmp_path, gds)
    assert match, "LVS does not match"
    assert violations <= ACHIEVED_DRC, f"{violations} DRC violations"


async def test_native_rows_with_anaroute_on_ihp(tmp_path: Path) -> None:
    """The mixed combination: native `rows` placer + `magical.anaroute` router."""
    nb = NativeBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(NETLIST), name="ota5t", top="ota5t"),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer="rows"), ctx(tmp_path, "p")
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle(
        "layout.route", RouteRequest(layout=ref, router="magical.anaroute"), ctx(tmp_path, "r")
    )
    assert res.ok, res.messages
    out = res.model_dump()
    print(f"[rows+anaroute] {out['metrics']}")  # noqa: T201
    assert out["metrics"]["unrouted"] == 0, res.messages
    violations, match = await check(tmp_path, out["layout"]["path"])
    assert match, "LVS does not match"
    assert violations <= ACHIEVED_DRC, f"{violations} DRC violations"


async def native_placed_then_anaroute(tmp_path: Path, placer: str) -> tuple[dict[str, Any], str]:
    """Native cells, native-hosted `placer`, `magical.anaroute`: (route result dict, messages)."""
    nb = NativeBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(NETLIST), name="ota5t", top="ota5t"),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer=placer), ctx(tmp_path, "p")
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle(
        "layout.route", RouteRequest(layout=ref, router="magical.anaroute"), ctx(tmp_path, "r")
    )
    assert res.ok, res.messages
    return res.model_dump(), " | ".join(res.messages)


async def test_anneal_pin_without_a_grid_site_gets_a_moved_grid_origin(tmp_path: Path) -> None:
    """`anneal`: the gate pad of XM4 is at most 175 nm from foreign Metal1 at every point of the
    default 100 nm grid (rule 180 nm), so net n1 stayed unrouted. A grid origin moved within one
    period gives the pin a via landing site."""
    out, text = await native_placed_then_anaroute(tmp_path, "anneal")
    print(f"[anneal+anaroute] {out['metrics']}")  # noqa: T201
    assert "routing grid origin moved by" in text and "XM4.G" in text, text
    assert out["metrics"]["unrouted"] == 0, text
    violations, match = await check(tmp_path, out["layout"]["path"])
    assert match, "LVS does not match"
    assert violations <= ACHIEVED_DRC, f"{violations} DRC violations"


async def test_ideaplace_overlapping_via_arrays_of_one_net_are_cleaned_up(tmp_path: Path) -> None:
    """`magical.ideaplace`: Anaroute treats net n1 as self-symmetric about a pin centre that is
    not on its grid and draws every via of it twice, 40 nm apart (V1.a, V1.b). The redundant
    arrays are dropped, reported, and the via count is that of the final geometry."""
    out, text = await native_placed_then_anaroute(tmp_path, "magical.ideaplace")
    print(f"[ideaplace+anaroute] {out['metrics']}")  # noqa: T201
    assert text.count("removed a redundant Via1 array of net n1") >= 1, text
    assert "warning:" not in text, text
    assert out["metrics"]["unrouted"] == 0, text
    assert out["metrics"]["vias"] < out["metrics"]["anaroute_via_count"]
    violations, match = await check(tmp_path, out["layout"]["path"])
    assert match, "LVS does not match"
    assert violations <= ACHIEVED_DRC, f"{violations} DRC violations"


@pytest.mark.parametrize(
    ("maker", "taker"),
    [("native", "magical"), ("magical", "native"), ("native", "native"), ("magical", "magical")],
)
async def test_place_a_device_library_made_by_another_backend(
    tmp_path: Path, maker: str, taker: str
) -> None:
    """Cell creation writes a device library; either backend places and routes it."""
    backends = {"native": NativeBackend(), "magical": MagicalBackend()}
    made = await backends[maker].handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(NETLIST), name="ota5t", top="ota5t"),
        ctx(tmp_path, "c"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    assert ref.device_lib and ref.backend == maker
    from aicdo.ir.devicelib import DeviceLibrary

    lib = DeviceLibrary.load(ref.device_lib)
    assert lib.producer == maker and lib.instance_count == 5
    producer_files = {p.name: p.stat().st_mtime_ns for p in Path(str(ref.run_dir)).glob("*.json")}

    res = await backends[taker].handle(
        "layout.place", PlaceRequest(layout=ref, name="ota5t"), ctx(tmp_path, "p")
    )
    assert res.ok, res.messages
    out = res.model_dump()
    placed = LayoutRef.model_validate(out["layout"])
    assert placed.device_lib == ref.device_lib and placed.backend == taker
    assert out["metrics"]["overlap_pairs"] == 0
    if taker != maker:  # a copy: the producer's own files stay as they were
        assert placed.run_dir != ref.run_dir
        assert not (Path(str(ref.run_dir)) / "placement.json").exists()
        assert producer_files == {
            p.name: p.stat().st_mtime_ns for p in Path(str(ref.run_dir)).glob("*.json")
        }
    res = await backends[taker].handle(
        "layout.route", RouteRequest(layout=placed), ctx(tmp_path, "r")
    )
    assert res.ok, res.messages
    out = res.model_dump()
    print(f"[{maker} library placed by {taker}] {out['metrics']}")  # noqa: T201
    assert out["metrics"]["unrouted"] == 0, res.messages
    violations, match = await check(tmp_path, out["layout"]["path"])
    print(f"[{maker} library placed by {taker}] DRC {violations}, LVS match {match}")  # noqa: T201
    assert match
    assert violations <= ACHIEVED_DRC


# ---- MAGICAL's own IHP devices (devices=magical) ---------------------------------------------

#: DRC violations of the routed OTA with MAGICAL's own devices: the devices themselves are clean
#: (`test_the_magical_devices_are_drc_clean`). The V1.b errors this flow had (two Via1 cuts 40 nm
#: apart) were the mirrored duplicate via arrays of a self-symmetric net, which the router
#: output clean-up now drops (`drop_redundant_vias`).
ACHIEVED_DRC_OWN_DEVICES = 0


async def test_the_magical_devices_are_drc_clean(tmp_path: Path) -> None:
    """Every device cell of the port alone passes the IHP deck (default and maximal)."""
    from aicdo.backends.magical import devgen

    cases = [("n", 4, 0.5, 2), ("p", 6, 0.5, 2), ("n", 8, 1.0, 4), ("p", 9, 0.3, 3),
             ("n", 1, 0.13, 1), ("p", 16, 0.13, 8)]  # fmt: skip
    specs = [
        {
            "block": f"{p}mos_{i}",
            "kind": "mos",
            "polarity": p,
            "w": w * 1e-6,
            "l": ln * 1e-6,
            "ng": ng,
        }  # fmt: skip
        for i, (p, w, ln, ng) in enumerate(cases)
    ]
    gds = tmp_path / "devices.gds"
    devgen.generate(specs, str(gds))
    kb = KLayoutBackend()
    for spec in specs:
        for variant in ("default", "maximal"):
            res = await kb.handle(
                "verify.drc",
                DrcRequest(
                    layout_path=str(gds),
                    cell=spec["block"],
                    pdk="ihp-sg13g2",
                    out_dir=str(tmp_path / "v" / variant / str(spec["block"])),
                    options={"deck_variant": variant},
                ),
                ctx(tmp_path, "d"),
            )
            assert res.model_dump()["violations"] == 0, (spec["block"], variant, res.messages)


async def test_magical_devices_flow_on_ihp(tmp_path: Path) -> None:
    """devices=magical: create (own generator), place (IdeaPlaceEx), route (Anaroute), DRC, LVS."""
    from aicdo.ir.devicelib import DeviceLibrary

    mb = MagicalBackend()
    res = await mb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(NETLIST), name="ota5t", top="ota5t", options={"devices": "magical"}
        ),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    assert "MAGICAL's own devices" in res.messages[0]
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    lib = DeviceLibrary.load(str(ref.device_lib))
    assert lib.producer == "magical" and lib.generator == "magical" and lib.pin_gds
    assert (Path(str(ref.run_dir)) / "devices_pins.gds").is_file()

    res = await mb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    assert res.ok, res.messages
    assert "MAGICAL's own devices" in res.messages[0]
    assert res.model_dump()["metrics"]["overlap_pairs"] == 0
    ref = LayoutRef.model_validate(res.model_dump()["layout"])

    res = await mb.handle("layout.route", RouteRequest(layout=ref), ctx(tmp_path, "r"))
    assert res.ok, res.messages
    out = res.model_dump()
    print(f"[magical devices] {out['metrics']}")  # noqa: T201
    assert out["metrics"]["unrouted"] == 0, res.messages
    violations, match = await check(tmp_path, out["layout"]["path"])
    print(f"[magical devices] DRC {violations}, LVS match {match}")  # noqa: T201
    assert match, "LVS does not match"
    assert violations <= ACHIEVED_DRC_OWN_DEVICES, f"{violations} DRC violations"


async def test_magical_devices_report_unknown_models_instead_of_falling_back(
    tmp_path: Path,
) -> None:
    net = tmp_path / "rc.spice"
    net.write_text(
        ".subckt rc a b vss\n"
        "XM1 a b vss vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1\n"
        "XC1 a b vss cap_rfcmim w=7u l=7u wfeed=3u\n"
        ".ends rc\n"
    )
    opts = {"devices": "magical"}
    res = await MagicalBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(net), name="rc", top="rc", options=opts),
        ctx(tmp_path, "c"),
    )
    assert not res.ok
    text = " ".join(res.messages)
    assert "cap_rfcmim" in text and 'devices="native"' in text and "no fallback" in text


# ---- resistors, MIM capacitor, hv MOS: each device alone, then a mixed flow ------------------

U = 1e-6
#: (kind, spec parameters): the parameter ranges the devices are checked over
PASSIVES: list[tuple[str, dict[str, Any]]] = [
    *[
        ("res", {"pcell": p, "w": w * U, "l": ln * U, "b": b})
        for p in ("rsil", "rppd", "rhigh")
        for (w, ln, b) in [(0.5, 1, 0), (1, 3, 0), (5, 10, 0), (0.8, 2.3, 1), (2, 8, 1)]
        if not (p == "rsil" and b)
    ],
    *[
        ("cap", {"pcell": "cmim", "w": w * U, "l": ln * U})
        for (w, ln) in [(1.14, 1.15), (3, 5), (6.99, 6.99), (20, 15), (30, 30)]
    ],
    *[
        ("mos", {"polarity": p, "hv": True, "w": w * U, "l": ln * U, "ng": ng})
        for p in "np"
        for (w, ln, ng) in [(0.3, 0.45, 1), (4, 0.5, 2), (8, 1, 4), (10, 0.45, 2)]
    ],
]


async def test_resistors_mim_and_hv_mos_are_drc_clean(tmp_path: Path) -> None:
    """Every device alone passes the IHP deck, default and maximal, over its parameter range."""
    from aicdo.backends.magical import devgen

    specs = [{"block": f"d{i}", "kind": k, **p} for i, (k, p) in enumerate(PASSIVES)]
    gds = tmp_path / "devices.gds"
    devgen.generate(specs, str(gds))
    kb = KLayoutBackend()
    for spec in specs:
        for variant in ("default", "maximal"):
            res = await kb.handle(
                "verify.drc",
                DrcRequest(
                    layout_path=str(gds),
                    cell=str(spec["block"]),
                    pdk="ihp-sg13g2",
                    out_dir=str(tmp_path / "v" / variant / str(spec["block"])),
                    options={"deck_variant": variant},
                ),
                ctx(tmp_path, "d"),
            )
            assert res.model_dump()["violations"] == 0, (spec, variant, res.messages)


#: one-device netlists (the pin names are the port labels); the extracted device must carry the
#: netlist's parameters. A meander's `l` is the PolyRes height (the deck's convention).
LVS_CASES = [
    ("XR1 1 2 sub rsil w=0.5u l=2u m=1", "rsil"),
    ("XR1 1 2 sub rppd w=1u l=3u b=0 m=1", "rppd"),
    ("XR1 1 2 sub rppd w=0.8u l=2.3u b=1 m=1", "rppd"),
    ("XR1 1 2 sub rhigh w=1u l=3u b=0 m=1", "rhigh"),
    ("XR1 1 2 sub rhigh w=1u l=4u b=1 m=1", "rhigh"),
    ("XC1 PLUS MINUS cap_cmim w=6.99u l=6.99u m=1", "cap_cmim"),
    ("XC1 PLUS MINUS cap_cmim w=20u l=15u m=1", "cap_cmim"),
    ("XM1 D G S B sg13_hv_nmos w=2u l=0.5u ng=2 m=1", "sg13_hv_nmos"),
    ("XM1 D G S B sg13_hv_pmos w=2u l=0.5u ng=2 m=1", "sg13_hv_pmos"),
]


@pytest.mark.parametrize(("line", "model"), LVS_CASES)
async def test_each_device_alone_extracts_and_matches_in_lvs(
    tmp_path: Path, line: str, model: str
) -> None:
    from aicdo.backends.magical.devgen import geom

    pins = ("1", "2", "PLUS", "MINUS", "D", "G", "S", "B")
    ports = [t for t in pins if t in line.split()]
    net = tmp_path / "t.spice"
    net.write_text(f".subckt t {' '.join(ports)}\n{line}\n.ends t\n")
    res = await MagicalBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(net), name="t", top="t", options={"devices": "magical"}
        ),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    run = Path(res.model_dump()["layout"]["run_dir"])
    cell = next(iter(geom.read_gds(str(run / "devices.gds"))))
    lvs = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(run / "devices_pins.gds"),
            cell=cell,
            pdk="ihp-sg13g2",
            top="t",
            netlist_path=str(run / "netlist_lvs.sp"),
            out_dir=str(tmp_path / "v"),
            options={"layout_top": cell, "schematic_top": "t"},
        ),
        ctx(tmp_path, "l"),
    )
    assert lvs.model_dump()["match"], (line, lvs.messages)
    extracted = (tmp_path / "v" / "devices_pins_extracted.cir").read_text()
    assert any(model in ln for ln in extracted.splitlines() if ln[:1] in "RCM"), extracted


MIXED = """.subckt ota_rc inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM2 out inn tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM3 n1 n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM4 out n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1
XR1 out rz vss rppd w=0.5u l=3u b=0 m=1
XC1 rz n1 cap_cmim w=10u l=10u m=1
.ends ota_rc
"""

#: DRC violations of the routed mixed OTA in the default deck: 2 x M5.a, a 40 nm Metal5 step where
#: Anaroute's 0.2 um stub ends in the cmim terminal pad (router output, not the device).
ACHIEVED_DRC_MIXED = 2


async def test_mos_resistor_and_mim_flow_with_magical_devices(tmp_path: Path) -> None:
    """OTA with an rppd and a cmim: create (devices=magical), place, route, DRC, LVS."""
    net = tmp_path / "ota_rc.spice"
    net.write_text(MIXED)
    mb = MagicalBackend()
    res = await mb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(net), name="ota_rc", top="ota_rc", options={"devices": "magical"}
        ),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await mb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    assert res.ok, res.messages
    assert res.model_dump()["metrics"]["overlap_pairs"] == 0
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await mb.handle("layout.route", RouteRequest(layout=ref), ctx(tmp_path, "r"))
    assert res.ok, res.messages
    out = res.model_dump()
    print(f"[magical devices, mos+rppd+cmim] {out['metrics']}")  # noqa: T201
    assert out["metrics"]["unrouted"] == 0, res.messages
    violations, match = await check(tmp_path, out["layout"]["path"], "ota_rc")
    print(f"[magical devices, mos+rppd+cmim] DRC {violations}, LVS match {match}")  # noqa: T201
    assert match, "LVS does not match"
    assert violations <= ACHIEVED_DRC_MIXED, f"{violations} DRC violations"
