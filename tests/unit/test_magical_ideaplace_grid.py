"""Even-size helpers of the IdeaPlaceEx host (odd bbox lengths abort IdeaPlaceEx)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import aicdo.backends.magical as mg


def _host() -> ModuleType:
    path = Path(mg.__file__).parent / "plugin_host.py"
    spec = importlib.util.spec_from_file_location("ph_grid_under_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_even_cell_size_and_grid() -> None:
    ph = _host()
    assert ph.even_cell_size(10880, 2035) == (10880, 2036)
    assert ph.even_cell_size(1, 3) == (2, 4)
    assert ph.even_grid(200) == 200
    assert ph.even_grid(201) == 202
    assert ph.even_grid(0) == 2


def test_even_pin_box_outward_and_clamped() -> None:
    ph = _host()
    assert ph.even_pin_box((11, 21, 31, 41), 100, 100) == (10, 20, 32, 42)
    assert ph.even_pin_box((-3, 0, 101, 99), 100, 100) == (0, 0, 100, 100)
    # IdeaPlaceEx pad length stays even: (grid - len % grid) is even for even grid/len
    w, h = ph.even_cell_size(10880, 2035)
    assert (h + 2 * 200) % 2 == 0


def test_grid_cell_size_grows_outward() -> None:
    ph = _host()
    assert ph.grid_cell_size(2360, 20790, 200) == (2400, 20800)
    assert ph.grid_cell_size(2400, 400, 200) == (2400, 400)
    assert ph.grid_cell_size(1, 199, 200) == (200, 200)
    assert ph.grid_cell_size(0, 0, 200) == (200, 200)


def test_mirror_box_x_round_trip() -> None:
    ph = _host()
    box = (10, 20, 40, 60)
    mirrored = ph.mirror_box_x(box, 100)
    assert mirrored == (60, 20, 90, 60)
    assert ph.mirror_box_x(mirrored, 100) == box


def test_mirrored_pin_stays_inside_grown_cell() -> None:
    """A mirrored cell is padded on the left: its pins move by the padding and stay inside."""
    ph = _host()
    bw, bh = 2360, 20790
    cw, ch = ph.grid_cell_size(*ph.even_cell_size(bw, bh), 200)
    pad = cw - bw
    box = list(ph.mirror_box_x((0, 0, 100, 100), bw))
    box[0] += pad
    box[2] += pad
    assert ph.even_pin_box(box, cw, ch) == (cw - 100, 0, cw, 100)
    # the block's lower-left corner in the cell frame is `pad`: the host adds it back
    assert pad + bw == cw


def test_abort_message_names_reason_and_log_tail() -> None:
    from aicdo.backends.magical.plugins import IDEAPLACE_MAX_CELLS, abort_message

    err = (
        "worker 'magical.ideaplace' exited (code -6)\n"
        "[INF] Ideaplace: Entering global placement...\n"
        "python: Eigen/PlainObjectBase.h:303: resize: Assertion `size >= 0' failed.\n"
    )
    msg = abort_message(err, IDEAPLACE_MAX_CELLS + 9)
    assert "IdeaPlaceEx aborted while placing 109 cells (code -6)" in msg
    assert "reason: python: Eigen/PlainObjectBase.h:303" in msg
    assert "more than 100 cells" in msg
    assert "Entering global placement" in msg
    assert "more than" not in abort_message(err, 5)
