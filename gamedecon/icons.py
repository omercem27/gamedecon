"""Blocker icons: cutting them from a recording and finding them on a board.

A blocker icon is a picture of exactly one board cell holding the blocker, from the middle
of one gap to the middle of the next; its pixel size does not matter. To compare it with a
board, every cell of the board and the icon are resampled to the same size (CANON_CELL_PX),
and the centre of the icon is matched against the centre of each cell with normalised
cross-correlation (-1 to 1, colour channels with their mean removed). The centre only,
because the cell outline would otherwise make every framed icon look alike. The constants
were measured in the board-layout probe on 3,000 synthetic boards and real H.264 frames:
true matches score 0.75-0.99, the best false match below 0.40, so 0.6 is the default
threshold with room on both sides.

numpy and Pillow are optional for GameDecon as a whole; without them `LayoutUnavailable` is
raised, which the pipeline reports as a missing dependency.
"""
import os
from typing import Dict, List, Optional, Sequence, Tuple

try:
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view
    from PIL import Image
except ImportError:  # reported through require_imaging() when the module is used
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]

from .model import Box

CANON_CELL_PX = 32              # every cell is resampled to this size before matching
TEMPLATE_INNER_PX = 20          # the centre of the icon that is matched (skips the outline)
SEARCH_RADIUS_PX = 2            # +-2 of 32 px absorbs sloppy icon crops and lattice error
TEMPLATE_SCALES = (0.9, 1.0, 1.1)
MIN_PATCH_STD = 4.0             # flatter patches cannot match anything (grey levels)
# A cell may stick out of the board box by this share of a cell (the same as in layout.py).
CELL_CLIP_TOLERANCE = 0.2


class LayoutUnavailable(Exception):
    """numpy or Pillow is missing, so boards and icons cannot be looked at."""


def require_imaging() -> None:
    """Raise LayoutUnavailable with the install command when numpy or Pillow is missing."""
    if np is None or Image is None:
        raise LayoutUnavailable("Board layouts and icons need numpy and Pillow. Install them with: "
                                "python3 -m pip install --user numpy pillow")


def load_icons(blockers: Sequence[object]) -> Dict[str, "Image.Image"]:
    """The icon pictures of the rules' blockers, by name (blockers without an icon are left
    out). Raises LayoutUnavailable without numpy or Pillow, OSError for an unreadable file."""
    require_imaging()
    icons = {}
    for blocker in blockers:
        path = getattr(blocker, "icon_path", "")
        if path and os.path.exists(path):
            with Image.open(path) as picture:
                icons[getattr(blocker, "name")] = picture.convert("RGB")
    return icons


def pixel_box(box: Box, width: int, height: int) -> Tuple[int, int, int, int]:
    """The shared box-to-pixel rule: left and top rounded down, right and bottom up."""
    import math
    left = min(max(int(math.floor(box[0] * width)), 0), width)
    top = min(max(int(math.floor(box[1] * height)), 0), height)
    right = min(max(int(math.ceil(box[2] * width)), left), width)
    bottom = min(max(int(math.ceil(box[3] * height)), top), height)
    return left, top, right, bottom


def crop_picture(path: str, box: Box, out_path: str) -> str:
    """Cut a box out of a picture (for example a booster icon from a frame)."""
    require_imaging()
    with Image.open(path) as picture:
        crop = picture.convert("RGB").crop(pixel_box(box, picture.width, picture.height))
    temporary = out_path + ".tmp.png"
    crop.save(temporary)
    os.replace(temporary, out_path)
    return out_path


