"""User generator templates of BAG: listing with source/readonly, copy, save, delete, safety."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from aicdo.backends.bag import BagBackend, load_specs, runenv
from aicdo.backends.base import BackendContext
from aicdo.ops.catalogue import ListTemplatesRequest, ListTemplatesResult, TemplateInfo
from aicdo.templates import (
    TemplateError,
    TemplateExists,
    TemplateReadOnly,
    TemplatesUnsupported,
    UnknownTemplate,
)
from aicdo.templates.user import user_template_dir
from tests.unit.test_bag_template_dirs import make_home

IHP = "ihp-sg13g2"
INV = "aicdo_bag_analog/inv_analog"


def ctx_for(tmp_path: Path, **settings: object) -> BackendContext:
    return BackendContext(
        project_root=tmp_path / "proj",
        run_dir=tmp_path / "run",
        pdk=IHP,
        settings={
            "bag_home": str(make_home(tmp_path)),
            "bag_tech": "ihp",
            "user_template_dir": str(tmp_path / "proj" / ".aicdo" / "templates" / "bag"),
            **settings,
        },
    )


def listed(be: BagBackend, ctx: BackendContext) -> dict[str, TemplateInfo]:
    return {f"{t.package}/{t.label}": t for t in be.scan(ctx, "ihp")}


def user_dir_of(ctx: BackendContext) -> Path:
    return Path(str(ctx.settings["user_template_dir"]))


def test_listing_marks_source_and_readonly(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    got = listed(be, ctx)
    assert got[INV].source == "bundled" and got[INV].readonly
    assert got["pkg/inv"].source == "bundled" and got["pkg/inv"].readonly  # BAG workspace
    be.save_template(ctx, got[INV].name, "inv_left", {"tap_side": "left"})
    got = listed(be, ctx)
    assert got["user/inv_left"].source == "user" and not got["user/inv_left"].readonly


async def test_list_result_names_the_user_directory(tmp_path: Path) -> None:
    ctx = ctx_for(tmp_path)
    res = await BagBackend().handle("generator.list_templates", ListTemplatesRequest(pdk=IHP), ctx)
    assert isinstance(res, ListTemplatesResult)
    assert res.user_template_dir == ctx.settings["user_template_dir"]


def test_copy_with_edited_defaults(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    new = be.save_template(ctx, src.name, "inv_left", {"tap_side": "left"})
    assert (new.source, new.readonly, new.label, new.package) == ("user", False, "inv_left", "user")
    assert new.params and new.params["tap_side"] == "left" and new.params["draw_taps"] is True
    spec = load_specs(Path(new.path))
    assert Path(new.path) == user_dir_of(ctx) / "inv_left" / "gen.yaml"
    assert spec["lay_class"] == "aicdo_bag_analog.layout.tapped.TapWrapper"
    assert spec["copied_from"] == INV and spec["aicdo_tech"] == "ihp"
    assert "default" not in spec and "aliases" not in spec and "rows" in spec
    # the bundled original is untouched
    original = listed(be, ctx)[INV].params
    assert original is not None and original["tap_side"] == "both"
    assert new.param_docs  # the option docs follow the layout class


def test_plain_copy_is_unchanged(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    new = be.save_template(ctx, src.name, "inv_copy", None)
    assert new.params == src.params


def test_copy_brings_sibling_files(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    d = tmp_path / "extra" / "amp"
    d.mkdir(parents=True)
    (d / "gen.yaml").write_text("lay_class: mine.Amp\nparams: {a: 1}\n")
    (d / "data.txt").write_text("sibling")
    ctx.settings["template_dirs"] = [str(tmp_path / "extra")]
    src = listed(be, ctx)["extra/amp"]
    assert src.source == "user"
    new = be.save_template(ctx, src.name, "amp2", {"a": 2})
    assert (Path(new.path).parent / "data.txt").read_text() == "sibling"
    assert (d / "gen.yaml").read_text().count("a: 1") == 1  # original untouched


def test_save_overwrites_user_template_only(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    new = be.save_template(ctx, src.name, "inv_left", {"tap_side": "left"})
    saved = be.save_template(ctx, new.name, None, {"tap_side": "right"})
    assert saved.name == new.name and saved.params and saved.params["tap_side"] == "right"
    with pytest.raises(TemplateReadOnly):
        be.save_template(ctx, src.name, None, {"tap_side": "right"})
    original = listed(be, ctx)[INV].params
    assert original is not None and original["tap_side"] == "both"


def test_json_string_keys_merge_into_integer_keys(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    edit = {"params": {"pinfo": {"tr_widths": {"sig": {"1": 2}}}}}
    new = be.save_template(ctx, src.name, "inv_w", edit)
    sig = load_specs(Path(new.path))["params"]["params"]["pinfo"]["tr_widths"]["sig"]
    assert sig[1] == 2 and set(sig) == {1, 2, 3}


@pytest.mark.parametrize(
    "bad", ["", "../evil", "a/b", ".hidden", "x.yaml", "1abc", "a b", "a" * 65, "..", "/abs"]
)
def test_bad_names_are_refused(tmp_path: Path, bad: str) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    with pytest.raises(TemplateError, match="invalid template name"):
        be.save_template(ctx, src.name, bad, None)
    assert not user_dir_of(ctx).exists()


def test_name_clashes_are_explicit(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    with pytest.raises(TemplateExists, match="bundled"):
        be.save_template(ctx, src.name, "inv_analog", None)  # a bundled name
    with pytest.raises(TemplateExists, match="inv_analog"):
        be.save_template(ctx, src.name, "inv_tapped", None)  # a bundled alias
    with pytest.raises(TemplateExists):
        be.save_template(ctx, src.name, "inv", None)  # a workspace template
    be.save_template(ctx, src.name, "mine", None)
    with pytest.raises(TemplateExists, match="user"):
        be.save_template(ctx, src.name, "mine", None)


def test_a_dropped_in_clash_is_listed_not_shadowed(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    d = user_dir_of(ctx) / "inv_analog"
    d.mkdir(parents=True)
    (d / "gen.yaml").write_text("lay_class: mine.Inv\nparams: {}\n")
    got = be.scan(ctx, "ihp")
    assert sum(t.label == "inv_analog" for t in got) == 2
    assert len({t.name for t in got}) == len(got)  # distinct ids, nothing shadowed
    with pytest.raises(Exception, match="ambiguous"):
        be.resolve_ref(ctx, "ihp", "inv_analog")
    assert be.resolve_ref(ctx, "ihp", "user/inv_analog") == str(d / "gen.yaml")


async def test_list_warns_about_clashing_names(tmp_path: Path) -> None:
    ctx = ctx_for(tmp_path)
    d = user_dir_of(ctx) / "inv_analog"
    d.mkdir(parents=True)
    (d / "gen.yaml").write_text("lay_class: mine.Inv\nparams: {}\n")
    res = await BagBackend().handle("generator.list_templates", ListTemplatesRequest(pdk=IHP), ctx)
    assert isinstance(res, ListTemplatesResult) and "share the name" in res.messages[0]


def test_delete_user_only(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    new = be.save_template(ctx, src.name, "gone", None)
    be.delete_template(ctx, new.name)
    assert not Path(new.path).parent.exists() and "user/gone" not in listed(be, ctx)
    with pytest.raises(TemplateReadOnly):
        be.delete_template(ctx, src.name)
    assert Path(src.path).is_file()
    with pytest.raises(UnknownTemplate):
        be.delete_template(ctx, str(tmp_path / "nothing.yaml"))


def test_a_file_outside_the_user_dirs_is_never_touched(tmp_path: Path) -> None:
    """A user template whose file is a symlink out of the user dir is read-only."""
    be, ctx = BagBackend(), ctx_for(tmp_path)
    outside = tmp_path / "outside.yaml"
    outside.write_text("lay_class: x.Y\nparams: {a: 1}\n")
    (user_dir_of(ctx) / "link").mkdir(parents=True)
    (user_dir_of(ctx) / "link" / "gen.yaml").symlink_to(outside)
    t = listed(be, ctx)["user/link"]
    with pytest.raises(TemplateReadOnly):
        be.save_template(ctx, t.name, None, {"a": 2})
    with pytest.raises(TemplateReadOnly):
        be.delete_template(ctx, t.name)
    assert outside.read_text() == "lay_class: x.Y\nparams: {a: 1}\n"


def test_unknown_source(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    with pytest.raises(UnknownTemplate):
        be.save_template(ctx, "/etc/passwd", "x", None)
    with pytest.raises(UnknownTemplate):
        be.save_template(ctx, INV, "x", None)  # a label, not a listed id


def test_no_user_dir_means_no_user_templates(tmp_path: Path) -> None:
    ctx = ctx_for(tmp_path)
    del ctx.settings["user_template_dir"]
    be = BagBackend()
    with pytest.raises(TemplatesUnsupported):
        be.save_template(ctx, "x", "y", None)
    with pytest.raises(TemplatesUnsupported):
        be.delete_template(ctx, "x")


def test_user_template_for_another_tech_is_hidden(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    src = listed(be, ctx)[INV]
    be.save_template(ctx, src.name, "ihp_only", None)
    assert not any(t.label == "ihp_only" for t in be.scan(ctx, "sky130"))
    assert any(t.label == "ihp_only" for t in be.scan(ctx, "ihp"))


def test_saved_spec_is_a_plain_yaml_mapping(tmp_path: Path) -> None:
    be, ctx = BagBackend(), ctx_for(tmp_path)
    new = be.save_template(ctx, listed(be, ctx)[INV].name, "y1", {"tap_side": "left"})
    assert isinstance(yaml.safe_load(Path(new.path).read_text()), dict)
    assert not list(Path(new.path).parent.glob("*.tmp"))


def test_user_dir_resolution(tmp_path: Path) -> None:
    root = tmp_path / "p"
    assert user_template_dir(root, "bag", {}, {}) == (root / ".aicdo/templates/bag").resolve()
    assert user_template_dir(root, "bag", {}, {"dir": "shared"}) == (root / "shared/bag").resolve()
    assert user_template_dir(root, "bag", {"user_template_dir": "mine"}, {"dir": "x"}) == (
        root / "mine"
    ).resolve()
    assert user_template_dir(root, "bag", {}, {"dir": str(tmp_path / "abs")}) == (
        tmp_path / "abs" / "bag"
    ).resolve()


def test_reference_generator_documents_the_bundled_templates_only() -> None:
    """docs/backends/bag-templates.md is built from the fixed bundled directory alone."""
    from aicdo.backends.bag.template_docs import render_reference

    text = render_reference([runenv.BUNDLED_SPECS], None, [])
    assert "copied_from" not in text and "aicdo_tech" not in text
