"""The file browser (`/files/roots`, `/files`) and the multi-file upload: roots, safety, secrets."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from aicdo.core.files import UnsafeFsPath, file_roots, is_hidden, list_dir, resolve_in_root
from tests.conftest import make_engine

V1 = "/api/v1"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A project with a design, a shared directory and an outside directory a symlink points to."""
    root = tmp_path / "p"
    (root / ".aicdo").mkdir(parents=True)
    (root / ".aicdo" / "config.toml").write_text('pdk = "ihp-sg13g2"\n')
    (root / "schem").mkdir()
    (root / "schem" / "ota.sch").write_text("v {xschem}")
    (root / "schem" / "ota.sym").write_text("v {xschem}")
    (root / "schem" / "api_token.txt").write_text("nope")
    (root / "schem" / "server.key").write_text("nope")
    (root / "netlist.sp").write_text("* n\n")
    (root / "zeta").mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "passwd").write_text("x")
    (root / "schem" / "escape").symlink_to(tmp_path / "outside")
    (root / "schem" / "leak").symlink_to(tmp_path / "outside" / "passwd")
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "lib.sp").write_text("* lib\n")
    return root


@pytest.fixture
def client(tree: Path, tmp_path: Path, registry: BackendRegistry) -> Iterator[TestClient]:
    toml = f'[files]\nroots = ["{tmp_path / "shared"}", "{tmp_path / "missing"}"]\n'
    eng = make_engine(tree, registry, toml)
    with TestClient(create_app(eng)) as c:
        c.post(f"{V1}/designs", json={"name": "ota", "netlist": "* n\n"})
        yield c


def test_roots(client: TestClient, tree: Path, tmp_path: Path) -> None:
    roots = client.get(f"{V1}/files/roots", params={"design": "ota"}).json()
    by_id = {r["id"]: r for r in roots}
    assert by_id["project"]["path"] == str(tree.resolve())
    assert by_id["design"]["path"] == str((tree / ".aicdo" / "designs" / "ota").resolve())
    assert by_id["config:0"]["path"] == str((tmp_path / "shared").resolve())
    assert by_id["config:0"]["label"] == "shared"
    assert "config:1" not in by_id  # a missing directory is left out, not an error
    # without a design there is no design root; an unknown design is a 404
    assert "design" not in {r["id"] for r in client.get(f"{V1}/files/roots").json()}
    assert client.get(f"{V1}/files/roots", params={"design": "nope"}).status_code == 404


def test_listing_dirs_first_and_hidden_secrets(client: TestClient) -> None:
    top = client.get(f"{V1}/files", params={"root": "project"}).json()
    assert top["path"] == "" and top["parent"] is None
    names = [(e["name"], e["type"]) for e in top["entries"]]
    assert names[:3] == [(".aicdo", "dir"), ("schem", "dir"), ("zeta", "dir")]
    assert ("netlist.sp", "file") in names
    assert all(e["type"] == "dir" for e in top["entries"][:3])
    f = next(e for e in top["entries"] if e["name"] == "netlist.sp")
    assert f["size"] == 4 and f["mtime"] is not None
    hidden = client.get(f"{V1}/files", params={"root": "project", "path": ".aicdo"}).json()
    assert "config.toml" not in [e["name"] for e in hidden["entries"]]
    schem = client.get(f"{V1}/files", params={"root": "project", "path": "schem"}).json()
    assert schem["parent"] == "" and schem["path"] == "schem"
    shown = {e["name"] for e in schem["entries"]}
    assert shown == {
        "ota.sch",
        "ota.sym",
    }  # token / key files and symlinks leaving the root are gone
    shared = client.get(f"{V1}/files", params={"root": "config:0"}).json()
    assert [e["name"] for e in shared["entries"]] == ["lib.sp"]


def test_never_escapes_a_root(client: TestClient, tmp_path: Path) -> None:
    for bad in ("..", "../outside", "schem/../../outside", "/etc", str(tmp_path / "outside")):
        r = client.get(f"{V1}/files", params={"root": "project", "path": bad})
        assert r.status_code == 400, bad
        assert "passwd" not in r.text
    for link in ("schem/escape", "schem/leak"):
        r = client.get(f"{V1}/files", params={"root": "project", "path": link})
        assert r.status_code in (400, 404), link
    assert client.get(f"{V1}/files", params={"root": "nosuch"}).status_code == 404
    assert (
        client.get(f"{V1}/files", params={"root": "project", "path": "missing"}).status_code == 404
    )
    assert (
        client.get(f"{V1}/files", params={"root": "project", "path": "netlist.sp"}).status_code
        == 404
    )


def test_requires_the_token(tree: Path, registry: BackendRegistry) -> None:
    with TestClient(create_app(make_engine(tree, registry), token="tok")) as c:
        assert c.get(f"{V1}/files/roots").status_code == 401
        assert c.get(f"{V1}/files", params={"root": "project"}).status_code == 401
        ok = c.get(
            f"{V1}/files", params={"root": "project"}, headers={"Authorization": "Bearer tok"}
        )
        assert ok.status_code == 200


