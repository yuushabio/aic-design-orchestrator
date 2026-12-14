"""Xyce backend: `sim.run` through `Xyce` (one invocation per analysis, CSV output)."""

from __future__ import annotations

import os
from pathlib import Path

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    PdkTable,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.xyce.deck import MEASURE_SUFFIX, XyceDeck, build_deck
from aicdo.backends.xyce.output import parse_csv, parse_errors
from aicdo.core import runner
from aicdo.core.binaries import Located, locate_binary, probe_tool
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.pdks.model import available_pdks, load_pdk
from aicdo.sim import Dataset, parse_meas_log, subckt_ports
from aicdo.sim.measure import depends_on_variants, evaluate_for_backend
from aicdo.sim.result import build_result
from aicdo.sim.variants import run_stem

__all__ = ["XyceBackend", "parse_errors"]

_TOOLS = Path.home() / "Workspace" / "tools" / "xyce"
DEFAULT_BINARY = _TOOLS / "install-plugin" / "bin" / "Xyce"
DEFAULT_PLUGINS = [_TOOLS / "plugins" / "libXyce_Plugin_PSP103_VA.so"]


def _abs(p: str | Path, base: Path) -> Path:
    p = Path(p).expanduser()
    return p if p.is_absolute() else base / p


class XyceBackend(Backend):
    name = "xyce"
    title = "Xyce"

    def pdk_table(self) -> PdkTable | None:
        """PDKs whose descriptor has a xyce setup."""
        return {n: None for n in available_pdks() if load_pdk(n).sim_setup("xyce") is not None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "sim.run": CapabilityInfo(
                features={
                    "analyses": ["op", "dc", "ac", "tran"],
                    "measures": True,
                    "measure_engine": "native",
                    "variants": True,
                    "corners": True,
                    "plugins": True,
                },
                note="Xyce batch mode, one run per analysis (variants: one per variant analysis); "
                "CSV output",
            )
        }

    @staticmethod
    def located(ctx: BackendContext) -> Located:
        """Setting `binary`, then `$AICDO_XYCE_BIN`, then PATH, then the local install."""
        if ctx.settings.get("binary"):
            return locate_binary(ctx.settings["binary"], "Xyce", label="[backends.xyce] binary")
        if os.environ.get("AICDO_XYCE_BIN"):
            return locate_binary(os.environ["AICDO_XYCE_BIN"], "Xyce", label="$AICDO_XYCE_BIN")
        return locate_binary(None, "Xyce", [str(DEFAULT_BINARY)], label="[backends.xyce] binary")

    @classmethod
    def binary(cls, ctx: BackendContext) -> str | None:
        return cls.located(ctx).path

    @staticmethod
    def _timeout(ctx: BackendContext) -> float | None:
        t = ctx.settings.get("timeout")
        return float(t) if t else None

    @staticmethod
    def plugins(ctx: BackendContext, pdk_plugins: list[str], have_setup: bool) -> list[str]:
        """Plugin libraries: the PDK's, plus the `plugins` setting; without that setting the
        default PSP103 plugin is used for PDK runs when it exists."""
        setting = ctx.settings.get("plugins")
        out = [str(p) for p in pdk_plugins]
        if setting is not None:
            out += [str(_abs(p, ctx.project_root)) for p in setting]
        elif have_setup:
            out += [str(p) for p in DEFAULT_PLUGINS if p.is_file()]
        return list(dict.fromkeys(out))

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        loc = self.located(ctx)
        version, reason = await probe_tool(loc, ["-v"], r"Release\s+(\d+(?:\.\d+)*)")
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

    def _plan(self, request: SimRequest, ctx: BackendContext) -> tuple[XyceDeck, list[str]]:
        """Resolve the netlist and PDK; build the decks and the plugin list."""
        net = _abs(request.netlist_path, ctx.project_root)
        if not net.is_file():
            raise FileNotFoundError(f"netlist not found: {net}")
        ports = subckt_ports(net.read_text(errors="replace"), request.top) if request.top else None
        libs: list[tuple[str, str | None]] = []
        includes: list[str] = []
        pdk_plugins: list[str] = []
        have_setup = False
        if ctx.pdk:
            desc = load_pdk(ctx.pdk, ctx.pdk_root, ctx.pdk_roots)
            setup = desc.sim_setup("xyce")
            if setup is not None:
                have_setup = True
                libs = [(str(p), s) for p, s in desc.sim_libs("xyce", request.corner)]
                for p, _ in libs:
                    if not Path(p).is_file():
                        raise FileNotFoundError(f"PDK model library not found: {p}")
                includes = [str(desc.resolve(i)) for i in setup.includes]
                pdk_plugins = [str(desc.resolve(o)) for o in setup.plugins]
            elif request.corner:
                raise ValueError(f"PDK {desc.name} has no xyce setup; cannot select a corner")
        elif request.corner:
            raise ValueError("a corner needs a PDK; set the design/project PDK")
        plugins = self.plugins(ctx, pdk_plugins, have_setup)
        for pl in plugins:
            if not Path(pl).is_file():
                raise FileNotFoundError(f"Xyce plugin not found: {pl}")
        deck = build_deck(
            request,
            str(net.resolve()),
            ports,
            libs=libs,
            includes=includes,
            title=f"aicdo sim.run {net.stem}" + (f" top={request.top}" if request.top else ""),
        )
        return deck, plugins

    async def _run(self, request: SimRequest, ctx: BackendContext) -> SimResult:
        binary = self.binary(ctx)
        if binary is None:
            return SimResult(ok=False, messages=["Xyce not found (set backends.xyce.binary)"])
        run_dir = _abs(request.out_dir, ctx.project_root) if request.out_dir else ctx.run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
        deck, plugins = self._plan(request, ctx)
        plugin_args = [a for p in plugins for a in ("-plugin", p)]
        datasets: list[Dataset] = []
        measures: dict[str, float | str] = {}
        errors: list[str] = []
        messages: list[str] = []
        logs: list[str] = []
        failed_run = False
        n = len(deck.runs)
        for done, r in enumerate(deck.runs):
            text = deck.texts[r.deck]
            (run_dir / r.deck).write_text(text)
            (run_dir / r.csv).unlink(missing_ok=True)
            for suffix in MEASURE_SUFFIX.values():
                (run_dir / f"{r.deck}.{suffix}").unlink(missing_ok=True)
            log_path = run_dir / f"xyce_{run_stem(r.variant, r.index, r.kind)}.log"
            argv = [binary, *plugin_args, r.deck]
            ctx.log(f"xyce: {' '.join(argv)}")
            ctx.progress(0.1 + 0.8 * done / n, f"running Xyce ({r.variant or r.kind})")
            res = await runner.run_tool(
                argv,
                cwd=run_dir,
                timeout=self._timeout(ctx),
                log_path=log_path,
                cancel_event=ctx.cancel_event,
            )
            log = log_path.read_text(errors="replace") if log_path.is_file() else ""
            logs.append(f"===== {r.deck} =====\n{log}")
            run_errors = parse_errors(log)
            errors += [e for e in run_errors if e not in errors]
            csv_path = run_dir / r.csv
            ds: Dataset | None = None
            if csv_path.is_file():
                try:
                    ds = parse_csv(csv_path.read_text(errors="replace"), r.kind)
                except ValueError as exc:
                    errors.append(f"{r.csv}: {exc}")
            if ds is not None and res.ok:
                ds.variant = r.variant
                datasets.append(ds)
            else:
                failed_run = True
            mtext = log
            msuffix = MEASURE_SUFFIX.get(r.kind)
            mfile = run_dir / f"{r.deck}.{msuffix}" if msuffix else None
            if mfile is not None and mfile.is_file():
                mtext = mfile.read_text(errors="replace")
            if msuffix and r.measures:
                measures.update(parse_meas_log(mtext, list(r.measures)))
            if res.timed_out:
                messages.append("Xyce timed out")
            elif res.cancelled:
                messages.append("cancelled")
            elif res.error:
                messages.append(res.error)
            if res.timed_out or res.cancelled:
                break
        log_path = run_dir / "xyce.log"
        log_path.write_text("\n".join(logs))
        ok = not failed_run and len(datasets) == n
        messages += errors
        if not ok and not messages:
            messages.append(f"Xyce failed; see {log_path}")
        cross = depends_on_variants(request.measures)  # computed below, not by `.measure`
        missing = [
            m.name for m in request.measures if m.name not in measures and m.name not in cross
        ]
        if ok and missing:
            messages.append(f"measures not produced: {', '.join(missing)}")
        failed = [k for k, v in measures.items() if isinstance(v, str)]
        if failed:
            messages.append(f"measures failed: {', '.join(failed)}")
        measures, why = evaluate_for_backend(
            request, datasets, self.capabilities()["sim.run"].features, measures
        )
        messages += why
        ctx.progress(1.0, "done")
        result = build_result(
            datasets,
            run_dir,
            measures=measures,
            deck_path=run_dir / deck.runs[0].deck if deck.runs else None,
            log_path=log_path,
            messages=messages,
            save=request.save,
            ok=ok,
        )
        result.artifacts += [
            Artifact(kind=ArtifactKind.SPICE, path=str(run_dir / r.deck)) for r in deck.runs[1:]
        ]
        return result
