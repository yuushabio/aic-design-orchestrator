from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from aicdo.backends.registry import BackendRegistry
from aicdo.cli import runtime
from aicdo.cli.main import app
from aicdo.cli.params import ParamError, build_request, set_param
from aicdo.core.engine import Engine
from aicdo.core.project import Project
from aicdo.ops.catalogue import GenerateRequest

runner = CliRunner()


@pytest.fixture
def proj(tmp_path: Path, registry: BackendRegistry, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), registry))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    return root


# ---- param coercion ------------------------------------------------------------------


def test_param_coercion() -> None:
    data: dict[str, object] = {}
    set_param(GenerateRequest, data, "spec.name", "123")  # str field stays a string
    set_param(GenerateRequest, data, "spec.constraints.aspect_ratio", "1.5")
    set_param(GenerateRequest, data, "outputs", "gds,lef")
    set_param(GenerateRequest, data, "options.delay", "0.5")
    set_param(GenerateRequest, data, "options.flag", "true")
    set_param(GenerateRequest, data, "options.label", "abc")
    set_param(GenerateRequest, data, "out_dir", '"x"')
    assert data == {
        "spec": {"name": "123", "constraints": {"aspect_ratio": 1.5}},
        "outputs": ["gds", "lef"],
        "options": {"delay": 0.5, "flag": True, "label": "abc"},
        "out_dir": '"x"',
    }
    d2: dict[str, object] = {}
    set_param(GenerateRequest, d2, "outputs", '["gds"]')
    assert d2 == {"outputs": ["gds"]}
    with pytest.raises(ParamError, match="unknown field"):
        set_param(GenerateRequest, d2, "nope", "1")
    with pytest.raises(ParamError, match="unknown field"):
        set_param(GenerateRequest, d2, "spec.nope", "1")


def test_build_request_file_and_override(tmp_path: Path) -> None:
    f = tmp_path / "r.yaml"
    f.write_text("layout_path: a.gds\ncell: top\n")
    from aicdo.ops.catalogue import DrcRequest

    assert build_request(DrcRequest, f, ["cell=other"]) == {
        "layout_path": "a.gds",
        "cell": "other",
    }
    g = tmp_path / "r.json"
    g.write_text('{"layout_path": "b.gds"}')
    assert build_request(DrcRequest, g, []) == {"layout_path": "b.gds"}
    with pytest.raises(ParamError, match="key=value"):
        build_request(DrcRequest, None, ["oops"])
    assert issubclass(DrcRequest, BaseModel)


# ---- in-process mode -------------------------------------------------------------------


def test_init(tmp_path: Path) -> None:
    d = tmp_path / "new"
    r = runner.invoke(app, ["--project", str(d), "init", "--pdk", "sky130A"])
    assert r.exit_code == 0 and (d / "aicdo.toml").is_file()
    assert 'pdk = "sky130A"' in (d / "aicdo.toml").read_text()
    Project.load(d)  # parses
    assert runner.invoke(app, ["--project", str(d), "init"]).exit_code == 1
    assert runner.invoke(app, ["--project", str(d), "init", "--force"]).exit_code == 0


def test_init_default_no_local_config(tmp_path: Path) -> None:
    assert runner.invoke(app, ["--project", str(tmp_path), "init"]).exit_code == 0
    assert not (tmp_path / ".aicdo").exists()


def test_init_local_config(tmp_path: Path) -> None:
    import stat
    import tomllib

    from aicdo.core.config import load_config

    r = runner.invoke(app, ["--project", str(tmp_path), "init", "--local-config"])
    assert r.exit_code == 0, r.output
    cfg = tmp_path / ".aicdo" / "config.toml"
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    assert (tmp_path / ".aicdo" / ".gitignore").read_text() == "*\n"
    assert tomllib.loads(cfg.read_text()) == {}
    assert str(cfg) in load_config(tmp_path, {"HOME": str(tmp_path / "nohome")}).sources


def test_init_local_config_kept_with_force(tmp_path: Path) -> None:
    (tmp_path / ".aicdo").mkdir()
    cfg = tmp_path / ".aicdo" / "config.toml"
    cfg.write_text("# secret\n")
    r = runner.invoke(app, ["--project", str(tmp_path), "init", "--local-config", "--force"])
    assert r.exit_code == 0 and "kept" in r.output
    assert cfg.read_text() == "# secret\n"


def test_init_local_config_only(tmp_path: Path) -> None:
    (tmp_path / "aicdo.toml").write_text('pdk = "x"\n')
    r = runner.invoke(app, ["--project", str(tmp_path), "init", "--local-config"])
    assert r.exit_code == 0, r.output
    assert (tmp_path / ".aicdo" / "config.toml").is_file()
    assert (tmp_path / "aicdo.toml").read_text() == 'pdk = "x"\n'
    assert "kept" in r.output


def test_no_project_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    r = runner.invoke(app, ["backends"])
    assert r.exit_code == 1 and "aicdo init" in r.output


def test_version() -> None:
    assert runner.invoke(app, ["version"]).output.strip()


