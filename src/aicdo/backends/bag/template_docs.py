"""Option reference of the BAG templates, extracted by static parsing (`ast` and YAML).

A BAG template is the sum of four layers (see `docs/backends/bag-templates.md`):

1. the template file (`specs_gen/<name>/gen.yaml`) with the defaults and its header comments,
2. the wrapper class (`lay_class`, normally aicdo's `TapWrapper` over bag3_digital's
   `STDCellWrapper`),
3. the core layout class (`params.cls_name`): its `get_params_info` / `get_default_param_values`,
4. the `pinfo` keys xbase reads (`make_place_info`, `MOSRowSpecs`, tile options).

Nothing here imports BAG: layers 2 and 3 are read from the class source with `ast`. aicdo's own
layers need nothing else. The external sources (bag3_digital, xbase) are read from the BAG home
(`DEFAULT_BAG_HOME`, or the `bag_home` setting) and, when they are missing, the result carries a
warning and documents aicdo's layers only.

`param_docs(path, bag_home)` gives the per-option docs the template list returns
(`TemplateInfo.param_docs`); `render_reference(...)` writes `docs/backends/bag-templates.md`.
"""

# ruff: noqa: E501  (long prose strings of the generated reference)
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from aicdo.backends.bag import devices as devmode
from aicdo.backends.bag import runenv

#: Marks a parameter with no default (the class requires it).
REQUIRED = "<required>"
#: Parent of aicdo's generator packages: `aicdo_bag_analog.layout.x` lives below it.
GENERATORS_DIR = runenv.GENERATORS_DIR
_REPO_SRC = Path(__file__).resolve().parents[3]

#: The units of IHP SG13G2 on the BAG plugin, by option name (last path component).
_UNITS = {
    "lch": "5 nm (26 = 0.13 um)",
    "width": "5 nm per finger (80 = 0.40 um)",
    "sub_width": "5 nm per finger",
    "min_height": "5 nm",
    "top_layer": "layer index",
    "conn_layer": "layer index",
    "tr_widths": "tracks",
    "tr_spaces": "tracks",
    "sig": "tracks",
    "sup": "tracks",
}


def _units(path: str) -> str:
    key = path.rsplit(".", 1)[-1].removesuffix("[]")
    if path.startswith("params.pinfo.tr_"):
        return "tracks"
    if key in _UNITS:
        return _UNITS[key]
    if key == "seg" or key.startswith(("seg_", "stack")):
        return "fingers"
    if re.fullmatch(r"w(_\w+)?", key):
        return "5 nm per finger (0 = the row width)"
    return ""


@dataclass
class OptionDoc:
    """One option of a template: `path` is the dotted path inside the JSON the user edits."""

    path: str
    description: str = ""
    default: Any = None
    has_default: bool = False
    required: bool = False
    units: str = ""
    source: str = ""
    layer: int = 1  # 1 wrapper, 2 core class, 3 pinfo (xbase)

    def to_param_doc(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "default": REQUIRED if self.required else self.default,
            "units": self.units,
            "source": self.source,
            "required": self.required,
        }


@dataclass
class Extraction:
    options: list[OptionDoc] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- source lookup


def prose(text: str) -> str:
    """Docs prose style: no semicolons and no dashes (source comments use both)."""
    text = re.sub(r"\s*;\s*", ", ", text.strip())
    return text.replace("\u2014", "-").replace("\u2013", "-")


def _module_file(module: str, bag_home: Path | None, rel_to: Path | None = None, level: int = 0) -> Path | None:
    parts = module.split(".") if module else []
    if level and rel_to is not None:
        base = rel_to.parent
        for _ in range(level - 1):
            base = base.parent
        cand = [base.joinpath(*parts).with_suffix(".py"), base.joinpath(*parts, "__init__.py")]
    elif parts and parts[0] == runenv.BUNDLED_PACKAGE:
        cand = [
            GENERATORS_DIR.joinpath(*parts).with_suffix(".py"),
            GENERATORS_DIR.joinpath(*parts, "__init__.py"),
        ]
    elif bag_home is not None and parts:
        cand = []
        for src in sorted((bag_home / "src").glob("*/src")):
            cand += [src.joinpath(*parts).with_suffix(".py"), src.joinpath(*parts, "__init__.py")]
    else:
        cand = []
    return next((c for c in cand if c.is_file()), None)


