"""Guard: the generic layers never branch on a backend's name.

Behaviour and wording of a backend come from its capability features and hooks (see "Capability
features" in docs/architecture.md). This test fails on `== "native"`-style comparisons, membership
tests and dicts keyed by backend names in core, api, ir, cli and web/src (non-test files).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAMES = (
    "native|aicl|align|magical|bag|klayout|virtuoso|ngspice|xyce|magic|xschem|netgen|spectre"
)
PATTERNS = [
    # x == "aicl", x !== 'bag', case "native":, x in ("align", ...), startswith("magical")
    re.compile(rf"(==|!=|===|!==)\s*[\"'`]({NAMES})[\"'`]"),
    re.compile(rf"[\"'`]({NAMES})[\"'`]\s*(==|!=|===|!==)"),
    re.compile(rf"\bcase\s+[\"'`]({NAMES})[\"'`]\s*:"),
    re.compile(rf"\bin\s*[(\[{{]\s*[\"'`]({NAMES})[\"'`]"),
    re.compile(rf"startswith\(\s*[\"'`]({NAMES})"),
    re.compile(rf"^\s*[\"']({NAMES})[\"']\s*:", re.M),  # dict keyed by a backend name
]
DIRS = [
    ROOT / "src/aicdo/core",
    ROOT / "src/aicdo/api",
    ROOT / "src/aicdo/ir",
    ROOT / "src/aicdo/cli",
    ROOT / "web/src",
]
SUFFIXES = {".py", ".ts", ".tsx"}

#: (path relative to the repo, matched text) -> why it stays. These are layout kinds (data
#: formats a backend registers by its `ref` feature), not branches on a backend.
ALLOWED: dict[tuple[str, str], str] = {
    ("src/aicdo/ir/layoutref.py", '"native":'): "LayoutRef kind -> required field (data format)",
    ("src/aicdo/core/layoutview.py", '== "native"'): "layout kind: reads the native run's "
    "routing.json",
    ("web/src/lib/stages.ts", 'case "native":'): "layout kind label (data format)",
}


def _hits() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for base in DIRS:
        for path in sorted(base.rglob("*")):
            parts = set(path.parts)
            if path.suffix not in SUFFIXES or "__tests__" in parts or "node_modules" in parts:
                continue
            if path.name.endswith((".test.ts", ".test.tsx")):
                continue
            text = path.read_text(errors="replace")
            rel = str(path.relative_to(ROOT))
            for pat in PATTERNS:
                out.extend((rel, m.group(0).strip()) for m in pat.finditer(text))
    return out


def test_no_backend_name_branches_in_generic_layers() -> None:
    found = [h for h in _hits() if h not in ALLOWED]
    assert not found, (
        "backend-name branches in generic code; declare a capability feature or a Backend hook "
        f"instead (docs/architecture.md, 'Capability features'): {found}"
    )


def test_allow_list_has_no_stale_entries() -> None:
    hits = set(_hits())
    stale = [k for k in ALLOWED if k not in hits]
    assert not stale, f"allow-list entries that no longer match: {stale}"


def test_guard_patterns_catch_the_known_forms() -> None:
    samples = [
        'if backend == "aicl":',
        "return backend === 'aicl';",
        'case "native": return 1;',
        'if name in ("bag", "x"):',
        'x.startswith("magical")',
    ]
    for s in samples:
        assert any(p.search(s) for p in PATTERNS), s
    assert not any(p.search('"native_ref": 1') for p in PATTERNS)
