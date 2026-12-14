"""The BAG template option reference (docs/backends/bag-templates.md) covers aicdo's own layers."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from aicdo.backends.bag import DEFAULT_BAG_HOME, runenv, scan_templates
from aicdo.backends.bag.template_docs import extract, param_docs, render_reference

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "backends" / "bag-templates.md"
LAYOUT = runenv.BUNDLED_SPECS.parent / "layout"
SPECS = sorted(runenv.BUNDLED_SPECS.glob("*/gen.yaml"))


def _info_keys(path: Path) -> set[str]:
    """Keys given in every `get_params_info` of a layout module."""
    keys: set[str] = set()
    for fn in ast.walk(ast.parse(path.read_text())):
        if isinstance(fn, ast.FunctionDef) and fn.name == "get_params_info":
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    keys.update(k.arg for k in node.keywords if k.arg)
                if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                    keys.add(str(node.slice.value))
    return keys


def test_doc_lists_every_param_of_the_layout_classes() -> None:
    text = DOC.read_text()
    for mod in sorted(LAYOUT.glob("*.py")):
        if mod.name in ("probe.py", "row_cell.py", "_util.py", "__init__.py"):
            continue  # not templates: a debug probe, the rows-mode internals, helpers
        for key in _info_keys(mod):
            assert f"`{key}`" in text or f"`params.{key}`" in text, f"{mod.name}: {key}"


def test_doc_has_a_section_per_template() -> None:
    text = DOC.read_text()
    for f in SPECS:
        assert f"### {f.parent.name}\n" in text


def test_reference_without_bag_sources_warns() -> None:
    warnings: list[str] = []
    text = render_reference([runenv.BUNDLED_SPECS], None, warnings)
    assert warnings
    assert "### ota_5t" in text and "`params.seg_in`" in text


def test_extraction_without_bag_home_keeps_own_layers() -> None:
    text = (runenv.BUNDLED_SPECS / "ota_5t" / "gen.yaml").read_text()
    ex = extract(yaml.safe_load(text), text, "x", None)
    assert ex.warnings
    paths = {o.path: o for o in ex.options}
    assert paths["params.seg_in"].default == 4
    assert paths["params.seg_in"].units == "fingers"
    assert paths["params.pinfo.lch"].default == 26
    assert paths["tap_side"].default == "both"


def test_param_docs_keys_and_cache(tmp_path: Path) -> None:
    f = runenv.BUNDLED_SPECS / "cs_amp" / "gen.yaml"
    docs = param_docs(f, None)
    assert {"draw_taps", "params.seg_n", "params.pinfo.row_specs[].width"} <= set(docs)
    assert docs["params.seg_n"]["description"]
    assert param_docs(f, None) is param_docs(f, None)
    assert param_docs(tmp_path / "missing.yaml", None) == {}


def test_scan_templates_fills_param_docs(tmp_path: Path) -> None:
    (tmp_path / "ws_ihp").mkdir()
    found = scan_templates(tmp_path, "ihp", [runenv.BUNDLED_SPECS])
    ota = next(t for t in found if t.label.endswith("ota_5t"))
    assert ota.param_docs["params.seg_in"].units == "fingers"


HAVE_BAG = Path(DEFAULT_BAG_HOME, "src", "xbase").is_dir()


@pytest.mark.skipif(not HAVE_BAG, reason="BAG sources absent")
def test_doc_matches_a_full_regeneration() -> None:
    fresh = render_reference([runenv.BUNDLED_SPECS], Path(DEFAULT_BAG_HOME))
    assert DOC.read_text() == fresh, "run scripts/bag/make_template_docs.py"
