from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends import bag as bagmod
from aicdo.backends.bag import BagBackend, deep_merge, dump_specs, load_specs, scan_templates
from aicdo.backends.base import BackendContext
from aicdo.core.runner import ToolResult
from aicdo.ir.cellspec import CellSpec
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    LayoutRefResult,
    ListTemplatesRequest,
    ListTemplatesResult,
    NetlistFromTemplateRequest,
)

FIX = Path(__file__).parent.parent / "fixtures" / "bag"


def make_home(tmp_path: Path) -> Path:
    home = tmp_path / "bag"
    gen = home / "ws" / "data" / "pkg" / "specs_gen" / "inv"
    gen.mkdir(parents=True)
    shutil.copy(FIX / "inv_gen.yaml", gen / "gen.yaml")
    (gen.parent / "bad.yaml").write_text("{: [")
    (home / "run_bag.sh").write_text("#!/bin/sh\n")
    return home


def ctx_for(tmp_path: Path, home: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", settings={"bag_home": str(home)}
    )


def fake_run(
    monkeypatch: pytest.MonkeyPatch, rc: int, log: str, write: tuple[str, ...]
) -> list[list[str]]:
    calls: list[list[str]] = []

    async def fake(argv, cwd=None, timeout=None, log_path=None, **kw):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        specs = load_specs(Path(argv[2]))
        root = Path(specs["root_dir"])
        for ext in write:
            (root / f"{specs['impl_cell']}.{ext}").write_text("x")
        Path(log_path).write_text(log)
        return ToolResult(argv=list(argv), returncode=rc)

    monkeypatch.setattr(bagmod, "run_tool", fake)
    return calls


def test_deep_merge_and_tuple_roundtrip() -> None:
    base = load_specs(FIX / "inv_gen.yaml")
    base["params"]["pinfo"]["tr_spaces"] = {("sup", ""): {2: 1}}  # BAG uses python tuple keys
    merged = deep_merge(base, {"params": {"seg": 4, "pinfo": {"lch": 40}}})
    assert merged["params"]["seg"] == 4
    assert merged["params"]["pinfo"]["lch"] == 40
    assert merged["params"]["pinfo"]["row_specs"] == base["params"]["pinfo"]["row_specs"]
    assert base["params"]["seg"] == 2
    again = load_specs_from_text(dump_specs(merged), Path("/dev/null"))
    assert again == merged


def load_specs_from_text(text: str, _p: Path) -> dict[str, Any]:
    import yaml

    out: dict[str, Any] = yaml.load(text, Loader=bagmod._Loader)  # noqa: S506
    return out


