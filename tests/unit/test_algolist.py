"""The flat router / placer list of the Routing and Placing stages: plugins (run on the backend
that hosts them) and backends' own engines, availability, compatibility, old-param mapping."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import (
    AlgorithmInfo,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    unavailable,
)
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.algolist import (
    AlgorithmEntry,
    UnknownAlgorithm,
    entry_for_params,
    find_entry,
    providers_of,
    request_of,
    stage_algorithms,
)
from aicdo.ir import LayoutRef
from aicdo.ir.physical import PlacedInstance, Placement
from tests.conftest import make_engine

NETLIST = "* x\n.subckt a b\nR1 b 0 1k\n.ends\n"


def _info(
    name: str, group: str = "", default: bool = False, ok: bool = True, provider: str = ""
) -> AlgorithmInfo:
    return AlgorithmInfo(
        name=name,
        label=name,
        group=group,
        provider=provider,
        default=default,
        available=ok,
        reason="" if ok else "broken plugin",
        options_schema={"type": "object", "properties": {"k": {"type": "integer"}}},
    )


class _Host(FakeBackend):
    """Hosts placer / router plugins (capability feature `plugins`)."""

    name = "host"
    title = "Host engine"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.route"] = CapabilityInfo(
            features={"plugins": "router", "placement_from": True}
        )
        caps["layout.place"] = CapabilityInfo(features={"plugins": "placer"})
        return caps

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        if kind == "router":
            return [
                _info("zeta", "Project plugins"),
                _info("maze", "Reference (AICDO)", default=True, provider="aicdo"),
                _info("magical.anaroute", "MAGICAL", provider="kern"),
                _info("bad", "Project plugins", ok=False),
            ]
        return [
            _info("rows", "Reference (AICDO)", default=True),
            _info("anneal", "Reference (AICDO)"),
        ]


class _Kernel(FakeBackend):
    """Backend with its own engines (no handoff feature)."""

    name = "kern"
    title = "Kernel"

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        if kind == "router":
            return [
                _info("ATLAS_ROUTER", default=True),
                _info("DIRECT_ROUTER"),
                _info("RMST"),
                _info("INTERACTIVE_ROUTER", ok=False),
            ]
        return [_info("RCA_PLACER", default=True)]


class _Single(FakeBackend):
    """No catalogue: the backend's own engine is one entry."""

    name = "single"
    title = "Single"


class _Down(FakeBackend):
    name = "down"
    title = "Down"

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        return unavailable("tool not found")


def _engine(tmp_path: Path) -> Any:
    reg = BackendRegistry(discover=False)
    for cls in (_Host, _Kernel, _Single, _Down):
        reg.register(cls)
    eng = make_engine(tmp_path / "p", reg)
    eng.designs.create("a", pdk="ihp-sg13g2", netlist_text=NETLIST)
    return eng


def _must(entry: AlgorithmEntry | None) -> AlgorithmEntry:
    assert entry is not None
    return entry


