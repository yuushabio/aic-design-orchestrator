"""Backend selection: explicit name, then project default for the domain, then first capable."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Literal

from pydantic import BaseModel, Field

from aicdo.backends.base import Backend, ProbeResult
from aicdo.ops.catalogue import get_op
from aicdo.ops.domains import default_keys


class Candidate(BaseModel):
    backend: str
    accepted: bool
    reason: str


class RoutingDecision(BaseModel):
    op: str
    backend: str
    source: Literal["explicit", "default", "fallback"]
    explanation: str
    candidates: list[Candidate] = Field(default_factory=list)


class RoutingError(Exception):
    def __init__(self, op: str, message: str, candidates: list[Candidate]) -> None:
        self.op = op
        self.candidates = candidates
        lines = [f"cannot route {op!r}: {message}"]
        lines += [f"  - {c.backend}: {c.reason}" for c in candidates]
        super().__init__("\n".join(lines))


class Router:
    def __init__(
        self,
        names: Callable[[], list[str]],
        get: Callable[[str], Awaitable[Backend]],
        probe: Callable[[str], Awaitable[ProbeResult]],
        defaults: Mapping[str, str] | None = None,
    ) -> None:
        self._names = names
        self._get = get
        self._probe = probe
        self.defaults = dict(defaults or {})

    async def _evaluate(self, name: str, op: str) -> Candidate:
        try:
            backend = await self._get(name)
        except Exception as exc:
            return Candidate(backend=name, accepted=False, reason=f"failed to load: {exc}")
        if not backend.supports(op):
            return Candidate(backend=name, accepted=False, reason=f"does not support {op}")
        pr = await self._probe(name)
        if not pr.available:
            why = pr.details.get("error") or pr.details.get("reason") or "tool not found"
            return Candidate(backend=name, accepted=False, reason=f"unavailable ({why})")
        ver = f" {pr.version}" if pr.version else ""
        return Candidate(backend=name, accepted=True, reason=f"supports {op}, available{ver}")

    async def route(self, op: str, backend: str | None = None) -> RoutingDecision:
        spec = get_op(op)
        names = self._names()
        if backend is not None:
            if backend not in names:
                raise RoutingError(
                    op,
                    f"explicit backend {backend!r} is not registered",
                    [Candidate(backend=n, accepted=False, reason="not requested") for n in names],
                )
            cand = await self._evaluate(backend, op)
            if not cand.accepted:
                raise RoutingError(op, f"explicit backend {backend!r} rejected", [cand])
            return RoutingDecision(
                op=op,
                backend=backend,
                source="explicit",
                explanation=f"{backend} chosen explicitly ({cand.reason})",
                candidates=[cand],
            )

        candidates: list[Candidate] = []
        default_key = next((k for k in default_keys(op) if k in self.defaults), spec.domain)
        default = self.defaults.get(default_key)
        default_note = ""
        if default is not None:
            if default not in names:
                cand = Candidate(
                    backend=default, accepted=False, reason="project default is not registered"
                )
            else:
                cand = await self._evaluate(default, op)
                cand.reason = f"project default for {default_key}: {cand.reason}"
            candidates.append(cand)
            if cand.accepted:
                return RoutingDecision(
                    op=op,
                    backend=default,
                    source="default",
                    explanation=f"{default} is the project default for domain {default_key!r} "
                    f"and is available",
                    candidates=candidates,
                )
            default_note = f"project default {default!r} rejected ({cand.reason}); "

        for name in names:
            if name == default:
                continue
            cand = await self._evaluate(name, op)
            candidates.append(cand)
            if cand.accepted:
                return RoutingDecision(
                    op=op,
                    backend=name,
                    source="fallback",
                    explanation=f"{default_note}{name} is the first capable available backend",
                    candidates=candidates,
                )
        raise RoutingError(op, "no capable, available backend", candidates)