def display_path(path: Path, bag_home: Path | None) -> str:
    """A short stable path for the docs: `aicdo_bag_analog/...` for the bundled generator
    package, `<pkg>/...` below a BAG package's `src` (`xbase/layout/...`)."""
    p = path.resolve()
    try:
        return p.relative_to(GENERATORS_DIR.resolve()).as_posix()
    except ValueError:
        pass
    if bag_home is not None:
        try:
            parts = p.relative_to(bag_home.resolve()).parts
        except ValueError:
            return p.as_posix()
        if len(parts) > 3 and parts[0] == "src" and parts[2] == "src":
            return "/".join(parts[3:])
        return "/".join(parts)
    return p.as_posix()


class _Source:
    """A parsed Python file: its classes and the names it imports."""

    def __init__(self, path: Path, bag_home: Path | None) -> None:
        self.path = path
        self.bag_home = bag_home
        self.tree = ast.parse(path.read_text(encoding="utf-8"))
        self.classes = {n.name: n for n in self.tree.body if isinstance(n, ast.ClassDef)}
        self.imports: dict[str, tuple[str, int]] = {}
        for n in self.tree.body:
            if isinstance(n, ast.ImportFrom):
                for a in n.names:
                    self.imports[a.asname or a.name] = (n.module or "", n.level)

    def find(self, name: str) -> tuple[_Source, ast.ClassDef] | None:
        if name in self.classes:
            return self, self.classes[name]
        if name in self.imports:
            module, level = self.imports[name]
            f = _module_file(module, self.bag_home, self.path, level)
            if f is not None:
                return _load(f, self.bag_home).find(name)
        return None


_SOURCES: dict[tuple[Path, Path | None], _Source] = {}


def _load(path: Path, bag_home: Path | None) -> _Source:
    key = (path, bag_home)
    if key not in _SOURCES:
        _SOURCES[key] = _Source(path, bag_home)
    return _SOURCES[key]


def _literal(node: ast.expr) -> Any:
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return "<" + ast.unparse(node) + ">"


def _eval_dict(
    node: ast.expr | None, env: dict[str, dict[str, Any]], src: _Source, cls: ast.ClassDef, kind: str
) -> dict[str, Any]:
    """Evaluate the `dict(...)` expression of a params method (calls to a base's method inlined)."""
    if node is None:
        return {}
    if isinstance(node, ast.Name):
        return dict(env.get(node.id, {}))
    if isinstance(node, ast.Dict):
        return {str(_literal(k)): _literal(v) for k, v in zip(node.keys, node.values, strict=True) if k is not None}
    if isinstance(node, ast.Call):
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id == "dict":
            out: dict[str, Any] = {}
            for a in node.args:
                out.update(_eval_dict(a, env, src, cls, kind))
            for kw in node.keywords:
                if kw.arg:
                    out[kw.arg] = _literal(kw.value)
                else:
                    out.update(_eval_dict(kw.value, env, src, cls, kind))
            return out
        if isinstance(fn, ast.Attribute) and fn.attr == kind:
            base = fn.value
            if isinstance(base, ast.Call) and isinstance(base.func, ast.Name) and base.func.id == "super":
                bases = [b.id for b in cls.bases if isinstance(b, ast.Name)]
                return _class_params(src, bases[0], kind) if bases else {}
            if isinstance(base, ast.Name):
                return _class_params(src, base.id, kind)
    return {}


def _class_params(src: _Source, name: str, kind: str) -> dict[str, Any]:
    """`get_params_info` (kind) or `get_default_param_values` of a class, inherited ones included."""
    hit = src.find(name)
    if hit is None:
        return {}
    where, cls = hit
    for item in cls.body:
        if isinstance(item, ast.FunctionDef) and item.name == kind:
            env: dict[str, dict[str, Any]] = {}
            for st in item.body:
                if isinstance(st, ast.Assign) and len(st.targets) == 1:
                    t = st.targets[0]
                    if isinstance(t, ast.Name):
                        env[t.id] = _eval_dict(st.value, env, where, cls, kind)
                    elif isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name):
                        env.setdefault(t.value.id, {})[str(_literal(t.slice))] = _literal(st.value)
                elif isinstance(st, ast.Return):
                    return _eval_dict(st.value, env, where, cls, kind)
            return {}
    out: dict[str, Any] = {}
    for b in cls.bases:
        if isinstance(b, ast.Name):
            out.update(_class_params(where, b.id, kind))
    return out