async def test_flat_list_plugins_then_engines(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    ids = [e.id for e in entries]
    # plugins first (Reference, then Project, then other origins), engines by backend after them
    assert ids[:4] == ["maze", "zeta", "bad", "magical.anaroute"]
    assert ids[4:] == [
        "@down",
        "ATLAS_ROUTER@kern",
        "DIRECT_ROUTER@kern",
        "RMST@kern",
        "INTERACTIVE_ROUTER@kern",
        "@single",
    ]
    maze = find_entry(entries, "maze")
    assert (maze.kind, maze.backend, maze.host, maze.group) == (
        "plugin",
        "host",
        "Host engine",
        "Reference (AICDO)",
    )
    assert maze.options_schema["properties"]["k"]["type"] == "integer"
    assert request_of(maze) == ("host", {"router": "maze"})
    atlas = find_entry(entries, "ATLAS_ROUTER@kern")
    assert (atlas.kind, atlas.title, atlas.group, atlas.host) == (
        "engine",
        "ATLAS (Kernel)",
        "Kernel",
        None,
    )
    assert request_of(atlas) == ("kern", {"router": "ATLAS_ROUTER"})
    assert find_entry(entries, "RMST@kern").title == "RMST (Kernel)"
    # a backend without a catalogue is one entry; an unavailable one says why
    single = find_entry(entries, "@single")
    assert single.kind == "engine" and single.title == "Single" and single.available
    assert request_of(single) == ("single", {})
    down = find_entry(entries, "@down")
    assert not down.available and "tool not found" in down.reason and not down.compatible


async def test_availability_reasons(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    bad = find_entry(entries, "bad")
    assert not bad.available and bad.reason == "broken plugin"
    inter = find_entry(entries, "INTERACTIVE_ROUTER@kern")
    assert not inter.available and inter.reason == "broken plugin"
    maze = find_entry(entries, "maze")
    assert maze.available and maze.compatible


async def test_default_is_first_compatible_or_the_project_default(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    assert [e.id for e in entries if e.default] == ["maze"]
    eng.project.config.defaults["routing"] = "kern"
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    assert [e.id for e in entries if e.default] == ["ATLAS_ROUTER@kern"]
    eng.project.config.defaults["routing"] = "down"  # unusable: the first usable entry
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    assert [e.id for e in entries if e.default] == ["maze"]


async def test_placers_use_the_same_model(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, eng.designs.get("a"), "placing", "place")
    assert [e.id for e in entries if e.kind == "plugin"] == ["rows", "anneal"]
    assert request_of(find_entry(entries, "rca@kern")) == ("kern", {"placer": "RCA_PLACER"})
    assert all(e.field == "placer" for e in entries)


async def _place(eng: Any, backend: str, tmp_path: Path) -> None:
    f = tmp_path / "placement.json"
    f.write_text(Placement(placements=[PlacedInstance(name="R1", x=0, y=0)]).model_dump_json())

    async def run(_jc: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "messages": [],
            "artifacts": [{"kind": "placement", "path": str(f), "metadata": {}}],
        }

    job = eng.jobs.submit("layout.place", backend, {}, run)
    await eng.jobs.wait(job.id)

    def setup(d: Any) -> None:
        d.layout = LayoutRef(kind="session", backend=backend, canvas="c")
        st = d.stage("placing")
        st.last_job, st.status, st.backend = job.id, "done", backend

    await eng.designs.update("a", setup)


async def test_compatibility_follows_the_placement_source(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _place(eng, "single", tmp_path)  # a placement made by another backend
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    maze = find_entry(entries, "maze")  # the host takes any backend's placement (placement_from)
    assert maze.compatible and "placement" in maze.compat_reason
    assert maze.compat is not None and maze.compat.placement_from == "current"
    atlas = find_entry(entries, "ATLAS_ROUTER@kern")  # no handoff feature: not this placement
    assert atlas.available and not atlas.compatible and atlas.compat_reason
    assert find_entry(entries, "@single").compatible  # the owner continues its own layout
    assert [e.id for e in entries if e.default] == ["maze"]


async def test_without_a_design_compatibility_is_not_judged(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, None, "routing", "route")
    maze = find_entry(entries, "maze")
    assert maze.compatible and maze.compat is None


async def test_non_algorithm_stage_has_no_list(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    assert await stage_algorithms(eng, eng.designs.get("a"), "verification", "drc") == []


async def test_find_entry_spellings_and_errors(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, None, "routing", "route")
    assert find_entry(entries, "atlas@kern").id == "ATLAS_ROUTER@kern"  # case, no suffix
    assert find_entry(entries, "ATLAS_ROUTER").id == "ATLAS_ROUTER@kern"  # unique engine name
    assert find_entry(entries, "maze").kind == "plugin"
    with pytest.raises(UnknownAlgorithm, match="no placer or router 'nope'"):
        find_entry(entries, "nope")
    with pytest.raises(UnknownAlgorithm, match="no placer or router"):
        find_entry(entries, "atlas@other")


async def test_old_params_map_to_entries(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    assert _must(entry_for_params(entries, "host", "maze")).id == "maze"
    assert _must(entry_for_params(entries, "kern", "ATLAS_ROUTER")).id == "ATLAS_ROUTER@kern"
    assert _must(entry_for_params(entries, "kern", "atlas_router")).id == "ATLAS_ROUTER@kern"
    assert _must(entry_for_params(entries, "", "maze")).id == "maze"
    assert _must(entry_for_params(entries, "kern", None)).id == "ATLAS_ROUTER@kern"
    assert _must(entry_for_params(entries, "host", None)).id == "maze"
    assert _must(entry_for_params(entries, "single", None)).id == "@single"
    assert _must(entry_for_params(entries, None, None)).id == "maze"
    assert entry_for_params(entries, "host", "ATLAS_ROUTER") is None  # another backend's engine
    assert entry_for_params(entries, "host", "gone") is None


async def test_plugin_names_shared_by_two_hosts_stay_distinct(tmp_path: Path) -> None:
    class _Host2(_Host):
        name = "host2"
        title = "Second host"

    reg = BackendRegistry(discover=False)
    reg.register(_Host)
    reg.register(_Host2)
    eng = make_engine(tmp_path / "q", reg)
    entries = await stage_algorithms(eng, None, "routing", "route")
    ids = [e.id for e in entries]
    assert "maze" in ids and "maze@host2" in ids
    assert request_of(find_entry(entries, "maze@host2")) == ("host2", {"router": "maze"})


async def test_providers_group_plugins_and_engines(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    # a plugin's provider is its declared one (a backend id merges with that backend's engines,
    # a name stays its own), else its group
    assert find_entry(entries, "maze").provider == "aicdo"
    assert find_entry(entries, "maze").provider_title == "aicdo"
    assert find_entry(entries, "zeta").provider == "project-plugins"
    assert find_entry(entries, "zeta").provider_title == "Project plugins"
    anaroute = find_entry(entries, "magical.anaroute")
    assert (anaroute.provider, anaroute.provider_title) == ("kern", "Kernel")
    assert find_entry(entries, "ATLAS_ROUTER@kern").provider == "kern"
    provs = {p.id: p for p in providers_of(entries)}
    assert list(provs) == ["aicdo", "project-plugins", "kern", "down", "single"]
    assert provs["kern"].count == 5 and provs["kern"].available and provs["kern"].compatible
    assert provs["aicdo"].default and not provs["kern"].default
    assert not provs["down"].available and "tool not found" in provs["down"].reason
    assert provs["project-plugins"].available  # zeta is usable though bad is not


async def test_provider_fits_only_when_an_entry_does(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _place(eng, "single", tmp_path)
    entries = await stage_algorithms(eng, eng.designs.get("a"), "routing", "route")
    # the engines of kern cannot take another backend's placement, its plugin (hosted) can
    provs = {p.id: p for p in providers_of(entries)}
    assert provs["aicdo"].compatible
    assert provs["kern"].compatible  # magical.anaroute is a hosted plugin
    assert provs["single"].compatible
    only_engines = [e for e in entries if e.provider == "kern" and e.kind == "engine"]
    assert only_engines and not providers_of(only_engines)[0].compatible
