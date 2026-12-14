"""The flat, grouped list of placers / routers a stage offers.

The Placing and Routing stages let the user pick the *algorithm* (the router or placer), not a host
backend with algorithms nested under it. This module builds that list generically from the registry:

* **plugin** entries: the placer / router plugins of the plugin registry, listed by a backend that
  declares it hosts plugins of that kind (capability feature ``plugins: placer | router`` of
  ``layout.place`` / ``layout.route``). Picking one runs the request on that host with
  ``placer`` / ``router`` = the plugin name.
* **engine** entries: what a backend's own ``layout.place`` / ``layout.route`` runs, from its
  ``algorithms(kind)`` (several engines), or one entry for the backend itself when it lists none.
  Picking one runs the request on that backend with its algorithm name.

Entry ids: a plugin is its name (``maze``); an engine is ``<name>@<backend>``
(``ATLAS_ROUTER@analace-kernel``); the backend's own single engine is ``@<backend>``.
``find_entry`` also takes the engine name in any case, without the ``_ROUTER`` / ``_PLACER``
suffix and, when unique, without ``@<backend>``.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from aicdo.core.stages import (
    BackendCompat,
    compatible,
    config_default_backend,
    effective_pdk,
    get_stage,
)

if TYPE_CHECKING:
    from aicdo.core.design import Design
    from aicdo.core.engine import Engine

#: stage op -> the algorithm kind it runs (the request field has the same name)
OP_KINDS: dict[str, str] = {"layout.place": "placer", "layout.route": "router"}


class AlgorithmEntry(BaseModel):
    id: str
    name: str = Field(description="Algorithm name as the backend takes it ('' = its own engine)")
    title: str
    group: str
    kind: str = Field(description="plugin | engine")
    field: str = Field(description="Request field the name goes in: placer | router")
    backend: str = Field(description="Backend the request runs on (the host for a plugin)")
    host: str | None = Field(None, description="Title of the host backend of a plugin entry")
    provider: str = Field(description="Who offers it (the Backend select): a backend id or name")
    provider_title: str = ""
    description: str = ""
    available: bool = True
    reason: str = ""
    compatible: bool = True
    compat_reason: str = ""
    default: bool = Field(False, description="The entry the stage uses when none is picked")
    backend_default: bool = Field(False, description="The backend's own default algorithm")
    options_schema: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    compat: BackendCompat | None = None


class AlgorithmProvider(BaseModel):
    """One entry of the Backend select: who offers routers (or placers) of the stage."""

    id: str
    title: str
    count: int
    available: bool
    reason: str = ""
    compatible: bool = True
    compat_reason: str = ""
    default: bool = False


class StageAlgorithms(BaseModel):
    providers: list[AlgorithmProvider]
    entries: list[AlgorithmEntry]


def providers_of(entries: list[AlgorithmEntry]) -> list[AlgorithmProvider]:
    """The providers of the entries, in list order: usable when any of its entries is, and fitting
    the layout when any usable one does."""
    out: dict[str, AlgorithmProvider] = {}
    for e in entries:
        p = out.get(e.provider)
        if p is None:
            p = out[e.provider] = AlgorithmProvider(
                id=e.provider, title=e.provider_title, count=0, available=False,
                reason=e.reason, compatible=False, compat_reason=e.compat_reason,
            )  # fmt: skip
        p.count += 1
        if e.available and not p.available:
            p.available, p.reason = True, ""
            p.compat_reason = e.compat_reason
        if e.available and e.compatible and not p.compatible:
            p.compatible, p.compat_reason = True, e.compat_reason
        p.default = p.default or e.default
    return list(out.values())


class UnknownAlgorithm(KeyError):
    pass


def _rank(group: str) -> int:
    return 0 if group.startswith("Reference") else 1 if group == "Project plugins" else 2


def _strip_kind(label: str, kind: str) -> str:
    suffix = "_" + kind.upper()
    if label.upper().endswith(suffix) and len(label) > len(suffix):
        return label[: -len(suffix)]
    return label


def _engine_title(name: str, kind: str, backend_title: str, backend: str) -> str:
    short = _strip_kind(name, kind)
    if short.lower() in (backend_title.lower(), backend.lower()):  # "ALIGN (ALIGN)" is just "ALIGN"
        return backend_title
    return f"{short} ({backend_title})"


def _plugin_provider(engine: Engine, info: Any | None, host: str) -> tuple[str, str]:
    """(id, title) of the provider of a plugin: its declared `provider` (a backend id, or a name),
    else its group. A backend id takes the backend's title and merges with its own engines."""
    declared = str(getattr(info, "provider", "") or "") if info is not None else ""
    group = str(getattr(info, "group", "") or "") if info is not None else ""
    if not declared and info is None:
        declared = host
    if declared:
        names = engine.registry.names()
        return declared, engine.registry.title(declared) if declared in names else declared
    return re.sub(r"[^a-z0-9]+", "-", group.lower()).strip("-") or "plugins", group or "Plugins"