def class_options(
    cls_path: str, bag_home: Path | None, warnings: list[str]
) -> tuple[list[tuple[str, str, Any, bool]], str]:
    """(name, description, default, has_default) of a class's params and the file they came from."""
    module, _, name = cls_path.rpartition(".")
    f = _module_file(module, bag_home)
    if f is None:
        warnings.append(
            f"source of {cls_path} not found (BAG home {bag_home}): its options are not documented"
        )
        return [], ""
    src = _load(f, bag_home)
    info = _class_params(src, name, "get_params_info")
    defaults = _class_params(src, name, "get_default_param_values")
    if not info:
        warnings.append(f"{cls_path} has no readable get_params_info in {display_path(f, bag_home)}")
    rows = [(k, str(v), defaults.get(k), k in defaults) for k, v in info.items()]
    return rows, display_path(f, bag_home)


# --------------------------------------------------------------------------- xbase pinfo layer

_XBASE_DATA = "xbase/src/xbase/layout/mos/placement/data.py"
_XBASE_ROWS = "xbase/src/xbase/layout/mos/data.py"
_XBASE_BASE = "xbase/src/xbase/layout/mos/base.py"

#: (path, description, fallback default, source key) of the keys xbase reads. The defaults are
#: read from xbase's source when it is there (`_xbase_defaults`); these are the fallback.
_PINFO: list[tuple[str, str, Any, str]] = [
    ("params.pinfo.lch", "Channel (gate) length. IHP draws only 26 (0.13 um).", REQUIRED, "data"),
    ("params.pinfo.top_layer", "Highest routing layer the cell uses (layer 0 is Metal1, 3 is Metal4).", None, "data"),
    ("params.pinfo.conn_layer", "Transistor connection layer, from the tech when unset.", None, "data"),
    ("params.pinfo.half_space", "Allow half-track spaces between wires.", True, "data"),
    ("params.pinfo.arr_options", "Process specific options of the whole array.", None, "data"),
    ("params.pinfo.tr_widths", "Track width per wire type (`sig`, `sup`) and layer.", REQUIRED, "data"),
    ("params.pinfo.tr_spaces", "Track space between wire types, per layer (empty: the layer's minimum).", REQUIRED, "data"),
    ("params.pinfo.row_specs", "The transistor rows, bottom to top.", REQUIRED, "data"),
    ("params.pinfo.min_height", "Minimum tile height.", 0, "data"),
    ("params.pinfo.options", "Process specific tile options (see `same_col_sub`).", {}, "data"),
    ("params.pinfo.bot_mirror", "Satisfy the mirror placement constraint at the bottom edge.", True, "data"),
    ("params.pinfo.top_mirror", "Satisfy the mirror placement constraint at the top edge.", True, "data"),
    ("params.pinfo.priority", "Extension priority of the tile.", 0, "data"),
    ("params.pinfo.wire_specs", "Horizontal wires placed over the whole tile height, per layer.", {}, "data"),
    ("params.pinfo.options.same_col_sub", "NMOS and PMOS taps share one column. `same_col_taps` of the wrapper sets it for you.", False, "base"),
    ("params.pinfo.row_specs[].mos_type", "Row type: `nch`, `pch`, `ptap` or `ntap`.", REQUIRED, "rows"),
    ("params.pinfo.row_specs[].width", "Maximum device width in this row, per finger.", REQUIRED, "rows"),
    ("params.pinfo.row_specs[].threshold", "Threshold flavour (IHP: `standard`).", REQUIRED, "rows"),
    ("params.pinfo.row_specs[].bot_wires", "Wires below the row, bottom up (`sig`, `sup`, `sig<0:2>` is three `sig` wires). Gate wires.", REQUIRED, "rows"),
    ("params.pinfo.row_specs[].top_wires", "Wires above the row, bottom up. Drain and source wires.", REQUIRED, "rows"),
    ("params.pinfo.row_specs[].sub_width", "Width of the substrate (tap) row, 0 for the row width.", 0, "rows"),
    ("params.pinfo.row_specs[].flip", "Flip the row vertically (gate wires above, drain and source below).", False, "rows"),
    ("params.pinfo.row_specs[].options", "Process specific options of the row.", None, "rows"),
    ("params.pinfo.row_specs[].options.ignore_bot_vm_sp_le", "Ignore the line end space of the vertical wires below the row.", False, "rows"),
    ("params.pinfo.row_specs[].options.ignore_top_vm_sp_le", "Ignore the line end space of the vertical wires above the row.", False, "rows"),
]
_PINFO_SRC = {"data": _XBASE_DATA, "rows": _XBASE_ROWS, "base": _XBASE_BASE}


