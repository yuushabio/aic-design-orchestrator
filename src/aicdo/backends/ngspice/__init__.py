"""ngspice backend: `sim.run` through `ngspice -b` with ASCII raw output."""

from __future__ import annotations

import re
from pathlib import Path

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    PdkTable,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.ngspice.deck import NgspiceDeck, build_deck
from aicdo.core import runner
from aicdo.core.binaries import Located, locate_binary, probe_tool
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.pdks.model import available_pdks, load_pdk
from aicdo.sim import (
    Dataset,
    dataset_from_plot,
    parse_ascii_raw,
    parse_meas_log,
    subckt_ports,
)
from aicdo.sim.measure import depends_on_variants, evaluate_for_backend
from aicdo.sim.result import build_result

__all__ = ["NgspiceBackend", "parse_errors"]

_TOOLS = Path.home() / "Workspace" / "tools"
_FATAL = re.compile(
    r"(simulation\(s\) aborted|fatal|singular matrix|timestep too small|"
    r"no convergence|cannot open|could not find|can't find|unknown (subckt|model))",
    re.IGNORECASE,
)


def parse_errors(log: str) -> list[str]:
    """Failure messages from an ngspice log: `Error...` lines (with the offending card that
    follows an `Error on line N` header) and known fatal conditions."""
    lines = log.splitlines()
    out: list[str] = []
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        msg = ""
        if re.match(r"error", s, re.IGNORECASE):
            msg = s
            if re.match(r"error on line \d+", s, re.IGNORECASE):
                nxt = next((x.strip() for x in lines[i + 1 : i + 4] if x.strip()), "")
                msg = f"{s} {nxt}".strip()
        elif _FATAL.search(s) and not s.lower().startswith("warning"):
            msg = s
        if msg and msg not in out:
            out.append(msg)
    return out