async def _availability(
    engine: Engine, backend: str, op: str, design: Design | None, pdk: str | None
) -> str | None:
    """None when `backend` can run `op` at all (loads, has it, supports the process, probes ok),
    else why not. Whether it can take this design's placement is `compatible`'s answer."""
    try:
        b = await engine.get_backend(backend)
    except Exception as exc:  # noqa: BLE001 - the reason is the answer
        return f"failed to load: {exc}"
    if not b.supports(op):
        return f"does not support {op}"
    eff = (
        effective_pdk(engine, design, op, pdk)
        if design is not None
        else pdk or engine.project.config.pdk
    )
    if (why := b.pdk_support(op, eff)) is not None:
        return why
    pr = await engine.probe_backend(backend)
    if not pr.available:
        why = pr.details.get("error") or pr.details.get("reason") or "tool not found"
        return f"unavailable ({why})"
    return None


async def stage_algorithm_lists(
    engine: Engine,
    design: Design | None,
    stage: str,
    action: str | None = None,
    placement_from: str | None = None,
    pdk: str | None = None,
    foreign_cell: str | None = None,
) -> StageAlgorithms:
    """`stage_algorithms` with its providers (the API's answer)."""
    entries = await stage_algorithms(
        engine, design, stage, action, placement_from, pdk, foreign_cell
    )
    return StageAlgorithms(providers=providers_of(entries), entries=entries)


async def stage_algorithms(
    engine: Engine,
    design: Design | None,
    stage: str,
    action: str | None = None,
    placement_from: str | None = None,
    pdk: str | None = None,
    foreign_cell: str | None = None,
) -> list[AlgorithmEntry]:
    """Every placer / router the stage action offers, with availability and compatibility.

    Without a `design` (the CLI resolving a name) compatibility is not judged."""
    act = get_stage(stage).action(action)
    kind = OP_KINDS.get(act.op or "")
    if act.op is None or kind is None:
        return []
    op = act.op

    names = engine.registry.names()
    hosts: list[str] = []
    others: list[str] = []
    caps: dict[str, Any] = {}
    for name in names:
        try:
            cap = (await engine.get_backend(name)).capabilities().get(op)
        except Exception:  # noqa: BLE001 - a backend that does not load has no engines to list
            continue
        if cap is None:
            continue
        caps[name] = cap
        (hosts if cap.features.get("plugins") == kind else others).append(name)

    compat_cache: dict[str, BackendCompat | None] = {}
    avail_cache: dict[str, str | None] = {}

    async def judge(backend: str) -> tuple[str | None, BackendCompat | None]:
        if backend not in avail_cache:
            avail_cache[backend] = await _availability(engine, backend, op, design, pdk)
            compat_cache[backend] = (
                await compatible(
                    engine, stage, act.id, backend, design, placement_from, pdk, foreign_cell
                )
                if design is not None and avail_cache[backend] is None
                else None
            )
        return avail_cache[backend], compat_cache[backend]

    async def algos(backend: str) -> tuple[list[Any] | None, str]:
        """The backend's algorithms of this kind; None + reason when it cannot list them."""
        why, _ = await judge(backend)
        if why is not None:
            return None, why
        try:
            return await engine.algorithms(backend, kind, pdk), ""
        except Exception as exc:  # noqa: BLE001 - shown as the reason, never swallowed
            return None, f"cannot list its {kind}s: {exc}"

    listed = await asyncio.gather(*(algos(n) for n in [*hosts, *others]))
    by_backend = dict(zip([*hosts, *others], listed, strict=True))

    def entry(
        backend: str,
        info: Any | None,
        *,
        plugin: bool,
        id_: str,
        why: str | None,
        compat: BackendCompat | None,
    ) -> AlgorithmEntry:
        btitle = engine.registry.title(backend)
        if plugin:
            pid, ptitle = _plugin_provider(engine, info, backend)
        else:
            pid, ptitle = backend, btitle
        name = info.name if info is not None else ""
        available = why is None and (info is None or info.available)
        reason = why or (info.reason if info is not None and not info.available else "")
        ok = compat.ok if compat is not None else True
        schema = (
            info.options_schema
            if info is not None
            else dict(caps[backend].features.get("options_schema") or {})
        )
        label = info.label if info is not None and info.label else name
        title = (
            label
            if plugin
            else _engine_title(label, kind, btitle, backend)
            if info is not None
            else btitle
        )
        return AlgorithmEntry(
            id=id_,
            name=name,
            title=title,
            group=(info.group if info is not None and info.group else "")
            or ("Other" if plugin else btitle),
            kind="plugin" if plugin else "engine",
            field=kind,
            backend=backend,
            host=btitle if plugin else None,
            provider=pid,
            provider_title=ptitle,
            description=info.description if info is not None else str(caps[backend].note),
            available=available,
            reason=reason,
            compatible=ok if available else False,
            compat_reason=(compat.reason if compat is not None else ""),
            backend_default=bool(info.default) if info is not None else True,
            options_schema=schema or {"type": "object", "properties": {}},
            compat=compat,
        )

    plugins: list[AlgorithmEntry] = []
    seen: set[str] = set()
    engines: list[AlgorithmEntry] = []
    for backend in hosts:
        got, why = by_backend[backend]
        _, compat = await judge(backend)
        if got is None:
            plugins.append(
                entry(backend, None, plugin=True, id_=f"@{backend}", why=why, compat=compat)
            )
            continue
        for info in got:
            pid = info.name if info.name not in seen else f"{info.name}@{backend}"
            seen.add(info.name)
            plugins.append(entry(backend, info, plugin=True, id_=pid, why=None, compat=compat))
    for backend in others:
        got, why = by_backend[backend]
        _, compat = await judge(backend)
        if not got:  # no catalogue (or unusable): the backend's own engine as one entry
            engines.append(
                entry(
                    backend, None, plugin=False, id_=f"@{backend}", why=why or None, compat=compat
                )
            )
            continue
        engines.extend(
            entry(backend, i, plugin=False, id_=f"{i.name}@{backend}", why=None, compat=compat)
            for i in got
        )
    plugins.sort(key=lambda e: _rank(e.group))  # stable: first-seen order within a rank
    out = [*plugins, *engines]
    _mark_default(engine, stage, op, out)
    return out