def to_grey(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114


def canonical_cells(crop: Image.Image, xs: List[float], ys: List[float],
                    radius: int = SEARCH_RADIUS_PX) -> np.ndarray:
    """Every lattice cell resampled to CANON_CELL_PX, plus a border of `radius` pixels.

    Returns float32 (rows, cols, size, size, 3).  Resampling to a fixed cell size removes
    the difference in cell size between levels, so one icon works for 6x6 and 9x11 boards.
    The whole lattice is resampled once and then cut up, which is far quicker than one
    resize per cell.
    """
    rows, cols = len(ys) - 1, len(xs) - 1
    px, py = xs[1] - xs[0], ys[1] - ys[0]
    pad_x = px * radius / CANON_CELL_PX
    pad_y = py * radius / CANON_CELL_PX
    # Pillow cannot resample a box that sticks out of the image: replicate the border first.
    margin = int(np.ceil(max(px, py) * (CELL_CLIP_TOLERANCE + 0.2))) + 2
    padded = Image.fromarray(np.pad(np.asarray(crop), ((margin, margin), (margin, margin),
                                                       (0, 0)), mode="edge"))
    box = (xs[0] - pad_x + margin, ys[0] - pad_y + margin,
           xs[-1] + pad_x + margin, ys[-1] + pad_y + margin)
    out_size = (cols * CANON_CELL_PX + 2 * radius, rows * CANON_CELL_PX + 2 * radius)
    board = np.asarray(padded.resize(out_size, Image.BILINEAR, box=box, reducing_gap=None),
                       dtype=np.float32)
    size = CANON_CELL_PX + 2 * radius
    out = np.zeros((rows, cols, size, size, 3), dtype=np.float32)
    for r in range(rows):
        for c in range(cols):
            y, x = r * CANON_CELL_PX, c * CANON_CELL_PX
            out[r, c] = board[y:y + size, x:x + size]
    return out


def icon_templates(icon: Image.Image, colour: bool, inner_px: int = TEMPLATE_INNER_PX,
                   scales: Sequence[float] = TEMPLATE_SCALES) -> List[np.ndarray]:
    """Centre part of the icon at a few scales, zero-mean and unit-norm."""
    templates = []
    for scale in scales:
        size = max(inner_px, int(round(CANON_CELL_PX * scale)))
        resized = np.asarray(icon.convert("RGB").resize((size, size), Image.BILINEAR),
                             dtype=np.float32)
        off = (size - inner_px) // 2
        inner = resized[off:off + inner_px, off:off + inner_px]
        data = inner if colour else to_grey(inner)[..., None]
        data = data - data.mean(axis=(0, 1), keepdims=True)
        norm = float(np.sqrt((data ** 2).sum()))
        templates.append(data / max(norm, 1e-6))
    return templates


def match_scores(cells: np.ndarray, templates: List[np.ndarray], colour: bool,
                 radius: int = SEARCH_RADIUS_PX) -> np.ndarray:
    """Best normalised cross-correlation of the templates inside each canonical cell.

    The template (centre of the icon) is tried at every offset up to `radius` pixels around
    the centred position, never further: further out the cell's own outline comes into view
    and starts to look like any icon that has a frame.
    """
    rows, cols = cells.shape[:2]
    inner_px = templates[0].shape[0]
    span = inner_px + 2 * radius
    start = (cells.shape[2] - span) // 2
    cells = cells[:, :, start:start + span, start:start + span]
    data = cells if colour else to_grey(cells)[..., None]
    flat = data.reshape((rows * cols,) + data.shape[2:])
    windows = sliding_window_view(flat, (inner_px, inner_px), axis=(1, 2))
    # windows: (cells, positions_y, positions_x, channels, th, tw)
    windows = windows - windows.mean(axis=(4, 5), keepdims=True)
    energy = (windows ** 2).sum(axis=(3, 4, 5))
    pixels = inner_px * inner_px * windows.shape[3]
    flat_std = np.sqrt(energy / pixels)
    best = np.zeros(rows * cols, dtype=np.float32)
    for template in templates:
        t = np.transpose(template, (2, 0, 1))
        dots = np.einsum("nyxchw,chw->nyx", windows, t, optimize=True)
        ncc = dots / np.maximum(np.sqrt(energy), 1e-6)
        ncc = np.where(flat_std >= MIN_PATCH_STD, ncc, 0.0)
        best = np.maximum(best, ncc.reshape(rows * cols, -1).max(axis=1))
    return best.reshape(rows, cols)