class NgspiceBackend(Backend):
    name = "ngspice"
    title = "ngspice"

    def pdk_table(self) -> PdkTable | None:
        """PDKs whose descriptor has a ngspice setup."""
        return {n: None for n in available_pdks() if load_pdk(n).sim_setup("ngspice") is not None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "sim.run": CapabilityInfo(
                features={
                    "analyses": ["op", "dc", "ac", "tran"],
                    "measures": True,
                    "measure_engine": "native",
                    "variants": True,
                    "corners": True,
                    "osdi": True,
                },
                note="ngspice batch mode; ASCII raw output; variants run as `alter` + re-run",
            )
        }

    @staticmethod
    def located(ctx: BackendContext) -> Located:
        return locate_binary(
            ctx.settings.get("binary"),
            "ngspice",
            [str(_TOOLS / "ngspice" / "bin" / "ngspice")],
            label="[backends.ngspice] binary",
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
        version, reason = await probe_tool(loc, ["-v"], r"ngspice[- ](\d+(?:\.\d+)*)")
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
        self, request: SimRequest, ctx: BackendContext, run_dir: Path
    ) -> tuple[NgspiceDeck, Path]:
        """Resolve the netlist and PDK, and build the deck text."""
        net = Path(request.netlist_path)
        net = net if net.is_absolute() else ctx.project_root / net
        if not net.is_file():
            raise FileNotFoundError(f"netlist not found: {net}")
        ports = subckt_ports(net.read_text(errors="replace"), request.top) if request.top else None
        libs: list[tuple[str, str | None]] = []
        includes: list[str] = []
        osdi: list[str] = []
        init: list[str] = []
        if ctx.pdk:
            desc = load_pdk(ctx.pdk, ctx.pdk_root, ctx.pdk_roots)
            setup = desc.sim_setup("ngspice")
            if setup is not None:
                libs = [(str(p), s) for p, s in desc.sim_libs("ngspice", request.corner)]
                for p, _ in libs:
                    if not Path(p).is_file():
                        raise FileNotFoundError(f"PDK model library not found: {p}")
                includes = [str(desc.resolve(i)) for i in setup.includes]
                # Older PDK checkouts lack some OSDI files (e.g. cap_cmom*); skip those and
                # let ngspice report a missing model if a netlist really uses it.
                osdi = [str(desc.resolve(o)) for o in setup.osdi]
                osdi = [o for o in osdi if Path(o).is_file()]
                if setup.osdi and not osdi:
                    raise FileNotFoundError(f"OSDI files not found, e.g. {setup.osdi[0]}")
                init = list(setup.init)
            elif request.corner:
                raise ValueError(f"PDK {desc.name} has no ngspice setup; cannot select a corner")
        elif request.corner:
            raise ValueError("a corner needs a PDK; set the design/project PDK")
        deck = build_deck(
            request,
            str(net.resolve()),
            ports,
            libs=libs,
            includes=includes,
            osdi=osdi,
            init=init,
            title=f"aicdo sim.run {net.stem}" + (f" top={request.top}" if request.top else ""),
        )
        return deck, net

    async def _run(self, request: SimRequest, ctx: BackendContext) -> SimResult:
        binary = self.binary(ctx)
        if binary is None:
            return SimResult(ok=False, messages=["ngspice not found (set backends.ngspice.binary)"])
        run_dir = Path(request.out_dir) if request.out_dir else ctx.run_dir
        if not run_dir.is_absolute():
            run_dir = ctx.project_root / run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
        deck, _net = self._plan(request, ctx, run_dir)
        deck_path = run_dir / "deck.cir"
        deck_path.write_text(deck.text)
        init_path = run_dir / ".spiceinit"
        init_path.unlink(missing_ok=True)
        if deck.spiceinit:
            init_path.write_text(deck.spiceinit)
        for r in deck.runs:
            (run_dir / r.raw).unlink(missing_ok=True)
        log_path = run_dir / "ngspice.log"
        argv = [binary, "-b", str(deck_path)]
        ctx.progress(0.1, "running ngspice")
        res = await runner.run_tool(
            argv,
            cwd=run_dir,
            timeout=self._timeout(ctx),
            log_path=log_path,
            cancel_event=ctx.cancel_event,
        )
        log = log_path.read_text(errors="replace") if log_path.is_file() else ""
        errors = parse_errors(log)
        datasets: list[Dataset] = []
        for r in deck.runs:
            raw = run_dir / r.raw
            if not raw.is_file():
                continue
            try:
                plots = parse_ascii_raw(raw.read_text(errors="replace"))
            except ValueError as exc:
                errors.append(f"{r.raw}: {exc}")
                continue
            if plots:
                ds = dataset_from_plot(plots[-1], r.kind)
                ds.variant = r.variant
                datasets.append(ds)
        cross = depends_on_variants(request.measures)  # computed below, not by `.meas`
        measures = parse_meas_log(log, [m.name for m in request.measures if m.name not in cross])
        # a measure that failed in one analysis (an extra AC run) but has a value is no error
        errors = [
            e
            for e in errors
            if not (
                (m := re.match(r"Error: measure\s+(\w+)\s", e))
                and isinstance(measures.get(m.group(1)), float)
            )
        ]
        messages: list[str] = []
        ok = res.ok and len(datasets) == len(deck.runs)
        if res.timed_out:
            messages.append("ngspice timed out")
        elif res.cancelled:
            messages.append("cancelled")
        elif res.error:
            messages.append(res.error)
        if errors:
            messages += errors
            if len(datasets) < len(deck.runs):
                ok = False
        if not ok and not messages:
            messages.append(f"ngspice exited with code {res.returncode}; see {log_path}")
        missing = [
            m.name for m in request.measures if m.name not in measures and m.name not in cross
        ]
        if ok and missing:
            messages.append(f"measures not produced: {', '.join(missing)}")
        failed = [k for k, v in measures.items() if isinstance(v, str)]
        if failed:
            messages.append(f"measures failed: {', '.join(failed)}")
        features = self.capabilities()["sim.run"].features
        measures, why = evaluate_for_backend(request, datasets, features, measures)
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