def _xbase_defaults(bag_home: Path | None) -> dict[str, Any]:
    """Defaults of the `specs.get('key', default)` / `val.get(...)` reads of xbase's placement data."""
    out: dict[str, Any] = {}
    if bag_home is None:
        return out
    for rel in (_XBASE_DATA, _XBASE_ROWS, _XBASE_BASE):
        f = bag_home / "src" / rel
        if not f.is_file():
            continue
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get"
                and len(n.args) == 2
                and isinstance(n.args[0], ast.Constant)
                and isinstance(n.args[0].value, str)
            ):
                out.setdefault(n.args[0].value, _literal(n.args[1]))
    return out


def pinfo_options(bag_home: Path | None, warnings: list[str]) -> list[OptionDoc]:
    have = bag_home is not None and (bag_home / "src" / _XBASE_DATA).is_file()
    if not have:
        warnings.append(
            f"xbase sources not found under {bag_home}: the pinfo defaults are aicdo's copy"
        )
    found = _xbase_defaults(bag_home)
    out = []
    for path, desc, default, srckey in _PINFO:
        key = path.rsplit(".", 1)[-1]
        d = default
        if have and key in found and default != REQUIRED:
            d = found[key]
        src = _PINFO_SRC[srckey].split("/src/", 1)[1]
        out.append(
            OptionDoc(
                path, desc, None if d == REQUIRED else d, d != REQUIRED and d is not None,
                d == REQUIRED, _units(path), src, 3,
            )
        )
    return out


# --------------------------------------------------------------------------- template layer


def _scalar(v: Any) -> bool:
    return not isinstance(v, (dict, list))


def flatten(node: Any, path: str, out: dict[str, Any]) -> None:
    """Leaves of the `params:` tree. A mapping of scalars, a list of scalars and the empty ones are
    leaves. The items of a list of mappings give `path[].key` (a list when the rows differ)."""
    if isinstance(node, dict) and node and not all(_scalar(v) for v in node.values()):
        for k, v in node.items():
            flatten(v, f"{path}.{k}" if path else str(k), out)
    elif isinstance(node, list) and node and all(isinstance(i, dict) for i in node):
        keys: list[str] = []
        for i in node:
            keys += [str(k) for k in i if str(k) not in keys]
        for k in keys:
            vals = [i[k] for i in node if k in i]
            out[f"{path}[].{k}"] = vals[0] if all(v == vals[0] for v in vals) else vals
    else:
        out[path] = node


_KEY = re.compile(r"^(\s*)(?:-\s+)?([A-Za-z_][\w]*):(.*)$")


def yaml_comments(text: str) -> dict[str, str]:
    """Inline `key: value  # comment` comments of the `params:` tree, by dotted path (`params.` kept)."""
    out: dict[str, str] = {}
    stack: list[tuple[int, str]] = []
    for line in text.splitlines():
        m = _KEY.match(line)
        if not m or line.lstrip().startswith("#"):
            continue
        indent, key, rest = len(m.group(1)), m.group(2), m.group(3)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, key))
        if "#" in rest and not line.lstrip().startswith("- "):
            comment = rest.split("#", 1)[1].strip()
            path = ".".join(k for _, k in stack)
            if path.startswith("params") and comment:
                out[path] = comment
    return out


def header_comment(text: str) -> str:
    """The leading comment block of a template file, as prose lines joined by spaces."""
    lines = []
    for line in text.splitlines():
        if line.startswith("#"):
            lines.append(line.lstrip("#").strip())
        elif line.strip() == "" and not lines:
            continue
        else:
            break
    return " ".join(lines)


def header_pins(header: str) -> str:
    m = re.search(r"Pins:\s*(.*?)(?:\.|$)(?=\s|$)", header)
    return m.group(1).strip() if m else ""