def test_scan_templates(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    t = scan_templates(home)
    assert [x.name for x in t] == ["data/pkg/specs_gen/inv/gen.yaml"]
    assert "gates.InvCore" in t[0].description and not t[0].schematic_only
    assert t[0].pdks == ["sky130A"]


async def test_list_templates(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    res = await BagBackend().handle("generator.list_templates", ListTemplatesRequest(),
                                    ctx_for(tmp_path, home))  # fmt: skip
    assert isinstance(res, ListTemplatesResult) and len(res.templates) == 1


async def test_generate_from_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    ctx = ctx_for(tmp_path, home)
    calls = fake_run(monkeypatch, 0, "ok", ("gds", "cdl"))
    req = GenerateRequest(
        spec=CellSpec(name="my_cell", pdk="sky130A"), template="a.b.Cls", params={"seg": 2},
        outputs=["gds", "spice", "lef"],
    )  # fmt: skip
    res = await BagBackend().handle("generator.generate", req, ctx)
    assert res.ok, res.messages
    specs = load_specs(tmp_path / "run" / "bag_specs.yaml")
    assert specs["lay_class"] == "a.b.Cls" and specs["impl_cell"] == "my_cell"
    assert specs["impl_lib"] == "AICDO_MY_CELL"
    assert Path(specs["root_dir"]).is_absolute() and specs["params"] == {"seg": 2}
    assert calls[0][-2:] == ["-raw", "-mod"] and calls[0][0].endswith("run_bag.sh")
    kinds = {a.kind.value for a in res.artifacts}
    assert {"gds", "cdl", "log"} <= kinds
    assert any("layermap" in m for m in res.messages)
    assert any("LEF" in m for m in res.messages)


async def test_generate_specs_file_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    fake_run(monkeypatch, 0, "", ("gds", "cdl"))
    req = GenerateRequest(
        spec=CellSpec(name="f", pdk="sky130A"), params={"seg": 6},
        options={"specs_file": "data/pkg/specs_gen/inv/gen.yaml", "impl_lib": "LIB"},
    )  # fmt: skip
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    specs = load_specs(tmp_path / "run" / "bag_specs.yaml")
    assert specs["params"]["seg"] == 6 and specs["params"]["pinfo"]["lch"] == 30
    assert specs["impl_lib"] == "LIB" and specs["impl_cell"] == "f"


async def test_schematic_only_generate_has_no_gds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    fake_run(monkeypatch, 0, "", ("cdl",))
    req = GenerateRequest(spec=CellSpec(name="s", pdk="sky130A"), template="pkg.schematic.inv.X")
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert res.ok and any("schematic-only" in m for m in res.messages)
    assert load_specs(tmp_path / "run" / "bag_specs.yaml")["sch_class"] == "pkg.schematic.inv.X"
    assert {a.kind.value for a in res.artifacts} >= {"cdl", "log"}


async def test_failure_without_gds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    fake_run(monkeypatch, 1, "Traceback\nValueError: boom", ())
    req = GenerateRequest(spec=CellSpec(name="l", pdk="sky130A"), template="x.Y")
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert not res.ok and "boom" in res.messages[0]


async def test_missing_template(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    req = GenerateRequest(spec=CellSpec(name="l", pdk="sky130A"))
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert not res.ok


async def test_probe_missing(tmp_path: Path) -> None:
    res = await BagBackend().probe(ctx_for(tmp_path, tmp_path / "nope"))
    assert not res.available


# ------------------------------------------------------------ template ops


def fake_run2(
    monkeypatch: pytest.MonkeyPatch, rc: int, writes: dict[str, str], log: str = ""
) -> list[list[str]]:
    """Fake run_tool that writes `<cell>.<ext>` files with the given texts."""
    calls: list[list[str]] = []

    async def fake(argv, cwd=None, timeout=None, log_path=None, **kw):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        specs = load_specs(Path(argv[2]))
        for ext, text in writes.items():
            (Path(specs["root_dir"]) / f"{specs['impl_cell']}.{ext}").write_text(text)
        Path(log_path).write_text(log)
        return ToolResult(argv=list(argv), returncode=rc)

    monkeypatch.setattr(bagmod, "run_tool", fake)
    return calls


def test_list_flags_schematic_only(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    shutil.copy(FIX / "inv_sch_gen.yaml", home / "ws" / "data" / "pkg" / "specs_gen" / "inv.yaml")
    by = {t.name.rsplit("/", 1)[-1]: t for t in scan_templates(home)}
    assert by["inv.yaml"].schematic_only and "[schematic-only]" in by["inv.yaml"].description
    assert not by["gen.yaml"].schematic_only


async def test_netlist_from_template_cdl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    calls = fake_run2(monkeypatch, 0, {"cdl": (FIX / "inv.cdl").read_text()})
    req = NetlistFromTemplateRequest(
        template="bag3_digital.schematic.inv.Cls", params={"seg_p": 2}, name="inv", format="cdl"
    )
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    assert calls[0][3:] == ["--no-layout", "-raw"]
    assert any("nmos4_standard" in m for m in res.messages)
    cdl = next(a for a in res.artifacts if a.kind.value == "cdl")
    assert "XN VSS out in VSS / nmos4_standard_w84_l30_seg2" in Path(cdl.path).read_text()
    specs = load_specs(tmp_path / "run" / "bag_specs.yaml")
    assert specs["sch_class"] == "bag3_digital.schematic.inv.Cls" and specs["impl_cell"] == "inv"
    assert "lay_class" not in specs


async def test_netlist_from_template_spice_parses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aicdo.ir.netlist import parse_spice

    home = make_home(tmp_path)
    fake_run2(monkeypatch, 0, {"cdl": (FIX / "inv.cdl").read_text()})
    req = NetlistFromTemplateRequest(
        template="data/pkg/specs_gen/inv/gen.yaml", name="aicdo_inv", standard_spice=False
    )
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    sp = next(a for a in res.artifacts if a.kind.value == "spice")
    assert sp.path.endswith(".sp")
    names = [s.name for s in parse_spice(Path(sp.path).read_text()).subckts]
    assert names[-1] == "aicdo_inv" and "nmos4_standard_w84_l30_seg2" in names


async def test_netlist_from_template_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    fake_run2(monkeypatch, 1, {}, "Traceback\nValueError: bad param")
    req = NetlistFromTemplateRequest(template="x.Y", name="inv")
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert not res.ok and "bad param" in res.messages[0]
    bad_pdk = NetlistFromTemplateRequest(template="x.Y", pdk="ihp")
    res = await BagBackend().handle("netlist.from_template", bad_pdk, ctx_for(tmp_path, home))
    assert not res.ok and "sky130A" in res.messages[0]


async def test_create_from_netlist_with_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    calls = fake_run2(monkeypatch, 0, {"gds": "x"})
    req = CreateFromNetlistRequest(
        netlist_text=".subckt a\n.ends", name="lay",
        options={"template": "a.b.Cls", "params": '{"seg": 4}'},
    )  # fmt: skip
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx_for(tmp_path, home))
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert res.layout is not None and res.layout.kind == "gds" and res.layout.cell == "lay"
    assert str(res.layout.path).endswith("lay.gds") and res.layout.backend == "bag"
    assert calls[0][3:] == ["-raw"]  # --no-sch makes BAG call Cadence `si`: not used
    assert load_specs(tmp_path / "run" / "bag_specs.yaml")["params"] == {"seg": 4}
    assert any("not used" in m for m in res.messages)


async def test_create_from_netlist_needs_template(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    req = CreateFromNetlistRequest(netlist_text=".subckt a\n.ends", name="lay")
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx_for(tmp_path, home))
    assert not res.ok and "options.template" in res.messages[0]
    bad = CreateFromNetlistRequest(
        netlist_text="x", name="l", options={"template": "a.B", "params": "[1"}
    )
    res = await BagBackend().handle("layout.create_from_netlist", bad, ctx_for(tmp_path, home))
    assert not res.ok and "JSON" in res.messages[0]


def test_capability_notes() -> None:
    caps = BagBackend().capabilities()
    assert {"netlist.from_template", "layout.create_from_netlist"} <= set(caps)
    notes = caps["generator.generate"].features["unsupported"]
    assert "Spectre" in notes["sim.run"] and "Calibre" in notes["verify.drc/lvs"]
    assert "placer" in notes["layout.place/route"]
    assert "sky130" in caps["netlist.from_template"].note


# ------------------------------------------------------------ PDK -> tech plugin selection


@pytest.mark.parametrize(
    ("pdk", "override", "tech"),
    [
        ("sky130A", None, "sky130"),
        ("ihp-sg13g2", None, "ihp"),
        (None, None, "sky130"),  # no PDK: the historical default
        ("ihp-sg13g2", "auto", "ihp"),
        ("ihp-sg13g2", "", "ihp"),
        ("ihp-sg13g2", "sky130", "sky130"),  # the override wins over the PDK
        ("sky130A", "ihp", "ihp"),
        ("sky130A", "IHP-SG13G2", "ihp"),
        ("mock", "ihp", "ihp"),  # unknown PDK is fine when the override picks the plugin
    ],
)
def test_select_tech(pdk: str | None, override: str | None, tech: str) -> None:
    assert bagmod.select_tech(pdk, override) == tech


def test_select_tech_errors() -> None:
    with pytest.raises(bagmod.BagError, match="sky130A"):
        bagmod.select_tech("gf180mcu")
    with pytest.raises(bagmod.BagError, match="bag_tech"):
        bagmod.select_tech("sky130A", "gf180")


def test_ws_dir_and_argv(tmp_path: Path) -> None:
    assert bagmod.ws_dir(tmp_path) == tmp_path / "ws"
    assert bagmod.ws_dir(tmp_path, "ihp") == tmp_path / "ws_ihp"
    sky = BagBackend.argv(tmp_path, Path("s.yaml"))
    assert sky[1:] == ["BAG_framework/run_scripts/gen_cell.py", "s.yaml", "-raw", "-mod"]
    ihp = BagBackend.argv(tmp_path, Path("s.yaml"), ("-raw",), "ihp")
    assert ihp[1:] == ["--tech", "ihp", "BAG_framework/run_scripts/gen_cell.py", "s.yaml", "-raw"]


def make_ihp_home(tmp_path: Path) -> Path:
    home = make_home(tmp_path)
    gen = home / "ws_ihp" / "data" / "bag3_digital" / "specs_gen" / "inv"
    gen.mkdir(parents=True)
    shutil.copy(FIX / "inv_ihp_gen.yaml", gen / "gen.yaml")
    return home


def fake_run_any(monkeypatch: pytest.MonkeyPatch, writes: dict[str, str]) -> list[list[str]]:
    """Fake run_tool for argv with or without `--tech`: the specs file is the .yaml argument."""
    calls: list[list[str]] = []

    async def fake(argv, cwd=None, timeout=None, log_path=None, **kw):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        specs = load_specs(Path(next(a for a in argv if a.endswith(".yaml"))))
        for ext, text in writes.items():
            (Path(specs["root_dir"]) / f"{specs['impl_cell']}.{ext}").write_text(text)
        Path(log_path).write_text("")
        return ToolResult(argv=list(argv), returncode=0)

    monkeypatch.setattr(bagmod, "run_tool", fake)
    return calls


def test_scan_templates_ihp(tmp_path: Path) -> None:
    home = make_ihp_home(tmp_path)
    ihp = scan_templates(home, "ihp")
    assert [t.name for t in ihp] == ["data/bag3_digital/specs_gen/inv/gen.yaml"]
    assert ihp[0].pdks == ["ihp-sg13g2"]
    assert [t.pdks for t in scan_templates(home)] == [["sky130A"]]  # sky130 side unchanged


async def test_list_templates_by_pdk(tmp_path: Path) -> None:
    home = make_ihp_home(tmp_path)
    ctx = ctx_for(tmp_path, home)
    ctx.settings["bundled_templates"] = False  # only the workspace here, see test_bag_templates
    be = BagBackend()
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="ihp-sg13g2"), ctx)
    assert isinstance(res, ListTemplatesResult)
    assert [t.pdks for t in res.templates] == [["ihp-sg13g2"]]
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="sky130A"), ctx)
    assert isinstance(res, ListTemplatesResult)
    assert [t.name for t in res.templates] == ["data/pkg/specs_gen/inv/gen.yaml"]
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="gf180"), ctx)
    assert isinstance(res, ListTemplatesResult) and res.templates == []


