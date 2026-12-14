"""MAGICAL IHP OTA with an rppd and a cmim (devices=magical): routed by an AICL backend, then
AICL's own LVS must match. The resistor body `B` has no GDS pin and the NMOS bulks tie the
substrate; `substrate_nodes` (derived from the device library and the PDK cards) binds them.

Runs against the headless worker (`analace-kernel`) and the editor (`aicl`: AICDO_AICL_URL and
AICDO_AICL_TOKEN). The editor's designs and canvases used here are all named `sb_*` and are
removed afterwards; nothing else in the account is touched."""

from __future__ import annotations

import os
import shutil
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

from aicdo.backends.aicl import AiclBackend
from aicdo.backends.analace_kernel import AnalaceKernelBackend
from aicdo.backends.analace_kernel.worker import default_command
from aicdo.backends.base import Backend, BackendContext
from aicdo.backends.magical import MagicalBackend
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LvsRequest,
    PlaceRequest,
    ReleaseRequest,
    RouteRequest,
)

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
WORK_DIR = os.environ.get("AICL_COP_WORK_DIR", "")
URL = os.environ.get("AICDO_AICL_URL", "")
TOKEN = os.environ.get("AICDO_AICL_TOKEN", "")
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

_ctx0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE_MAGICAL = (
    MagicalBackend.wrapper(_ctx0).is_file() and MagicalBackend.venv_python(_ctx0).is_file()
)


def _editor_up() -> bool:
    if not (URL and TOKEN):
        return False
    try:
        return httpx.get(f"{URL.rstrip('/')}/api/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [
    pytest.mark.requires_magical,
    pytest.mark.slow,
    pytest.mark.skipif(not HAVE_MAGICAL, reason="MAGICAL not installed"),
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
]


def make_ctx(root: Path, name: str, **settings: object) -> BackendContext:
    return BackendContext(
        project_root=root,
        run_dir=root / "runs" / name,
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
        pdk_roots={"ihp-sg13g2": str(PDK_ROOT)},
        settings=dict(settings),
    )


@pytest.fixture(autouse=True)
def _magical_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(MagicalBackend.home(_ctx0)))


@pytest.fixture(autouse=True)
def _show_imports(monkeypatch: pytest.MonkeyPatch) -> None:
    from aicdo.backends.analace_kernel.worker import Worker

    orig = Worker.call

    async def call(self: Worker, op: str, args: dict | None = None, *a: object, **k: object):  # type: ignore[no-untyped-def,type-arg]
        if op == "abstract.import":
            print(
                "[abstract.import]", (args or {}).get("cells"), (args or {}).get("substrate_nodes")
            )  # noqa: T201
        return await orig(self, op, args, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Worker, "call", call)


@pytest.fixture
async def local() -> AsyncIterator[AnalaceKernelBackend]:
    b = AnalaceKernelBackend()
    yield b
    await b.aclose()


def _lvs(ref: LayoutRef, lib: DeviceLibrary, tmp: Path) -> LvsRequest:
    """AICL's own LVS of the session design against the worker's / editor's own netlist (the
    reference the substrate binding changes)."""
    return LvsRequest(
        layout_path=str(ref.canvas),
        netlist_path=str(lib.path(lib.netlist_lvs)),
        top=lib.cell,
        options={"schematic": "design"},
        out_dir=str(tmp / "lvs"),
    )


async def _flow(
    be: Backend, tmp: Path, ctxf: Callable[[str], BackendContext], canvas: str
) -> tuple[LayoutRef, DeviceLibrary]:
    net = tmp / "ota_rc.spice"
    net.write_text(MIXED)
    mb = MagicalBackend()
    made = await mb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(net), name="ota_rc", top="ota_rc", options={"devices": "magical"}
        ),
        make_ctx(tmp, "c"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    assert ref.device_lib
    lib = DeviceLibrary.load(ref.device_lib)
    opts = {"canvas": canvas}
    placed = await be.handle(
        "layout.place",
        PlaceRequest(layout=ref, name="ota_rc", options=opts),
        ctxf("p"),
    )
    assert placed.ok, placed.messages
    print("[place]", *[m for m in placed.messages if "substrate" in m or "warning" in m])  # noqa: T201
    routed = await be.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed.model_dump()["layout"]),
                     options={"export_gds": True}),
        ctxf("r"),
    )  # fmt: skip
    assert routed.ok, routed.messages
    print("[route]", routed.model_dump()["metrics"])  # noqa: T201
    return LayoutRef.model_validate(routed.model_dump()["layout"]), lib


async def test_analace_kernel_routes_and_lvs_matches(
    local: AnalaceKernelBackend, tmp_path: Path
) -> None:
    def ctxf(n: str) -> BackendContext:
        return make_ctx(tmp_path, n, work_dir=WORK_DIR)

    if default_command(WORK_DIR) is None:
        pytest.skip("ANALACE Kernel worker command not available")
    ref, lib = await _flow(local, tmp_path, ctxf, "sb_ota_rc")
    res = await local.handle(
        "verify.lvs",
        _lvs(ref, lib, tmp_path),
        ctxf("l"),
    )  # fmt: skip
    print("[analace-kernel LVS]", res.model_dump().get("match"), res.messages[:6])  # noqa: T201
    assert res.model_dump()["match"], res.messages


