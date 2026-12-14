"""Rendering shared by in-process and client mode."""

from __future__ import annotations

import json
from typing import Any

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from aicdo.api.schemas import OpInfo
from aicdo.core.design import Design
from aicdo.core.engine import BackendInfo
from aicdo.core.jobs import Job, JobEvent
from aicdo.core.router import RoutingDecision
from aicdo.ir.constraint_schema import option_properties
from aicdo.plugins.registry import PluginInfo

out = Console(highlight=False)
err = Console(stderr=True, highlight=False)

_STATE_STYLE = {
    "succeeded": "green",
    "failed": "red",
    "cancelled": "yellow",
    "running": "cyan",
    "queued": "dim",
}


def echo_json(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


def line(text: str, style: str | None = None) -> None:
    out.print(Text(text, style=style or ""), soft_wrap=True)


def state_text(state: str) -> Text:
    return Text(state, style=_STATE_STYLE.get(state, ""))


def plugins_table(infos: list[PluginInfo]) -> Table:
    t = Table("name", "kind", "origin", "version", "description")
    for p in infos:
        desc = f"[red]error:[/red] {p.error}" if p.error else p.description
        t.add_row(p.name, p.kind, p.origin, p.version, desc)
    return t


def algorithms_table(rows: list[tuple[str, Any]]) -> Table:
    t = Table("kind", "name", "default", "options", "available")
    for kind, a in rows:
        props = option_properties(a.options_schema)
        t.add_row(
            kind,
            a.name,
            "yes" if a.default else "",
            str(len(props)),
            "yes" if a.available else f"no: {a.reason}",
        )
    return t


def algorithm_entries_table(entries: list[Any], judged: bool) -> Table:
    """The flat router / placer list: id, what it is, where it runs, availability and (with a
    design) whether it can take the design's placement."""
    cols = ["id", "title", "backend", "runs in", "default", "status", *(["fits"] if judged else [])]
    t = Table(*cols)
    for e in entries:
        status = "ok" if e.available else f"unavailable: {e.reason}"
        row = [e.id, e.title, e.provider_title, e.host or e.backend]
        row += ["yes" if e.default else "", status]
        if judged:
            row.append("yes" if e.compatible else f"no: {e.compat_reason}")
        t.add_row(*row)
    return t


def algorithm_options_table(a: Any) -> Table:
    t = Table("option", "type", "default", "allowed", "description")
    for key, p in a.options_schema.get("properties", {}).items():
        if p.get("x-bind"):  # not a request option: read from the design
            t.add_row(key, "constraint", "", "", f"taken from the design ({p['x-bind']})")
            continue
        if "enum" in p:
            allowed = "|".join(map(str, p["enum"]))
        elif "minimum" in p or "maximum" in p:
            allowed = f"{p.get('minimum', '')}..{p.get('maximum', '')}"
        else:
            allowed = ""
        t.add_row(key, str(p.get("type", "")), str(p.get("default", "")), allowed,
                  str(p.get("description", ""))[:90])  # fmt: skip
    return t


def backends_table(infos: list[BackendInfo], probe: bool) -> Table:
    t = Table("name", "title", "domains", "ops", "worker", *(["status"] if probe else []))
    for b in infos:
        row = [b.name, b.title or b.name, ",".join(b.domains), str(len(b.ops))]
        row.append("yes" if b.worker else "no")
        if probe:
            if b.error:
                row.append(f"error: {b.error}")
            elif b.probe is None:
                row.append("-")
            elif b.probe.available:
                row.append(f"available {b.probe.version or ''}".strip())
            else:
                why = unavailable_reason(b)
                first = why.splitlines()[0] if why else ""
                row.append(f"unavailable: {first}".strip() if first else "unavailable")
        elif b.error:
            row.append(f"error: {b.error}")
        t.add_row(*row)
    return t


def unavailable_reason(b: BackendInfo) -> str:
    """Why a probed backend is unavailable (multi-line; empty when it is available)."""
    if b.probe is None or b.probe.available:
        return ""
    return (
        b.probe.reason
        or str(b.probe.details.get("error") or b.probe.details.get("reason") or "")
    )


def print_unavailable_reasons(infos: list[BackendInfo]) -> None:
    """Full reasons of the unavailable backends, below the table (the cells show line 1 only)."""
    for b in infos:
        why = unavailable_reason(b)
        if why:
            out.print(Text(f"\n{b.name} is unavailable:\n{why}"))


def ops_table(ops: list[OpInfo]) -> Table:
    t = Table("op", "summary")
    for o in ops:
        t.add_row(o.name, o.summary)
    return t


def _type_str(s: dict[str, Any]) -> str:
    if "$ref" in s:
        return str(s["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in s:
        return " | ".join(_type_str(x) for x in s["anyOf"])
    if "enum" in s:
        return "|".join(str(e) for e in s["enum"])
    t = s.get("type")
    if t == "array":
        return f"list[{_type_str(s.get('items', {}))}]"
    if t == "object":
        ap = s.get("additionalProperties")
        return f"dict[str, {_type_str(ap)}]" if isinstance(ap, dict) and ap else "object"
    return str(t or "any")


def schema_table(schema: dict[str, Any], title: str) -> Table:
    required = set(schema.get("required", []))
    t = Table("field", "type", "req", "default", "description", title=title, title_justify="left")
    for name, prop in schema.get("properties", {}).items():
        default = json.dumps(prop["default"]) if "default" in prop else ""
        t.add_row(
            name,
            _type_str(prop),
            "*" if name in required else "",
            default,
            prop.get("description", ""),
        )
    return t


def decision_view(d: RoutingDecision) -> None:
    line(f"{d.op} -> {d.backend} ({d.source})", "bold")
    line(d.explanation)
    if d.candidates:
        t = Table("backend", "accepted", "reason")
        for c in d.candidates:
            t.add_row(c.backend, "yes" if c.accepted else "no", c.reason)
        out.print(t)


def jobs_table(jobs: list[Job]) -> Table:
    t = Table("id", "op", "backend", "state", "created")
    for j in jobs:
        t.add_row(j.id, j.op, j.backend, state_text(j.state.value), j.created_at[:19])
    return t


def event_line(ev: JobEvent) -> None:
    if ev.kind == "log":
        line(f"  | {ev.data.get('line', '')}", "dim")
    elif ev.kind == "progress":
        pct = float(ev.data.get("fraction", 0.0)) * 100
        line(f"[{pct:3.0f}%] {ev.data.get('message', '')}", "cyan")
    elif ev.kind == "child":
        line(f"-> job {ev.data.get('job')} ({ev.data.get('stage', '')})", "magenta")
    elif ev.kind == "state":
        line(f"state: {ev.data.get('state')}", "bold")


def job_view(job: Job, show_request: bool = False) -> None:
    out.print(Text("job ", style="bold") + Text(job.id) + Text("  ") + state_text(job.state.value))
    line(f"op: {job.op}  backend: {job.backend}")
    line(f"run dir: {job.run_dir}")
    if job.error:
        line(f"error: {job.error}", "red")
    if show_request:
        line("request: " + json.dumps(job.request))
    res = job.result
    if res is None:
        return
    for m in res.get("messages", []):
        line(f"message: {m}")
    arts = res.get("artifacts", [])
    if arts:
        line("artifacts:")
        for a in arts:
            line(f"  {a.get('kind', 'other'):<12} {a.get('path', '')}")
    for k, v in res.items():
        if k not in ("ok", "messages", "artifacts"):
            line(f"{k}: {json.dumps(v)}")


def designs_table(designs: list[Design]) -> Table:
    t = Table("name", "pdk", "top", "netlist", "layout", "updated")
    for d in designs:
        layout = d.layout.kind if d.layout else "-"
        t.add_row(
            d.name,
            d.pdk or "-",
            d.top or "-",
            d.netlist_name or d.netlist or "-",
            layout,
            d.updated_at[:19],
        )
    return t


def design_view(d: Design) -> None:
    line(f"design {d.name}", "bold")
    line(f"pdk: {d.pdk or '-'}  top: {d.top or '-'}  netlist: {d.netlist_name or d.netlist or '-'}")
    if d.layout:
        line("layout: " + json.dumps(d.layout.model_dump(exclude_none=True)))
    t = Table("stage", "status", "action", "backend", "job", "summary")
    for sid, st in d.stages.items():
        t.add_row(
            sid, state_text(st.status), st.action or "-", st.backend or "-", st.last_job or "-",
            st.summary,
        )  # fmt: skip
    out.print(t)
