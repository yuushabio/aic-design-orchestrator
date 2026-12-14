from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.core.config import ConfigError, load_config, user_config_path
from aicdo.core.project import Project, find_project
from aicdo.pdks import available_pdks, load_pdk

REAL_HOME = Path.home()  # captured before any test fakes $HOME


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_find_project(tmp_path: Path) -> None:
    write(tmp_path / "aicdo.toml", 'pdk = "x"\n')
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert find_project(sub) == tmp_path.resolve()
    assert find_project(tmp_path.parent / "elsewhere_nonexistent_zz") is None


def test_no_config_is_empty_and_nothing_created(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    assert cfg.pdk is None and cfg.defaults == {} and cfg.sources == []
    assert not (tmp_path / "home" / ".config").exists()
    assert user_config_path(tmp_path) is None


def test_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    home = tmp_path / "home"
    # lowest: ~/.config (HOME is isolated to tmp_path/home)
    g = write(home / ".config/aicdo/config.toml", 'pdk = "home"\n[defaults]\nlayout = "h"\n')
    cfg = load_config(proj)
    assert cfg.pdk == "home" and cfg.sources == [str(g)]
    # aicdo.toml beats ~/.config
    p = write(
        proj / "aicdo.toml",
        'pdk = "proj"\n[defaults]\nverify = "klayout"\n'
        '[backends.k]\nurl = "u"\nbinary = "/proj/klayout"\n[server]\nport = 1\n',
    )
    cfg = load_config(proj)
    assert cfg.pdk == "proj" and cfg.defaults == {"layout": "h", "verify": "klayout"}
    # machine-local overrides aicdo.toml: a scalar and a nested key; unrelated keys survive
    loc = write(
        proj / ".aicdo/config.toml",
        'pdk = "local"\n[backends.k]\nbinary = "/u/klayout"\n',
    )
    cfg = load_config(proj)
    assert cfg.pdk == "local"
    assert cfg.backend_settings("k") == {"binary": "/u/klayout", "url": "u"}
    assert cfg.server == {"port": 1} and cfg.defaults["verify"] == "klayout"
    # AICDO_CONFIG beats local
    env = write(tmp_path / "env.toml", 'pdk = "env"\n[backends.k]\nbinary = "/env/klayout"\n')
    monkeypatch.setenv("AICDO_CONFIG", str(env))
    cfg = load_config(proj)
    assert cfg.pdk == "env"
    assert cfg.backend_settings("k") == {"binary": "/env/klayout", "url": "u"}
    assert cfg.sources == [str(g), str(p), str(loc), str(env)]
    assert Project.load(proj).config.pdk == "env"


def test_explicit_env_config_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="file not found"):
        load_config(tmp_path, {"AICDO_CONFIG": str(tmp_path / "nope.toml"), "HOME": str(tmp_path)})


def test_fake_home_is_lowest(tmp_path: Path) -> None:
    home = tmp_path / "fakehome"
    write(home / ".config/aicdo/config.toml", 'pdk = "g"\npdk_root = "/g"\n')
    write(tmp_path / "aicdo.toml", 'pdk = "p"\n')
    cfg = load_config(tmp_path, {"HOME": str(home)})
    assert cfg.pdk == "p" and cfg.pdk_root == "/g"
    assert [Path(x).name for x in cfg.sources] == ["config.toml", "aicdo.toml"]


def test_pdk_descriptors() -> None:
    assert {"ihp-sg13g2", "sky130A"} <= set(available_pdks())
    pdk = load_pdk("ihp-sg13g2", "/pdk/root")
    assert pdk.drc["klayout"].endswith("ihp-sg13g2.drc")
    assert str(pdk.resolve(pdk.magic_rc)) == "/pdk/root/libs.tech/magic/ihp-sg13g2.magicrc"
    with pytest.raises(FileNotFoundError):
        load_pdk("nope")
    with pytest.raises(ValueError):
        load_pdk("sky130A").resolve("x")


def test_pdk_from_file(tmp_path: Path) -> None:
    f = write(tmp_path / "my.toml", 'name = "my"\nmagic_rc = "m.rc"\n')
    assert load_pdk(f, tmp_path).resolve("m.rc") == tmp_path / "m.rc"


@pytest.mark.skipif(
    not (REAL_HOME / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2").is_dir(),
    reason="local IHP PDK missing",
)
def test_ihp_descriptor_paths_exist() -> None:
    root = str(REAL_HOME / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2")
    pdk = load_pdk("ihp-sg13g2", root)
    paths = [
        pdk.layer_map,
        pdk.layer_properties,
        pdk.klayout_tech,
        pdk.magic_rc,
        pdk.xschem_rc,
        *pdk.drc.values(),
        *pdk.lvs.values(),
    ]
    for rel in paths:
        p = pdk.resolve(rel)
        assert p is not None and p.exists(), p


def test_duplicate_table_is_a_readable_config_error(tmp_path: Path) -> None:
    f = tmp_path / "aicdo.toml"
    f.write_text("[backends.klayout]\na = 1\n\n[backends.klayout]\nb = 2\n")
    with pytest.raises(ConfigError) as ei:
        load_config(tmp_path, {"HOME": str(tmp_path / "nohome")})
    msg = str(ei.value)
    assert f"config error in {f} line 4, column" in msg
    assert "Cannot declare ('backends', 'klayout') twice" in msg
    assert "\n" not in msg and "(at line" not in msg


def test_bad_syntax_is_a_config_error(tmp_path: Path) -> None:
    (tmp_path / "aicdo.toml").write_text("pdk = \n")
    with pytest.raises(ConfigError, match=r"config error in .*aicdo\.toml line 1, column \d+"):
        load_config(tmp_path, {"HOME": str(tmp_path / "nohome")})


def test_missing_explicit_file_is_a_config_error(tmp_path: Path) -> None:
    missing = tmp_path / "nope.toml"
    with pytest.raises(ConfigError, match="file not found") as ei:
        load_config(None, {"HOME": str(tmp_path), "AICDO_CONFIG": str(missing)})
    assert str(missing) in str(ei.value)


def test_invalid_value_names_the_key(tmp_path: Path) -> None:
    (tmp_path / "aicdo.toml").write_text("pdk = 5\n[defaults]\nlayout = 3\n")
    with pytest.raises(ConfigError) as ei:
        load_config(tmp_path, {"HOME": str(tmp_path / "nohome")})
    assert "invalid value for" in str(ei.value) and "pdk" in str(ei.value)
    assert "defaults.layout" in str(ei.value)


def test_backend_settings_expand_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("AICDO_CONFIG", raising=False)
    (tmp_path / "aicdo.toml").write_text(
        '[backends.align]\nbinary = "~/tools/s2l.py"\nalign_home = "~"\n'
        'flags = ["~/a", "x~"]\nn = 3\nurl = "http://h/~u"\n'
    )
    s = load_config(tmp_path).backend_settings("align")
    home = str(tmp_path / "home")
    assert s["binary"] == f"{home}/tools/s2l.py" and s["align_home"] == home
    assert s["flags"] == [f"{home}/a", "x~"] and s["n"] == 3 and s["url"] == "http://h/~u"


def test_fake_backend_hidden_unless_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from aicdo.backends.registry import BackendRegistry

    monkeypatch.delenv("AICDO_FAKE_BACKEND", raising=False)
    names = BackendRegistry().names()
    assert "fake" not in names and "klayout" in names
    monkeypatch.setenv("AICDO_FAKE_BACKEND", "1")
    assert "fake" in BackendRegistry().names()
