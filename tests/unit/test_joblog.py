"""Informative job logs: header, inputs summary, redaction, result summary."""

from __future__ import annotations

from pathlib import Path

from aicdo.backends.registry import BackendRegistry
from aicdo.core import joblog
from aicdo.ir.abstract import AbstractBlock
from aicdo.ops.catalogue import CreateFromNetlistRequest, DrcRequest, RouteRequest
from tests.conftest import make_engine


def test_redact_blanks_secrets() -> None:
    assert "abc123def456" not in joblog.redact("Authorization: Bearer abc123def456")
    assert joblog.redact("token=s3cretvalue ok") == "token=<redacted> ok"
    assert "hunter2" not in joblog.redact("run --password hunter2 --x 1")
    assert joblog.redact("plain text") == "plain text"
    assert joblog.redact("url?k=zzzz9999", ["zzzz9999"]) == "url?k=<redacted>"
    assert joblog.secret_values({"aicl": {"api_token": "tok-12345", "url": "http://x"}}) == [
        "tok-12345"
    ]


def test_short_truncates() -> None:
    assert len(joblog.short("x" * 500, 40)) == 40
    assert joblog.short("/a/" + "b" * 300, 30).endswith("b" * 20)


def test_inputs_abstract_blocks_none_and_listed() -> None:
    base = {"netlist_path": "/n/amp.sp", "name": "amp", "top": "amp"}
    none = joblog.input_lines(CreateFromNetlistRequest(**base))
    assert "abstract blocks: none" in none
    assert "constraints: none" in none
    assert any(line.startswith("netlist_path: /n/amp.sp") for line in none)
    block = AbstractBlock(cell="cm", subckt="cm_sub", gds_path="/g/cm.gds")
    other = AbstractBlock(cell="bias", from_design="biasdes")
    req = CreateFromNetlistRequest(
        **base, abstracts=[block, other], options={"seed": 3, "api_key": "k"}
    )
    lines = joblog.input_lines(req)
    assert "abstract blocks: 2" in lines
    row = next(line for line in lines if "cell cm" in line)
    assert "subckt cm_sub" in row and "/g/cm.gds" in row
    assert any("cell bias" in line and "design biasdes" in line for line in lines)
    assert not any("abstract blocks: none" in line for line in lines)
    opts = next(line for line in lines if line.startswith("options (non-default):"))
    assert "seed=3" in opts and "api_key=<redacted>" in opts


def test_inputs_layout_and_placement() -> None:
    req = RouteRequest.model_validate(
        {
            "layout": {
                "kind": "session", "canvas": "c1", "backend": "analace-kernel", "cell": "top",
            },
            "placement_path": "/runs/00001-aa/placement.json",
        }
    )
    lines = joblog.input_lines(req, lambda _r: "00007-bb")
    layout = next(line for line in lines if line.startswith("layout source"))
    assert "kind=session" in layout and "canvas c1" in layout and "from job 00007-bb" in layout
    assert any(line.startswith("placement source (placement_from): /runs") for line in lines)


async def test_job_log_sections(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(tmp_path / "p", registry)
    try:
        job = await eng.submit(
            "verify.drc",
            DrcRequest(layout_path="x.gds", options={"mode": "fast"}),
            tag={"design": "amp", "stage": "drc", "action": "run"},
        )
        job = await eng.jobs.wait(job.id)
        lines = job.log_lines
        text = "\n".join(lines)
        for title in ("Header", "Inputs", "Progress", "Result"):
            assert f"== {title} ==" in lines
        assert f"job: {job.id}" in text and "op: verify.drc" in text
        assert "stage: drc   action: run" in text and "design: amp" in text
        assert "backend: fake - " in text and "routing:" in text
        assert f"run dir: {job.run_dir}" in text
        assert "layout_path: x.gds" in text and "options (non-default): mode=fast" in text
        assert "status: ok" in text and "duration:" in text and "artifacts: 1" in text
        assert "violations: 0" in text
        assert any("%" in ln and "start" in ln and "+" in ln for ln in lines)  # progress step
        order = [lines.index(f"== {t} ==") for t in ("Inputs", "Progress", "Result")]
        assert order == sorted(order)
        assert (Path(job.run_dir) / "job.log").read_text().splitlines() == lines
    finally:
        await eng.aclose()


async def test_job_log_failure_and_redaction(tmp_path: Path, registry: BackendRegistry) -> None:
    toml = '[backends.fake]\ntoken = "supersecret-token-9"\n'
    eng = make_engine(tmp_path / "p", registry, toml)
    try:
        backend = await eng.get_backend("fake")

        async def boom(op, request, ctx):  # type: ignore[no-untyped-def]
            ctx.log("calling with supersecret-token-9 and Bearer abcdef123456")
            ctx.log("warning: something odd")
            (Path(ctx.run_dir) / "tool.log").write_text("line1\nERROR: bad deck\n")
            raise RuntimeError("tool exploded")

        backend.handle = boom  # type: ignore[method-assign]
        job = await eng.submit("verify.drc", {"layout_path": "x.gds"})
        job = await eng.jobs.wait(job.id)
        text = "\n".join(job.log_lines)
        assert "supersecret-token-9" not in text and "abcdef123456" not in text
        assert "<redacted>" in text
        assert "status: FAILED" in text and "error: RuntimeError: tool exploded" in text
        assert "ERROR: bad deck" in text  # tool log tail
        assert "== Warnings (1) ==" in job.log_lines and "  - warning: something odd" in text
    finally:
        await eng.aclose()
