"""Backend PDK support in stage compatibility, auto-choice and the job's PDK; PDK detection;
the original name of an uploaded netlist."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.align import AlignBackend
from aicdo.backends.bag import BagBackend
from aicdo.backends.base import BackendContext, PdkTable
from aicdo.backends.core import CoreBackend
from aicdo.backends.fake import FakeBackend
from aicdo.backends.magical import MagicalBackend
from aicdo.backends.native import NativeBackend
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.backends.virtuoso.backend import VirtuosoBackend
from aicdo.core.design import DesignStore
from aicdo.core.engine import Engine
from aicdo.core.stages import (
    StageIncompatible,
    choose_backend,
    compatible,
    effective_pdk,
    stage_backends,
    stage_statuses,
)
from aicdo.ops.base import OpRequest, OpResult
from aicdo.pdks.names import IHP, SKY130, canonical_pdk, detect_pdk
from tests.conftest import make_engine

V1 = "/api/v1"
IHP_NL = "* x\n.subckt inv a y vdd vss\nM1 y a vss vss sg13_lv_nmos w=1u l=130n\n.ends\n"
SKY_NL = "* x\n.subckt inv a y vdd vss\nXM1 y a vss vss sky130_fd_pr__nfet_01v8 w=1 l=0.15\n.ends\n"
PLAIN_NL = "* x\n.subckt inv a y\nR1 a y 1k\n.ends\n"


# ---------------------------------------------------------------- names and detection


def test_canonical_names() -> None:
    assert canonical_pdk("ihp") == IHP == canonical_pdk("SG13G2")
    assert canonical_pdk("sky130") == SKY130 == canonical_pdk("sky130a")
    assert canonical_pdk("gf180") == "gf180"
    assert canonical_pdk(None) == ""


def test_detect_pdk() -> None:
    assert detect_pdk(IHP_NL) == IHP
    assert detect_pdk(SKY_NL) == SKY130
    assert detect_pdk("M1 a b c d SG13_HV_PMOS w=1u l=1u\n") == IHP
    assert detect_pdk(PLAIN_NL) is None
    assert detect_pdk("M1 a b c d nch w=1u\n") is None
    assert detect_pdk("") is None and detect_pdk(None) is None
    # comments do not count; mixed PDKs are ambiguous
    assert detect_pdk("* sg13_lv_nmos\nR1 a b 1k\n") is None
    assert detect_pdk(IHP_NL + SKY_NL) is None


# ---------------------------------------------------------------- declarations


def test_declared_support() -> None:
    magical = MagicalBackend()
    assert magical.pdk_support("layout.place", SKY130) is None
    assert (
        magical.pdk_support("layout.route", SKY130) == "does not support sky130A for layout.route"
    )
    assert magical.pdk_support("layout.route", "ihp") is None
    assert magical.pdk_support("layout.place", "magical-mock") is None
    assert magical.pdk_support("netlist.analyze", SKY130) is None  # PDK independent
    native = NativeBackend()
    assert native.pdk_support("layout.route", "sky130") is None
    assert native.pdk_support("layout.route", "gf180") == "does not support gf180"
    assert AlignBackend().pdk_support("layout.place", "mock-pdk") is None
    assert AlignBackend().pdk_support("layout.place", "gf180") is not None
    assert BagBackend().pdk_support("generator.generate", IHP) is None
    assert BagBackend().pdk_support("generator.generate", "gf180") is not None
    assert VirtuosoBackend().pdk_support("layout.place", "gf180") is None  # unknown = any
    assert FakeBackend().pdk_support("layout.place", "gf180") is None
    assert native.pdk_support("layout.place", None) is None  # no PDK, no restriction


def test_simulators_follow_pdk_sim_sections() -> None:
    table = NgspiceBackend().pdk_table()
    assert table is not None and set(table) <= {IHP, SKY130} and SKY130 in table
    assert NgspiceBackend().pdk_support("sim.run", "gf180") == "does not support gf180"


# ---------------------------------------------------------------- stage compatibility


class IhpOnly(FakeBackend):
    name = "ihponly"
    pdks: ClassVar[PdkTable | None] = {IHP: None}


class SkyPlaceOnly(FakeBackend):
    name = "skyplace"
    pdks: ClassVar[PdkTable | None] = {
        SKY130: frozenset({"layout.place", "layout.create_from_netlist"})
    }


class Recorder(FakeBackend):
    name = "rec"
    seen: ClassVar[list[tuple[str | None, dict[str, Any]]]] = []

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        Recorder.seen.append((ctx.pdk, request.model_dump(exclude_none=True)))
        return await super().handle(op, request, ctx)


def make(tmp_path: Path, *classes: type[FakeBackend]) -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    for c in classes:
        reg.register(c)
    return make_engine(tmp_path / "p", reg)


def design_with(eng: Engine, pdk: str, netlist: str = PLAIN_NL, name: str = "d") -> Any:
    eng.designs.create(name, pdk=pdk, netlist_text=netlist)
    return eng.designs.get(name)


@pytest.mark.asyncio
async def test_unsupported_pdk_is_not_ok(tmp_path: Path) -> None:
    eng = make(tmp_path, FakeBackend, IhpOnly, SkyPlaceOnly)
    d = design_with(eng, SKY130)
    c = await compatible(eng, "routing", "route", "ihponly", d)
    assert not c.ok and c.reason == "does not support sky130A"
    # a partially supporting backend: place yes, route no
    d.layout = None
    assert (await compatible(eng, "placing", "place", "skyplace", d)).ok
    r = await compatible(eng, "routing", "route", "skyplace", d)
    assert not r.ok and r.reason == "does not support sky130A for layout.route"
    # the picked PDK replaces the design's
    assert (await compatible(eng, "routing", "route", "ihponly", d, pdk="ihp")).ok
    assert (await compatible(eng, "routing", "route", "fake", d)).ok


@pytest.mark.asyncio
async def test_pdk_blocked_backends_stay_listed(tmp_path: Path) -> None:
    eng = make(tmp_path, FakeBackend, IhpOnly)
    d = design_with(eng, SKY130)
    names = {c.backend: c for c in await stage_backends(eng, d, "placing", "place")}
    assert not names["ihponly"].ok and "sky130A" in names["ihponly"].reason
    assert names["fake"].ok
    st = {s.id: s for s in await stage_statuses(eng, d)}
    listed = {b.backend: b for b in st["placing"].actions[0].backends}
    assert not listed["ihponly"].ok
    again = {c.backend: c for c in await stage_backends(eng, d, "placing", "place", pdk=IHP)}
    assert again["ihponly"].ok


@pytest.mark.asyncio
async def test_auto_choice_skips_unsupporting_backends(tmp_path: Path) -> None:
    eng = make(tmp_path, IhpOnly, FakeBackend)  # ihponly registered first
    d = design_with(eng, SKY130)
    assert (await choose_backend(eng, "routing", "route", d, None)).backend == "fake"
    with pytest.raises(StageIncompatible, match="does not support sky130A"):
        await choose_backend(eng, "routing", "route", d, "ihponly")
    only = make(tmp_path / "x", IhpOnly)
    d2 = design_with(only, SKY130)
    with pytest.raises(StageIncompatible, match="ihponly: does not support sky130A"):
        await choose_backend(only, "routing", "route", d2, None)
    assert (
        await choose_backend(only, "routing", "route", d2, None, pdk="ihp")
    ).backend == "ihponly"


@pytest.mark.asyncio
async def test_cell_default_pdk_is_the_netlists(tmp_path: Path) -> None:
    eng = make(tmp_path, FakeBackend)
    d = design_with(eng, SKY130, IHP_NL)
    assert effective_pdk(eng, d, "layout.create_from_netlist") == IHP
    assert effective_pdk(eng, d, "layout.create_from_netlist", "sky130A") == "sky130A"
    assert (
        effective_pdk(eng, d, "layout.place") == SKY130
    )  # only cell creation looks at the netlist
    d2 = design_with(eng, SKY130, PLAIN_NL, "d2")
    assert effective_pdk(eng, d2, "layout.create_from_netlist") == SKY130


@pytest.mark.asyncio
async def test_cell_compat_uses_netlist_pdk(tmp_path: Path) -> None:
    eng = make(tmp_path, FakeBackend, IhpOnly)
    d = design_with(eng, SKY130, IHP_NL)  # design says sky130A, devices say IHP
    assert (await compatible(eng, "cell", "from_netlist", "ihponly", d)).ok
    assert not (await compatible(eng, "cell", "from_netlist", "ihponly", d, pdk="sky130A")).ok


# ---------------------------------------------------------------- the PDK reaches the job


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    Recorder.seen.clear()
    with TestClient(create_app(make(tmp_path, Recorder, IhpOnly))) as c:
        yield c


def _wait(c: TestClient, job: str) -> dict[str, Any]:
    import time

    for _ in range(200):
        j: dict[str, Any] = c.get(f"{V1}/jobs/{job}").json()
        if j["state"] in ("succeeded", "failed"):
            return j
        time.sleep(0.02)
    raise AssertionError("no finish")


def test_picked_pdk_reaches_the_backend(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "d", "pdk": "sky130A", "netlist": IHP_NL})
    # default: the netlist's process
    j = client.post(f"{V1}/designs/d/stages/cell/run", json={"backend": "rec"}).json()
    assert _wait(client, j["id"])["state"] == "succeeded"
    assert Recorder.seen[-1][0] == IHP
    # picked PDK wins; create_from_netlist has no `pdk` field so it must not be sent in the request
    j = client.post(
        f"{V1}/designs/d/stages/cell/run", json={"backend": "rec", "params": {"pdk": "sky130A"}}
    ).json()
    assert _wait(client, j["id"])["state"] == "succeeded"
    assert Recorder.seen[-1][0] == "sky130A" and "pdk" not in Recorder.seen[-1][1]
    assert client.get(f"{V1}/jobs/{j['id']}").json()["request"]["_stage"]["pdk"] == "sky130A"
    # a backend that lacks the picked PDK is refused up front
    bad = client.post(
        f"{V1}/designs/d/stages/cell/run", json={"backend": "ihponly", "params": {"pdk": "sky130A"}}
    )
    assert bad.status_code in (409, 422) and "does not support sky130A" in bad.text


def test_pdk_for_ops_with_a_pdk_field_goes_into_the_request(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "d", "pdk": "sky130A", "netlist": PLAIN_NL})
    r = client.get(
        f"{V1}/designs/d/stages/verification/backends", params={"action": "drc", "pdk": "ihp"}
    )
    assert r.status_code == 200
    by = {b["backend"]: b for b in r.json()}
    assert by["rec"]["ok"]
    sky = client.get(f"{V1}/designs/d/stages/placing/backends", params={"action": "place"}).json()
    assert {b["backend"]: b["ok"] for b in sky}["ihponly"] is False


def test_compat_endpoint_takes_pdk(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "d", "pdk": "sky130A", "netlist": PLAIN_NL})
    q = {"action": "from_netlist"}
    off = {
        b["backend"]: b for b in client.get(f"{V1}/designs/d/stages/cell/backends", params=q).json()
    }
    assert not off["ihponly"]["ok"] and off["ihponly"]["reason"] == "does not support sky130A"
    on = {
        b["backend"]: b
        for b in client.get(f"{V1}/designs/d/stages/cell/backends", params={**q, "pdk": IHP}).json()
    }
    assert on["ihponly"]["ok"]


def test_netlist_state_reports_detected_pdk(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "d", "netlist": SKY_NL})
    assert client.get(f"{V1}/designs/d/netlist").json()["detected_pdk"] == SKY130


# ---------------------------------------------------------------- netlist file name


def test_netlist_name_persists(tmp_path: Path) -> None:
    s = DesignStore(tmp_path / "d")
    d = s.create("a", netlist_text=PLAIN_NL)
    assert d.netlist == "netlist.sp" and d.netlist_name is None
    s.set_netlist(d, PLAIN_NL, "C:\\work\\amp.cir")
    s.save(d)
    assert s.get("a").netlist_name == "amp.cir" and s.get("a").netlist == "netlist.sp"
    s.set_netlist(d, PLAIN_NL)  # typed in the editor
    assert d.netlist_name is None


def test_old_design_files_load(tmp_path: Path) -> None:
    s = DesignStore(tmp_path / "d")
    s.create("old", netlist_text=PLAIN_NL)
    p = s.dir("old") / "design.json"
    import json

    data = json.loads(p.read_text())
    data.pop("netlist_name", None)
    p.write_text(json.dumps(data))
    assert s.get("old").netlist_name is None


def test_upload_records_name_and_edit_keeps_it(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "d"})
    r = client.post(
        f"{V1}/designs/d/files",
        files={"file": ("amp.cir", PLAIN_NL.encode())},
        data={"role": "netlist"},
    )
    assert r.status_code == 200
    assert r.json()["design"]["netlist"] == "netlist.sp"
    assert r.json()["design"]["netlist_name"] == "amp.cir"
    client.put(f"{V1}/designs/d/netlist", json={"text": PLAIN_NL + "* more\n"})
    assert client.get(f"{V1}/designs/d").json()["netlist_name"] == "amp.cir"
    assert client.get(f"{V1}/designs/d/netlist").json()["name"] == "amp.cir"
    # typed text (create call without a file name) has no original name
    c = client.post(f"{V1}/designs", json={"name": "e", "netlist": PLAIN_NL})
    assert c.json()["netlist_name"] is None
    assert client.get(f"{V1}/designs/e/netlist").json()["name"] == "netlist.sp"


def test_create_with_file_name_keeps_it(client: TestClient) -> None:
    """The new-design dialog sends the picked file's name along with its text."""
    c = client.post(
        f"{V1}/designs", json={"name": "f", "netlist": PLAIN_NL, "netlist_name": "C:\\x\\ota.cir"}
    )
    assert c.json()["netlist"] == "netlist.sp" and c.json()["netlist_name"] == "ota.cir"
    client.put(f"{V1}/designs/f/netlist", json={"text": PLAIN_NL + "* edit\n"})
    assert client.get(f"{V1}/designs/f").json()["netlist_name"] == "ota.cir"
    assert client.get(f"{V1}/designs/f/netlist").json()["name"] == "ota.cir"
