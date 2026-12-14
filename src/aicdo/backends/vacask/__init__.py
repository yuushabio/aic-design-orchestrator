"""VACASK backend (experimental): `sim.run` through `vacask` with ASCII raw output.

Phase 1: the generic analyses op, dc, ac and tran. The circuit is emitted from aicdo's netlist
IR (`deck.py`); PDK models come from a converted overlay outside the PDK checkout (the PDK
descriptor's `sim.vacask` setup with `overlay: true`, root from `[backends.vacask] model_roots`).
Pinned to VACASK 0.3.4. VACASK is AGPL-licensed: it is only ever run as a subprocess.
"""

from __future__ import annotations

from pathlib import Path

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    PdkTable,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.vacask.deck import (
    UnsupportedRequest,
    VacaskDeck,
    build_deck,
    build_toml,
)
from aicdo.backends.vacask.output import dataset_from_raw, parse_errors
from aicdo.core import runner
from aicdo.core.binaries import Located, locate_binary, probe_tool
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.pdks.model import available_pdks, load_pdk, resolve_overlay
from aicdo.sim import Dataset, parse_ascii_raw
from aicdo.sim.measure import evaluate_for_backend
from aicdo.sim.result import build_result

__all__ = ["PINNED_VERSION", "VacaskBackend", "parse_errors"]

PINNED_VERSION = "0.3.4"
_TOOLS = Path.home() / "Workspace" / "tools"
_SIM = "vacask"  # key of PdkDescriptor.sim