def test_core_helpers(tree: Path, tmp_path: Path) -> None:
    assert resolve_in_root(tree, "schem") == (tree / "schem").resolve()
    for bad in ("../x", "/abs", "schem/escape/passwd", "a/../../b"):
        with pytest.raises(UnsafeFsPath):
            resolve_in_root(tree, bad)
    assert is_hidden(Path(".aicdo/config.toml"))
    assert not is_hidden(Path("other/config.toml"))
    for name in ("api_token.txt", "my-secret.json", "id_rsa", "x.pem", ".env.local", "credentials"):
        assert is_hidden(Path(name)), name
    for name in ("ota.sch", "tokenizer.py", "secretary.txt", "netlist.sp"):
        assert not is_hidden(Path(name)), name
    pdks = {"ihp-sg13g2": str(tmp_path / "shared")}
    roots = file_roots(tree, pdks, [], None, None, any_dir=False)
    assert [r.id for r in roots] == ["project", "pdk:ihp-sg13g2"]
    roots = file_roots(tree, {"ihp-sg13g2": str(tmp_path / "shared")}, [], None, None)
    assert [r.id for r in roots][-1] == "system:/" and roots[-1].path == "/"
    assert all(r.kind == "system" for r in roots if r.id in ("home", "system:/"))
    listing = list_dir("project", tree, "zeta")
    assert listing.entries == [] and listing.parent == ""


def test_upload_batch(client: TestClient, tree: Path) -> None:
    r = client.post(
        f"{V1}/designs/ota/files",
        files=[
            ("files", ("ota.sch", b"v {xschem}\n")),
            ("files", ("../../evil.sym", b"sym")),
            ("files", ("ota.sch", b"again")),  # a duplicate name gets a suffix
        ],
    )
    assert r.status_code == 200, r.text
    body = r.json()
    base = tree / ".aicdo" / "designs" / "ota" / "uploads" / body["batch"]
    assert Path(body["dir"]) == base and base.is_dir()
    names = [f["name"] for f in body["files"]]
    assert names == ["ota.sch", "evil.sym", "ota_1.sch"]
    for f in body["files"]:
        p = Path(f["path"])
        assert p.is_absolute() and p.parent == base and p.is_file()
        assert f["size"] == p.stat().st_size
    assert not (tree.parent / "evil.sym").exists() and not (tree / "evil.sym").exists()
    # the batch shows up in the design root of the browser, and uploading nothing is an error
    listing = client.get(
        f"{V1}/files",
        params={"root": "design", "design": "ota", "path": f"uploads/{body['batch']}"},
    ).json()
    assert {e["name"] for e in listing["entries"]} == set(names)
    assert client.post(f"{V1}/designs/ota/files").status_code == 422
    # a hostile name that cannot be made safe is refused
    bad = client.post(f"{V1}/designs/ota/files", files=[("files", ("..", b"x"))])
    assert bad.status_code in (200, 422)
    if bad.status_code == 200:
        assert bad.json()["files"][0]["name"] == "upload"


def test_upload_batch_size_cap(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from aicdo.api import app as app_mod

    monkeypatch.setattr(app_mod, "MAX_UPLOAD", 10)
    r = client.post(f"{V1}/designs/ota/files", files=[("files", ("big.sch", b"x" * 11))])
    assert r.status_code == 413
    r = client.post(
        f"{V1}/designs/ota/files",
        files=[("files", ("a.sch", b"x" * 6)), ("files", ("b.sym", b"x" * 6))],
    )
    assert r.status_code == 413  # the total counts too
    ok = client.post(f"{V1}/designs/ota/files", files=[("files", ("a.sch", b"x" * 6))])
    assert ok.status_code == 200


def test_single_file_upload_still_works(client: TestClient) -> None:
    r = client.post(
        f"{V1}/designs/ota/files",
        files={"file": ("my.sp", b"* n\nR1 a b 1k\n")},
        data={"role": "netlist"},
    )
    assert r.status_code == 200 and r.json()["role"] == "netlist"
    assert os.path.basename(r.json()["name"]) == "my.sp"


def test_backend_roots_are_browsable(tree: Path, tmp_path: Path, registry: BackendRegistry) -> None:
    """A backend's own directories (`Backend.file_roots`: the BAG workspaces) are roots too, so a
    template specs file can be browsed for; an unconfigured BAG adds none."""
    from aicdo.backends.bag import BagBackend

    registry.register(BagBackend)
    home = tmp_path / "bag"
    specs = home / "ws_ihp" / "data" / "pkg" / "specs_gen" / "inv"
    specs.mkdir(parents=True)
    (specs / "gen.yaml").write_text("lay_class: a.B\nparams: {}\n")
    eng = make_engine(tree, registry, f'[backends.bag]\nbag_home = "{home}"\n')
    with TestClient(create_app(eng)) as c:
        roots = {r["id"]: r for r in c.get(f"{V1}/files/roots").json()}
        root = roots["backend:bag:0"]
        assert root["kind"] == "backend" and root["label"] == "BAG ws_ihp (ihp-sg13g2)"
        assert root["path"] == str((home / "ws_ihp").resolve())
        listing = c.get(
            f"{V1}/files", params={"root": "backend:bag:0", "path": "data/pkg/specs_gen/inv"}
        ).json()
        assert [e["name"] for e in listing["entries"]] == ["gen.yaml"]
        assert listing["abs"] == str((specs).resolve())
    eng = make_engine(tree, registry, f'[backends.bag]\nbag_home = "{tmp_path / "nowhere"}"\n')
    with TestClient(create_app(eng)) as c:
        assert not [r for r in c.get(f"{V1}/files/roots").json() if r["kind"] == "backend"]


def test_any_dir_root_lists_outside_the_project_but_hides_secrets(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "amp.sch").write_text("v {xschem}\n")
    (outside / "api_token.txt").write_text("x")
    rel = str(outside.relative_to("/"))
    names = [e.name for e in list_dir("system:/", Path("/"), rel).entries]
    assert "amp.sch" in names and "api_token.txt" not in names
