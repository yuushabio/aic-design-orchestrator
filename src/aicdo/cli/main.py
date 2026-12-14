"""aicdo command line. Runs in-process via the Engine, or against a server with --server."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from rich.table import Table
from rich.text import Text
from typer.core import TyperGroup

from aicdo import __version__
from aicdo.cli import render
from aicdo.cli import runtime as rt_mod
from aicdo.cli.params import ParamError, build_request, build_stage_params
from aicdo.cli.runtime import LocalRuntime, RemoteRuntime, Runtime
from aicdo.client import AicdoClientError
from aicdo.core.algolist import (
    UnknownAlgorithm,
    find_entry,
    request_of,
)
from aicdo.core.cleanup import CleanupReport, JobFilter, JobInUse
from aicdo.core.config import ConfigError
from aicdo.core.design import DesignError
from aicdo.core.engine import OperationFailed
from aicdo.core.jobs import Job, JobState
from aicdo.core.project import PROJECT_FILE, Project, find_project
from aicdo.core.router import RoutingError
from aicdo.core.stages import StageError, UnknownAction, UnknownStage, get_stage
from aicdo.ir.abstract import AbstractBlock
from aicdo.ops.catalogue import UnknownOperation, get_op
from aicdo.pdks.names import canonical_pdk
from aicdo.templates import TemplateError, get_template, list_templates, render_template

DEFAULT_PORT = 8790
DEFAULT_HOST = "127.0.0.1"


class DefaultListGroup(TyperGroup):
    """A group whose bare invocation (or unknown first word) means its `list` command."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if not args or (args[0] not in self.commands and args[0] not in ctx.help_option_names):
            args = ["list", *args]
        return super().parse_args(ctx, args)


app = typer.Typer(help="Analog IC Design Orchestrator (AICDO)", no_args_is_help=True)
ops_app = typer.Typer(
    cls=DefaultListGroup, help="List and inspect operations", no_args_is_help=False
)
jobs_app = typer.Typer(
    cls=DefaultListGroup, help="List, inspect, cancel and delete jobs", no_args_is_help=False
)
design_app = typer.Typer(
    cls=DefaultListGroup, help="Create and inspect designs", no_args_is_help=False
)
templates_app = typer.Typer(help="Netlist templates to start designs from", no_args_is_help=True)
stage_app = typer.Typer(help="Run one flow stage on a design", no_args_is_help=True)
flow_app = typer.Typer(help="Run several flow stages in order", no_args_is_help=True)
plugins_app = typer.Typer(
    cls=DefaultListGroup, help="List and reload plugins", no_args_is_help=False
)
plugin_app = typer.Typer(help="Create plugins", no_args_is_help=True)
backends_app = typer.Typer(
    cls=DefaultListGroup, help="List, probe and inspect backends", no_args_is_help=False
)
routers_app = typer.Typer(
    cls=DefaultListGroup,
    help="The routers the Routing stage offers: plugins and backends' own engines",
    no_args_is_help=False,
)
placers_app = typer.Typer(
    cls=DefaultListGroup,
    help="The placers the Placing stage offers: plugins and backends' own engines",
    no_args_is_help=False,
)
app.add_typer(backends_app, name="backends")
app.add_typer(routers_app, name="routers")
app.add_typer(placers_app, name="placers")
app.add_typer(plugins_app, name="plugins")
app.add_typer(plugin_app, name="plugin")
app.add_typer(design_app, name="design")
app.add_typer(templates_app, name="templates")
app.add_typer(stage_app, name="stage")
app.add_typer(flow_app, name="flow")
app.add_typer(ops_app, name="ops")
app.add_typer(jobs_app, name="jobs")


@dataclass
class State:
    server: str | None
    token: str | None
    project: Path | None

    def open(self) -> Runtime:
        if self.server:
            return RemoteRuntime(self.server, self.token)
        root = self.project or find_project(Path.cwd())
        if root is None:
            raise CliError(f"no {PROJECT_FILE} found here or above; run `aicdo init` first")
        return LocalRuntime(rt_mod.make_engine(root))


class CliError(Exception):
    pass


@app.callback()
def main(
    ctx: typer.Context,
    server: Annotated[
        str | None,
        typer.Option("--server", envvar="AICDO_SERVER", help="API server URL (client mode)"),
    ] = None,
    token: Annotated[
        str | None,
        typer.Option("--token", envvar="AICDO_API_TOKEN", help="Bearer token for --server"),
    ] = None,
    project: Annotated[
        Path | None,
        typer.Option("--project", help="Project directory (default: nearest aicdo.toml)"),
    ] = None,
) -> None:
    ctx.obj = State(server=server, token=token, project=project)


def _exec(ctx: typer.Context, fn: Callable[[Runtime], Awaitable[int]]) -> None:
    state: State = ctx.obj

    async def go() -> int:
        rt = state.open()
        try:
            return await fn(rt)
        finally:
            await rt.aclose()

    try:
        code = asyncio.run(go())
    except (
        CliError,
        ConfigError,
        ParamError,
        UnknownOperation,
        RoutingError,
        OperationFailed,
        DesignError,
        TemplateError,
        StageError,
        UnknownAlgorithm,
        JobInUse,
    ) as exc:
        render.err.print(
            f"error: {exc.args[0] if isinstance(exc, KeyError) else exc}", markup=False
        )
        raise typer.Exit(1) from None
    except AicdoClientError as exc:
        render.err.print(f"error: {exc}", markup=False)
        raise typer.Exit(1) from None
    except ValidationError as exc:
        render.err.print(f"error: invalid request\n{exc}", markup=False)
        raise typer.Exit(1) from None
    except (OSError, KeyError) as exc:
        render.err.print(f"error: {exc}", markup=False)
        raise typer.Exit(1) from None
    if code:
        raise typer.Exit(code)


@app.command()
def version() -> None:
    """Print the aicdo version."""
    typer.echo(__version__)