def test_inprocess_listing(proj: Path) -> None:
    base = ["--project", str(proj)]
    r = runner.invoke(app, [*base, "backends", "--probe"])
    assert r.exit_code == 0 and "fake" in r.output and "available" in r.output
    data = json.loads(runner.invoke(app, [*base, "backends", "--json"]).output)
    assert data[0]["name"] == "fake"
    r = runner.invoke(app, [*base, "ops"])
    assert "verify.drc" in r.output and "layout.export_gds" in r.output
    r = runner.invoke(app, [*base, "ops", "verify"])
    assert "verify.drc" in r.output and "layout.export_gds" not in r.output
    assert len(json.loads(runner.invoke(app, [*base, "ops", "--json"]).output)) > 10
    r = runner.invoke(app, [*base, "ops", "show", "generator.generate"])
    assert r.exit_code == 0 and "spec" in r.output and "outputs" in r.output
    assert "list[" in r.output
    assert runner.invoke(app, [*base, "ops", "show", "nope"]).exit_code == 1
    r = runner.invoke(app, [*base, "explain", "verify.drc"])
    assert "verify.drc -> fake" in r.output
    r = runner.invoke(app, [*base, "explain", "verify.pex"])
    assert r.exit_code == 1 and "cannot route" in r.output


def test_inprocess_run_and_jobs(proj: Path) -> None:
    base = ["--project", str(proj)]
    r = runner.invoke(app, [*base, "run", "verify.drc", "-p", "layout_path=x.gds"])
    assert r.exit_code == 0, r.output
    assert "fake: handling verify.drc" in r.output
    assert "[  0%] start" in r.output
    assert "succeeded" in r.output and "violations: 0" in r.output and "drc.rpt" in r.output
    j = json.loads(
        runner.invoke(
            app, [*base, "run", "verify.drc", "-b", "fake", "--json", "-p", "layout_path=y.gds"]
        ).output
    )
    assert j["state"] == "succeeded" and j["request"]["layout_path"] == "y.gds"
    r = runner.invoke(app, [*base, "jobs"])
    assert r.exit_code == 0 and r.output.count("verify.drc") == 2
    jid = j["id"]
    r = runner.invoke(app, [*base, "jobs", "show", jid])
    assert jid in r.output and "y.gds" in r.output
    r = runner.invoke(app, [*base, "jobs", "logs", jid])
    assert "fake: handling verify.drc" in r.output
    r = runner.invoke(app, [*base, "jobs", "logs", jid, "--follow"])
    assert "fake: handling verify.drc" in r.output
    r = runner.invoke(app, [*base, "jobs", "cancel", jid])
    assert r.exit_code == 1 and "already finished" in r.output
    assert runner.invoke(app, [*base, "jobs", "list", "--state", "failed"]).exit_code == 0


def test_inprocess_run_file_and_errors(proj: Path, tmp_path: Path) -> None:
    base = ["--project", str(proj)]
    f = tmp_path / "req.yaml"
    f.write_text("layout_path: from_file.gds\n")
    r = runner.invoke(app, [*base, "run", "verify.drc", "-f", str(f), "--json"])
    assert json.loads(r.output)["request"]["layout_path"] == "from_file.gds"
    r = runner.invoke(app, [*base, "run", "verify.drc"])  # missing required field
    assert r.exit_code == 1 and "layout_path" in r.output
    r = runner.invoke(app, [*base, "run", "verify.drc", "-p", "bogus=1"])
    assert r.exit_code == 1 and "unknown field" in r.output
    r = runner.invoke(app, [*base, "run", "nope.op"])
    assert r.exit_code == 1 and "unknown operation" in r.output
    # a backend error gives a non-zero exit
    r = runner.invoke(app, [*base, "run", "netlist.import", "-p", "path=/nonexistent.sp"])
    assert r.exit_code == 1 and "failed" in r.output


def test_inprocess_nested_params(proj: Path) -> None:
    r = runner.invoke(
        app,
        [
            "--project",
            str(proj),
            "run",
            "generator.generate",
            "-p",
            "spec.name=ota",
            "-p",
            "spec.pdk=p",
            "-p",
            "outputs=gds,oasis",
            "-p",
            "options.delay=0",
            "--json",
        ],
    )
    assert r.exit_code == 0, r.output
    req = json.loads(r.output)["request"]
    assert req["spec"]["name"] == "ota" and req["outputs"] == ["gds", "oasis"]


# ---- --server mode ----------------------------------------------------------------------