async def test_generate_ihp_selects_plugin_and_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_ihp_home(tmp_path)
    calls = fake_run_any(monkeypatch, {"gds": "x", "cdl": "x"})
    req = GenerateRequest(
        spec=CellSpec(name="inv_ihp", pdk="ihp-sg13g2"), params={"seg": 4},
        options={"specs_file": "data/bag3_digital/specs_gen/inv/gen.yaml"},
    )  # fmt: skip
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    assert calls[0][1:3] == ["--tech", "ihp"]  # run_bag.sh --tech ihp gen_cell.py ...
    specs = load_specs(tmp_path / "run" / "bag_specs.yaml")
    assert specs["params"]["seg"] == 4 and specs["params"]["pinfo"]["lch"] == 26
    assert any("IHP" in m for m in res.messages) and not any("sky130" in m for m in res.messages)


async def test_generate_sky130_pdk_keeps_launcher_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_ihp_home(tmp_path)
    calls = fake_run_any(monkeypatch, {"gds": "x", "cdl": "x"})
    req = GenerateRequest(spec=CellSpec(name="c", pdk="sky130A"), template="a.b.Cls")
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    assert "--tech" not in calls[0]


async def test_bag_tech_setting_overrides_pdk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_ihp_home(tmp_path)
    calls = fake_run_any(monkeypatch, {"gds": "x", "cdl": "x"})
    ctx = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run",
        settings={"bag_home": str(home), "bag_tech": "ihp"},
    )  # fmt: skip
    req = GenerateRequest(spec=CellSpec(name="c", pdk="sky130A"), template="a.b.Cls")
    assert (await BagBackend().handle("generator.generate", req, ctx)).ok
    assert calls[0][1:3] == ["--tech", "ihp"]