async def test_second_route_and_a_changed_abstract_need_no_restart(
    local: AnalaceKernelBackend, tmp_path: Path
) -> None:
    """A routed design is routed again (design.unroute); a cell made again with another size is
    re-imported (abstract.release + abstract.import) in the same worker."""
    if default_command(WORK_DIR) is None:
        pytest.skip("ANALACE Kernel worker command not available")

    def ctxf(n: str) -> BackendContext:
        return make_ctx(tmp_path, n, work_dir=WORK_DIR)

    ref, _lib = await _flow(local, tmp_path, ctxf, "sb_ota_rc")
    again = await local.handle("layout.route", RouteRequest(layout=ref), ctxf("r2"))
    print("[route again]", again.ok, [m for m in again.messages if "unroute" in m])  # noqa: T201
    assert again.ok, again.messages
    assert any("design.unroute" in m for m in again.messages)
    w = await local._session(ctxf("x"))
    gen, restarts = w.generation, w.restarts
    # the same flow with a longer resistor: its cell (and its name) change
    (tmp_path / "ota_rc.spice").write_text(MIXED.replace("l=3u", "l=4u"))
    mb = MagicalBackend()
    made = await mb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(tmp_path / "ota_rc.spice"), name="ota_rc", top="ota_rc",
            options={"devices": "magical"},
        ),
        make_ctx(tmp_path, "c2"),
    )  # fmt: skip
    assert made.ok, made.messages
    placed = await local.handle(
        "layout.place",
        PlaceRequest(layout=LayoutRef.model_validate(made.model_dump()["layout"]),
                     name="ota_rc", options={"canvas": "sb_ota_rc"}),
        ctxf("p2"),
    )  # fmt: skip
    print("[re-place]", placed.ok, [m for m in placed.messages if "abstract" in m][:4])  # noqa: T201
    assert placed.ok, placed.messages
    print("[worker]", f"generation {gen}->{w.generation}, restarts {restarts}->{w.restarts}")  # noqa: T201
    assert (w.generation, w.restarts) == (gen, restarts), "the worker restarted"


async def test_without_substrate_nodes_lvs_still_mismatches(
    local: AnalaceKernelBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control: with nothing bound (the earlier behaviour) the same flow mismatches."""
    monkeypatch.setattr("aicdo.backends.aicl.shared.substrate_nodes_of", lambda lib, pdk: {})

    def ctxf(n: str) -> BackendContext:
        return make_ctx(tmp_path, n, work_dir=WORK_DIR)

    if default_command(WORK_DIR) is None:
        pytest.skip("ANALACE Kernel worker command not available")
    ref, lib = await _flow(local, tmp_path, ctxf, "sb_ota_rc")
    res = await local.handle(
        "verify.lvs",
        _lvs(ref, lib, tmp_path),
        ctxf("l"),
    )  # fmt: skip
    match = res.model_dump().get("match")
    print("[analace-kernel LVS, no substrate_nodes]", match, res.messages[:6])  # noqa: T201
    assert res.model_dump()["match"] is False


@pytest.mark.skipif(not _editor_up(), reason="AICL editor not configured or not reachable")
@pytest.mark.parametrize("bound", [True, False], ids=["substrate_bound", "control_unbound"])
async def test_editor_routes_and_lvs_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: bool
) -> None:
    if not bound:  # the control: nothing bound (the earlier behaviour) mismatches
        monkeypatch.setattr("aicdo.backends.aicl.shared.substrate_nodes_of", lambda lib, pdk: {})

    def ctxf(n: str) -> BackendContext:
        return make_ctx(tmp_path, n, url=URL, token=TOKEN, abstract_name="sb_{cell}")

    be = AiclBackend()
    canvas = "sb_ota_rc"
    try:
        ref, lib = await _flow(be, tmp_path, ctxf, canvas)
        res = await be.handle(
            "verify.lvs",
            _lvs(ref, lib, tmp_path),
            ctxf("l"),
        )  # fmt: skip
        print("[aicl editor LVS]", res.model_dump().get("match"), res.messages[:6])  # noqa: T201
        assert res.model_dump()["match"] is bound, res.messages
    finally:
        await be.handle(
            "layout.release",
            ReleaseRequest(layout=LayoutRef(kind="session", backend="aicl-copilot-studio", canvas=canvas)),  # noqa: E501
            ctxf("x"),
        )
        async with AiclBackend.client(ctxf("x")) as c:
            listing = (await c.run("ls designs"))[0]
            for line in listing.text.splitlines()[1:]:
                name = line.split()[0] if line.split() else ""
                if name.startswith("sb_"):
                    await c.run(f"design delete {name}")
            canv = (await c.run("ls canvases"))[0]
            for line in canv.text.splitlines()[1:]:
                name = line.split()[0] if line.split() else ""
                if name.startswith("sb_"):
                    await c.run(f"close '{name}'")