def test_server_mode(live_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # no project here: client mode must not need one
    base = ["--server", live_server]
    r = runner.invoke(app, [*base, "backends", "--probe"])
    assert r.exit_code == 0 and "fake" in r.output and "available" in r.output
    assert "verify.drc" in runner.invoke(app, [*base, "ops", "verify"]).output
    r = runner.invoke(app, [*base, "ops", "show", "verify.drc"])
    assert "layout_path" in r.output
    assert "verify.drc -> fake" in runner.invoke(app, [*base, "explain", "verify.drc"]).output
    r = runner.invoke(app, [*base, "run", "verify.drc", "-p", "layout_path=x.gds"])
    assert r.exit_code == 0, r.output
    assert "fake: handling verify.drc" in r.output and "violations: 0" in r.output
    assert "[  0%] start" in r.output
    r = runner.invoke(
        app, [*base, "run", "verify.drc", "--no-wait", "--json", "-p", "layout_path=z.gds"]
    )
    jid = json.loads(r.output)["id"]
    r = runner.invoke(app, [*base, "jobs", "logs", jid, "--follow"])
    assert "fake: handling verify.drc" in r.output
    r = runner.invoke(app, [*base, "jobs"])
    assert r.output.count("verify.drc") == 2
    assert jid in runner.invoke(app, [*base, "jobs", "show", jid]).output
    r = runner.invoke(app, [*base, "run", "netlist.import", "-p", "path=/nonexistent.sp"])
    assert r.exit_code == 1
    r = runner.invoke(app, [*base, "run", "verify.pex", "-p", "layout_path=x"])
    assert r.exit_code == 1 and "cannot route" in r.output


def test_server_mode_env_and_cancel(
    live_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AICDO_SERVER", live_server)
    r = runner.invoke(
        app,
        [
            "run",
            "generator.generate",
            "-p",
            "spec.name=n",
            "-p",
            "spec.pdk=p",
            "-p",
            "options.delay=30",
            "--no-wait",
            "--json",
        ],
    )
    jid = json.loads(r.output)["id"]
    r = runner.invoke(app, ["jobs", "cancel", jid])
    assert r.exit_code == 0 and "cancelled" in r.output
    j = json.loads(runner.invoke(app, ["jobs", "show", jid, "--json"]).output)
    assert j["state"] == "cancelled"
    r = runner.invoke(
        app,
        [
            "run",
            "generator.generate",
            "-p",
            "spec.name=n",
            "-p",
            "spec.pdk=p",
            "-p",
            "options.delay=30",
            "--no-wait",
        ],
    )
    assert runner.invoke(app, ["jobs", "cancel", r.output.strip()]).exit_code == 0


def test_server_mode_token(
    live_server_token: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    r = runner.invoke(app, ["--server", live_server_token, "ops"])
    assert r.exit_code == 1 and "401" in r.output
    r = runner.invoke(app, ["--server", live_server_token, "--token", "s3cret", "ops"])
    assert r.exit_code == 0 and "verify.drc" in r.output
    monkeypatch.setenv("AICDO_API_TOKEN", "s3cret")
    r = runner.invoke(
        app, ["--server", live_server_token, "run", "verify.drc", "-p", "layout_path=x"]
    )
    assert r.exit_code == 0, r.output


def _capture_uvicorn(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    import uvicorn

    seen: dict[str, object] = {}

    def fake_run(app: object, **kw: object) -> None:
        seen.update(kw)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.delenv("AICDO_HOST", raising=False)
    monkeypatch.delenv("AICDO_PORT", raising=False)
    monkeypatch.delenv("AICDO_CONFIG", raising=False)
    return seen


def test_serve_defaults(proj: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_uvicorn(monkeypatch)
    res = runner.invoke(app, ["--project", str(proj), "serve"])
    assert res.exit_code == 0, res.output
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 8790)


def test_serve_port_precedence(proj: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_uvicorn(monkeypatch)
    (proj / "aicdo.toml").write_text(
        'pdk = "ihp-sg13g2"\n[server]\nhost = "0.0.0.0"\nport = 9001\n'
    )
    runner.invoke(app, ["--project", str(proj), "serve"])
    assert (seen["host"], seen["port"]) == ("0.0.0.0", 9001)  # config beats default
    monkeypatch.setenv("AICDO_PORT", "9002")
    monkeypatch.setenv("AICDO_HOST", "10.0.0.1")
    runner.invoke(app, ["--project", str(proj), "serve"])
    assert (seen["host"], seen["port"]) == ("10.0.0.1", 9002)  # env beats config
    runner.invoke(app, ["--project", str(proj), "serve", "--port", "9003", "--host", "h"])
    assert (seen["host"], seen["port"]) == ("h", 9003)  # option beats env


def test_serve_reports_config_error_without_traceback(
    proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _capture_uvicorn(monkeypatch)
    (proj / "aicdo.toml").write_text("[backends.klayout]\n\n[backends.klayout]\n")
    res = runner.invoke(app, ["--project", str(proj), "serve"])
    assert res.exit_code == 1 and not seen
    assert "config error in" in res.output and "line 3" in res.output
    assert "Traceback" not in res.output


def test_other_commands_report_config_error(proj: Path) -> None:
    (proj / "aicdo.toml").write_text("[backends.klayout]\n\n[backends.klayout]\n")
    res = runner.invoke(app, ["--project", str(proj), "backends", "list"])
    assert res.exit_code == 1
    assert "error: config error in" in res.output and "Traceback" not in res.output