async def test_context_pdk_selects_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_ihp_home(tmp_path)
    calls = fake_run_any(monkeypatch, {"gds": "x"})
    ctx = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk="ihp-sg13g2",
        settings={"bag_home": str(home)},
    )  # fmt: skip
    req = CreateFromNetlistRequest(
        netlist_text=".subckt a\n.ends", name="lay", options={"template": "a.b.Cls"}
    )
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.ok, res.messages
    assert calls[0][1:3] == ["--tech", "ihp"]


async def test_ihp_workspace_missing(tmp_path: Path) -> None:
    home = make_home(tmp_path)  # sky130 only
    req = GenerateRequest(spec=CellSpec(name="c", pdk="ihp-sg13g2"), template="a.b.Cls")
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert not res.ok and "install_ihp.sh" in res.messages[0]


async def test_netlist_from_template_ihp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aicdo.ir.netlist import parse_spice

    home = make_ihp_home(tmp_path)
    calls = fake_run_any(monkeypatch, {"cdl": (FIX / "inv_ihp.cdl").read_text()})
    req = NetlistFromTemplateRequest(
        template="data/bag3_digital/specs_gen/inv/gen.yaml", name="aicdo_inv_ihp",
        pdk="ihp-sg13g2", format="cdl",
    )  # fmt: skip
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    assert calls[0][1:3] == ["--tech", "ihp"] and calls[0][-2:] == ["--no-layout", "-raw"]
    assert any("sg13_lv_nmos" in m for m in res.messages)
    cdl = next(a for a in res.artifacts if a.kind.value == "cdl")
    text = Path(cdl.path).read_text()
    assert "sg13_lv_nmos" in text and "sg13_lv_pmos" in text and "s8" not in text
    names = [s.name for s in parse_spice(text).subckts]
    assert names[-1] == "aicdo_inv_ihp" and "nmos4_standard_w80_l26_seg2" in names


