"""Cadence Virtuoso backend: SKILL via skillbridge, plus strmout/strmin/si subprocesses."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
    unavailable,
)
from aicdo.backends.virtuoso import layout, netlist, schematic, spectre, verify
from aicdo.backends.virtuoso.common import CellView, LayerMap, parse_cellview
from aicdo.backends.virtuoso.session import (
    SkillError,
    SkillSession,
    open_skillbridge,
    skillbridge_version,
)
from aicdo.core import runner
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.netlist import Netlist
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    AddShapesRequest,
    AddShapesResult,
    CreateCellRequest,
    CreateCellResult,
    DrcRequest,
    DrcResult,
    ExportLayoutRequest,
    ImportGdsRequest,
    ImportGdsResult,
    LvsRequest,
    LvsResult,
    NetlistExportRequest,
    PlaceInstanceRequest,
    SchematicCreateRequest,
    SimRequest,
    SimResult,
    Trace,
)

SessionFactory = Callable[[BackendContext], SkillSession]

_SKILL_OPS = (
    "layout.create_cell",
    "layout.add_shapes",
    "layout.place_instance",
    "schematic.create",
)
_TOOL_OPS = ("layout.export_gds", "layout.import_gds", "netlist.export")
_VERIFY_OPS = ("verify.drc", "verify.lvs")
_OPS = (*_SKILL_OPS, *_TOOL_OPS, "sim.run", *_VERIFY_OPS)


def _default_factory(ctx: BackendContext) -> SkillSession:
    return open_skillbridge(ctx.settings.get("workspace_id") or None)


def _setting(ctx: BackendContext, key: str, default: Any = None) -> Any:
    val = ctx.settings.get(key)
    return default if val in (None, "") else val


class VirtuosoBackend(Backend):
    name = "virtuoso"
    title = "Cadence Virtuoso"

    def __init__(self, session_factory: SessionFactory | None = None) -> None:
        self._factory = session_factory

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = {op: CapabilityInfo(features={"mechanism": "skillbridge"}) for op in _SKILL_OPS}
        caps["layout.export_gds"] = CapabilityInfo(features={"mechanism": "strmout"})
        caps["layout.import_gds"] = CapabilityInfo(features={"mechanism": "strmin"})
        caps["netlist.export"] = CapabilityInfo(
            features={"mechanism": "si", "formats": ["spice", "cdl"]},
            note="spice uses the spectre netlister unless 'spice_simulator' is set",
        )
        caps["sim.run"] = CapabilityInfo(
            features={
                "mechanism": "spectre",
                "analyses": ["op", "dc", "ac", "tran"],
                "measures": False,
                "output": "psfascii",
            },
            note="runs the spectre CLI (setting spectre_binary, $AICDO_SPECTRE_BIN or PATH); "
            "model includes via options.model_files or the PDK sim.spectre field; "
            "measures are reported as unsupported",
        )
        for op in _VERIFY_OPS:
            caps[op] = CapabilityInfo(
                features={"mechanism": "calibre|pvs", "engines": list(verify.ENGINES)},
                note="needs Calibre or PVS (settings verify_engine, calibre_binary, pvs_binary) "
                "and a deck (PDK drc_deck_*/lvs_deck_* fields, settings drc_deck/lvs_deck, or "
                "options.deck); the probe reports which engines are installed",
            )
        return caps

    # ------------------------------------------------------------------ helpers

    async def _open(self, ctx: BackendContext, timeout: float = 30.0) -> SkillSession:
        factory = self._factory or _default_factory
        try:
            return await asyncio.wait_for(asyncio.to_thread(factory, ctx), timeout)
        except TimeoutError as exc:
            raise SkillError(f"timed out after {timeout:g}s connecting to Virtuoso") from exc

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        """Available when SKILL (skillbridge) or the Spectre CLI is usable.

        `details['skill']` and `details['spectre']` report each side separately; an op whose
        side is missing fails with a clear message when run.
        """
        spectre_bin = spectre.find_spectre(_setting(ctx, "spectre_binary"))
        spectre_set = _setting(ctx, "spectre_binary")
        spectre_why = (
            f"[backends.virtuoso] spectre_binary is {str(spectre_set)!r} but no such executable "
            "was found"
            if spectre_set
            else "spectre not found on PATH ([backends.virtuoso] spectre_binary and "
            "$AICDO_SPECTRE_BIN are not set)"
        )
        spectre_info: dict[str, Any] = (
            {"available": True, "binary": spectre_bin}
            if spectre_bin
            else {"available": False, "error": spectre_why}
        )
        res = await self._probe_skill(ctx)
        skill_ok = res.available
        engines = verify.find_engines(ctx.settings)
        selected = next((e for e in verify.ENGINES if engines[e]), None)
        details = {
            **res.details,
            "skill": {"available": skill_ok},
            "spectre": spectre_info,
            "verify": {"engines": engines, "selected": selected},
        }
        if (spectre_bin or selected) and not skill_ok:
            details.pop("error", None)
            details["skill"]["error"] = res.details.get("error")
        ok = skill_ok or bool(spectre_bin) or selected is not None
        reason = ""
        if not ok:
            reason = (
                f"no usable Virtuoso side. SKILL: {res.details.get('error') or res.reason}. "
                f"Spectre: {spectre_why}. Verify engines (pvs/pegasus/calibre/...): none found "
                "(set [backends.virtuoso] <engine>_binary or $AICDO_<ENGINE>_BIN, or put them "
                "on PATH)."
            )
        return ProbeResult(available=ok, version=res.version, details=details, reason=reason)

    async def _probe_skill(self, ctx: BackendContext) -> ProbeResult:
        version = skillbridge_version()
        if self._factory is None and importlib.util.find_spec("skillbridge") is None:
            return unavailable("skillbridge is not installed (pip install 'aicdo[virtuoso]')")
        try:
            session = await self._open(ctx, float(_setting(ctx, "probe_timeout", 10.0)))
        except SkillError as exc:
            return ProbeResult(
                available=False,
                version=version,
                details={"error": str(exc)},
                reason=f"cannot connect to Virtuoso: {exc}",
            )
        except Exception as exc:
            return unavailable(f"{type(exc).__name__}: {exc}", version=version)
        await asyncio.to_thread(session.close)
        return ProbeResult(
            available=True,
            version=version,
            details={"workspace_id": _setting(ctx, "workspace_id", "default")},
        )

    @staticmethod
    def _cv(ctx: BackendContext, path: str, cell: str | None, view: str = "layout") -> CellView:
        return parse_cellview(path, cell, _setting(ctx, "default_lib"), view)

    @staticmethod
    def _cds_dir(ctx: BackendContext) -> Path:
        d = _setting(ctx, "cds_lib_dir")
        return Path(d) if d else ctx.project_root

    # ------------------------------------------------------------------ dispatch

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _OPS:
            raise UnsupportedOperation(self.name, op, "not implemented by the Virtuoso backend")
        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        ctx.progress(0.0, op)
        try:
            if op in _SKILL_OPS:
                result = await self._skill_op(op, request, ctx)
            elif op == "verify.drc":
                assert isinstance(request, DrcRequest)
                result = await self._drc(request, ctx)
            elif op == "verify.lvs":
                assert isinstance(request, LvsRequest)
                result = await self._lvs(request, ctx)
            elif op == "sim.run":
                assert isinstance(request, SimRequest)
                result = await self._sim_run(request, ctx)
            elif op == "layout.export_gds":
                assert isinstance(request, ExportLayoutRequest)
                result = await self._export_gds(request, ctx)
            elif op == "layout.import_gds":
                assert isinstance(request, ImportGdsRequest)
                result = await self._import_gds(request, ctx)
            else:
                assert isinstance(request, NetlistExportRequest)
                result = await self._netlist_export(request, ctx)
        except (SkillError, ValueError, FileNotFoundError) as exc:
            result = _failed(op, str(exc))
        ctx.progress(1.0, "done")
        return result

    # ------------------------------------------------------------------ SKILL ops

    async def _skill_op(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        session = await self._open(ctx)
        try:
            return await asyncio.to_thread(self._skill_sync, op, request, ctx, session)
        finally:
            await asyncio.to_thread(session.close)

    def _skill_sync(
        self, op: str, request: OpRequest, ctx: BackendContext, session: SkillSession
    ) -> OpResult:
        if op == "layout.create_cell":
            assert isinstance(request, CreateCellRequest)
            cv = self._cv(ctx, request.layout_path, request.cell)
            msgs = layout.create_cell(session, cv, request.dbu_per_um)
            return CreateCellResult(cell=request.cell, messages=msgs)
        if op == "layout.add_shapes":
            assert isinstance(request, AddShapesRequest)
            cv = self._cv(ctx, request.layout_path, request.cell)
            n = layout.add_shapes(
                session,
                cv,
                request.shapes,
                LayerMap(ctx.settings.get("layer_map")),
                1000,
                float(_setting(ctx, "label_height", 0.1)),
            )
            return AddShapesResult(added=n, messages=[f"added {n} shape(s) to {cv}"])
        if op == "layout.place_instance":
            assert isinstance(request, PlaceInstanceRequest)
            cv = self._cv(ctx, request.layout_path, request.cell)
            name = layout.place_instance(session, cv, request.instance, 1000)
            return OpResult(messages=[f"placed {name} in {cv}"])
        assert isinstance(request, SchematicCreateRequest)
        return self._schematic_create(request, ctx, session)

    def _schematic_create(
        self, request: SchematicCreateRequest, ctx: BackendContext, session: SkillSession
    ) -> OpResult:
        nl: Netlist
        if request.netlist is not None:
            nl = request.netlist
        elif request.netlist_path:
            p = Path(request.netlist_path)
            p = p if p.is_absolute() else ctx.project_root / p
            nl = Netlist.from_spice(p.read_text())
        else:
            raise ValueError("give 'netlist' or 'netlist_path'")
        top = schematic.pick_top(nl, request.name)
        cv = self._cv(ctx, request.out_path or "", request.name, "schematic")
        errors, msgs = schematic.create_schematic(
            session,
            cv,
            top,
            ctx.settings.get("symbol_map") or {},
            pitch=float(_setting(ctx, "grid_pitch", 5.0)),
            columns=int(_setting(ctx, "grid_columns", 4)),
            port_directions=ctx.settings.get("port_directions"),
        )
        return OpResult(ok=errors == 0, messages=msgs)

    # ------------------------------------------------------------------ subprocess ops

    async def _run(self, argv: list[str], cwd: Path, log: Path, ctx: BackendContext) -> Any:
        ctx.log("virtuoso: " + " ".join(argv))
        t = _setting(ctx, "timeout")
        return await runner.run_tool(
            argv,
            cwd=cwd,
            timeout=float(t) if t else None,
            log_path=log,
            cancel_event=ctx.cancel_event,
        )

    async def _export_gds(self, request: ExportLayoutRequest, ctx: BackendContext) -> OpResult:
        cv = self._cv(ctx, request.layout_path, request.cell)
        if request.out_path:
            p = Path(request.out_path)
            out = p if p.is_absolute() else ctx.project_root / p
        else:
            out = ctx.run_dir / f"{cv.cell}.gds"
        log = ctx.run_dir / "strmout.log"
        argv = netlist.strmout_argv(
            str(_setting(ctx, "strmout_binary", "strmout")),
            cv,
            out,
            _setting(ctx, "stream_layer_map"),
            ctx.run_dir / "strmout.run.log",
        )
        res = await self._run(argv, self._cds_dir(ctx), log, ctx)
        if not res.ok or not out.is_file():
            return _failed("layout.export_gds", _tool_msg(res, "strmout", out))
        return OpResult(
            messages=[f"exported {cv} to {out}"],
            artifacts=[Artifact(kind=ArtifactKind.GDS, path=str(out))],
        )

    async def _import_gds(self, request: ImportGdsRequest, ctx: BackendContext) -> ImportGdsResult:
        lib = (request.layout_path or _setting(ctx, "default_lib") or "").split("/")[0]
        if not lib:
            raise ValueError("no target library: set layout_path or the default_lib setting")
        gds = Path(request.gds_path)
        gds = gds if gds.is_absolute() else ctx.project_root / gds
        argv = netlist.strmin_argv(
            str(_setting(ctx, "strmin_binary", "strmin")),
            gds,
            lib,
            request.top_cell,
            _setting(ctx, "tech_lib"),
            _setting(ctx, "stream_layer_map"),
            ctx.run_dir / "strmin.run.log",
        )
        res = await self._run(argv, self._cds_dir(ctx), ctx.run_dir / "strmin.log", ctx)
        if not res.ok:
            return ImportGdsResult(
                ok=False, messages=[f"layout.import_gds failed: {_tool_msg(res, 'strmin', None)}"]
            )
        return ImportGdsResult(
            cells=[request.top_cell] if request.top_cell else [],
            top_cell=request.top_cell,
            messages=[f"imported {gds} into library {lib}"],
        )

    async def _sim_run(self, request: SimRequest, ctx: BackendContext) -> SimResult:
        binary = spectre.find_spectre(_setting(ctx, "spectre_binary"))
        if not binary:
            return _sim_failed(
                "spectre not found: set the spectre_binary setting, $AICDO_SPECTRE_BIN, or PATH"
            )
        src = Path(request.netlist_path)
        src = src if src.is_absolute() else ctx.project_root / src
        if not src.is_file():
            return _sim_failed(f"netlist not found: {src}")
        out_dir = Path(request.out_dir) if request.out_dir else ctx.run_dir / "spectre"
        out_dir = out_dir if out_dir.is_absolute() else ctx.project_root / out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        raw = out_dir / "psf"
        text = src.read_text()
        design = out_dir / "design.sp"
        design.write_text(spectre.prepare_netlist(text))
        pdk_sim: Any = None
        if ctx.pdk:
            try:
                from aicdo.pdks import load_pdk

                pdk_sim = getattr(load_pdk(ctx.pdk, ctx.pdk_root, ctx.pdk_roots), "sim", None)
            except (FileNotFoundError, ValueError):
                pdk_sim = None
        models = spectre.model_files(request, pdk_sim, ctx.pdk_root)
        deck = spectre.build_deck(request, text, str(design), models)
        deck_path = out_dir / "deck.scs"
        deck_path.write_text(deck.text)
        log = out_dir / "spectre.log"
        argv = [binary, "+escchars", "-format", "psfascii", "-raw", str(raw), deck_path.name]
        res = await self._run(argv, out_dir, log, ctx)
        log_text = log.read_text(errors="replace") if log.is_file() else ""
        deck_art = Artifact(kind=ArtifactKind.OTHER, path=str(deck_path), metadata={"role": "deck"})
        log_art = Artifact(kind=ArtifactKind.LOG, path=str(log))
        arts = [deck_art, log_art]
        if not res.ok:
            return SimResult(
                ok=False,
                messages=[f"sim.run failed: {_tool_msg(res, 'spectre', raw)}", *_tail(log_text)],
                artifacts=arts,
            )
        datasets = spectre.read_psf_dir(raw) if raw.is_dir() else []
        if not datasets:
            return SimResult(
                ok=False,
                messages=[
                    f"sim.run failed: spectre wrote no PSF results in {raw}",
                    *_tail(log_text),
                ],
                artifacts=arts,
            )
        traces: list[Trace] = []
        npts = 0
        for d in datasets:
            csv = out_dir / f"waveform_{d.analysis}.csv"
            npts = max(npts, spectre.write_csv(d, csv))
            arts.append(
                Artifact(
                    kind=ArtifactKind.WAVEFORM,
                    path=str(csv),
                    metadata={"analysis": d.analysis, "type": d.kind, "x": d.sweep or "index"},
                )
            )
            cols = spectre.columns(d)
            for name in spectre.pick_names(d, request.save):
                xs, ys = spectre.downsample(d.x, cols[name])
                traces.append(
                    Trace(
                        name=name,
                        analysis=d.analysis,
                        x_label=d.sweep or "",
                        x=xs,
                        y=ys,
                    )
                )
        msgs = [f"spectre ran {len(datasets)} analysis result(s) in {out_dir}", *deck.unsupported]
        return SimResult(
            vectors=traces,
            n_points=npts,
            artifacts=arts,
            messages=msgs,
            measures={},
        )

    # ------------------------------------------------------------------ verification

    def _abs(self, ctx: BackendContext, p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else ctx.project_root / q

    def _verify_deck(
        self, kind: str, engine: str, request: DrcRequest | LvsRequest, ctx: BackendContext
    ) -> Path:
        """Deck: request.deck / options.deck, then setting `<kind>_deck`, then the PDK field."""
        explicit = request.deck or request.options.get("deck") or _setting(ctx, f"{kind}_deck")
        if explicit:
            deck = self._abs(ctx, str(explicit))
        else:
            field = f"{kind}_deck_{engine}"
            name = request.pdk or ctx.pdk
            if not name:
                raise ValueError(
                    f"no {kind.upper()} deck: set options.deck, the {kind}_deck setting, "
                    f"or a PDK with a {field} field"
                )
            from aicdo.pdks import load_pdk

            desc = load_pdk(name, ctx.pdk_root, ctx.pdk_roots)
            rel = getattr(desc, field, None)
            if not rel:
                raise ValueError(
                    f"PDK {desc.name} has no {field}; set the {kind}_deck setting or options.deck"
                )
            resolved = desc.resolve(rel)
            assert resolved is not None
            deck = resolved
        if not deck.is_file():
            raise ValueError(f"{kind.upper()} deck not found: {deck}")
        return deck

    async def _verify_gds(
        self, request: DrcRequest | LvsRequest, ctx: BackendContext, out: Path
    ) -> tuple[Path, str]:
        """(GDS file, top cell): the layout_path itself if it is a GDS, else streamed out."""
        p = self._abs(ctx, request.layout_path)
        if p.suffix.lower() in verify.GDS_SUFFIXES:
            if not p.is_file():
                raise FileNotFoundError(f"GDS not found: {p}")
            if not request.cell:
                raise ValueError("'cell' is required when layout_path is a GDS file")
            return p, request.cell
        cv = self._cv(ctx, request.layout_path, request.cell)
        gds = out / f"{cv.cell}.gds"
        res = await self._export_gds(
            ExportLayoutRequest(layout_path=request.layout_path, cell=cv.cell, out_path=str(gds)),
            ctx,
        )
        if not res.ok:
            raise ValueError("; ".join(res.messages))
        return gds, cv.cell

    def _verify_setup(
        self, kind: str, request: DrcRequest | LvsRequest, ctx: BackendContext
    ) -> tuple[str, str, Path, Path]:
        """(engine, binary, deck, out dir); raises for a missing binary or deck."""
        engine, binary = verify.pick_engine(ctx.settings, str(request.options.get("engine") or ""))
        deck = self._verify_deck(kind, engine, request, ctx)
        out = (
            self._abs(ctx, request.out_dir) if request.out_dir else ctx.run_dir / f"{engine}_{kind}"
        )
        out.mkdir(parents=True, exist_ok=True)
        return engine, binary, deck, out

    async def _drc(self, request: DrcRequest, ctx: BackendContext) -> DrcResult:
        engine, binary, deck, out = self._verify_setup("drc", request, ctx)
        gds, cell = await self._verify_gds(request, ctx, out)
        log = out / f"{engine}_drc.log"
        arts: list[Artifact] = [Artifact(kind=ArtifactKind.LOG, path=str(log))]
        run_dir = out
        if engine == "calibre":
            rdb, summ = out / f"{cell}.drc.results", out / f"{cell}.drc.summary"
            rules = out / f"{cell}_drc.rules"
            rules.write_text(verify.calibre_drc_rules(deck, gds, cell, rdb, summ))
            argv = verify.calibre_argv(binary, "drc", rules, ctx.settings)
            arts.append(_runset_art(rules))
        else:
            run_dir = out / "pvs_run"
            run_dir.mkdir(exist_ok=True)
            argv = verify.pvs_drc_argv(binary, cell, gds, run_dir, deck, ctx.settings)
        res = await self._run(argv, out, log, ctx)
        log_text = log.read_text(errors="replace") if log.is_file() else ""

        def fail(msg: str) -> DrcResult:
            return DrcResult(
                ok=False,
                engine=engine,
                runtime_s=res.duration,
                messages=[f"verify.drc failed: {msg}", *_tail(log_text)],
                artifacts=arts,
            )

        if not res.ok:
            return fail(_tool_msg(res, engine, None))
        if engine == "pvs":
            summ_f = verify.find_first(run_dir, ("*.sum", "*.summary"))
            rdb_f = verify.find_first(run_dir, ("*drc_errors.ascii", "*.ascii", "*.drc_results"))
        else:
            summ_f = summ if summ.is_file() else None
            rdb_f = rdb if rdb.is_file() else None
        total, counts = (
            verify.parse_summary(summ_f.read_text(errors="replace")) if summ_f else (None, {})
        )
        if rdb_f:
            markers = verify.parse_ascii_rdb(rdb_f)
            by_marker = {c["name"]: c["count"] for c in markers["categories"]}
            counts = counts or by_marker
            if total is None:
                total = sum(by_marker.values())
            mf = out / verify.MARKERS_FILE
            mf.write_text(json.dumps(markers))
            arts.append(
                Artifact(kind=ArtifactKind.OTHER, path=str(mf), metadata={"role": "markers"})
            )
            arts.append(
                Artifact(kind=ArtifactKind.OTHER, path=str(rdb_f), metadata={"role": "rdb"})
            )
        if total is None:
            return fail(f"{engine} wrote no summary or results")
        counts = {k: v for k, v in counts.items() if v}
        if summ_f:
            meta = {"violations": total, "categories": counts, "engine": engine}
            arts.insert(0, Artifact(kind=ArtifactKind.DRC_REPORT, path=str(summ_f), metadata=meta))
        msgs = [
            f"DRC ({engine}): {total} violation(s) in {len(counts)} categor(ies), "
            f"{res.duration:.1f}s",
            *[f"{c}: {n}" for c, n in sorted(counts.items())],
        ]
        return DrcResult(
            violations=total,
            categories=counts,
            engine=engine,
            runtime_s=res.duration,
            messages=msgs,
            artifacts=arts,
        )

    async def _lvs(self, request: LvsRequest, ctx: BackendContext) -> LvsResult:
        engine, binary, deck, out = self._verify_setup("lvs", request, ctx)
        if request.netlist_path:
            source = self._abs(ctx, request.netlist_path)
            if not source.is_file():
                raise FileNotFoundError(f"netlist not found: {source}")
        gds, cell = await self._verify_gds(request, ctx, out)
        if not request.netlist_path:  # export the schematic as CDL
            cv = self._cv(ctx, request.layout_path, request.cell)
            source = out / f"{cell}.cdl"
            nres = await self._netlist_export(
                NetlistExportRequest(
                    source_path=f"{cv.lib}/{cv.cell}/schematic",
                    format="cdl",
                    lvs_mode=True,
                    out_path=str(source),
                    top=cell,
                ),
                ctx,
            )
            if not nres.ok:
                raise ValueError("; ".join(nres.messages))
        log = out / f"{engine}_lvs.log"
        arts: list[Artifact] = [Artifact(kind=ArtifactKind.LOG, path=str(log))]
        run_dir = out
        report = out / f"{cell}.lvs.report"
        if engine == "calibre":
            rules = out / f"{cell}_lvs.rules"
            rules.write_text(verify.calibre_lvs_rules(deck, gds, cell, source, cell, report))
            argv = verify.calibre_argv(binary, "lvs", rules, ctx.settings)
            arts.append(_runset_art(rules))
        else:
            run_dir = out / "pvs_run"
            run_dir.mkdir(exist_ok=True)
            argv = verify.pvs_lvs_argv(binary, cell, gds, source, run_dir, deck, ctx.settings)
        res = await self._run(argv, out, log, ctx)
        log_text = log.read_text(errors="replace") if log.is_file() else ""

        def fail(msg: str) -> LvsResult:
            return LvsResult(
                ok=False,
                engine=engine,
                runtime_s=res.duration,
                messages=[f"verify.lvs failed: {msg}", *_tail(log_text)],
                artifacts=arts,
            )

        if not res.ok:
            return fail(_tool_msg(res, engine, None))
        rep_f: Path | None
        if engine == "pvs":
            rep_f = verify.find_first(run_dir, ("*.rep", "*.lvs.rep", "*.sum"))
        else:
            rep_f = report if report.is_file() else None
        match, mism = (
            verify.parse_lvs_report(rep_f.read_text(errors="replace")) if rep_f else (None, [])
        )
        if rep_f:
            meta = {"match": match, "engine": engine}
            arts.insert(0, Artifact(kind=ArtifactKind.LVS_REPORT, path=str(rep_f), metadata=meta))
        if match is None:
            return fail("LVS verdict not found in the report")
        head = "netlists match" if match else "netlists do not match"
        return LvsResult(
            match=match,
            mismatches=[] if match else mism,
            engine=engine,
            runtime_s=res.duration,
            messages=[f"LVS ({engine}): {head}, {res.duration:.1f}s", *([] if match else mism)],
            artifacts=arts,
        )

    async def _netlist_export(self, request: NetlistExportRequest, ctx: BackendContext) -> OpResult:
        cv = self._cv(ctx, request.source_path, request.top, "schematic")
        if request.format == "cdl" or request.lvs_mode:
            sim, ext, kind = "auCdl", "cdl", ArtifactKind.CDL
        else:
            sim = str(_setting(ctx, "spice_simulator", "spectre"))
            ext, kind = "scs" if sim == "spectre" else "sp", ArtifactKind.SPICE
        rundir = ctx.run_dir / f"si_{cv.cell}"
        rundir.mkdir(parents=True, exist_ok=True)
        raw_name = f"{cv.cell}.{ext}"
        (rundir / "si.env").write_text(netlist.si_env(cv, sim, rundir, raw_name))
        cds_lib = self._cds_dir(ctx) / "cds.lib"
        argv = netlist.si_argv(str(_setting(ctx, "si_binary", "si")), cds_lib, rundir)
        res = await self._run(argv, self._cds_dir(ctx), ctx.run_dir / "si.log", ctx)
        raw = rundir / raw_name
        if not res.ok or not raw.is_file():
            return _failed("netlist.export", _tool_msg(res, "si", raw))
        out = raw
        if request.out_path:
            p = Path(request.out_path)
            out = p if p.is_absolute() else ctx.project_root / p
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(raw.read_bytes())
        return OpResult(
            messages=[f"netlisted {cv} ({sim}) to {out}"],
            artifacts=[Artifact(kind=kind, path=str(out))],
        )


def _sim_failed(msg: str) -> SimResult:
    return SimResult(ok=False, messages=[f"sim.run failed: {msg}"])


def _tool_msg(res: Any, tool: str, expected: Path | None) -> str:
    if res.error:
        return str(res.error)
    if res.timed_out:
        return f"{tool} timed out"
    if res.cancelled:
        return f"{tool} cancelled"
    if res.returncode != 0:
        return f"{tool} exit code {res.returncode}"
    return f"{tool} did not produce {expected}"


def _failed(op: str, msg: str) -> OpResult:
    kinds: dict[str, type[OpResult]] = {
        "layout.import_gds": ImportGdsResult,
        "layout.create_cell": CreateCellResult,
        "layout.add_shapes": AddShapesResult,
        "sim.run": SimResult,
        "verify.drc": DrcResult,
        "verify.lvs": LvsResult,
    }
    return kinds.get(op, OpResult)(ok=False, messages=[f"{op} failed: {msg}"])


def _tail(text: str, n: int = 5) -> list[str]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-n:]


def _runset_art(path: Path) -> Artifact:
    return Artifact(kind=ArtifactKind.OTHER, path=str(path), metadata={"role": "runset"})