@app.command()
def init(
    ctx: typer.Context,
    pdk: Annotated[str, typer.Option("--pdk", help="PDK name")] = "ihp-sg13g2",
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite an existing aicdo.toml")
    ] = False,
    local_config: Annotated[
        bool,
        typer.Option(
            "--local-config",
            help="Also create .aicdo/config.toml for machine-local settings and secrets "
            "(gitignored)",
        ),
    ] = False,
) -> None:
    """Write aicdo.toml in the current (or --project) directory."""
    state: State = ctx.obj
    root = state.project or Path.cwd()
    root.mkdir(parents=True, exist_ok=True)
    path = root / PROJECT_FILE
    if path.exists() and not force:
        if not local_config:
            render.err.print(f"error: {path} exists (use --force)", markup=False)
            raise typer.Exit(1)
        render.line(f"kept existing {path}")
    else:
        _write_project_file(path, pdk)
    if local_config:
        _write_local_config(root)


_LOCAL_CONFIG = """\
# Machine-local aicdo settings; overrides aicdo.toml. Keep secrets here.

# pdk_root = "/path/to/PDKs"

# [pdk_roots]
# ihp-sg13g2 = "/path/to/IHP-Open-PDK/ihp-sg13g2"
# sky130A = "/path/to/sky130A"

# [backends.aicl-copilot-studio]
# url = "http://127.0.0.1:8781"
# token = "aicl_..."

# [backends.analace-kernel]
# work_dir = "/path/to/analace-kernel"  # checkout with a .venv, or analace-kernel-headless on PATH

# [backends.klayout]
# binary = "/usr/bin/klayout"

# [server]
# token = "change-me"
# host = "127.0.0.1"
# port = 8790
"""