def extract(specs: dict[str, Any], yaml_text: str, yaml_src: str, bag_home: Path | None) -> Extraction:
    """All options of a template, in reading order: wrapper, core class, pinfo, then whatever the
    file sets beyond those."""
    ex = Extraction()
    by_path: dict[str, OptionDoc] = {}

    def put(o: OptionDoc) -> None:
        by_path[o.path] = o

    inner: dict[str, Any] = specs["params"] if isinstance(specs.get("params"), dict) else {}
    lay = str(specs.get("lay_class") or "")
    cls_name = str(inner.get("cls_name") or "")
    if lay:
        rows, src = class_options(lay, bag_home, ex.warnings)
        wrapper = bool(cls_name) or any(k == "cls_name" for k, *_ in rows)
        for k, desc, default, has in rows:
            path = k if wrapper else f"params.{k}"
            put(OptionDoc(path, desc, default, has, not has, _units(path), src, 1 if wrapper else 2))
        if wrapper and cls_name:
            rows, src = class_options(cls_name, bag_home, ex.warnings)
            for k, desc, default, has in rows:
                path = f"params.{k}"
                put(OptionDoc(path, desc, default, has, not has, _units(path), src, 2))
    for o in pinfo_options(bag_home, ex.warnings):
        by_path.setdefault(o.path, o)
    leaves: dict[str, Any] = {}
    flatten(inner, "", leaves)
    notes = yaml_comments(yaml_text)
    for path, value in leaves.items():
        opt = by_path.get(path)
        if opt is None:
            layer = 3 if path.startswith("params.pinfo") else 2 if path.startswith("params.") else 1
            opt = by_path[path] = OptionDoc(path, layer=layer)
        opt.default, opt.has_default, opt.required = value, True, False
        comment = notes.get("params." + path) or notes.get(f"params.{path}".replace("[]", ""))
        if comment:
            opt.description = (opt.description + " " if opt.description else "") + comment.rstrip(".") + "."
        if not opt.units:
            opt.units = _units(path)
        opt.source = ", ".join(s for s in (opt.source, yaml_src) if s)
    for path, o in by_path.items():  # no text of its own: the nearest ancestor's
        if not o.description:
            parts = path.replace("[]", "").split(".")
            while len(parts) > 1 and not o.description:
                parts.pop()
                anc = by_path.get(".".join(parts))
                if anc:
                    o.description = anc.description
    for path, o in by_path.items():  # a parent of other options is not set as a whole
        if any(q.startswith((path + ".", path + "[]")) for q in by_path):
            o.required = False
    ex.options = sorted(by_path.values(), key=lambda o: o.layer)  # stable: reading order kept
    for o in ex.options:
        o.description = prose(o.description)
    return ex


_CACHE: dict[tuple[str, float, str], dict[str, dict[str, Any]]] = {}


