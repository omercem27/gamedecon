"""`python3 -m gamedecon frame`: any moment of a recording as a picture.

Used to check a number against the video ("what was on screen at 12:34.5?"), to cut a
booster icon with --box, and to cut a blocker icon for the rules with --board-cell: the
board is analysed on that frame and exactly one cell (gap centre to gap centre) is saved.
"""
import os
import shutil
import tempfile
from typing import Tuple

from .data import parse_moment
from .media import grab
from .model import FrameRef


def _parse_box(text: str) -> Tuple[float, float, float, float]:
    try:
        values = tuple(float(part) for part in text.split(","))
    except ValueError:
        values = ()
    if len(values) != 4 or not (0 <= values[0] < values[2] <= 1 and 0 <= values[1] < values[3] <= 1):
        raise ValueError("--box needs four numbers from 0 to 1 as x1,y1,x2,y2, for example "
                         "0.1,0.88,0.25,0.95")
    return values  # type: ignore[return-value]


def _parse_cell(text: str) -> Tuple[int, int]:
    try:
        row, col = (int(part) for part in text.split(","))
    except ValueError:
        raise ValueError("--board-cell needs ROW,COL counted from 0 at the top-left, for "
                         "example 2,3")
    return row, col


def save_frame(video: str, moment: str, out_path: str, box: str = "", rules_path: str = "",
               board_cell: str = "") -> str:
    """Write the frame shown at `moment` (optionally a crop or one board cell) to `out_path`."""
    if not os.path.exists(video):
        raise ValueError("Cannot find the recording %s." % video)
    _, ms = parse_moment(moment)
    fmt = "png" if out_path.lower().endswith(".png") else "jpg"
    crop = _parse_box(box) if box else None
    if board_cell:
        if not rules_path:
            raise ValueError("--board-cell needs --rules, to know where the board is.")
        return _save_board_cell(video, ms, out_path, rules_path, _parse_cell(board_cell))
    folder = tempfile.mkdtemp(prefix="gamedecon-frame-")
    try:
        result = grab(video, "v1", [ms], folder, box=crop, fmt=fmt, nearest=True)
        if ms not in result.paths:
            raise ValueError("There is no frame at %s in %s. %s" % (moment, video, result.problem))
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        shutil.move(result.paths[ms], out_path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return out_path


def _save_board_cell(video: str, ms: int, out_path: str, rules_path: str,
                     cell: Tuple[int, int]) -> str:
    from .icons import pixel_box, require_imaging
    from .layout import analyse_board
    from .rules import load_rules
    require_imaging()
    from PIL import Image
    rules = load_rules(rules_path)
    if rules.board is None:
        raise ValueError("The rules file declares no board (\"board\": {\"box\": [...]}).")
    folder = tempfile.mkdtemp(prefix="gamedecon-board-")
    try:
        result = grab(video, "v1", [ms], folder, box=rules.board.box, fmt="png", nearest=True)
        if ms not in result.paths:
            raise ValueError("There is no frame at that time in %s." % video)
        layout = analyse_board(result.paths[ms], rules.board, {}, FrameRef("v1", ms, ms, ""))
        row, col = cell
        if layout.grid is None or not (0 <= row < layout.rows and 0 <= col < layout.cols):
            raise ValueError("The board at that moment has %d rows and %d columns; cell %d,%d is "
                             "not on it." % (layout.rows, layout.cols, row, col))
        grid = layout.grid
        left = grid.x0 + col * grid.pitch_x
        top = grid.y0 + row * grid.pitch_y
        with Image.open(result.paths[ms]) as picture:
            box = (left / picture.width, top / picture.height,
                   min(1.0, (left + grid.pitch_x) / picture.width),
                   min(1.0, (top + grid.pitch_y) / picture.height))
            icon = picture.convert("RGB").crop(pixel_box(box, picture.width, picture.height))
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        icon.save(out_path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return out_path
