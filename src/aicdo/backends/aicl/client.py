"""HTTP client for the AICL web editor's command API (``POST /api/cmd``, bearer token).

Written from the observed contract only:

* ``POST /api/cmd`` with ``{"command": "<statements>"}`` answers
  ``{"ok": bool, "lines": [{"kind": "in|plain|ok|warn|error", "text": str}], "files":
  [{"name": str, "data": <base64>}], "session": <32 hex>, "output": str}``.
* ``Authorization: Bearer aicl_<id>_<secret>``; HTTP 401 (bad token), 403 (scope), 429 (with
  ``Retry-After``), 400/413 (bad script), 503/504 (no session / ran too long); errors carry
  ``{"detail": str}``.
* The body may carry ``"files": {"ota.spice": "<text>"}``: local text files the commands read
  (``build ota.spice``), taking precedence over the account's library; 400 for a bad path, 413
  over 2 MB.
* ``GET /api/health`` is public: ``{"ok": true, "auth": ..., "edition": ...}``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any

import httpx

from .results import CheckResult, parse_results

DEFAULT_URL = "http://127.0.0.1:8781"
DEFAULT_TIMEOUT = 3600.0  # the server stops a script after an hour


class AiclError(Exception):
    """Base class for failures talking to the editor."""


class AiclConnectionError(AiclError):
    """The editor could not be reached (or timed out)."""


class AiclAuthError(AiclError):
    """401: missing, wrong or expired token (or tokens are off on this editor)."""


class AiclScopeError(AiclError):
    """403: the token lacks the scope a command needs."""


class AiclRateLimited(AiclError):
    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AiclServerError(AiclError):
    """5xx from the editor (no session available, script stopped, internal error)."""


class AiclRequestError(AiclError):
    """Other 4xx: the script was refused before running (unparseable, too large, ...)."""


class AiclCommandError(AiclError):
    """A command ran and failed (``ok`` false in the reply)."""

    def __init__(self, command: str, message: str) -> None:
        super().__init__(f"{command!r} failed: {message}")
        self.command = command
        self.message = message


class AbstractError(AiclError):
    """Abstract cells that cannot be used (missing cell or subcircuit, pins that do not match)."""


#: A file sent with a request: text, or a base64 object for binary content.
FilePayload = str | dict[str, str]


def binary_file(data: bytes) -> dict[str, str]:
    """``files`` value for a binary file (a GDS)."""
    return {"encoding": "base64", "data": base64.b64encode(data).decode("ascii")}


@dataclass(frozen=True)
class ReplyLine:
    kind: str
    text: str


@dataclass(frozen=True)
class ReplyFile:
    name: str
    data: bytes


@dataclass
class CommandReply:
    """The result of one statement."""

    command: str
    ok: bool
    lines: list[ReplyLine] = field(default_factory=list)
    files: list[ReplyFile] = field(default_factory=list)
    session: str = ""
    #: Structured results (newer editors); empty from an editor that sends only text lines.
    results: list[CheckResult] = field(default_factory=list)

    def result(self, check: str) -> Any:
        """The first typed result of `check` (``drc``, ``lvs``, ``sim``), or None."""
        return next((r for r in self.results if r.check == check), None)

    @property
    def text(self) -> str:
        """Output lines (the echoed input excluded), one per line."""
        return "\n".join(ln.text for ln in self.lines if ln.kind != "in")

    @property
    def errors(self) -> list[str]:
        return [ln.text for ln in self.lines if ln.kind == "error"]

    @property
    def warnings(self) -> list[str]:
        return [ln.text for ln in self.lines if ln.kind == "warn"]

    def raise_for_failure(self) -> CommandReply:
        if not self.ok:
            raise AiclCommandError(self.command, "; ".join(self.errors) or self.text or "failed")
        return self

    @classmethod
    def from_json(cls, command: str, data: dict[str, Any]) -> CommandReply:
        lines = [
            ReplyLine(str(x.get("kind", "plain")), str(x.get("text", "")))
            for x in data.get("lines") or []
            if isinstance(x, dict)
        ]
        files: list[ReplyFile] = []
        for f in data.get("files") or []:
            try:
                files.append(ReplyFile(str(f["name"]), base64.b64decode(f["data"])))
            except (KeyError, TypeError, binascii.Error) as exc:
                raise AiclError(f"unreadable file in reply: {exc}") from exc
        return cls(
            command=command,
            ok=bool(data.get("ok")),
            lines=lines,
            files=files,
            session=str(data.get("session") or ""),
            results=parse_results(data.get("results")),
        )


def split_statements(text: str) -> list[str]:
    """Split a script on ``;`` and newlines, honouring quotes, dropping ``#`` comments."""
    out: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            cur.append(c)
        elif c == "#":
            while i + 1 < len(text) and text[i + 1] != "\n":
                i += 1
        elif c in ";\n":
            if "".join(cur).strip():
                out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    if quote:
        raise AiclRequestError(f"unclosed {quote} in command")
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