def test_capabilities_list_both_pdks() -> None:
    caps = BagBackend().capabilities()
    assert caps["generator.generate"].features["pdks"] == ["sky130A", "ihp-sg13g2"]
    assert "sg13_lv_nmos" in caps["netlist.from_template"].note


# ------------------------------------------------------------------ template discovery


async def test_list_says_why_when_bag_is_not_installed(tmp_path: Path) -> None:
    """No run_bag.sh: not ok, and the message says how to configure BAG (default vs set home)."""
    be = BagBackend()
    home = tmp_path / "nowhere"
    res = await be.handle("generator.list_templates", ListTemplatesRequest(),
                          ctx_for(tmp_path, home))  # fmt: skip
    assert isinstance(res, ListTemplatesResult) and not res.ok and res.templates == []
    assert res.template_driven and res.template_files == [".yaml", ".yml"]
    assert "no run_bag.sh under" in res.messages[0] and str(home) in res.messages[0]
    assert "[backends.bag] bag_home" in res.messages[0]
    # the default location, with nothing configured: "not configured", with the toml line to add
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings={})
    if not (Path(bagmod.DEFAULT_BAG_HOME) / "run_bag.sh").is_file():
        res = await be.handle("generator.list_templates", ListTemplatesRequest(), ctx)
        assert isinstance(res, ListTemplatesResult) and not res.ok
        assert res.messages[0].startswith("BAG is not configured")
        assert 'bag_home = "/path/to/bag"' in res.messages[0]
    assert bagmod.install_hint(Path("/x")).startswith("BAG is not configured: no run_bag.sh")
    assert "[backends.bag] bag_home)" in bagmod.install_hint(Path("/x"), {"bag_home": "/x"})