def _mark_default(engine: Engine, stage: str, op: str, entries: list[AlgorithmEntry]) -> None:
    """The project default (`[stages.<id>] backend`, `[defaults] routing`; the backend's own default
    algorithm, e.g. `[backends.native] router`), else the first usable entry that keeps the cell."""
    usable = [e for e in entries if e.available and e.compatible]
    usable.sort(key=lambda e: bool(e.compat and e.compat.recreates_cell))  # stable
    for pref in config_default_backend(engine, stage, op):
        mine = [e for e in usable if e.backend == pref]
        if mine:
            next((e for e in mine if e.backend_default), mine[0]).default = True
            return
    if usable:
        usable[0].default = True


# ---------------------------------------------------------------- resolving names and old params


def _norm(text: str) -> str:
    return text.lower()


def find_entry(entries: list[AlgorithmEntry], ref: str) -> AlgorithmEntry:
    """The entry a user-written id names: the exact id, an engine name in any case (with or without
    the `_ROUTER` / `_PLACER` suffix), the bare name of a plugin or of a unique engine."""
    ref = ref.strip()
    for e in entries:
        if e.id == ref:
            return e
    name, at, backend = ref.partition("@")
    want = _norm(name)

    def hit(e: AlgorithmEntry) -> bool:
        short = _norm(_strip_kind(e.name, e.field))
        return want in (_norm(e.name), short) and (not at or e.backend == backend)

    plugins = [e for e in entries if e.kind == "plugin" and hit(e)]
    if len(plugins) == 1:
        return plugins[0]
    found = plugins or [e for e in entries if hit(e)]
    if len(found) == 1:
        return found[0]
    if not found:
        known = ", ".join(e.id for e in entries) or "none"
        raise UnknownAlgorithm(f"no placer or router {ref!r}; known: {known}")
    raise UnknownAlgorithm(
        f"{ref!r} is ambiguous: {', '.join(e.id for e in found)}; write <name>@<backend>"
    )


def entry_for_params(
    entries: list[AlgorithmEntry], backend: str | None, name: str | None
) -> AlgorithmEntry | None:
    """The entry an older request (stored stage params, a draft) means: `backend` + `router` /
    `placer`. `native` + `maze` is the `maze` entry, `analace-kernel` + `ATLAS_ROUTER` the engine
    entry; only a backend: its own default entry; nothing: the stage default."""
    if name:
        for e in entries:
            if e.name == name and (not backend or e.backend == backend):
                return e
        for e in entries:
            if _norm(e.name) == _norm(name) and (not backend or e.backend == backend):
                return e
        return None
    if backend:
        mine = [e for e in entries if e.backend == backend and e.available]
        return next((e for e in mine if e.backend_default), mine[0] if mine else None)
    return next((e for e in entries if e.default), None)


def request_of(entry: AlgorithmEntry) -> tuple[str, dict[str, Any]]:
    """(backend, request params) that run `entry`: the host / backend and `placer` / `router`."""
    return entry.backend, ({entry.field: entry.name} if entry.name else {})


async def resolve_stage_algorithm(
    engine: Engine, stage: str, action: str | None, ref: str
) -> tuple[str, dict[str, Any]]:
    """`ref` (see `find_entry`) -> (backend, request params), for the CLI (no design needed)."""
    entries = await stage_algorithms(engine, None, stage, action)
    entry = find_entry(entries, ref)
    if not entry.available:
        raise UnknownAlgorithm(f"{entry.id} is unavailable: {entry.reason}")
    return request_of(entry)