class CommandClient:
    """Async client; use as ``async with CommandClient(url, token) as c``."""

    def __init__(
        self,
        url: str = DEFAULT_URL,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = 3,
        max_retry_wait: float = 120.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.max_retries = max_retries
        self.max_retry_wait = max_retry_wait
        self._sleep = sleep
        self.session: str = ""
        self._http = httpx.AsyncClient(base_url=self.url, timeout=timeout)

    async def __aenter__(self) -> CommandClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.session:
            h["X-AICL-Session"] = self.session
        return h

    async def health(self) -> dict[str, Any]:
        try:
            r = await self._http.get("/api/health", timeout=min(self.timeout, 10.0))
        except httpx.HTTPError as exc:
            raise AiclConnectionError(f"{self.url}: {exc}") from exc
        if r.status_code != 200:
            raise AiclServerError(f"/api/health answered {r.status_code}")
        data = r.json()
        return data if isinstance(data, dict) else {}

    async def get_json(self, path: str) -> dict[str, Any] | None:
        """GET an authenticated JSON endpoint; None when the editor lacks it (404/405)."""
        try:
            r = await self._http.get(path, headers=self._headers(), timeout=min(self.timeout, 15.0))
        except httpx.HTTPError as exc:
            raise AiclConnectionError(f"{self.url}: {exc}") from exc
        if r.status_code in (404, 405):
            return None
        if r.status_code != 200:
            raise _map_error(r)
        data = r.json()
        return data if isinstance(data, dict) else None

    async def runners_status(self) -> dict[str, Any] | None:
        """``GET /api/runners/status`` (None on an editor without the endpoint)."""
        return await self.get_json("/api/runners/status")

    async def _post(self, statement: str, files: dict[str, Any] | None = None) -> dict[str, Any]:
        attempt = 0
        body: dict[str, Any] = {"command": statement}
        if files:
            body["files"] = files
        while True:
            try:
                r = await self._http.post("/api/cmd", json=body, headers=self._headers())
            except httpx.TimeoutException as exc:
                raise AiclConnectionError(f"timed out running {statement!r}") from exc
            except httpx.HTTPError as exc:
                raise AiclConnectionError(f"{self.url}: {exc}") from exc
            if r.status_code == 429:
                wait = _retry_after(r)
                if attempt >= self.max_retries or wait > self.max_retry_wait:
                    raise AiclRateLimited(_detail(r) or "rate limited", wait)
                attempt += 1
                await self._sleep(wait)
                continue
            if r.status_code == 200:
                data = r.json()
                if not isinstance(data, dict):
                    raise AiclServerError("unexpected reply shape")
                return data
            raise _map_error(r)

    async def run(
        self,
        command_text: str,
        stop_on_error: bool = True,
        files: dict[str, Any] | None = None,
    ) -> list[CommandReply]:
        """Run a script statement by statement; returns one reply per statement run.

        The first reply pins the editor session, so later statements see the same canvas.
        With ``stop_on_error`` the script stops after the first failing statement (the reply
        list then ends with it).

        ``files`` ({path: text}) are local text files (a netlist for ``build``) sent with each
        statement; the editor reads them before its library. A binary file (a GDS for
        ``verify --gds``) is ``{path: {"encoding": "base64", "data": ...}}`` (16 MB in all).
        """
        replies: list[CommandReply] = []
        for stmt in split_statements(command_text):
            reply = CommandReply.from_json(stmt, await self._post(stmt, files))
            if reply.session and not self.session:
                self.session = reply.session
            replies.append(reply)
            if stop_on_error and not reply.ok:
                break
        return replies


def _retry_after(r: httpx.Response) -> float:
    try:
        return max(0.0, float(r.headers.get("Retry-After", "1")))
    except ValueError:
        return 1.0


def _detail(r: httpx.Response) -> str:
    try:
        d = r.json()
    except ValueError:
        return r.text.strip()
    if isinstance(d, dict):
        return str(d.get("detail") or d.get("error") or "")
    return ""


def _map_error(r: httpx.Response) -> AiclError:
    msg = _detail(r) or f"HTTP {r.status_code}"
    if r.status_code == 401:
        return AiclAuthError(msg)
    if r.status_code == 403:
        return AiclScopeError(msg)
    if r.status_code == 404:
        return AiclAuthError(f"{msg} (access tokens may be off on this editor)")
    if r.status_code >= 500:
        return AiclServerError(msg)
    return AiclRequestError(msg)