async def test_list_says_why_when_workspace_or_specs_are_missing(tmp_path: Path) -> None:
    home = make_home(tmp_path)  # sky130 workspace only
    be = BagBackend()
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="ihp-sg13g2"),
                          ctx_for(tmp_path, home))  # fmt: skip
    assert isinstance(res, ListTemplatesResult) and not res.ok and res.templates == []
    assert "ws_ihp/ not found" in res.messages[0] and "install_ihp.sh" in res.messages[0]
    # an installed but empty workspace is ok with no templates, and says where it looked
    shutil.rmtree(home / "ws" / "data")
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="sky130A"),
                          ctx_for(tmp_path, home))  # fmt: skip
    assert isinstance(res, ListTemplatesResult) and res.ok and res.templates == []
    assert res.messages[0].startswith("no generator specs found under")
    assert str(home / "ws" / "data") in res.messages[0]
    # an unsupported PDK says which ones BAG has
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="gf180"),
                          ctx_for(tmp_path, home))  # fmt: skip
    assert isinstance(res, ListTemplatesResult) and not res.ok and "gf180" in res.messages[0]


async def test_list_carries_the_specs_path_and_where_it_looked(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    res = await BagBackend().handle("generator.list_templates", ListTemplatesRequest(),
                                    ctx_for(tmp_path, home))  # fmt: skip
    assert isinstance(res, ListTemplatesResult) and res.ok and res.template_driven
    assert res.templates[0].path == str(home / "ws" / "data/pkg/specs_gen/inv/gen.yaml")
    assert res.messages == [f"1 templates (sky130A) under {home / 'ws'}"]


async def test_probe_says_why_bag_is_unavailable(tmp_path: Path) -> None:
    """The stage's backend list shows the probe's reason: the install hint, not 'tool not found'."""
    be = BagBackend()
    res = await be.probe(ctx_for(tmp_path, tmp_path / "nowhere"))
    assert not res.available and "[backends.bag] bag_home" in res.details["reason"]
    home = make_home(tmp_path)  # run_bag.sh and ws/, but no env/bin/python
    res = await be.probe(ctx_for(tmp_path, home))
    assert not res.available and res.details["reason"].startswith("BAG env not built")
    (home / "env" / "bin").mkdir(parents=True)
    (home / "env" / "bin" / "python").write_text("")
    shutil.rmtree(home / "ws")
    res = await be.probe(ctx_for(tmp_path, home))
    assert not res.available and "ws/ not found" in res.details["reason"]


def test_file_roots_are_the_installed_workspaces(tmp_path: Path) -> None:
    be = BagBackend()
    assert be.file_roots(ctx_for(tmp_path, tmp_path / "nowhere")) == []
    home = make_ihp_home(tmp_path)
    ctx = ctx_for(tmp_path, home)
    ctx.settings["bundled_templates"] = False
    assert be.file_roots(ctx) == [
        ("BAG ws (sky130A)", home / "ws"),
        ("BAG ws_ihp (ihp-sg13g2)", home / "ws_ihp"),
    ]


async def test_netlist_from_a_browsed_specs_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`template` may be the absolute path of a specs file (what Browse... gives), anywhere."""
    home = make_home(tmp_path)
    mine = tmp_path / "mine" / "my_inv.yaml"
    mine.parent.mkdir()
    shutil.copy(FIX / "inv_gen.yaml", mine)
    calls = fake_run2(monkeypatch, 0, {"cdl": (FIX / "inv.cdl").read_text()})
    req = NetlistFromTemplateRequest(template=str(mine), params={"seg": 5}, name="inv")
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    specs = load_specs(Path(calls[0][2]))
    assert specs["lay_class"].endswith("InvCore") and specs["params"]["seg"] == 5
    assert specs["impl_cell"] == "inv"
    # a missing file is a clear error, not a class lookup
    req = NetlistFromTemplateRequest(template=str(tmp_path / "gone.yaml"))
    res = await BagBackend().handle("netlist.from_template", req, ctx_for(tmp_path, home))
    assert not res.ok and "specs_file not found" in res.messages[0]


def test_json_string_keys_merge_into_yaml_integer_keys() -> None:
    from aicdo.backends.bag import build_specs, deep_merge

    base = {"params": {"pinfo": {"tr_widths": {"sig": {1: 1, 2: 1}}, "lch": 26}, "seg": 1}}
    over = {"params": {"pinfo": {"tr_widths": {"sig": {"1": 2, "3": 1}}}, "seg": 2}}
    merged = deep_merge(base, over)
    assert merged["params"]["pinfo"]["tr_widths"]["sig"] == {1: 2, 2: 1, 3: 1}
    assert merged["params"]["seg"] == 2 and merged["params"]["pinfo"]["lch"] == 26
    # no base: an all-integer-text table becomes integer-keyed, other keys stay text
    specs = build_specs("a.b.C", {"tr_spaces": {"10": 1}, "name": {"x": 1}}, "c", "L", Path("/r"))
    assert specs["params"] == {"tr_spaces": {10: 1}, "name": {"x": 1}}
    assert sorted(merged["params"]["pinfo"]["tr_widths"]["sig"])  # sortable: one key type


async def test_a_failed_run_does_not_report_an_earlier_runs_gds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    ctx = ctx_for(tmp_path, home)
    stale = Path(ctx.run_dir) / "bag_out" / "l.gds"  # left by an earlier run in the same dir
    stale.parent.mkdir(parents=True)
    stale.write_text("old")
    fake_run(monkeypatch, 1, "Traceback\nValueError: boom", ())
    req = GenerateRequest(spec=CellSpec(name="l", pdk="sky130A"), template="x.Y")
    res = await BagBackend().handle("generator.generate", req, ctx)
    assert not res.ok and "boom" in res.messages[0]
    assert not stale.exists()


@pytest.mark.parametrize("ref", ["inv", "pkg/inv", "WS_PATH"])
async def test_generate_takes_a_template_path_or_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ref: str
) -> None:
    """`template` is a specs file (path) or a picker label, as in From template / Cell creation."""
    home = make_home(tmp_path)
    fake_run(monkeypatch, 0, "", ("gds", "cdl"))
    if ref == "WS_PATH":
        ref = str(home / "ws" / "data" / "pkg" / "specs_gen" / "inv" / "gen.yaml")
    req = GenerateRequest(spec=CellSpec(name="g", pdk="sky130A"), template=ref, params={"seg": 8})
    res = await BagBackend().handle("generator.generate", req, ctx_for(tmp_path, home))
    assert res.ok, res.messages
    specs = load_specs(tmp_path / "run" / "bag_specs.yaml")
    assert specs["params"]["seg"] == 8 and specs["params"]["pinfo"]["lch"] == 30  # the yaml's base
    assert specs["impl_cell"] == "g" and "lay_class" in specs


async def test_generate_class_name_still_works_and_no_template_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    fake_run(monkeypatch, 0, "", ("gds",))
    ok = await BagBackend().handle(
        "generator.generate",
        GenerateRequest(spec=CellSpec(name="c", pdk="sky130A"), template="a.b.Cls"),
        ctx_for(tmp_path, home),
    )
    assert ok.ok and load_specs(tmp_path / "run" / "bag_specs.yaml")["lay_class"] == "a.b.Cls"
    none = await BagBackend().handle(
        "generator.generate",
        GenerateRequest(spec=CellSpec(name="c", pdk="sky130A")),
        ctx_for(tmp_path, home),
    )
    assert not none.ok and "needs `template`" in none.messages[0]