class VacaskBackend(Backend):
    name = "vacask"
    title = "VACASK (experimental)"

    def pdk_table(self) -> PdkTable | None:
        """PDKs whose descriptor has a vacask setup."""
        return {n: None for n in available_pdks() if load_pdk(n).sim_setup(_SIM) is not None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "sim.run": CapabilityInfo(
                features={
                    "analyses": ["op", "dc", "ac", "tran"],
                    "measures": True,
                    # no native .meas: aicdo evaluates the measures from the datasets
                    "measure_engine": "aicdo",
                    "variants": True,
                    "corners": True,
                },
                note=f"VACASK {PINNED_VERSION} (experimental): op/dc/ac/tran; measures are "
                "evaluated by aicdo from the results; variants run as `alter` + analysis; "
                "no raw control text; ASCII raw output",
            )
        }

    @staticmethod
    def located(ctx: BackendContext) -> Located:
        return locate_binary(
            ctx.settings.get("binary"),
            "vacask",
            [str(_TOOLS / "vacask" / "bin" / "vacask")],
            label="[backends.vacask] binary",
        )

    @classmethod
    def binary(cls, ctx: BackendContext) -> str | None:
        return cls.located(ctx).path

    @staticmethod
    def _timeout(ctx: BackendContext) -> float | None:
        t = ctx.settings.get("timeout")
        return float(t) if t else None

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        loc = self.located(ctx)
        version, reason = await probe_tool(loc, ["-h"], r"vacask (\d+(?:\.\d+)*)")
        if version is not None and version != PINNED_VERSION and not ctx.settings.get("unpinned"):
            reason = (
                f"VACASK {version} found, but this backend is qualified for {PINNED_VERSION} only "
                "(set [backends.vacask] unpinned = true to run it anyway)"
            )
            return ProbeResult(
                available=False,
                version=version,
                details={"binary": loc.path or "", "error": reason},
                reason=reason,
            )
        return ProbeResult(
            available=version is not None,
            version=version,
            details={"binary": loc.path or ""},
            reason=reason,
        )

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op != "sim.run":
            raise UnsupportedOperation(self.name, op, "only sim.run is implemented")
        assert isinstance(request, SimRequest)
        try:
            return await self._run(request, ctx)
        except (ValueError, FileNotFoundError, OSError) as exc:
            return SimResult(ok=False, messages=[f"sim.run failed: {exc}"])

    # ------------------------------------------------------------------ run

    def _plan(
        self, request: SimRequest, ctx: BackendContext, notes: list[str]
    ) -> tuple[VacaskDeck, str | None]:
        """Resolve netlist and PDK models; the deck and the extra VACASK config text. `notes` gets
        the model overlay root in use and where it came from."""
        net = Path(request.netlist_path)
        net = net if net.is_absolute() else ctx.project_root / net
        if not net.is_file():
            raise FileNotFoundError(f"netlist not found: {net}")
        libs: list[tuple[str, str | None]] = []
        includes: list[str] = []
        include_dirs: list[str] = []
        module_dirs: list[str] = []
        if ctx.pdk:
            desc = load_pdk(ctx.pdk, ctx.pdk_root, ctx.pdk_roots)
            setup = desc.sim_setup(_SIM)
            if setup is not None:
                root: str | None = None
                if setup.overlay:
                    found = resolve_overlay(ctx.settings, desc, _SIM)
                    if found.error:
                        raise ValueError(found.error)
                    root = found.root
                    if root is None:
                        raise ValueError(
                            f"PDK {desc.name} needs converted VACASK models: set "
                            f"[backends.vacask] model_roots.{desc.name} to the converted model "
                            f"root (see docs/backends/vacask.md)"
                        )
                if root:
                    notes.append(f"vacask model overlay {root} (from {found.source})")
                libs = [(str(p), s) for p, s in desc.sim_libs(_SIM, request.corner, root)]
                includes = [str(desc.resolve(i, root)) for i in setup.includes]
                for p in [p for p, _ in libs] + includes:
                    if not Path(p).is_file():
                        raise FileNotFoundError(
                            f"PDK model library not found: {p}"
                            + (f" (model root {root} is not a converted overlay)" if root else "")
                        )
                include_dirs = [str(desc.resolve(d, root)) for d in setup.include_dirs]
                module_dirs = [str(desc.resolve(d, root)) for d in setup.module_dirs]
            elif request.corner:
                raise ValueError(f"PDK {desc.name} has no vacask setup; cannot select a corner")
        elif request.corner:
            raise ValueError("a corner needs a PDK; set the design/project PDK")
        deck = build_deck(
            request,
            net.read_text(errors="replace"),
            libs=libs,
            includes=includes,
            title=f"aicdo sim.run {net.stem}" + (f" top={request.top}" if request.top else ""),
        )
        return deck, build_toml(include_dirs, module_dirs)

    async def _run(self, request: SimRequest, ctx: BackendContext) -> SimResult:
        loc = self.located(ctx)
        if loc.path is None:
            return SimResult(ok=False, messages=[loc.reason or "vacask not found"])
        run_dir = Path(request.out_dir) if request.out_dir else ctx.run_dir
        if not run_dir.is_absolute():
            run_dir = ctx.project_root / run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
        try:
            notes: list[str] = []
            deck, toml = self._plan(request, ctx, notes)
        except UnsupportedRequest as exc:
            return SimResult(ok=False, messages=[f"sim.run rejected by vacask: {exc}"])
        deck_path = run_dir / "deck.sim"
        deck_path.write_text(deck.text)
        argv = [loc.path]
        toml_path = run_dir / "vacask.toml"
        toml_path.unlink(missing_ok=True)
        if toml:
            toml_path.write_text(toml)
            argv += ["--extra-tomlfile", str(toml_path)]
        argv.append(deck_path.name)
        for r in deck.runs:
            (run_dir / r.raw).unlink(missing_ok=True)
        log_path = run_dir / "vacask.log"
        ctx.progress(0.1, "running vacask")
        res = await runner.run_tool(
            argv,
            cwd=run_dir,
            timeout=self._timeout(ctx),
            log_path=log_path,
            cancel_event=ctx.cancel_event,
        )
        log = log_path.read_text(errors="replace") if log_path.is_file() else ""
        if notes and log_path.is_file():  # record which model root was used, and where from
            log_path.write_text("".join(f"# aicdo: {n}\n" for n in notes) + log)
        messages: list[str] = list(deck.warnings)
        datasets: list[Dataset] = []
        problems: list[str] = []
        for r in deck.runs:
            raw = run_dir / r.raw
            if not raw.is_file():
                problems.append(f"{r.name}: no raw file {r.raw} was written")
                continue
            try:
                plots = parse_ascii_raw(raw.read_text(errors="replace"))
                if not plots:
                    raise ValueError("raw file holds no plot")
                ds = dataset_from_raw(plots[-1], r.kind, r.x_label, r.sweep)
                ds.variant = r.variant
            except ValueError as exc:
                problems.append(f"{r.raw}: {exc}")
                continue
            missing = [n for n in deck.expected.get(r.index, []) if n not in ds.vectors]
            if missing:
                problems.append(
                    f"{r.raw}: requested vector(s) not in the results: {', '.join(missing)}"
                )
                continue
            datasets.append(ds)
        ok = res.ok and not problems and len(datasets) == len(deck.runs)
        if res.timed_out:
            messages.append("vacask timed out")
        elif res.cancelled:
            messages.append("cancelled")
        elif res.error:
            messages.append(res.error)
        if not ok:
            if not (res.timed_out or res.cancelled):
                messages += parse_errors(log)[:5]
            messages += problems
            messages = [*notes, *messages]  # a failed run says which overlay it used
            if len(messages) == len(notes):
                messages.append(f"vacask exited with code {res.returncode}; see {log_path}")
        measures: dict[str, float | str] = {}
        if request.measures and datasets:
            measures, why = evaluate_for_backend(
                request, datasets, self.capabilities()["sim.run"].features
            )
            messages += why
        ctx.progress(1.0, "done")
        return build_result(
            datasets,
            run_dir,
            measures=measures,
            deck_path=deck_path,
            log_path=log_path,
            messages=messages,
            save=request.save,
            ok=ok,
        )
