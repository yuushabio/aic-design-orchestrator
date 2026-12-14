"""The abstract-cell flow of the web UI, through the API: a BAG inverter design imported into a ring
oscillator as the abstract of its `inv` subcircuit, the ring built by `analace-kernel`.

1. design `inverter`: Netlist stage from template `inv_analog` (bag), Cell stage with bag;
2. design `ring` from the `ring_oscillator` netlist template;
3. the AbstractBlocks panel: block from design `inverter`, bound to the ring's subcircuit `inv`
   (what the panel stores), saved with PUT /designs/ring/abstracts;
4. the rail is cycled (GET), then the Cell stage of `ring` runs with analace-kernel.

The GDS of the ring must instance `inv` with the BAG hierarchy; a block bound to a name the ring's
netlist does not instance must be refused, not built from devices.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.analace_kernel.worker import default_command
from aicdo.backends.bag import DEFAULT_BAG_HOME
from aicdo.ir.gdsread import read_gds

WORK_DIR = os.environ.get("AICL_COP_WORK_DIR", "")
V1 = "/api/v1"

pytestmark = [
    pytest.mark.requires_bag,
    pytest.mark.requires_analace_kernel,
    pytest.mark.skipif(
        default_command(str(WORK_DIR)) is None, reason="ANALACE Kernel worker command not available"
    ),
    pytest.mark.skipif(
        not (Path(DEFAULT_BAG_HOME) / "ws_ihp").is_dir(), reason="BAG IHP plugin not installed"
    ),
]


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    (tmp_path / "aicdo.toml").write_text(
        f'pdk = "ihp-sg13g2"\n\n[backends.analace-kernel]\nwork_dir = "{WORK_DIR}"\n'
    )
    with TestClient(create_app(tmp_path)) as c:
        yield c


def _wait(c: TestClient, job: dict[str, Any], timeout: float = 900) -> dict[str, Any]:
    end = time.time() + timeout
    while job["state"] in ("queued", "running") and time.time() < end:
        time.sleep(1)
        job = c.get(f"{V1}/jobs/{job['id']}").json()
    return job


def _stage(
    c: TestClient, design: str, stage: str, action: str, backend: str, params: dict[str, Any]
) -> dict[str, Any]:
    r = c.post(
        f"{V1}/designs/{design}/stages/{stage}/run",
        json={"action": action, "backend": backend, "params": params},
    )
    assert r.status_code == 200, r.text
    job = _wait(c, r.json())
    assert job["state"] == "succeeded", job.get("error") or job.get("result")
    return job


def _bag_inverter(c: TestClient) -> None:
    assert c.post(f"{V1}/designs", json={"name": "inverter", "pdk": "ihp"}).status_code == 200
    _stage(c, "inverter", "netlist", "from_template", "bag", {"template": "inv_analog"})
    algs = c.get(f"{V1}/backends/bag/algorithms", params={"kind": "cell", "pdk": "ihp-sg13g2"})
    specs = next(a for a in algs.json() if a["name"].endswith("inv_analog/gen.yaml"))
    _stage(
        c, "inverter", "cell", "from_netlist", "bag",
        {"options": dict(specs["options_schema"]["x-request"])},
    )  # fmt: skip
    layout = c.get(f"{V1}/designs/inverter").json()["layout"]
    assert layout["kind"] == "gds" and Path(layout["path"]).is_file()


def _cells(gds: Path) -> set[str]:
    return set(read_gds(str(gds)).cells)


def test_bag_inverter_is_the_rings_inv_abstract(client: TestClient) -> None:
    c = client
    _bag_inverter(c)
    r = c.post(f"{V1}/designs", json={"name": "ring", "pdk": "ihp", "template": "ring_oscillator"})
    assert r.status_code == 200, r.text

    # the block the panel stores: from `inverter`, replacing the ring's subcircuit `inv`
    block = {"cell": "inv", "from_design": "inverter", "subckt": "inv"}
    r = c.put(f"{V1}/designs/ring/abstracts", json=[block])
    assert r.status_code == 200, r.text
    for _ in range(2):  # cycling the flow rail reloads the design
        c.get(f"{V1}/designs/ring")
        c.get(f"{V1}/designs/ring/stages")
    assert [b["cell"] for b in c.get(f"{V1}/designs/ring").json()["abstracts"]] == ["inv"]

    job = _stage(
        c, "ring", "cell", "from_netlist", "analace-kernel", {"options": {"export_gds": True}}
    )
    full = c.get(f"{V1}/jobs/{job['id']}").json()
    assert [(b["subckt"], b.get("from_design")) for b in full["request"]["abstracts"]] == [
        ("inv", None)
    ]  # resolved to the BAG inverter's GDS
    msgs = full["result"]["messages"]
    assert any(m.startswith("abstract inv:") for m in msgs), msgs
    assert msgs[0].startswith("abstract blocks given to analace-kernel: inv <- inverter.gds"), msgs
    # a stale form's empty `abstracts` does not hide the design's blocks
    again = _stage(c, "ring", "cell", "from_netlist", "analace-kernel", {"abstracts": []})
    assert c.get(f"{V1}/jobs/{again['id']}").json()["request"]["abstracts"][0]["subckt"] == "inv"
    assert not any("no instance bound" in m for m in msgs), msgs
    run = Path(full["run_dir"])
    gds = next(p for p in run.glob("*.gds") if "render" not in p.name)
    cells = _cells(gds)
    assert "inv" in cells and {"InvCore", "MOSConn"} <= cells, sorted(cells)  # BAG hierarchy


def test_abstract_bound_to_a_name_the_netlist_lacks_is_refused(client: TestClient) -> None:
    c = client
    _bag_inverter(c)
    c.post(f"{V1}/designs", json={"name": "ring", "pdk": "ihp", "template": "ring_oscillator"})
    # what the panel used to store: the source design's own names, which the ring never instances
    for block in (
        {"cell": "inverter", "from_design": "inverter"},
        {"cell": "inverter", "from_design": "inverter", "subckt": "inverter"},
    ):
        assert c.put(f"{V1}/designs/ring/abstracts", json=[block]).status_code == 200
        r = c.post(
            f"{V1}/designs/ring/stages/cell/run",
            json={"action": "from_netlist", "backend": "analace-kernel", "params": {}},
        )
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert "does not instantiate" in detail and "Subcircuits of the netlist: inv" in detail
