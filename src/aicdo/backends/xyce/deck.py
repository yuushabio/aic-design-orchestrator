"""Xyce decks for a `sim.run` request (pure functions, golden-testable).

Xyce allows one analysis type per run, so each analysis gets its own deck
(`<i>_<type>.cir`) and CSV (`<i>_<type>.csv`); the backend runs them one after another.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from aicdo.ops.catalogue import (
    AcAnalysis,
    Analysis,
    DcAnalysis,
    SimMeasure,
    SimRequest,
    SimSource,
    TranAnalysis,
)
from aicdo.sim.deck import (
    dut_card,
    element_card,
    fmt_num,
    measure_card,
    normalize_save,
    quote_path,
    source_card,
)
from aicdo.sim.measure import depends_on_variants
from aicdo.sim.variants import plan_variants, run_stem

MEASURE_SUFFIX = {"tran": "mt0", "ac": "ma0", "dc": "ms0"}
_AC_DERIVED = re.compile(r"^(?:vdb|vm|vp|vr|vi|idb|im|ip|ir|ii)\((.*)\)$", re.IGNORECASE)


@dataclass(frozen=True)
class AnalysisRun:
    index: int
    kind: str  # op | dc | ac | tran
    deck: str  # deck file name inside the run dir
    csv: str  # `.print` output file name
    sweep: str | None = None  # name of the sweep column for dc
    variant: str = ""  # name of the `SimVariant` the run belongs to ("" for the base run)
    measures: tuple[str, ...] = ()  # the measures the run's `.measure` cards compute


@dataclass
class XyceDeck:
    texts: dict[str, str]  # deck file name -> text
    runs: list[AnalysisRun]


def _dc_source(a: DcAnalysis, source_names: set[str]) -> str:
    return f"V{a.source}" if a.source in source_names else a.source


def analysis_command(a: Analysis, source_names: set[str]) -> str:
    if isinstance(a, DcAnalysis):
        src = _dc_source(a, source_names)
        return f"dc {src} {fmt_num(a.start)} {fmt_num(a.stop)} {fmt_num(a.step)}"
    if isinstance(a, AcAnalysis):
        return f"ac {a.sweep} {fmt_num(a.points)} {fmt_num(a.fstart)} {fmt_num(a.fstop)}"
    if isinstance(a, TranAnalysis):
        cmd = f"tran {fmt_num(a.tstep)} {fmt_num(a.tstop)}"
        if a.tstart not in (0, 0.0, "0"):
            cmd += f" {fmt_num(a.tstart)}"
        return cmd + (" uic" if a.uic else "")
    return "op"


def print_vars(request: SimRequest) -> list[str]:
    """Variables of a `.print`. AC magnitude/phase requests become the complex `v(x)` (the
    CSV then has Re/Im columns, from which dB and phase are derived)."""
    if not request.save:
        return ["v(*)"] + [f"i(V{s.name})" for s in request.sources if s.kind == "v"]
    out: list[str] = []
    for s in request.save:
        name = normalize_save(s)
        m = _AC_DERIVED.match(name)
        if m:
            name = f"{name[0]}({m.group(1)})"
        if name.lower() not in (o.lower() for o in out):
            out.append(name)
    return out


def option_card(key: str, value: object) -> str:
    """`.options <pkg> <name>=<value>`; a dotted key `timeint.reltol` names the package,
    a plain key goes to `device`."""
    pkg, _, name = key.rpartition(".")
    pkg = pkg or "device"
    return f".options {pkg} {name}" + ("" if value is True else f"={value}")


def build_deck(
    request: SimRequest,
    netlist_path: str,
    ports: list[str] | None,
    libs: list[tuple[str, str | None]] | None = None,
    includes: list[str] | None = None,
    title: str = "aicdo sim.run",
) -> XyceDeck:
    """One deck per analysis run: the base analyses, then those of each variant (its sources
    carry the overridden values). `ports` is the ports of `request.top` when it is a
    subcircuit."""

    def head_for(sources: list[SimSource]) -> list[str]:
        head: list[str] = [f"* {title}"]
        for path, section in libs or []:
            head.append(f".lib {quote_path(path)} {section}" if section else f".include {path}")
        head += [f".include {quote_path(p)}" for p in includes or []]
        head.append(f".include {quote_path(netlist_path)}")
        if request.top and ports is not None:
            head.append(dut_card(request.top, ports))
        head += [source_card(s) for s in sources]
        head += [element_card(e) for e in request.elements]
        for k, v in request.options.items():
            if v is not False:
                head.append(option_card(k, v))
        if request.temperature is not None:
            head.append(f".options device temp={fmt_num(request.temperature)}")
        return head

    sweeps = [a.type for a in request.analyses if a.type != "op"]
    plans, _restore = plan_variants(request)
    # a PARAM measure over several runs is computed by the backend from the runs' values
    cross = depends_on_variants(request.measures)
    base_measures = [m for m in request.measures if not m.variant and m.name not in cross]
    if base_measures:
        if not sweeps:
            raise ValueError("measures need a dc, ac or tran analysis")
        kinds = {a.type for a in request.analyses}
        for m in base_measures:
            kind = m.analysis or sweeps[0]
            if kind not in kinds:
                raise ValueError(f"measure {m.name!r}: no {kind} analysis in the request")
            if kind not in MEASURE_SUFFIX:
                raise ValueError(f"measure {m.name!r}: Xyce cannot measure a {kind} analysis")
    for plan in plans:
        v_sweeps = [a.type for a in plan.variant.analyses if a.type != "op"]
        for m in request.measures:
            if m.variant == plan.variant.name and (m.analysis or v_sweeps[0]) not in MEASURE_SUFFIX:
                raise ValueError(f"measure {m.name!r}: Xyce cannot measure that analysis")

    names = {s.name for s in request.sources if s.kind == "v"}
    texts: dict[str, str] = {}
    runs: list[AnalysisRun] = []
    # (variant, index within it, analysis, sources, measures that read the run)
    steps: list[tuple[str, int, Analysis, list[SimSource], list[SimMeasure]]] = [
        (
            "",
            i,
            a,
            request.sources,
            [m for m in base_measures if (m.analysis or sweeps[0]) == a.type],
        )
        for i, a in enumerate(request.analyses)
    ]
    for plan in plans:
        srcs = [
            s.model_copy(
                update={
                    f: plan.effective[(s.name.lower(), f)]
                    for f in ("dc", "ac")
                    if (s.name.lower(), f) in plan.effective
                }
            )
            for s in request.sources
        ]
        v_sweeps = [a.type for a in plan.variant.analyses if a.type != "op"]
        for i, a in enumerate(plan.variant.analyses):
            ms = [
                m
                for m in request.measures
                if m.variant == plan.variant.name and (m.analysis or v_sweeps[0]) == a.type
            ]
            steps.append((plan.variant.name, i, a, srcs, ms))
    for variant, i, a, srcs, ms in steps:
        stem = run_stem(variant, i, a.type)
        run = AnalysisRun(
            index=i,
            kind=a.type,
            deck=f"{stem}.cir",
            csv=f"{stem}.csv",
            sweep=_dc_source(a, names) if isinstance(a, DcAnalysis) else None,
            variant=variant,
            measures=tuple(m.name for m in ms),
        )
        runs.append(run)
        lines = head_for(srcs)
        pv = print_vars(request)
        # `.op` is printed with a dc `.print` (Xyce rejects `.print op` with csv output)
        ptype = "dc" if a.type == "op" else a.type
        if run.sweep:
            pv = [run.sweep, *pv]  # the csv has no sweep column unless it is printed
        lines.append(f".print {ptype} format=csv file={run.csv} " + " ".join(pv))
        lines.append("." + analysis_command(a, names))
        lines += [measure_card(m, a.type) for m in ms]
        if request.control:
            lines.append(request.control.strip())
        lines.append(".end")
        texts[run.deck] = "\n".join(lines) + "\n"
    return XyceDeck(texts=texts, runs=runs)