def param_docs(path: Path, bag_home: Path | None) -> dict[str, dict[str, Any]]:
    """Per-option docs of a template file, keyed by dotted path (`TemplateInfo.param_docs`),
    cached by file mtime."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    key = (str(path), mtime, str(bag_home))
    if key not in _CACHE:
        try:
            text = path.read_text(encoding="utf-8")
            specs = yaml.safe_load(text)
            ex = extract(specs, text, display_path(path, bag_home), bag_home) if isinstance(specs, dict) else None
        except (OSError, yaml.YAMLError, SyntaxError):
            ex = None
        _CACHE[key] = {o.path: o.to_param_doc() for o in ex.options} if ex else {}
    return _CACHE[key]


# --------------------------------------------------------------------------- markdown


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _val(o: OptionDoc) -> str:
    if o.required:
        return "required"
    if not o.has_default:
        return "-"
    return "`" + _cell(json.dumps(o.default, default=str)) + "`"


def option_table(options: list[OptionDoc]) -> list[str]:
    lines = ["| Option | Default | Units | Description | Source |", "|---|---|---|---|---|"]
    for o in options:
        src = ", ".join(f"`{s.strip()}`" for s in o.source.split(",") if s.strip())
        lines.append(
            f"| `{o.path}` | {_val(o)} | {_cell(o.units) or '-'} | {_cell(o.description) or '-'} | {_cell(src) or '-'} |"
        )
    return lines


def _example(specs: dict[str, Any], options: list[OptionDoc]) -> str:
    """A JSON `params` override: the first two sizing options of the template, set to double."""
    pick: dict[str, Any] = {}
    for o in options:
        k = o.path
        if k.startswith("params.") and k.count(".") == 1 and isinstance(o.default, int) and not isinstance(o.default, bool) and o.default > 0:
            pick[k.split(".", 1)[1]] = o.default * 2
        if len(pick) == 2:
            break
    body: dict[str, Any] = {"tap_side": "left"} if any(o.path == "tap_side" for o in options) else {}
    if pick:
        body["params"] = pick
    return json.dumps(body, indent=2)


def _fm(v: Any) -> str:
    return json.dumps(v, default=str)


def _backend_options() -> list[str]:
    t = ["| Option | Used by | Default | Description |", "|---|---|---|---|"]
    rows = [
        ("template", "template, devices", "-", "The template name (a spec name, a class name or the path of a specs file). Netlist stage and Cell creation fill it from the picker."),
        ("specs_file", "template, rows", "-", "Path of a template file (a specs `.yaml`). It wins over `template`. Rows mode needs it for the row partition. Cell creation fills it from the template the Netlist stage used."),
        ("params", "template, rows", "`{}`", "A JSON object (as text), deep-merged over the `params:` tree of the template file (see \"How options are merged\")."),
        ("pdk", "all", "the design's process", "The PDK, which selects the BAG tech plugin (`sky130A` or `ihp-sg13g2`). The `bag_tech` setting overrides it."),
        ("mode", "Cell creation", "`template`", "`devices` draws one cell per distinct device, `rows` one cell per row of the template, unset draws the template."),
        ("impl_lib", "template", "`AICDO_<CELL>`", "The BAG library name the cell is generated in."),
        ("netlist_origin", "set by AICDO", "-", "`template` or `template-edited`: where the design netlist came from. The planner sets it, do not set it by hand."),
        ("snap_l", "devices, rows", "`false`", f"Draw a device whose gate length is not {devmode.DRAWN_LCH * devmode.RES_NM / 1000:g} um at that length and warn. Off, such a device is refused."),
        ("taps", "devices, rows", f"`{devmode.DEFAULT_TAPS}`", "Bulk tap columns per cell: " + ", ".join(f"`{m}`" for m in devmode.TAPS_MODES) + f". `one` gives a device whose fingers span more than {devmode.ONE_TAP_MAX_SPAN_NM} nm taps on both sides."),
    ]
    for r in rows:
        t.append("| " + " | ".join(f"`{c}`" if i == 0 else _cell(c) for i, c in enumerate(r)) + " |")
    return t


def render_reference(
    template_dirs: list[Path], bag_home: Path | None, warnings: list[str] | None = None
) -> str:
    """The whole `docs/backends/bag-templates.md`."""
    warns: list[str] = [] if warnings is None else warnings
    ext = bag_home is not None and (bag_home / "src" / "bag3_digital").is_dir()
    if not ext:
        warns.append(
            f"BAG home {bag_home} has no bag3_digital / xbase sources: only aicdo's own layers are documented"
        )
    L: list[str] = [
        "# BAG template options",
        "",
        "<!-- Generated by scripts/bag/make_template_docs.py, do not edit by hand. -->",
        "",
        "Every option of the BAG templates that AICDO bundles (`aicdo_bag_analog`). The templates are AICDO's",
        "own, not BAG's: BAG ships its logic cells under `specs_gen` too, but these are separate files in",
        "`src/aicdo/backends/bag/generators/aicdo_bag_analog/specs_gen/<template>/gen.yaml`. The web template",
        "picker shows the same option docs next to the parameter editor.",
        "",
        "An option comes from one of four layers, listed per template below:",
        "",
        "1. **Template file**: the `params:` tree of `gen.yaml` holds the defaults (and the header comment says what the cell draws).",
        "2. **Wrapper**: `layout/tapped.py` (`TapWrapper`, `TapCell`) over bag3_digital's `STDCellWrapper`: taps.",
        "3. **Core class**: `params.cls_name`, its `get_params_info` and `get_default_param_values` (sizes such as `seg_in`).",
        "4. **pinfo**: the keys xbase reads to build the transistor rows (`lch`, `row_specs`, `tr_widths`, ...).",
        "",
        "## How options are merged",
        "",
        "The `params` option of Cell creation and From template is a JSON object. It is deep-merged over the",
        "`params:` tree of the template file (`build_specs` and `deep_merge` in `backends/bag/__init__.py`):",
        "a key you give replaces the file's value, a key you leave out keeps it, and objects merge key by key.",
        "Lists are replaced as a whole, so to change one row of `row_specs` give the full list. Object keys that",
        "are numbers in the file (`tr_widths.sig` is `{1: 1, 2: 1, 3: 1}`) can be given as JSON strings (`\"1\"`).",
        "",
        "Option paths in this reference are dotted paths inside that JSON object. `draw_taps` is a top level",
        "key. `params.seg_in` is `{\"params\": {\"seg_in\": 8}}`. `params.pinfo.row_specs[].width` is the `width` of",
        "each entry of the `row_specs` list.",
        "",
        "From the GUI: pick the template in the Netlist stage (From template), edit the JSON in",
        "\"Template parameters\" (the textarea is prefilled with the template's own parameters) or use the",
        "Options panel, and run. From the CLI:",
        "",
        "```",
        "aicdo stage run ota netlist -a from_template -b bag -p template=ota_5t -p 'params={\"params\": {\"seg_in\": 8}}'",
        "```",
        "",
    ]
    L += ["## Backend options", "", "Request options of the BAG backend (`options.*` of Cell creation, `-p options={...}` on the CLI).", ""]
    L += _backend_options() + [""]

    # shared sections
    shared_w = Extraction()
    wrap_rows, wsrc = class_options("aicdo_bag_analog.layout.tapped.TapWrapper", bag_home, shared_w.warnings)
    warns += shared_w.warnings
    L += [
        "## Wrapper options",
        "",
        "Every bundled template uses `aicdo_bag_analog.layout.tapped.TapWrapper` as `lay_class`. It draws",
        "substrate and well taps beside the core and joins them with metal to the core's supply rails, which",
        "bag3_digital's own `STDCellWrapper` does not (it only labels them, so a strict LVS sees the bulks",
        "floating). The options sit at the top of the `params` JSON.",
        "",
        "| Option | Default | Description |",
        "|---|---|---|",
    ]
    for k, desc, default, has in wrap_rows:
        L.append(f"| `{k}` | {'`' + _cell(_fm(default)) + '`' if has else 'required'} | {_cell(prose(desc))} |")
    L += [
        "",
        f"Source: `{wsrc}`, which extends `STDCellWrapper` of bag3_digital",
        "(`$BAG_HOME/src/bag3_digital/src/bag3_digital/layout/stdcells/util.py`). `same_col_taps` sets xbase's",
        "tile option `same_col_sub` in the core's `pinfo` unless you set that explicitly.",
        "",
        "## pinfo, row_specs and tile options",
        "",
        "`params.pinfo` is read by xbase (`MOSBasePlaceInfo.make_place_info`) to build the transistor rows.",
        "A template's core class draws into the rows in order (row 0 is the first `row_specs` entry).",
        "",
    ]
    pinfo_warn: list[str] = []
    L += option_table(pinfo_options(bag_home, pinfo_warn)) + [""]
    warns += pinfo_warn[:0]
    L += [
        "## Units",
        "",
        "The IHP SG13G2 BAG plugin (`ws_ihp/tech/tech_config.yaml`, header: \"Lengths in 5 nm resolution units\")",
        f"counts every length in units of {devmode.RES_NM} nm. So:",
        "",
        f"- `lch: {devmode.DRAWN_LCH}` is {devmode.DRAWN_LCH * devmode.RES_NM} nm = 0.13 um, the only gate length the plugin draws.",
        f"- `width: 80` is 80 * {devmode.RES_NM} = 400 nm = 0.40 um **per finger**. The width of a device is `seg` (fingers) times that:",
        "  `seg_in: 4` on an 80 row is 1.6 um. A PMOS row with `width: 120` is 0.60 um per finger.",
        "- `w_*` options of the core classes (`w_in`, `w_n`, ...) are in the same unit, per finger. `0` means the row's `width`.",
        f"- A finger column is one contacted poly pitch, {devmode.FINGER_PITCH_NM} nm. `min_height` is in 5 nm units too.",
        "- `tr_widths` and `tr_spaces` count routing tracks of the layer, not length (the routing grid is",
        "  `routing_grid` in the same tech config, Metal1 pitch 0.51 um, Metal2 0.42 um, Metal3 0.51 um, Metal4 0.84 um).",
        "- `top_layer` and `conn_layer` are layer indices: 0 is Metal1, 1 Metal2, 2 Metal3, 3 Metal4.",
        "",
        "The sky130 plugin (`ws`) has its own resolution: check its `tech_config.yaml`. The bundled templates are IHP only.",
        "",
        "## Devices mode and rows mode",
        "",
        "Cell creation with `options.mode` = `devices` or `rows` does not draw the template as one cell. Devices mode",
        "reads the design netlist and draws one single-transistor cell per distinct device (`backends/bag/devices.py`).",
        "Rows mode draws one cell per `rows` entry of the template (`backends/bag/rows.py`). Their options are",
        "`snap_l` and `taps` (backend options above). Both build their cells with",
        "`aicdo_bag_analog.layout.mos_device.MOSDeviceWrapper` (`MOSDeviceWrapper` over `TapWrapper`):",
        "",
    ]
    mw_rows, msrc = class_options("aicdo_bag_analog.layout.mos_device.MOSDeviceWrapper", bag_home, warns)
    L += ["| Option | Default | Description |", "|---|---|---|"]
    for k, desc, default, has in mw_rows:
        L.append(f"| `{k}` | {'`' + _cell(_fm(default)) + '`' if has else 'required'} | {_cell(prose(desc))} |")
    L += [
        "",
        f"Source: `{msrc}`. The device cell classes `NMOSDeviceCore` and `PMOSDeviceCore` take",
        "`pinfo`, `seg`, `w` (fingers and width per finger, `w: 0` for the row width) and `tie_source`",
        "(default `false`; true for a device whose source and bulk share a net: the source is the `sup`",
        "rail, pin `S`, the taps join, and the cell has no `B` pin). `taps` is `both`",
        "(two tap columns joined by a Metal2 bulk wire), `one` (one tap column, local bulk pin) or `none`",
        "(no tap, the bulk comes from neighbouring cells).",
        "",
        "The `rows` section of a template names the devices of each row, left to right as the layout class places",
        "them, one entry per `row_specs` row in order:",
        "",
        "```yaml",
        "rows:",
        "  - {name: nrow, devices: [XT, XINP, XINN]}",
        "  - {name: prow, devices: [XLD, XLO]}",
        "```",
        "",
        "BAG itself ignores `rows`. A template without it is refused in rows mode.",
        "",
        "## Templates",
        "",
    ]
    files: list[Path] = []
    for d in template_dirs:
        files += sorted(d.glob("**/*.y*ml"))
    for f in files:
        text = f.read_text(encoding="utf-8")
        specs = yaml.safe_load(text)
        if not isinstance(specs, dict) or not (specs.get("lay_class") or specs.get("sch_class")):
            continue
        name = f.parent.name if f.stem == "gen" else f.stem
        ex = extract(specs, text, display_path(f, bag_home), bag_home)
        warns += [w for w in ex.warnings if w not in warns]
        head = header_comment(text)
        L += [f"### {name}", ""]
        if specs.get("description"):
            L += [prose(str(specs["description"])) + ".", ""]
        L += [prose(head).rstrip(".") + ".", ""] if head else []
        meta = [f"- File: `{display_path(f, bag_home)}`", f"- Layout class: `{specs.get('lay_class', '')}`"]
        if (specs.get("params") or {}).get("cls_name"):
            meta.append(f"- Core class: `{specs['params']['cls_name']}`")
        pins = header_pins(head)
        if pins:
            meta.append(f"- Pins: {pins}")
        if specs.get("default"):
            meta.append("- Default template of the pickers")
        if specs.get("aliases"):
            meta.append("- Aliases: " + ", ".join(f"`{a}`" for a in specs["aliases"]))
        L += meta + ["", "Options:", ""] + option_table(ex.options) + [""]
        L += [
            "Override from the GUI (Template parameters) or the CLI (`-p 'params=...'`), a JSON object merged over the defaults:",
            "",
            "```json",
            _example(specs, ex.options),
            "```",
            "",
        ]
        rows = specs.get("rows")
        if isinstance(rows, list):
            L += ["Rows (rows mode), one per `row_specs` entry:", ""]
            for r in rows:
                L.append(f"- `{r.get('name')}`: " + ", ".join(f"`{x}`" for x in r.get("devices", [])))
            L.append("")
    L += [
        "## Sources",
        "",
        "Source paths in the tables are short: `aicdo_bag_analog/...` is below",
        "`src/aicdo/backends/bag/generators/`, and `xbase/...` or `bag3_digital/...` is below that package's",
        "`src` directory in `$BAG_HOME/src/<package>/src/` (BAG home: `[backends.bag] bag_home`, default `~/Workspace/tools/bag`).",
        "",
    ]
    srcs = [
        "src/aicdo/backends/bag/generators/aicdo_bag_analog/specs_gen/*/gen.yaml",
        "src/aicdo/backends/bag/generators/aicdo_bag_analog/layout/*.py",
        "$BAG_HOME/src/bag3_digital/src/bag3_digital/layout/stdcells/util.py",
        "$BAG_HOME/src/bag3_digital/src/bag3_digital/layout/stdcells/gates.py",
        f"$BAG_HOME/src/{_XBASE_DATA}",
        f"$BAG_HOME/src/{_XBASE_ROWS}",
        "$BAG_HOME/ws_ihp/tech/tech_config.yaml",
    ]
    L += [f"- `{s}`" for s in srcs] + ["", "Regenerate with `scripts/bag/make_template_docs.py`.", ""]
    return "\n".join(L)