def _write_local_config(root: Path) -> None:
    d = root / ".aicdo"
    cfg = d / "config.toml"
    if cfg.exists():
        render.line(f"kept existing {cfg}")
        return
    d.mkdir(parents=True, exist_ok=True)
    ignore = d / ".gitignore"
    ignore.write_text("*\n")
    fd = os.open(cfg, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(_LOCAL_CONFIG)
    cfg.chmod(0o600)
    render.line(f"wrote {cfg}")
    render.line(f"wrote {ignore}")


def _write_project_file(path: Path, pdk: str) -> None:
    path.write_text(
        f'pdk = "{pdk}"\n'
        '# pdk_root = "/path/to/pdk"\n\n'
        "[defaults]  # preferred backend per domain\n"
        '# layout = "klayout"\n'
        '# verify = "klayout"\n\n'
        "# [backends.klayout]\n"
        '# python = "/path/to/venv/bin/python"  # run in a separate worker process\n\n'
        "# [server]\n"
        '# token = "change-me"  # require this bearer token (or set AICDO_API_TOKEN)\n'
    )
    render.line(f"wrote {path}")


def _server_binding(
    cfg_server: dict[str, Any], host: str | None, port: int | None
) -> tuple[str, int]:
    """Host/port: CLI option or AICDO_HOST/AICDO_PORT (given as `host`/`port`), then
    `[server] host`/`port` from the config, then the built-in defaults."""
    if host is None:
        raw_host = cfg_server.get("host")
        host = str(raw_host) if raw_host else DEFAULT_HOST
    if port is None:
        raw_port = cfg_server.get("port")
        if raw_port is None:
            port = DEFAULT_PORT
        else:
            try:
                port = int(raw_port)
            except (TypeError, ValueError):
                raise ConfigError(
                    f"config error: [server] port must be an integer, got {raw_port!r}"
                ) from None
            if not 0 < port < 65536:
                raise ConfigError(f"config error: [server] port out of range: {port}")
    return host, port


@app.command()
def serve(
    ctx: typer.Context,
    host: Annotated[
        str | None,
        typer.Option(
            "--host",
            envvar="AICDO_HOST",
            help=f"Bind address (else [server] host, else {DEFAULT_HOST})",
        ),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(
            "--port",
            envvar="AICDO_PORT",
            help=f"Port (else [server] port, else {DEFAULT_PORT})",
        ),
    ] = None,
    reload: Annotated[bool, typer.Option("--reload")] = False,
) -> None:
    """Run the API server (OpenAPI docs at /api/docs)."""
    import uvicorn

    from aicdo.api import create_app

    state: State = ctx.obj
    root = state.project or find_project(Path.cwd())
    if root is None:
        render.err.print(f"error: no {PROJECT_FILE} found; run `aicdo init` first", markup=False)
        raise typer.Exit(1)
    try:
        project = Project.load(root)  # validate the config before starting the server
        host, port = _server_binding(project.config.server, host, port)
    except ConfigError as exc:
        render.err.print(str(exc), markup=False)
        raise typer.Exit(1) from None
    if reload:
        os.environ["AICDO_PROJECT"] = str(root)
        uvicorn.run("aicdo.api.app:app_factory", factory=True, host=host, port=port, reload=True)
    else:
        uvicorn.run(create_app(project), host=host, port=port)


@backends_app.command("list")
def backends_list(
    ctx: typer.Context,
    probe: Annotated[
        bool, typer.Option("--probe", help="Check that each tool is installed (shows availability)")
    ] = False,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List backends."""

    async def fn(rt: Runtime) -> int:
        infos = await rt.backends(probe)
        if json_:
            render.echo_json([i.model_dump(mode="json") for i in infos])
        else:
            render.out.print(render.backends_table(infos, probe))
            if probe:
                render.print_unavailable_reasons(infos)
        return 0

    _exec(ctx, fn)


def _algorithm_list(
    ctx: typer.Context, stage: str, design: str | None, placement_from: str | None,
    show: str | None, json_: bool,
) -> None:
    async def fn(rt: Runtime) -> int:
        entries = await rt.stage_algorithms(stage, design, placement_from)
        if show:
            e = find_entry(entries, show)
            if json_:
                render.echo_json(e.model_dump(mode="json"))
            else:
                render.out.print(f"{e.id}: {e.title} ({e.group})", markup=False)
                if e.host:
                    render.out.print(f"runs in: {e.host}", markup=False)
                if e.description:
                    render.out.print(e.description, markup=False)
                render.out.print(render.algorithm_options_table(e))
        elif json_:
            render.echo_json([e.model_dump(mode="json", exclude={"compat"}) for e in entries])
        else:
            render.out.print(render.algorithm_entries_table(entries, design is not None))
        return 0

    _exec(ctx, fn)


@routers_app.command("list")
def routers_list(
    ctx: typer.Context,
    design: Annotated[
        str | None, typer.Option("--design", "-d", help="Judge which can route this design")
    ] = None,
    placement_from: Annotated[
        str | None, typer.Option("--placement-from", help="job id or `current` (with --design)")
    ] = None,
    show: Annotated[
        str | None, typer.Option("--show", help="Router id: show its options")
    ] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List the routers: `maze` (a plugin; runs on the backend that hosts it) and engines
    (`ATLAS_ROUTER@analace-kernel`). Ids are what `--router` takes."""
    _algorithm_list(ctx, "routing", design, placement_from, show, json_)


@placers_app.command("list")
def placers_list(
    ctx: typer.Context,
    design: Annotated[
        str | None, typer.Option("--design", "-d", help="Judge which can place this design")
    ] = None,
    show: Annotated[
        str | None, typer.Option("--show", help="Placer id: show its options")
    ] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List the placers: `rows` (a plugin; runs on the backend that hosts it) and engines
    (`RCA_PLACER@analace-kernel`). Ids are what `--placer` takes."""
    _algorithm_list(ctx, "placing", design, None, show, json_)


def _stage_of_op(op: str) -> str | None:
    from aicdo.core.stages import all_stages

    return next((s.id for s in all_stages() for a in s.actions if a.op == op), None)


async def _pick_algorithm(
    rt: Runtime, stage: str, ref: str, design: str | None, backend: str | None,
    params: dict[str, Any],
) -> tuple[str | None, dict[str, Any]]:
    """`--router` / `--placer` ref -> the backend that runs it and the `router` / `placer` param.
    A `--backend` that disagrees with the entry is an error, never silently overridden."""
    entry = find_entry(await rt.stage_algorithms(stage, design), ref)
    if not entry.available:
        raise CliError(f"{entry.id} is unavailable: {entry.reason}")
    host, extra = request_of(entry)
    if backend and backend != host:
        raise CliError(f"{entry.id} runs on {host}, not {backend}; drop --backend")
    return host, {**params, **extra}


@backends_app.command("probe")
def backends_probe(
    ctx: typer.Context,
    backend: Annotated[str, typer.Argument(help="Backend name, e.g. aicl-copilot-studio")],
    json_: Annotated[bool, typer.Option("--json", hidden=True, help="Always JSON")] = True,
) -> None:
    """Probe one backend and print its details as JSON (for aicl-copilot-studio: runner status).

    An unavailable backend also gets its reason (searched places, config source) on stderr."""

    async def fn(rt: Runtime) -> int:
        infos = [i for i in await rt.backends(True) if i.name == backend]
        if not infos:
            raise CliError(f"unknown backend {backend!r}")
        render.echo_json(infos[0].model_dump(mode="json", include={"name", "probe", "error"}))
        why = render.unavailable_reason(infos[0])
        if why:
            render.err.print(Text(f"{backend} is unavailable:\n{why}"))
        return 0

    _ = json_
    _exec(ctx, fn)


@backends_app.command("algorithms")
def backends_algorithms(
    ctx: typer.Context,
    backend: Annotated[str, typer.Argument(help="Backend name, e.g. aicl-copilot-studio")],
    kind: Annotated[
        str | None, typer.Option("--kind", "-k", help="placer or router (default: both)")
    ] = None,
    name: Annotated[
        str | None, typer.Option("--name", "-n", help="Show this algorithm's option table")
    ] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List the placers and routers a backend offers, with their options."""

    async def fn(rt: Runtime) -> int:
        if kind not in (None, "placer", "router"):
            raise CliError(f"--kind must be placer or router, not {kind!r}")
        kinds = [kind] if kind else ["placer", "router"]
        rows = [(k, a) for k in kinds for a in await rt.algorithms(backend, k)]
        if name:
            rows = [(k, a) for k, a in rows if name.lower() in (a.name.lower(), a.label.lower())]
            if not rows:
                raise CliError(f"{backend} offers no algorithm {name!r}")
        if json_:
            render.echo_json([{"kind": k, **a.model_dump(mode="json")} for k, a in rows])
        elif name:
            for k, a in rows:
                render.out.print(f"{k} {a.name}: {a.description}")
                render.out.print(render.algorithm_options_table(a))
        else:
            render.out.print(render.algorithms_table(rows))
        return 0

    _exec(ctx, fn)


@ops_app.command("list")
def ops_list(
    ctx: typer.Context,
    domain: Annotated[
        str | None, typer.Argument(help="Only this domain (layout, verify, ...)")
    ] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List operations."""

    async def fn(rt: Runtime) -> int:
        ops = await rt.ops(domain)
        if json_:
            render.echo_json([o.model_dump(mode="json") for o in ops])
        else:
            render.out.print(render.ops_table(ops))
        return 0

    _exec(ctx, fn)


@ops_app.command("show")
def ops_show(
    ctx: typer.Context, op: str, json_: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Show an operation's request and result fields."""

    async def fn(rt: Runtime) -> int:
        info = await rt.op(op)
        if json_:
            render.echo_json(info.model_dump(mode="json"))
        else:
            render.line(f"{info.name}: {info.summary}", "bold")
            render.out.print(render.schema_table(info.request, "Request"))
            render.out.print(render.schema_table(info.result, "Result"))
        return 0

    _exec(ctx, fn)


@app.command()
def explain(
    ctx: typer.Context,
    op: str,
    backend: Annotated[str | None, typer.Option("--backend", "-b")] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show which backend would run OP and why."""

    async def fn(rt: Runtime) -> int:
        d = await rt.explain(op, backend)
        if json_:
            render.echo_json(d.model_dump(mode="json"))
        else:
            render.decision_view(d)
        return 0

    _exec(ctx, fn)


async def _follow(rt: Runtime, job: Job, json_: bool, no_wait: bool = False) -> int:
    """Stream a started job to the terminal and return the exit code."""
    if no_wait and rt.remote:
        if json_:
            render.echo_json(job.model_dump(mode="json"))
        else:
            render.line(job.id)
        return 0
    if not json_:
        render.line(f"job {job.id} on {job.backend}", "bold")
    async for ev in rt.events(job.id):
        if not json_:
            render.event_line(ev)
    job = await rt.job(job.id)
    if json_:
        render.echo_json(job.model_dump(mode="json"))
    else:
        render.job_view(job)
    return 0 if job.state == JobState.SUCCEEDED else 1


@design_app.command("new")
def design_new(
    ctx: typer.Context,
    name: str,
    netlist: Annotated[Path | None, typer.Option("--netlist", "-n", help="SPICE file")] = None,
    pdk: Annotated[
        str | None, typer.Option("--pdk", help="PDK of the design (default: the project's)")
    ] = None,
    top: Annotated[
        str | None, typer.Option("--top", help="Top cell (default: detected from the netlist)")
    ] = None,
    template: Annotated[
        str | None,
        typer.Option(
            "--template", "-t", help="Start from a netlist template (see `aicdo templates list`)"
        ),
    ] = None,
    netlist_file: Annotated[
        str | None,
        typer.Option(
            "--netlist-file",
            help="With --template: file name of the design's netlist (default <template>.sp)",
        ),
    ] = None,
) -> None:
    """Create a design, optionally from a SPICE netlist file or a netlist template."""

    async def fn(rt: Runtime) -> int:
        text = netlist.read_text() if netlist is not None else None
        render.design_view(await rt.design_new(name, pdk, top, text, template, netlist_file))
        return 0

    _exec(ctx, fn)


@templates_app.command("list")
def templates_list(
    pdk: Annotated[str | None, typer.Option("--pdk", help="Mark support for this PDK")] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List the netlist templates (the catalogue shipped with aicdo, no server needed)."""
    name = canonical_pdk(pdk) if pdk else None
    items = list_templates()
    if json_:
        render.echo_json([t.model_dump(mode="json") for t in items])
        return
    table = Table("id", "name", "category", "testbench", "pdks", *(["supported"] if name else []))
    for t in items:
        row = [t.id, t.name, t.category, t.testbench, ", ".join(t.pdks)]
        if name:
            row.append("yes" if name in t.pdks else "NO")
        table.add_row(*row)
    render.out.print(table)


@templates_app.command("show")
def templates_show(
    template_id: str,
    pdk: Annotated[str | None, typer.Option("--pdk", help="PDK to render for")] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Print a template's netlist for a PDK (default: its first supported PDK)."""
    try:
        t = get_template(template_id)
        r = render_template(template_id, pdk or t.pdks[0])
    except TemplateError as exc:
        render.err.print(f"error: {exc}", markup=False)
        raise typer.Exit(1) from None
    if json_:
        render.echo_json(r.model_dump(mode="json"))
        return
    render.out.print(r.text, markup=False, highlight=False, end="")


@design_app.command("list")
def design_list(ctx: typer.Context, json_: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List designs."""

    async def fn(rt: Runtime) -> int:
        designs = await rt.design_list()
        if json_:
            render.echo_json([d.model_dump(mode="json") for d in designs])
        else:
            render.out.print(render.designs_table(designs))
        return 0

    _exec(ctx, fn)


@design_app.command("show")
def design_show(
    ctx: typer.Context, name: str, json_: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Show a design and the state of its stages."""

    async def fn(rt: Runtime) -> int:
        d = await rt.design_get(name)
        if json_:
            render.echo_json(d.model_dump(mode="json"))
        else:
            render.design_view(d)
        return 0

    _exec(ctx, fn)


@design_app.command("abstract")
def design_abstract(
    ctx: typer.Context,
    name: str,
    cell: Annotated[
        str | None, typer.Option("--cell", "-c", help="Cell in the GDS (the abstract's name)")
    ] = None,
    gds: Annotated[Path | None, typer.Option("--gds", help="GDS file holding the cell")] = None,
    netlist: Annotated[
        Path | None, typer.Option("--netlist", "-n", help="SPICE/CDL file with its subcircuit")
    ] = None,
    subckt: Annotated[
        str | None, typer.Option("--subckt", help="Subcircuit, when its name differs from CELL")
    ] = None,
    port: Annotated[
        list[str] | None,
        typer.Option("--port", "-p", help="SUBCKT_PORT=GDS_PIN for names that differ (repeatable)"),
    ] = None,
    from_design: Annotated[
        str | None,
        typer.Option("--from-design", help="Use another design's GDS layout and netlist"),
    ] = None,
    replace: Annotated[bool, typer.Option("--replace", help="Import again if it exists")] = False,
    design: Annotated[
        str | None,
        typer.Option("--design", help="Editor design name (default: CELL__PROCESS)"),
    ] = None,
    no_taps: Annotated[
        bool,
        typer.Option("--no-taps", help="The cell has transistors but no taps: LVS goes flat"),
    ] = False,
    clear: Annotated[bool, typer.Option("--clear", help="Remove all abstracts")] = False,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Declare layouts made elsewhere as abstract blocks.

    The AICL cell stage places and routes them as fixed cells.

    Without --cell/--gds/--from-design the current abstracts are listed.

    A block replaces an earlier one of the same cell.
    """

    async def fn(rt: Runtime) -> int:
        update: list[AbstractBlock] | None = None
        if cell or gds or from_design:
            if cell is None and from_design is None:
                raise typer.BadParameter("give --cell (or --from-design)")
            ports: dict[str, str] = {}
            for item in port or []:
                key, sep, val = item.partition("=")
                if not sep or not key or not val:
                    raise typer.BadParameter(f"--port wants SUBCKT_PORT=GDS_PIN, got {item!r}")
                ports[key] = val
            try:
                update = [
                    AbstractBlock(
                        cell=cell or str(from_design),
                        subckt=subckt,
                        gds_path=str(gds.resolve()) if gds else None,
                        netlist_path=str(netlist.resolve()) if netlist else None,
                        ports=ports,
                        from_design=from_design,
                        replace=replace,
                        design=design,
                        taps=False if no_taps else None,
                    )
                ]
            except ValidationError as exc:
                raise typer.BadParameter(str(exc.errors()[0]["msg"])) from None
        d = await rt.design_abstracts(name, update, clear)
        if json_:
            render.echo_json([b.model_dump(mode="json") for b in d.abstracts])
        else:
            for b in d.abstracts:
                src = f"design {b.from_design}" if b.from_design else b.gds_path
                render.line(f"{b.cell}  {src}" + (f"  ports {b.ports}" if b.ports else ""))
            if not d.abstracts:
                render.line("no abstracts")
        return 0

    _exec(ctx, fn)


@design_app.command("delete")
def design_delete(
    ctx: typer.Context,
    name: str,
    jobs: Annotated[
        bool, typer.Option("--jobs", help="Also delete the design's jobs and run directories")
    ] = False,
) -> None:
    """Delete a design and its files (and, with --jobs, its jobs)."""

    async def fn(rt: Runtime) -> int:
        report = await rt.design_delete(name, jobs)
        render.line(f"deleted {name}")
        if report is not None:
            _print_cleanup(report)
        return 0

    _exec(ctx, fn)


@stage_app.command("run")
def stage_run(
    ctx: typer.Context,
    design: str,
    stage: str,
    action: Annotated[
        str | None,
        typer.Option("--action", "-a", help="Action of the stage (default: the stage's default)"),
    ] = None,
    backend: Annotated[
        str | None,
        typer.Option("--backend", "-b", help="Backend to run on (default: chosen automatically)"),
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("-p", "--param", help="key=value (JSON values accepted)")
    ] = None,
    placer: Annotated[
        str | None,
        typer.Option("--placer", help="Placing: a placer id (see `placers list`), e.g. rows"),
    ] = None,
    router: Annotated[
        str | None,
        typer.Option(
            "--router",
            help="Routing: a router id (see `routers list`), e.g. maze or atlas@analace-kernel",
        ),
    ] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
    no_wait: Annotated[bool, typer.Option("--no-wait")] = False,
) -> None:
    """Run STAGE (netlist, cell, placing, routing, verification, simulation, generation)."""

    async def fn(rt: Runtime) -> int:
        nonlocal backend
        params = _stage_params(stage, action, param or [])
        if placer or router:
            if (stage, bool(placer)) not in (("placing", True), ("routing", False)):
                raise CliError("--placer belongs to the placing stage, --router to routing")
            backend, params = await _pick_algorithm(
                rt, stage, placer or router or "", design, backend, params
            )
        job = await rt.stage_run(design, stage, action, backend, params)
        return await _follow(rt, job, json_, no_wait)

    _exec(ctx, fn)


@flow_app.command("run")
def flow_run(
    ctx: typer.Context,
    design: str,
    stages: Annotated[
        str | None,
        typer.Option(
            "--stages", "-s", help="Comma list of stage[:action]; default cell,placing,routing"
        ),
    ] = None,
    backend: Annotated[
        list[str] | None, typer.Option("-b", "--backend", help="stage=backend (repeatable)")
    ] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
    no_wait: Annotated[bool, typer.Option("--no-wait")] = False,
) -> None:
    """Run a flow: the chosen stages in order, stopping at the first failure."""

    async def fn(rt: Runtime) -> int:
        backends: dict[str, str] = {}
        for item in backend or []:
            key, sep, val = item.partition("=")
            if not sep:
                raise CliError(f"--backend expects stage=backend, got {item!r}")
            backends[key] = val
        names = [s.strip() for s in stages.split(",") if s.strip()] if stages else None
        job = await rt.flow_run(design, names, backends)
        return await _follow(rt, job, json_, no_wait)

    _exec(ctx, fn)


def _stage_params(stage: str, action: str | None, items: list[str]) -> dict[str, Any]:
    """`-p` items of `stage run`, nested and typed by the action's request model."""
    op = None
    with contextlib.suppress(UnknownStage, UnknownAction):  # the run reports an unknown stage
        op = get_stage(stage).action(action).op
    return build_stage_params(get_op(op).request_model if op else None, items)


def _kv_params(items: list[str]) -> dict[str, Any]:
    import json

    out: dict[str, Any] = {}
    for item in items:
        key, sep, val = item.partition("=")
        if not sep:
            raise CliError(f"-p expects key=value, got {item!r}")
        try:
            out[key] = json.loads(val)
        except ValueError:
            out[key] = val
    return out


def _port_map(items: list[str], what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        key, sep, val = item.partition("=")
        if not sep or not key:
            raise CliError(f"--{what} expects PORT=VALUE, got {item!r}")
        out[key] = val
    return out


@app.command()
def sim(
    ctx: typer.Context,
    design: Annotated[
        str | None, typer.Argument(help="Design to simulate (its netlist), or use --netlist")
    ] = None,
    testbench: Annotated[
        str | None, typer.Option("--testbench", "-t", help="Testbench kind (see --list)")
    ] = None,
    role: Annotated[
        list[str] | None,
        typer.Option("--role", help="PORT=ROLE, e.g. inp=input+ (default: guessed from the name)"),
    ] = None,
    bias: Annotated[
        list[str] | None,
        typer.Option(
            "--bias",
            help="PORT=VALUE of a bias port: v:0.6 (voltage, also a bare number) or i:10u "
            "(current into the port); gives the port its role",
        ),
    ] = None,
    extra: Annotated[
        list[str] | None,
        typer.Option(
            "--extra",
            help="Extra port NODE:KIND:SPEC, repeatable: a source or load on a port or an "
            "internal net. KIND v, i (dc=, ac=, pulse(...)/sin(...)/pwl(...), ref=, name=) or "
            "r, c, l (a value, ref=). E.g. vbn:v:dc=0.6, vb:i:10u, out:c:1p, out:r:10k,ref=vss",
        ),
    ] = None,
    target: Annotated[
        list[str] | None,
        typer.Option(
            "--target", help="METRIC=SPEC the result is checked against: >=40, <1n, 20..30"
        ),
    ] = None,
    tb_param: Annotated[
        list[str] | None,
        typer.Option("--tb-param", help="NAME=VALUE parameter of the testbench, e.g. vdd=1.8"),
    ] = None,
    netlist: Annotated[
        Path | None, typer.Option("--netlist", help="SPICE file instead of the design's netlist")
    ] = None,
    top: Annotated[str | None, typer.Option("--top", help="Top subcircuit")] = None,
    backend: Annotated[str | None, typer.Option("--backend", "-b")] = None,
    show: Annotated[
        bool, typer.Option("--show", help="Print the generated request and do not run")
    ] = False,
    list_: Annotated[bool, typer.Option("--list", help="List the testbench kinds")] = False,
    json_: Annotated[bool, typer.Option("--json")] = False,
    no_wait: Annotated[bool, typer.Option("--no-wait")] = False,
) -> None:
    """Simulate a netlist with a generated testbench (kind + port roles + parameters).

    The ports of the top subcircuit get a role from their name (vdd, vss, in, out, vb, clk, ...)
    unless --role says otherwise. The generated sources, analyses and measures are the same
    `sim.run` request the web testbench builder makes.
    """
    from aicdo.ir.netlist import parse_spice
    from aicdo.sim import testbench as tb
    from aicdo.sim.deck import internal_nets

    async def fn(rt: Runtime) -> int:
        if list_:
            group = ""
            for k in tb.kinds():
                if k.group != group:
                    group = k.group
                    render.line(f"{group}")
                needs = ", ".join(
                    f"{s.label.lower()}{'*' if s.required else ''}" for s in k.slots[:-5]
                )
                render.line(f"  {k.id:12} {k.label} ({needs})")
                shown = ", ".join(m.label for m in k.metrics if not m.when)
                render.line(f"  {'':12} {k.summary}")
                if shown:
                    render.line(f"  {'':12} reports: {shown}")
            render.line("* = required. Roles: " + ", ".join(tb.ROLES) + " (bias: --bias p=i:10u)")
            return 0
        if testbench is None:
            raise CliError("give --testbench KIND (aicdo sim --list shows the kinds)")
        if netlist is None and design is None:
            raise CliError("give a DESIGN or --netlist FILE")
        if netlist is not None:
            text = netlist.read_text(errors="replace")
            dtop = top
        else:
            assert design is not None
            text = await rt.design_netlist(design)
            dtop = top or (await rt.design_get(design)).top
        subckts = parse_spice(text).subckts
        chosen = next((s for s in subckts if dtop and s.name.lower() == dtop.lower()), None)
        if chosen is None and len(subckts) == 1:
            chosen = subckts[0]
        if chosen is None:
            raise CliError(
                "no top subcircuit: give --top (subcircuits: "
                f"{', '.join(s.name for s in subckts) or 'none'})"
            )
        try:
            extras = [tb.parse_extra(x) for x in extra or []]
        except tb.TestbenchError as exc:
            raise CliError(str(exc)) from None
        roles = tb.guess_roles(list(chosen.ports))
        for port, r in _port_map(role or [], "role").items():
            if port not in roles:
                raise CliError(f"--role: {port!r} is not a port of {chosen.name} ({chosen.ports})")
            roles[port] = r
        try:
            gen = tb.generate(
                testbench,
                roles,
                _port_map(tb_param or [], "tb-param"),
                _port_map(bias or [], "bias"),
                extras,
                internal_nets(text, chosen.name),
            )
        except tb.TestbenchError as exc:
            raise CliError(str(exc)) from None
        for w in gen.warnings:
            render.err.print(f"warning: {w}", markup=False)
        body: dict[str, Any] = {**gen.request, "top": chosen.name}
        if target:
            for metric, spec in _port_map(target, "target").items():
                try:
                    tb.check_target(0.0, spec)  # a malformed spec fails here, not in the UI
                except tb.TestbenchError as exc:
                    raise CliError(str(exc)) from None
                body["testbench"] = {
                    **body["testbench"],
                    "targets": {**body["testbench"].get("targets", {}), metric: spec},
                }
        if netlist is not None:
            body["netlist_path"] = str(netlist.resolve())
        if show:
            render.echo_json(body)
            return 0
        if netlist is not None:
            job = await rt.submit("sim.run", body, backend)
        else:
            assert design is not None
            job = await rt.stage_run(design, "simulation", None, backend, body)
        return await _follow(rt, job, json_, no_wait)

    _exec(ctx, fn)


@app.command()
def run(
    ctx: typer.Context,
    op: str,
    backend: Annotated[str | None, typer.Option("--backend", "-b")] = None,
    param: Annotated[
        list[str] | None,
        typer.Option("-p", "--param", help="key=value (dotted keys nest, JSON values accepted)"),
    ] = None,
    file: Annotated[
        Path | None, typer.Option("-f", "--file", help="Request as YAML or JSON")
    ] = None,
    placer: Annotated[
        str | None, typer.Option("--placer", help="layout.place: a placer id, e.g. rows")
    ] = None,
    router: Annotated[
        str | None,
        typer.Option(
            "--router", help="layout.route: a router id, e.g. maze or atlas@analace-kernel"
        ),
    ] = None,
    json_: Annotated[bool, typer.Option("--json", help="Print the final job as JSON")] = False,
    no_wait: Annotated[
        bool, typer.Option("--no-wait", help="Submit and return the job id")
    ] = False,
) -> None:
    """Run an operation, streaming progress and logs, then print the result.

    `--router` / `--placer` take an id of `aicdo routers list` / `aicdo placers list`; the
    request then goes to the backend that runs it (do not combine with `--backend`)."""

    async def fn(rt: Runtime) -> int:
        nonlocal backend
        body = build_request(get_op(op).request_model, file, param or [])
        if placer or router:
            stage = _stage_of_op(op)
            if stage is None or (op, bool(placer)) not in (
                ("layout.place", True),
                ("layout.route", False),
            ):
                raise CliError("--placer belongs to layout.place, --router to layout.route")
            backend, body = await _pick_algorithm(
                rt, stage, placer or router or "", None, backend, body
            )
        job = await rt.submit(op, body, backend)
        return await _follow(rt, job, json_, no_wait)

    _exec(ctx, fn)


@jobs_app.command("list")
def jobs_list(
    ctx: typer.Context,
    state: Annotated[JobState | None, typer.Option("--state")] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List jobs."""

    async def fn(rt: Runtime) -> int:
        jobs = await rt.jobs(state)
        if json_:
            render.echo_json([j.model_dump(mode="json") for j in jobs])
        else:
            render.out.print(render.jobs_table(jobs))
        return 0

    _exec(ctx, fn)


@jobs_app.command("show")
def jobs_show(
    ctx: typer.Context, job_id: str, json_: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Show a job."""

    async def fn(rt: Runtime) -> int:
        job = await rt.job(job_id)
        if json_:
            render.echo_json(job.model_dump(mode="json"))
        else:
            render.job_view(job, show_request=True)
        return 0

    _exec(ctx, fn)


@jobs_app.command("cancel")
def jobs_cancel(ctx: typer.Context, job_id: str) -> None:
    """Cancel a running job."""

    async def fn(rt: Runtime) -> int:
        ok = await rt.cancel(job_id)
        render.line(f"cancelled {job_id}" if ok else f"{job_id} already finished")
        return 0 if ok else 1

    _exec(ctx, fn)


_DURATION = re.compile(r"^(\d+)\s*([smhdw])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_older_than(text: str) -> str:
    """`7d`, `12h`, `30m`, `2w` (ago, from now) or an ISO 8601 date/time -> ISO timestamp (UTC)."""
    t = text.strip()
    if m := _DURATION.match(t):
        delta = timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})
        return (datetime.now(UTC) - delta).isoformat()
    try:
        when = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        raise CliError(
            f"--older-than: {text!r} is neither a duration (7d, 12h, 30m) nor an ISO date"
        ) from None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).isoformat()


def _human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _print_cleanup(report: CleanupReport) -> None:
    verb = "would delete" if report.dry_run else "deleted"
    n = len(report.deleted)
    render.line(f"{verb} {n} job{'s' if n != 1 else ''} ({_human_bytes(report.bytes)})")
    for jid in report.deleted:
        render.line(f"  {jid}")
    if report.skipped:
        render.line(f"kept {len(report.skipped)}:")
        for sk in report.skipped:
            render.line(f"  {sk.id}: {sk.reason}")


@jobs_app.command("clear")
def jobs_clear(
    ctx: typer.Context,
    design: Annotated[
        str | None, typer.Option("--design", "-d", help="Only jobs of this design")
    ] = None,
    stage: Annotated[
        str | None, typer.Option("--stage", "-s", help="Only jobs of this stage")
    ] = None,
    failed: Annotated[
        bool, typer.Option("--failed", help="Only failed and cancelled jobs")
    ] = False,
    older_than: Annotated[
        str | None,
        typer.Option("--older-than", help="Only jobs older than this: 7d, 12h, 30m or an ISO date"),
    ] = None,
    all_: Annotated[
        bool, typer.Option("--all", help="Every finished job (required when no other filter)")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Only show what would be deleted")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation")] = False,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Delete finished jobs and their run directories.

    Jobs a design still uses and running jobs are kept and listed with the reason.

    A design uses its current layout, a stage's last job, a placement another run routed.
    """
    if not (design or stage or failed or older_than or all_):
        raise typer.BadParameter(
            "give a filter (--design, --stage, --failed, --older-than) or --all"
        )
    try:
        older = parse_older_than(older_than) if older_than else None
    except CliError as exc:
        render.err.print(f"error: {exc}", markup=False)
        raise typer.Exit(1) from None
    filt = JobFilter(
        design=design,
        stage=stage,
        states=[JobState.FAILED, JobState.CANCELLED] if failed else None,
        older_than=older,
    )

    async def fn(rt: Runtime) -> int:
        preview = await rt.jobs_clear(filt, True)
        if dry_run:
            if json_:
                render.echo_json(preview.model_dump(mode="json"))
            else:
                _print_cleanup(preview)
            return 0
        if not preview.deleted:
            if json_:
                render.echo_json(preview.model_dump(mode="json"))
            else:
                render.line("nothing to delete")
                for sk in preview.skipped:
                    render.line(f"  kept {sk.id}: {sk.reason}")
            return 0
        if not yes:
            _print_cleanup(preview)
            if not typer.confirm(f"Delete {len(preview.deleted)} job(s)?", default=False):
                render.line("aborted")
                return 1
        report = await rt.jobs_clear(filt, False)
        if json_:
            render.echo_json(report.model_dump(mode="json"))
        else:
            _print_cleanup(report)
        return 0

    _exec(ctx, fn)


@jobs_app.command("rm")
def jobs_rm(ctx: typer.Context, job_id: str) -> None:
    """Delete one finished job and its run directory (refused when a design still uses it)."""

    async def fn(rt: Runtime) -> int:
        freed = await rt.job_delete(job_id)
        render.line(f"deleted {job_id} ({_human_bytes(freed)})")
        return 0

    _exec(ctx, fn)


@jobs_app.command("logs")
def jobs_logs(
    ctx: typer.Context,
    job_id: str,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Stream until the job ends")
    ] = False,
) -> None:
    """Print a job's log lines."""

    async def fn(rt: Runtime) -> int:
        if follow:
            async for ev in rt.events(job_id):
                if ev.kind == "log":
                    render.line(str(ev.data.get("line", "")))
        else:
            for ln in (await rt.job(job_id)).log_lines:
                render.line(ln)
        return 0

    _exec(ctx, fn)


# ---------------------------------------------------------------- plugins and bench


@plugins_app.command("list")
def plugins_list(
    ctx: typer.Context,
    kind: Annotated[str | None, typer.Option("--kind", "-k", help="placer, router, ...")] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List placers, routers and constraint finders (broken ones show their error)."""

    async def fn(rt: Runtime) -> int:
        infos = await rt.plugins(kind)
        if json_:
            render.echo_json([i.model_dump(mode="json") for i in infos])
        else:
            render.out.print(render.plugins_table(infos))
        return 0

    _exec(ctx, fn)


@plugins_app.command("reload")
def plugins_reload(
    ctx: typer.Context, json_: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Re-scan plugin sources and re-import changed files."""

    async def fn(rt: Runtime) -> int:
        infos = await rt.plugins_reload()
        if json_:
            render.echo_json([i.model_dump(mode="json") for i in infos])
        else:
            render.out.print(render.plugins_table(infos))
        return 0

    _exec(ctx, fn)


@plugin_app.command("new")
def plugin_new(
    ctx: typer.Context,
    kind: Annotated[str, typer.Argument(help="placer, router or constraint_finder")],
    name: str,
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file")] = False,
) -> None:
    """Write a commented, working template to <project>/plugins/NAME.py."""
    from aicdo.plugins.templates import TEMPLATES, write_template

    state: State = ctx.obj
    try:
        if state.server:
            raise CliError("`plugin new` writes into a local project; do not pass --server")
        root = state.project or find_project(Path.cwd())
        if root is None:
            raise CliError(f"no {PROJECT_FILE} found here or above; run `aicdo init` first")
        if kind not in TEMPLATES:
            raise CliError(f"unknown kind {kind!r}; templates: {', '.join(TEMPLATES)}")
        path = write_template(root, kind, name, force)
    except (CliError, ValueError, FileExistsError) as exc:
        render.err.print(f"error: {exc}", markup=False)
        raise typer.Exit(1) from None
    render.line(f"wrote {path}")
    render.line("edit it, then check with: aicdo plugins list")


def _opt_map(items: list[str], what: str) -> dict[str, dict[str, Any]]:
    """`NAME.key=value` -> {NAME: {key: value}}."""
    out: dict[str, dict[str, Any]] = {}
    for item in items:
        left, sep, val = item.partition("=")
        plugin_name, dot, key = left.rpartition(".")
        if not sep or not dot or not plugin_name:
            raise CliError(f"--{what}-opt expects NAME.key=value, got {item!r}")
        out.setdefault(plugin_name, {}).update(_kv_params([f"{key}={val}"]))
    return out


def _split(value: str | None) -> list[str] | None:
    return [x.strip() for x in value.split(",") if x.strip()] if value else None


@app.command()
def bench(
    ctx: typer.Context,
    placers: Annotated[str | None, typer.Option(help="Comma list (default: all placers)")] = None,
    routers: Annotated[
        str | None, typer.Option(help="Comma list (default: none, placement only)")
    ] = None,
    designs: Annotated[str | None, typer.Option(help="Comma list (default: all designs)")] = None,
    out_dir: Annotated[
        Path | None, typer.Option("--out", help="Write bench.csv and bench.md here")
    ] = None,
    backend: Annotated[
        str | None,
        typer.Option(
            "--backend", "-b", help="Run plain plugin names on this backend (default: their host)"
        ),
    ] = None,
    placer_opt: Annotated[
        list[str] | None, typer.Option("--placer-opt", help="NAME.key=value (repeatable)")
    ] = None,
    router_opt: Annotated[
        list[str] | None, typer.Option("--router-opt", help="NAME.key=value (repeatable)")
    ] = None,
    verify: Annotated[
        bool | None,
        typer.Option(
            "--verify/--no-verify",
            help="Add drc_violations and lvs_match (KLayout) for routed cases; "
            "default: on when klayout is available",
        ),
    ] = None,
    json_: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Run placers x routers x designs and tabulate the metrics (CSV and markdown).

    Placers and routers are ids of `aicdo placers list` / `aicdo routers list`: a plugin by
    name (`rows`, `maze`) or an engine as `<name>@<backend>` (`atlas@analace-kernel`; the name
    in any case, without `_ROUTER` / `_PLACER`). A case runs each step on the backend that hosts
    the algorithm; options are `ID.key=value` with the id as written.

    Every case runs on a scratch copy of the design, so the real design is not modified.

    A case is: cell, place, route, verify.
    """
    from aicdo.plugins.bench import BenchCase, run_matrix
    from aicdo.plugins.benchflow import klayout_available, resolve_bench_ids, run_case

    async def fn(rt: Runtime) -> int:
        pl = _split(placers)
        if pl is None:
            pl = [p.name for p in await rt.plugins("placer") if not p.error]
        ds = _split(designs)
        if ds is None:
            ds = [d.name for d in await rt.design_list()]

        verify_on = verify if verify is not None else await klayout_available(rt)
        tag = time.strftime("%y%m%d%H%M%S")

        resolved = await resolve_bench_ids(rt, pl, _split(routers) or [], backend)

        async def run_one(case: BenchCase) -> dict[str, Any]:
            return await run_case(rt, case, backend, verify_on, tag, resolved)

        report = await run_matrix(
            pl,
            _split(routers) or [],
            ds,
            run_one,
            _opt_map(placer_opt or [], "placer"),
            _opt_map(router_opt or [], "router"),
        )
        if out_dir is not None:
            csv_path, md_path = report.write(out_dir)
            if not json_:
                render.line(f"wrote {csv_path} and {md_path}")
        if json_:
            render.echo_json(report.model_dump(mode="json"))
        else:
            if not report.rows:
                render.line("empty matrix: need at least one placer and one design", "yellow")
            render.out.print(report.to_markdown(), markup=False)
        return 1 if any(not r.ok for r in report.rows) else 0

    _exec(ctx, fn)
