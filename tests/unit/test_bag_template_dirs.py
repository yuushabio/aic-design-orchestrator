"""BAG template discovery beyond the workspace (`template_dirs`, bundled specs) and the run env."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from aicdo.backends import bag as bagmod
from aicdo.backends.bag import BagBackend, load_specs, runenv, scan_templates
from aicdo.backends.base import BackendContext
from aicdo.core.runner import ToolResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    ListTemplatesRequest,
    ListTemplatesResult,
    NetlistFromTemplateRequest,
)

BUNDLED = {
    "cs_amp", "cs_amp_diode", "ota_5t", "nmos_mirror", "diff_pair", "sa_double_tail",
    "comp_strongarm", "inv_analog",
}  # fmt: skip


def make_home(tmp_path: Path) -> Path:
    home = tmp_path / "bag"
    for ws in ("ws", "ws_ihp"):
        (home / ws / "data" / "pkg" / "specs_gen" / "inv").mkdir(parents=True)
        (home / ws / "data" / "pkg" / "specs_gen" / "inv" / "gen.yaml").write_text(
            "lay_class: pkg.layout.Inv\nimpl_lib: L\nimpl_cell: inv\nparams: {seg: 2}\n"
        )
    (home / "run_bag.sh").write_text("#!/bin/sh\n")
    return home


def user_dir(tmp_path: Path) -> Path:
    d = tmp_path / "mytemplates"
    (d / "amps" / "diff").mkdir(parents=True)
    (d / "amps" / "diff" / "gen.yaml").write_text(
        "lay_class: mine.layout.Diff\nimpl_lib: M\nimpl_cell: diff\nparams: {seg: 4}\n"
    )
    (d / "mirror.yaml").write_text("sch_class: mine.schematic.mirror.mine__mirror\nparams: {}\n")
    (d / "notes.yaml").write_text("just: some notes\n")  # not a specs file
    (d / "broken.yaml").write_text("{: [")
    (d / "readme.txt").write_text("not yaml")
    return d


def ctx_for(tmp_path: Path, home: Path, **settings: Any) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        settings={"bag_home": str(home), **settings},
    )


# ------------------------------------------------------------------ the bundled package


def test_bundled_specs_are_valid_and_complete() -> None:
    names = {p.parent.name for p in runenv.BUNDLED_SPECS.glob("*/gen.yaml")}
    assert names == BUNDLED
    pkg = runenv.GENERATORS_DIR / runenv.BUNDLED_PACKAGE
    for name in sorted(names):
        specs = load_specs(runenv.BUNDLED_SPECS / name / "gen.yaml")
        assert specs["impl_cell"].startswith("aicdo_") and specs["params"]["draw_taps"] is True
        # taps joined to the supply rails with metal (not bag3_digital's label-only STDCellWrapper)
        assert specs["lay_class"] == f"{runenv.BUNDLED_PACKAGE}.layout.tapped.TapWrapper"
        cls_name = specs["params"]["cls_name"]
        if name == "inv_analog":  # wraps bag3_digital's inverter core
            assert cls_name == "bag3_digital.layout.stdcells.gates.InvCore"
        else:
            assert cls_name.startswith(f"{runenv.BUNDLED_PACKAGE}.layout.")
            mod = cls_name.split(".")[2]
            assert (pkg / "layout" / f"{mod}.py").is_file()
        pinfo = specs["params"]["params"]["pinfo"]
        assert pinfo["lch"] == 26 and pinfo["top_layer"] == 3  # the IHP plugin's only lch


def test_every_schematic_class_has_its_netlist_info() -> None:
    sch = runenv.GENERATORS_DIR / runenv.BUNDLED_PACKAGE / "schematic"
    for py in sorted(sch.glob("*.py")):
        if py.name == "__init__.py":
            continue
        text = py.read_text()
        assert f"class {runenv.BUNDLED_PACKAGE}__{py.stem}(" in text
        info = yaml.safe_load((sch / "netlist_info" / f"{py.stem}.yaml").read_text())
        assert info["lib_name"] == runenv.BUNDLED_PACKAGE and info["cell_name"] == py.stem
        assert info["terminals"] and info["instances"]


def test_netlist_info_yaml_is_what_the_generator_script_writes() -> None:
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "make_netlist_info", root / "scripts/bag/make_netlist_info.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["make_netlist_info"] = mod
    spec.loader.exec_module(mod)
    dest = runenv.GENERATORS_DIR / runenv.BUNDLED_PACKAGE / "schematic" / "netlist_info"
    assert {p.stem for p in dest.glob("*.yaml")} == set(mod.CELLS)
    for cell in mod.CELLS:
        assert (dest / f"{cell}.yaml").read_text() == mod.cell_yaml(cell), cell


# ------------------------------------------------------------------ runenv


def test_template_dirs_bundled_only_for_ihp(tmp_path: Path) -> None:
    assert runenv.template_dirs({}, "ihp") == [runenv.BUNDLED_SPECS]
    assert runenv.template_dirs({}, "sky130") == []
    assert runenv.template_dirs({"bundled_templates": False}, "ihp") == []


def test_template_dirs_setting_is_a_list_with_relative_and_home_paths(tmp_path: Path) -> None:
    (tmp_path / "rel").mkdir()
    got = runenv.template_dirs(
        {"template_dirs": ["rel", "~/x", str(tmp_path / "rel")]}, "sky130", base=tmp_path
    )
    assert got == [tmp_path / "rel", Path("~/x").expanduser().resolve()]  # duplicate dropped
    assert runenv.template_dirs({"template_dirs": str(tmp_path)}, "sky130") == [tmp_path]
    assert runenv.template_dirs({"template_dirs": []}, "ihp") == [runenv.BUNDLED_SPECS]


def test_run_env_puts_the_generator_package_on_pythonpath(tmp_path: Path) -> None:
    env = runenv.run_env({}, environ={})
    assert env == {"PYTHONPATH": str(runenv.GENERATORS_DIR)}
    assert (runenv.GENERATORS_DIR / "aicdo_bag_analog" / "__init__.py").is_file()
    env = runenv.run_env({"python_path": ["mine", str(tmp_path)]}, tmp_path, {"PYTHONPATH": "/pre"})
    assert env["PYTHONPATH"].split(os.pathsep) == [
        str(runenv.GENERATORS_DIR),
        str(tmp_path / "mine"),
        str(tmp_path),
        "/pre",
    ]


async def test_bag_runs_get_the_extended_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = make_home(tmp_path)
    seen: list[dict[str, str]] = []

    async def fake(argv, cwd=None, env=None, timeout=None, log_path=None, **kw):  # type: ignore[no-untyped-def]
        seen.append(dict(env or {}))
        specs = load_specs(Path(next(a for a in argv if a.endswith(".yaml"))))
        (Path(specs["root_dir"]) / f"{specs['impl_cell']}.cdl").write_text("x")
        (Path(specs["root_dir"]) / f"{specs['impl_cell']}.gds").write_text("x")
        Path(log_path).write_text("")
        return ToolResult(argv=list(argv), returncode=0)

    monkeypatch.setattr(bagmod, "run_tool", fake)
    ctx = ctx_for(tmp_path, home, python_path=[str(tmp_path / "mygens")])
    be = BagBackend()
    tpl = str(runenv.BUNDLED_SPECS / "ota_5t" / "gen.yaml")
    res = await be.handle(
        "netlist.from_template",
        NetlistFromTemplateRequest(
            template=tpl, name="ota", pdk="ihp-sg13g2", standard_spice=False
        ),
        ctx,
    )
    assert res.ok, res.messages
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            name="ota", netlist_text="x", options={"specs_file": tpl, "pdk": "ihp-sg13g2"}
        ),
        ctx,
    )
    assert res.ok, res.messages
    assert len(seen) == 2
    for env in seen:
        parts = env["PYTHONPATH"].split(os.pathsep)
        assert parts[:2] == [str(runenv.GENERATORS_DIR), str(tmp_path / "mygens")]


# ------------------------------------------------------------------ discovery


def test_scan_templates_extra_dirs(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    d = user_dir(tmp_path)
    got = {t.name: t for t in scan_templates(home, "ihp", [d])}
    ws_name = "data/pkg/specs_gen/inv/gen.yaml"
    diff, mirror = str(d / "amps/diff/gen.yaml"), str(d / "mirror.yaml")
    assert set(got) == {ws_name, diff, mirror}  # notes.yaml, broken.yaml, readme.txt are skipped
    assert (got[diff].package, got[diff].label) == ("mytemplates", "amps/diff")
    assert (got[mirror].package, got[mirror].label) == ("mytemplates", "mirror")
    assert got[mirror].schematic_only and not got[diff].schematic_only
    assert got[diff].path == diff and got[diff].params == {"seg": 4}
    assert got[diff].pdks == ["ihp-sg13g2"]
    assert [t.name for t in scan_templates(home, "ihp")] == [ws_name]  # no dirs, as before


def test_scan_bundled_dir_is_labelled_by_its_package(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    got = scan_templates(home, "ihp", [runenv.BUNDLED_SPECS])
    bundled = [t for t in got if t.package == "aicdo_bag_analog"]
    assert {t.label for t in bundled} == BUNDLED
    ota = next(t for t in bundled if t.label == "ota_5t")
    assert ota.name == str(runenv.BUNDLED_SPECS / "ota_5t" / "gen.yaml")
    assert "TapWrapper" in ota.description and "OTA5TCore" in ota.description
    assert ota.params and ota.params["cls_name"].endswith("OTA5TCore")


async def test_list_templates_includes_bundled_for_ihp_only(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    d = user_dir(tmp_path)
    ctx = ctx_for(tmp_path, home, template_dirs=[str(d)])
    be = BagBackend()
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="ihp-sg13g2"), ctx)
    assert isinstance(res, ListTemplatesResult) and res.ok
    assert {t.label for t in res.templates if t.package == "aicdo_bag_analog"} == BUNDLED
    assert {t.label for t in res.templates if t.package == "mytemplates"} == {"amps/diff", "mirror"}
    assert {t.label for t in res.templates if t.package == "pkg"} == {"inv"}
    res = await be.handle("generator.list_templates", ListTemplatesRequest(pdk="sky130A"), ctx)
    assert isinstance(res, ListTemplatesResult)
    assert {t.package for t in res.templates} == {"pkg", "mytemplates"}  # bundled specs are IHP


async def test_list_templates_template_dirs_relative_to_the_project(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    user_dir(tmp_path)
    ctx = ctx_for(tmp_path, home, template_dirs=["mytemplates"], bundled_templates=False)
    res = await BagBackend().handle(
        "generator.list_templates", ListTemplatesRequest(pdk="ihp-sg13g2"), ctx
    )
    assert isinstance(res, ListTemplatesResult)
    assert {t.package for t in res.templates} == {"pkg", "mytemplates"}


def test_file_roots_add_bundled_and_template_dirs(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    d = user_dir(tmp_path)
    be = BagBackend()
    roots = be.file_roots(ctx_for(tmp_path, home, template_dirs=[str(d), str(tmp_path / "gone")]))
    assert roots == [
        ("BAG ws (sky130A)", home / "ws"),
        ("BAG ws_ihp (ihp-sg13g2)", home / "ws_ihp"),
        ("BAG templates bundled with aicdo", runenv.BUNDLED_SPECS),
        ("BAG templates (mytemplates)", d),  # a directory that does not exist is not a root
    ]
    off = be.file_roots(ctx_for(tmp_path, home, bundled_templates=False))
    assert [p for _, p in off] == [home / "ws", home / "ws_ihp"]
    assert be.file_roots(ctx_for(tmp_path, tmp_path / "nowhere")) == []


async def test_cell_generators_list_the_new_templates(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    ctx = ctx_for(tmp_path, home, template_dirs=[str(user_dir(tmp_path))])
    ctx.pdk = "ihp-sg13g2"
    algos = await BagBackend().algorithms("cell", ctx)
    by = {a.label: a for a in algos}
    assert "aicdo_bag_analog/ota_5t" in by and "mytemplates/amps/diff" in by
    ota = by["aicdo_bag_analog/ota_5t"]
    assert ota.available and ota.options_schema["x-request"]["specs_file"] == ota.name
    assert not by["mytemplates/mirror"].available  # schematic only


def test_runenv_module_has_no_backend_branches() -> None:
    # discovery is generic: nothing outside the bag backend knows template_dirs
    root = Path(__file__).resolve().parents[2] / "src/aicdo"
    hits = [
        p
        for p in root.rglob("*.py")
        if "backends/bag" not in p.as_posix() and "template_dirs" in p.read_text()
    ]
    assert hits == []


def test_untapped_bag3_digital_cells_are_labelled_in_the_picker(tmp_path: Path) -> None:
    """bag3_digital's `inv` (no taps) is labelled; the bundled one is described."""
    inv = tmp_path / "inv"
    inv.mkdir()
    (inv / "gen.yaml").write_text(
        "lay_class: bag3_digital.layout.stdcells.gates.InvCore\nparams: {seg: 2}\n"
    )
    info = bagmod._template_info(
        inv / "gen.yaml", load_specs(inv / "gen.yaml"), "inv", "p", "inv", "x"
    )
    assert "UNTAPPED" in info.description and "aicdo_bag_analog/inv_analog" in info.description
    spec = runenv.BUNDLED_SPECS / "inv_analog" / "gen.yaml"
    tapped = bagmod._template_info(
        spec, load_specs(spec), "inv_analog", "aicdo_bag_analog", "inv_analog", "x"
    )
    assert "UNTAPPED" not in tapped.description and "Analog inverter" in tapped.description
    assert tapped.default and tapped.aliases == ["inv_tapped"]
