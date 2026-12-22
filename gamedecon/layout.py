"""Understanding the level board: grid, colours, blockers, progress.

The rules declare where the board is. For a crop of that box, `analyse_board` finds the grid
of cells and describes every cell as a colour, a blocker or empty:

1. Per axis, an "edge crossing" profile (how much colour step each row or column runs
   across) is folded at candidate pitches; gap lines between cells show as a clean valley.
   The smallest pitch whose valley is nearly as deep as the best one is the cell pitch.
2. Each lattice cell gets the median colour of its centre and the colour of the gap corners
   around it. A cell whose centre stands out from both is a block; an empty slot that is
   visibly lighter than the background still belongs to the board.
3. Blockers are recognised by matching the rules' icons (icons.py).
4. Block colours are clustered in CIE Lab and named from their hue (red, yellow, ...), or
   given the names the rules declare.
5. Same-colour 4-connected groups are counted, and a small schematic picture is drawn.

The approach and every constant come from the board-layout probe, which measured it on
3,000 degraded synthetic boards (exact grid and every cell right on 99.3 % without hints,
99.97 % with rows and cols declared, every wrong board flagged) and on real H.264 frames.
Known limits: cells must be separated by visible gaps of about 3 px or more, an all-empty
outer row that looks like the background cannot be seen (flagged), and blockers drawn on top
of a coloured block are not recognised as such.

numpy and Pillow are optional; without them `LayoutUnavailable` is raised.
"""
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple  # noqa: F401

try:
    import numpy as np
    from PIL import Image, ImageDraw
except ImportError:  # reported through icons.require_imaging() when the module is used
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]

from .icons import (CANON_CELL_PX, LayoutUnavailable, canonical_cells, icon_templates,
                    match_scores, require_imaging)
from .model import BoardGrid, BoardLayout, FrameRef

__all__ = ["LayoutUnavailable", "analyse_board", "cleared_cells", "same_layout",
           "same_picture", "write_schematic"]

# ---------------------------------------------------------------- named constants
# A pixel counts as part of a real edge when the colour step across it (largest channel, 0-255,
# central difference) reaches this.  Measured in probe_gradients.py at JPEG quality 30-70 with
# blur: codec ringing inside gaps is below 14 in 99 percent and below 25 in 99.9 percent of
# pixels; real cell edges are above 27 in 99 percent of cells (median 90-130).
EDGE_MIN_STEP = 24.0
# The step is clipped here so one very bright cell does not outweigh several darker ones.
EDGE_CLIP_STEP = 96.0
# Boards larger than this per side are not expected on a phone screen.
MAX_CELLS_PER_SIDE = 20
MIN_PITCH_PX = 10.0
# Pitch candidates are scanned in steps of this many pixels (thin gaps need a fine scan:
# the lattice may drift at most half a gap over the whole board).
PITCH_SCAN_STEP = 0.1
# Among all pitches whose gap lines are nearly as clean as the best one, take the smallest:
# every multiple of the true pitch is equally clean, no smaller pitch is.
PITCH_KEEP_RATIO = 0.8
# The first clean-enough candidate sits on the rising slope of the true peak; the peak is
# searched up to this share above it (far below the next multiple, which is +100 percent).
PITCH_CLIMB_SHARE = 0.08
PITCH_PLATEAU_TOLERANCE = 0.02
# Check of a finished lattice: in a real cell most of the middle is one colour.  A lattice
# that is 2x or 3x too coarse (possible when gaps are only 2 px wide) puts several blocks and
# a gap cross into each "cell".  Measured: true lattices >= 0.85, coarse ones 0.3 to 0.5.
UNIFORM_REGION_SHARE = 0.6        # middle part of the cell that is examined
UNIFORM_CHANNEL_TOLERANCE = 30.0  # a pixel "has the cell's colour" within this many levels
UNIFORM_MIN_SHARE = 0.7           # below this a lattice with faint gaps is doubted
UNIFORM_RESCUE_SHARE = 0.85       # a finer lattice must reach this to replace it
UNIFORM_MAX_DIVISOR = 4           # finer lattices tried when the check fails: pitch / 2..4
# The check only runs when the gaps are faint (valley depth below this); with clear gaps the
# scan never picks a multiple (depth at the true pitch >= 0.84 of the best, exp_keep.py), and
# textured cells (blockers, detailed art) are legitimately not uniform.
CLEAR_VALLEY_DEPTH = 0.85
# A finer lattice must keep at least this share of the coarse lattice's valley depth
# (a wrong half pitch measures about 0.5, see exp_keep.py).
FINER_MIN_DEPTH_RATIO = 0.55
# Cells are treated as square when the two pitches agree within this share.
SQUARE_TOLERANCE = 0.04
# When they agree but differ by more than SQUARE_SNAP_MIN, the axis with fewer gap lines is
# refitted within SQUARE_SNAP_TOLERANCE of the other axis's pitch.
SQUARE_SNAP_MIN = 0.003
SQUARE_SNAP_TOLERANCE = 0.004
# The straight-line fit needs gaps at least this many cells apart; two neighbouring gaps
# alone pin the pitch no better than the scan does.
MIN_FIT_SPAN = 2
# Default search range around a pitch taken over from the other axis.
FORCED_PITCH_TOLERANCE = 0.02
# The straight-line fit through the gap centres may correct the scanned pitch by this share.
PITCH_REFINE_SHARE = 0.06
# Columns/rows whose profile is below this share of the 95th percentile are "nothing here".
EXTENT_MIN_SHARE = 0.08
# Valley depth (0-1) below which a pitch estimate is not trusted.
MIN_VALLEY_DEPTH = 0.35
# Lattice cells may stick out of the declared box by this share of a cell.
CELL_CLIP_TOLERANCE = 0.2
# Share of the cell (per side) used for the centre colour.
CENTRE_SHARE = 0.4
# Size of the background sample at lattice corners, as a share of the pitch.
CORNER_SHARE = 0.07
# CIE76 colour distances.
OCCUPIED_MIN_DELTA_E = 15.0     # centre versus local background: a block, not a hole
VISIBLE_MIN_DELTA_E = 4.5       # centre versus outside background: a visible empty slot
COLOR_MERGE_DELTA_E = 12.0      # clusters closer than this are the same colour
COLOR_AMBIGUOUS_MARGIN = 6.0    # a cell this close to a second cluster is doubtful
# Blocker matching.
MATCH_THRESHOLD = 0.6           # default for rules "match_threshold" (see report)
MATCH_GREY_ZONE = 0.08          # scores this close to the threshold are flagged
# Visible-empty logic: an unoccupied cell clearly unlike the board's gap colour and flat
# against its own corners is "outside"; this many of them prove the board sits on a panel.
PANEL_MIN_OUTSIDE_CELLS = 2
# Two neighbouring empty cells on the same plate differ by less than this (noise is ~1.5,
# a gradient adds ~0.5 per cell); a plate edge is a step of VISIBLE_MIN_DELTA_E or more.
PANEL_STEP_DELTA_E = 3.0
# Without hints an all-empty outer row cannot be seen when empties look like the background.
# The chance that a whole outer row is empty is about (share of empty cells) ** (cells per
# row); the layout is flagged when that chance reaches this value and the box has room.
HIDDEN_LINE_RISK = 0.005
# Share of the holes inside the board that must look like slots before slot style is assumed.
SLOT_MIN_SHARE_OF_HOLES = 0.6
# Boards inside a declared frame (board.frame_color).
OUTSIDE_CELL = "(outside)"       # label of a grid cell that is not part of the board (L shapes)
FRAME_DELTA_E = 10.0            # a pixel this close to the frame colour is frame
FRAME_LINE_SHARE = 0.02         # a row or column of the box holds frame above this share
FRAME_THICKNESS_TOLERANCE = 0.3  # seen thickness versus frame_cells (soft edges count as inside)
FRAMED_PITCH_TOLERANCE = 0.04   # width and height must give the same cell size within this share
FRAMED_CELL_SHARE = 0.8         # middle part of a cell whose four quarters must be one colour
FRAMED_CELL_DELTA_E = 14.0      # ... within this distance
FRAMED_MIN_SCORE = 0.8          # share of one-coloured cells below which no grid is taken
FRAMED_MIN_LEAD = 0.1           # ... and by which the best grid must beat the next one
FRAMED_FRAME_CELL = 0.25        # a cell with this share of frame pixels is not a board cell
FRAMED_CLEAN_CELL = 0.05        # a board cell has fewer frame pixels than this
SCHEMATIC_CELL_PX = 24
SCHEMATIC_GAP_PX = 2
SCHEMATIC_MARGIN_PX = 6


# ---------------------------------------------------------------- data
@dataclass
class AxisFit:
    """Lattice along one axis of the board crop."""
    pitch: float = 0.0
    first_line: float = 0.0          # position of one gap centre (pixels in the crop)
    gap: float = 0.0                 # estimated gap width in pixels
    depth: float = 0.0               # 0-1, how clean the gap lines are
    extent: Tuple[int, int] = (0, 0)
    gap_lines: int = 0               # distance (in cells) between the outermost gaps fitted
    ok: bool = False
    note: str = ""


@dataclass
class Lattice:
    """Detected grid geometry in crop pixels; reused for the last frame of an attempt."""
    x0: float
    y0: float
    pitch_x: float
    pitch_y: float
    rows: int
    cols: int


@dataclass
class Measurement:
    """What analyse_crop found, before it becomes a BoardLayout."""
    rows: int
    cols: int
    cells: List[List[str]]
    color_counts: Dict[str, int]
    blocker_counts: Dict[str, int]
    object_count: int
    empty_cells: int
    confidence: str = "high"
    problems: List[str] = field(default_factory=list)
    grid: Optional[Lattice] = None
    palette: Dict[str, Tuple[int, int, int]] = field(default_factory=dict)
    blocker_scores: Dict[str, List[List[float]]] = field(default_factory=dict)
    diagnostics: Dict[str, float] = field(default_factory=dict)


# ---------------------------------------------------------------- colour helpers
def rgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """sRGB (0-255, last axis = 3) to CIE L*a*b* (D65)."""
    c = np.asarray(rgb, dtype=np.float64) / 255.0
    linear = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    m = np.array([[0.4124564, 0.3575761, 0.1804375],
                  [0.2126729, 0.7151522, 0.0721750],
                  [0.0193339, 0.1191920, 0.9503041]])
    xyz = linear @ m.T
    xyz = xyz / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16.0 / 116.0)
    lab = np.empty_like(f)
    lab[..., 0] = 116.0 * f[..., 1] - 16.0
    lab[..., 1] = 500.0 * (f[..., 0] - f[..., 1])
    lab[..., 2] = 200.0 * (f[..., 1] - f[..., 2])
    return lab


def color_name(rgb: Sequence[float]) -> str:
    """Stable human name for a colour, from hue / saturation / brightness (HSV)."""
    r, g, b = [float(v) / 255.0 for v in rgb]
    mx, mn = max(r, g, b), min(r, g, b)
    value = mx
    saturation = 0.0 if mx == 0 else (mx - mn) / mx
    if value < 0.2:
        return "black"
    if saturation < 0.15:
        return "white" if value > 0.8 else "gray"
    if mx == r:
        hue = (60.0 * ((g - b) / (mx - mn))) % 360.0
    elif mx == g:
        hue = 60.0 * ((b - r) / (mx - mn)) + 120.0
    else:
        hue = 60.0 * ((r - g) / (mx - mn)) + 240.0
    if 15.0 <= hue < 45.0 and value < 0.6:
        return "brown"
    for upper, name in HUE_NAMES:
        if hue < upper:
            return name
    return "red"


# Upper hue bound (degrees) of each name; red wraps around 0.
HUE_NAMES = [(15.0, "red"), (40.0, "orange"), (70.0, "yellow"), (160.0, "green"),
             (200.0, "cyan"), (255.0, "blue"), (290.0, "purple"), (345.0, "pink")]


# ---------------------------------------------------------------- step 2: lattice per axis
def crossing_profile(rgb: np.ndarray, axis: int) -> np.ndarray:
    """How much "edge" each column (axis=0) or row (axis=1) of the crop runs across.

    A column that lies in the gap between two cell columns crosses no cell's top or bottom
    edge, so its value is near zero; a column through cells crosses two edges per cell.
    Using the gradient *along* the line makes this independent of the background colour.
    """
    img = rgb.astype(np.float32)
    if axis == 0:
        step = np.abs(img[2:, :, :] - img[:-2, :, :]).max(axis=2)      # vertical step
        strong = np.clip(step, 0, EDGE_CLIP_STEP) * (step >= EDGE_MIN_STEP)
        return strong.sum(axis=0)
    step = np.abs(img[:, 2:, :] - img[:, :-2, :]).max(axis=2)          # horizontal step
    strong = np.clip(step, 0, EDGE_CLIP_STEP) * (step >= EDGE_MIN_STEP)
    return strong.sum(axis=1)


def active_extent(profile: np.ndarray) -> Tuple[int, int]:
    """First and last index (inclusive) where the profile shows board content."""
    level = np.percentile(profile, 95)
    if level <= 0:
        return (0, -1)
    active = np.nonzero(profile > EXTENT_MIN_SHARE * level)[0]
    if len(active) == 0:
        return (0, -1)
    return (int(active[0]), int(active[-1]))


def fold(profile: np.ndarray, pitch: float, positions: Optional[np.ndarray] = None,
         fill: Optional[float] = None) -> np.ndarray:
    """Mean of the profile at each phase of the pitch (bins at least one pixel wide).

    Bins are never narrower than a pixel, so every bin receives samples; a bin that still
    ends up empty (rounding) takes the mean of the profile so it can never look like a gap.
    `positions` and `fill` only save recomputing arange and the mean inside the pitch scan.
    """
    if positions is None:
        positions = np.arange(len(profile), dtype=np.float64)
    bins_count = max(2, int(np.floor(pitch)))
    bins = np.minimum((np.mod(positions, pitch) * (bins_count / pitch)).astype(np.int64),
                      bins_count - 1)
    sums = np.bincount(bins, weights=profile, minlength=bins_count)
    counts = np.bincount(bins, minlength=bins_count)
    folded = sums / np.maximum(counts, 1)
    if (counts == 0).any():
        folded[counts == 0] = profile.mean() if fill is None else fill
    return folded


def valley_depth(profile: np.ndarray, pitch: float, positions: Optional[np.ndarray] = None,
                 mean: Optional[float] = None) -> float:
    """1 when some phase of this pitch only ever hits empty lines, 0 when none stands out."""
    if mean is None:
        mean = float(profile.mean())
    if mean <= 0:
        return 0.0
    return 1.0 - float(fold(profile, pitch, positions, mean).min()) / mean


def scan_pitch(profile: np.ndarray, low: float, high: float) -> Tuple[float, float, np.ndarray,
                                                                         np.ndarray]:
    """Smallest pitch whose gap lines are (nearly) as clean as the cleanest.

    Every multiple of the true pitch is equally clean and no smaller pitch is, so the first
    candidate that reaches PITCH_KEEP_RATIO of the best depth is on the slope of the true
    peak; the peak itself is the best candidate within PITCH_CLIMB_SHARE above it.
    """
    candidates = np.arange(low, high + PITCH_SCAN_STEP, PITCH_SCAN_STEP)
    positions = np.arange(len(profile), dtype=np.float64)
    mean = float(profile.mean())
    depths = np.array([valley_depth(profile, p, positions, mean) for p in candidates])
    best = float(depths.max()) if len(depths) else 0.0
    if best <= 0:
        return 0.0, 0.0, candidates, depths
    first = int(np.argmax(depths >= PITCH_KEEP_RATIO * best))
    in_climb = (candidates >= candidates[first]) \
        & (candidates <= candidates[first] * (1.0 + PITCH_CLIMB_SHARE))
    local_best = float(depths[in_climb].max())
    peak = int(np.argmax(np.where(in_climb, depths, -1.0)))
    near = depths >= local_best - PITCH_PLATEAU_TOLERANCE
    start = peak
    while start > 0 and in_climb[start - 1] and near[start - 1]:
        start -= 1
    end = peak
    while end + 1 < len(depths) and in_climb[end + 1] and near[end + 1]:
        end += 1
    pitch = float(candidates[start:end + 1].mean())
    return pitch, local_best, candidates, depths


def valley_centre(folded: np.ndarray) -> Tuple[float, float]:
    """Centre (in bins) and width of the lowest valley of a circular profile."""
    n = len(folded)
    low = float(folded.min())
    threshold = low + 0.5 * (float(np.median(folded)) - low)
    start = int(np.argmin(folded))
    left = 0
    while left < n and folded[(start - left - 1) % n] < threshold:
        left += 1
    right = 0
    while right < n and folded[(start + right + 1) % n] < threshold:
        right += 1
    offsets = np.arange(-left, right + 1)
    values = folded[(start + offsets) % n]
    weights = (threshold - values) + 1e-9
    centre = start + float((offsets * weights).sum() / weights.sum()) + 0.5
    return centre, float(left + right + 1)


def gap_centres(inner: np.ndarray, pitch: float, first_line: float) -> Tuple[List[int],
                                                                               List[float]]:
    """Centre of every gap that has cell columns on both sides, with its lattice index.

    Lines next to an empty column are skipped: there the profile only falls off on one side,
    and where exactly it falls off depends on the art inside the cell (measured: up to 13 px
    early for a textured blocker), so such lines would bend the fit.
    """
    n = len(inner)
    nothing = EXTENT_MIN_SHARE * float(np.percentile(inner, 95))
    indices: List[int] = []
    centres: List[float] = []
    half = 0.3 * pitch
    k = int(np.ceil((half - first_line) / pitch))
    while first_line + k * pitch < n - half:
        x = first_line + k * pitch
        lo = max(0, int(np.floor(x - half)))
        hi = min(n, int(np.ceil(x + half)) + 1)
        left_side = inner[max(0, int(x - 0.8 * pitch)):lo + 1]
        right_side = inner[hi - 1:min(n, int(x + 0.8 * pitch) + 1)]
        window = inner[lo:hi]
        k += 1
        if len(left_side) == 0 or len(right_side) == 0 or len(window) < 3:
            continue
        side = min(float(left_side.max()), float(right_side.max()))
        floor = float(window.min())
        if side <= nothing or floor >= 0.7 * side:
            continue
        threshold = floor + 0.5 * (side - floor)
        i = int(np.argmin(window))
        a = i
        while a > 0 and window[a - 1] < threshold:
            a -= 1
        b = i
        while b + 1 < len(window) and window[b + 1] < threshold:
            b += 1
        weights = threshold - window[a:b + 1] + 1e-9
        centre = lo + float((np.arange(a, b + 1) * weights).sum() / weights.sum()) + 0.5
        indices.append(k - 1)
        centres.append(centre)
    return indices, centres


def fit_axis(profile: np.ndarray, hint_cells: Optional[int] = None,
             forced_pitch: Optional[float] = None,
             forced_tolerance: float = FORCED_PITCH_TOLERANCE) -> AxisFit:
    """Pitch and gap-centre phase along one axis from its crossing profile.

    With forced_pitch only pitches within forced_tolerance of it are considered (used to
    carry the spacing of the clearer axis over to the other one).
    """
    fit = AxisFit()
    first, last = active_extent(profile)
    fit.extent = (first, last)
    length = last - first + 1
    if length < 2 * MIN_PITCH_PX:
        fit.note = "no board content found"
        return fit
    inner = profile[first:last + 1]
    low = max(MIN_PITCH_PX, length / float(MAX_CELLS_PER_SIDE))
    high = length / 1.5
    if hint_cells:
        low = max(low, 0.97 * length / hint_cells)
        if hint_cells > 1:
            high = min(high, 1.04 * len(profile) / hint_cells)
    refine_share = PITCH_REFINE_SHARE
    if forced_pitch:
        low = forced_pitch * (1.0 - forced_tolerance)
        high = forced_pitch * (1.0 + forced_tolerance)
        refine_share = forced_tolerance
    if high <= low:
        high = low + 1.0
    pitch, depth, _, _ = scan_pitch(inner, low, high)
    if pitch <= 0:
        fit.note = "no repeating gaps found"
        return fit
    folded = fold(inner, pitch)
    centre_bin, width_bins = valley_centre(folded)
    bin_px = pitch / len(folded)
    line = centre_bin * bin_px
    # The scan is biased by a few tenths of a pixel (short pitches fit one line more);
    # a straight-line fit through the individual gap centres removes that.
    indices, centres = gap_centres(inner, pitch, line)
    span = (max(indices) - min(indices)) if indices else 0
    fit.gap_lines = span
    if span >= MIN_FIT_SPAN:
        slope, intercept = np.polyfit(np.array(indices, dtype=float), np.array(centres), 1)
        anchor = forced_pitch if forced_pitch else pitch
        if abs(slope - anchor) < refine_share * anchor:
            pitch, line = float(slope), float(intercept)
    if indices and span < MIN_FIT_SPAN:
        offsets = np.array(centres) - np.array(indices, dtype=float) * pitch
        line = float(np.median(offsets))
    fit.pitch = pitch
    fit.gap = width_bins * bin_px
    fit.first_line = first + line
    fit.depth = depth
    fit.ok = depth >= MIN_VALLEY_DEPTH
    return fit


def lattice_lines(fit: AxisFit, size: int) -> List[float]:
    """All gap-centre positions whose cells lie (almost) inside the crop."""
    tolerance = CELL_CLIP_TOLERANCE * fit.pitch
    k_low = int(np.ceil((-tolerance - fit.first_line) / fit.pitch))
    lines = []
    k = k_low
    while fit.first_line + (k + 1) * fit.pitch <= size + tolerance:
        lines.append(fit.first_line + k * fit.pitch)
        k += 1
    if lines:
        lines.append(lines[-1] + fit.pitch)
    return lines


def lattice_uniformity(rgb: np.ndarray, xs: List[float], ys: List[float]) -> float:
    """Median share of same-coloured pixels in the middle of the coloured lattice cells."""
    px, py = xs[1] - xs[0], ys[1] - ys[0]
    margin = (1.0 - UNIFORM_REGION_SHARE) / 2.0
    height, width = rgb.shape[:2]
    medians = []
    shares = []
    for r in range(len(ys) - 1):
        for c in range(len(xs) - 1):
            xa = max(0, int(round(xs[c] + margin * px)))
            xb = min(width, int(round(xs[c + 1] - margin * px)))
            ya = max(0, int(round(ys[r] + margin * py)))
            yb = min(height, int(round(ys[r + 1] - margin * py)))
            if xb - xa < 2 or yb - ya < 2:
                continue
            block = rgb[ya:yb, xa:xb].reshape(-1, 3).astype(np.float32)
            median = np.median(block, axis=0)
            close = np.abs(block - median).max(axis=1) <= UNIFORM_CHANNEL_TOLERANCE
            medians.append(median)
            shares.append(float(close.mean()))
    if not shares:
        return 0.0
    medians_array = np.array(medians)
    typical = np.median(medians_array, axis=0)
    coloured = np.abs(medians_array - typical).max(axis=1) > UNIFORM_CHANNEL_TOLERANCE
    shares_array = np.array(shares)
    # with few coloured cells (sparse board) fall back to the cells that are not uniform
    # background; an all-background lattice is trivially uniform
    if coloured.sum() < 3:
        return float(np.median(shares_array))
    return float(np.median(shares_array[coloured]))


def fit_lattice(rgb: np.ndarray, rows_hint: Optional[int], cols_hint: Optional[int],
                problems: List[str], diagnostics: Dict[str, float]) -> Tuple[List[float],
                                                                             List[float]]:
    """Gap-centre lines of the board along x and y (empty lists when no grid is found)."""
    height, width = rgb.shape[:2]
    profile_x = crossing_profile(rgb, 0)
    profile_y = crossing_profile(rgb, 1)
    fit_x = fit_axis(profile_x, cols_hint)
    fit_y = fit_axis(profile_y, rows_hint)
    notes: List[str] = []
    fit_x, fit_y = reconcile_axes(rgb, fit_x, fit_y, cols_hint, rows_hint, notes)
    if fit_x.pitch <= 0 or fit_y.pitch <= 0:
        problems.extend(notes)
        return [], []
    xs, ys = lattice_lines(fit_x, width), lattice_lines(fit_y, height)
    uniformity = lattice_uniformity(rgb, xs, ys) if len(xs) > 1 and len(ys) > 1 else 0.0
    faint = min(fit_x.depth, fit_y.depth) < CLEAR_VALLEY_DEPTH
    if faint and uniformity < UNIFORM_MIN_SHARE:
        finer = finer_lattice(rgb, profile_x, profile_y, fit_x, fit_y, cols_hint, rows_hint)
        if finer is not None:
            fit_x, fit_y, xs, ys, uniformity = finer
            notes = []
        else:
            notes.append("the cells found are not evenly coloured inside; "
                         "the grid may be too coarse")
    problems.extend(notes)
    diagnostics.update({"depth_x": fit_x.depth, "depth_y": fit_y.depth,
                        "pitch_x": fit_x.pitch, "pitch_y": fit_y.pitch,
                        "gap_x": fit_x.gap, "gap_y": fit_y.gap, "uniformity": uniformity})
    return xs, ys


def finer_lattice(rgb: np.ndarray, profile_x: np.ndarray, profile_y: np.ndarray,
                  fit_x: AxisFit, fit_y: AxisFit, cols_hint: Optional[int],
                  rows_hint: Optional[int]):
    """Try the pitch divided by 2, 3, 4 on each axis; first square, uniform lattice wins."""
    height, width = rgb.shape[:2]
    pairs = [(dx, dy) for dx in range(1, UNIFORM_MAX_DIVISOR + 1)
             for dy in range(1, UNIFORM_MAX_DIVISOR + 1) if (dx, dy) != (1, 1)]
    pairs.sort(key=lambda pair: (pair[0] * pair[1], pair))
    for dx, dy in pairs:
        pitch_x, pitch_y = fit_x.pitch / dx, fit_y.pitch / dy
        if abs(pitch_x / pitch_y - 1.0) > SQUARE_TOLERANCE or min(pitch_x, pitch_y) < MIN_PITCH_PX:
            continue
        new_x = fit_axis(profile_x, cols_hint, forced_pitch=pitch_x) if dx > 1 else fit_x
        new_y = fit_axis(profile_y, rows_hint, forced_pitch=pitch_y) if dy > 1 else fit_y
        if new_x.pitch <= 0 or new_y.pitch <= 0:
            continue
        if new_x.depth < FINER_MIN_DEPTH_RATIO * fit_x.depth \
                or new_y.depth < FINER_MIN_DEPTH_RATIO * fit_y.depth:
            continue
        xs, ys = lattice_lines(new_x, width), lattice_lines(new_y, height)
        if len(xs) < 2 or len(ys) < 2:
            continue
        uniformity = lattice_uniformity(rgb, xs, ys)
        if uniformity >= UNIFORM_RESCUE_SHARE:
            return new_x, new_y, xs, ys, uniformity
    return None


# ---------------------------------------------------------------- step 3: per-cell colours
def patch_median(rgb: np.ndarray, x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    """Median colour of a rectangle; a rectangle outside the image is moved to its border.

    Lattice cells may stick out of the crop a little (CELL_CLIP_TOLERANCE), so a corner sample
    can fall just outside; the nearest pixels inside are the best available background there.
    """
    h, w = rgb.shape[:2]
    xa, xb = int(round(x0)), int(round(x1))
    ya, yb = int(round(y0)), int(round(y1))
    xb, yb = max(xb, xa + 1), max(yb, ya + 1)
    if xa < 0:
        xa, xb = 0, min(w, xb - xa)
    if ya < 0:
        ya, yb = 0, min(h, yb - ya)
    if xb > w:
        xa, xb = max(0, w - (xb - xa)), w
    if yb > h:
        ya, yb = max(0, h - (yb - ya)), h
    return np.median(rgb[ya:yb, xa:xb].reshape(-1, 3), axis=0)


def cell_colours(rgb: np.ndarray, xs: List[float], ys: List[float]) -> Tuple[np.ndarray,
                                                                               np.ndarray]:
    """Centre colour of every lattice cell and background colour at every lattice corner."""
    rows, cols = len(ys) - 1, len(xs) - 1
    centres = np.zeros((rows, cols, 3))
    px, py = xs[1] - xs[0], ys[1] - ys[0]
    margin = (1.0 - CENTRE_SHARE) / 2.0
    for r in range(rows):
        for c in range(cols):
            centres[r, c] = patch_median(rgb, xs[c] + margin * px, ys[r] + margin * py,
                                         xs[c + 1] - margin * px, ys[r + 1] - margin * py)
    half = max(1.0, CORNER_SHARE * min(px, py) / 2.0 + 0.5)
    corners = np.zeros((rows + 1, cols + 1, 3))
    for r in range(rows + 1):
        for c in range(cols + 1):
            corners[r, c] = patch_median(rgb, xs[c] - half, ys[r] - half,
                                         xs[c] + half, ys[r] + half)
    return centres, corners


def local_background(corners: np.ndarray) -> np.ndarray:
    """Background colour around each cell: median of its (up to four) corner samples."""
    rows, cols = corners.shape[0] - 1, corners.shape[1] - 1
    out = np.zeros((rows, cols, 3))
    for r in range(rows):
        for c in range(cols):
            four = np.stack([corners[r, c], corners[r, c + 1],
                             corners[r + 1, c], corners[r + 1, c + 1]])
            out[r, c] = np.nanmedian(four, axis=0)
    return out


# ---------------------------------------------------------------- step 4: blockers
# ---------------------------------------------------------------- step 6: colour clustering
def cluster_colours(lab: np.ndarray, merge_distance: float = COLOR_MERGE_DELTA_E,
                    max_colors: Optional[int] = None) -> Tuple[np.ndarray, np.ndarray]:
    """Agglomerative clustering (centroid linkage) of Lab colours.

    Returns (label per colour, centroid per cluster).  Merging stops when the two closest
    centroids are further apart than merge_distance, so the number of colours is found, not
    assumed; max_colors forces further merging when the rules declare an upper bound.
    """
    n = len(lab)
    if n == 0:
        return np.zeros(0, dtype=int), np.zeros((0, 3))
    # start from exact duplicates collapsed on a coarse lattice to keep this O(k^2) small
    centroids = [lab[i].copy() for i in range(n)]
    members = [[i] for i in range(n)]
    while len(centroids) > 1:
        pts = np.array(centroids)
        dist = np.sqrt(((pts[:, None, :] - pts[None, :, :]) ** 2).sum(axis=2))
        np.fill_diagonal(dist, np.inf)
        i, j = np.unravel_index(int(np.argmin(dist)), dist.shape)
        too_far = dist[i, j] > merge_distance
        over_limit = max_colors is not None and len(centroids) > max_colors
        if too_far and not over_limit:
            break
        merged = members[i] + members[j]
        centroids[i] = lab[merged].mean(axis=0)
        members[i] = merged
        del centroids[j]
        del members[j]
    labels = np.zeros(n, dtype=int)
    for k, group in enumerate(members):
        labels[group] = k
    return labels, np.array(centroids)


def name_clusters(centroid_rgb: np.ndarray) -> List[str]:
    """Hue names for clusters; two clusters with the same name become 'light x' / 'dark x'."""
    names = [color_name(c) for c in centroid_rgb]
    for name in set(names):
        same = [i for i, n in enumerate(names) if n == name]
        if len(same) < 2:
            continue
        same.sort(key=lambda i: -float(centroid_rgb[i].sum()))
        tags = ["light", "dark"] if len(same) == 2 else []
        for rank, i in enumerate(same):
            names[i] = "%s %s" % (tags[rank], name) if tags else "%s %d" % (name, rank + 1)
    return names


# ---------------------------------------------------------------- step 7: groups, progress
def count_groups(cells: List[List[str]], skip: Sequence[str]) -> int:
    """Number of 4-connected groups of equal labels, ignoring the labels in `skip`."""
    rows = len(cells)
    cols = len(cells[0]) if rows else 0
    seen = [[False] * cols for _ in range(rows)]
    groups = 0
    for r in range(rows):
        for c in range(cols):
            if seen[r][c] or cells[r][c] in skip:
                continue
            groups += 1
            stack = [(r, c)]
            seen[r][c] = True
            while stack:
                y, x = stack.pop()
                for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                    if 0 <= ny < rows and 0 <= nx < cols and not seen[ny][nx] \
                            and cells[ny][nx] == cells[y][x]:
                        seen[ny][nx] = True
                        stack.append((ny, nx))
    return groups


# ---------------------------------------------------------------- the whole analysis
def analyse_crop(crop: Image.Image, rows_hint: Optional[int] = None,
                  cols_hint: Optional[int] = None, icons: Optional[Dict[str, Image.Image]] = None,
                  thresholds: Optional[Dict[str, float]] = None, grid: Optional[Lattice] = None,
                  palette: Optional[Dict[str, Tuple[int, int, int]]] = None,
                  max_colors: Optional[int] = None, colour_ncc: bool = True,
                  detect_visible_empty: bool = True,
                  framed: Optional["FramedCells"] = None) -> Measurement:
    """Describe the board in a crop of the declared board box (the measured algorithm of the
    board-layout probe; see the module docstring for the steps)."""
    rgb = np.asarray(crop.convert("RGB"))
    height, width = rgb.shape[:2]
    problems: List[str] = []
    diagnostics: Dict[str, float] = {}

    # -- lattice
    if grid is None:
        xs, ys = fit_lattice(rgb, rows_hint, cols_hint, problems, diagnostics)
    else:
        xs = [grid.x0 + k * grid.pitch_x for k in range(grid.cols + 1)]
        ys = [grid.y0 + k * grid.pitch_y for k in range(grid.rows + 1)]
    if len(xs) < 2 or len(ys) < 2:
        return Measurement(0, 0, [], {}, {}, 0, 0, "low", ["no grid found in the board box"],
                      None, {}, {}, diagnostics)
    pitch_x, pitch_y = xs[1] - xs[0], ys[1] - ys[0]

    # -- per-cell measurements on the whole lattice
    centres, corners = cell_colours(rgb, xs, ys)
    background = local_background(corners)
    centres_lab = rgb_to_lab(centres)
    background_lab = rgb_to_lab(background)
    contrast = np.sqrt(((centres_lab - background_lab) ** 2).sum(axis=2))

    # -- blockers
    lat_rows, lat_cols = contrast.shape
    blocker = np.full((lat_rows, lat_cols), "", dtype=object)
    scores: Dict[str, np.ndarray] = {}
    if icons:
        canon = canonical_cells(crop.convert("RGB"), xs, ys)
        best_score = np.zeros((lat_rows, lat_cols))
        for name, icon in icons.items():
            scores[name] = match_scores(canon, icon_templates(icon, colour_ncc), colour_ncc)
            limit = (thresholds or {}).get(name, MATCH_THRESHOLD)
            hit = (scores[name] >= limit) & (scores[name] > best_score)
            blocker[hit] = name
            best_score = np.where(hit, scores[name], best_score)
            grey = np.abs(scores[name] - limit) < MATCH_GREY_ZONE
            if grey.any():
                problems.append("%d cell(s) match the %s icon only weakly" % (int(grey.sum()),
                                                                               name))

    # -- which lattice cells belong to the board
    # A block must stand out from the background right around it *and* from the typical
    # gap colour of the whole lattice: the local sample alone is fooled when colour bleeds
    # from bright neighbours into a narrow gap (4:2:0 chroma), the global one alone by gradients.
    typical_gap = rgb_to_lab(np.median(corners.reshape(-1, 3), axis=0))
    versus_typical = np.sqrt(((centres_lab - typical_gap) ** 2).sum(axis=2))
    occupied = (np.minimum(contrast, versus_typical) >= OCCUPIED_MIN_DELTA_E) | (blocker != "")
    if framed is not None:             # frame and empty colour are declared: no guessing
        occupied = framed.occupied | ((blocker != "") & ~framed.outside)
        blocker[framed.outside] = ""
    members = occupied.copy()
    seen_empty_style = "none"
    if detect_visible_empty and occupied.any():
        visible, seen_empty_style = visible_empty_cells(centres_lab, rgb_to_lab(corners),
                                                        occupied)
        members |= visible
    diagnostics["visible_empties"] = float((members & ~occupied).sum())
    if grid is None:
        window = choose_window(occupied, members, rows_hint, cols_hint, problems)
    else:
        window = (0, 0, lat_rows, lat_cols)
    r0, c0, rows, cols = window
    if grid is None and seen_empty_style == "panel" and rows and cols:
        note_plate_at_box_edge(occupied, window, rows_hint, cols_hint, problems)
    if rows == 0 or cols == 0:
        return Measurement(0, 0, [], {}, {}, 0, 0, "low", problems + ["the board looks empty"],
                      None, {}, {}, diagnostics)
    found_grid = Lattice(xs[c0], ys[r0], pitch_x, pitch_y, rows, cols)
    occupied = occupied[r0:r0 + rows, c0:c0 + cols]
    blocker = blocker[r0:r0 + rows, c0:c0 + cols]
    centres = centres[r0:r0 + rows, c0:c0 + cols]
    centres_lab = centres_lab[r0:r0 + rows, c0:c0 + cols]
    scores = {k: v[r0:r0 + rows, c0:c0 + cols] for k, v in scores.items()}

    # -- colours
    colour_mask = occupied & (blocker == "")
    idx = np.argwhere(colour_mask)
    lab_list = centres_lab[colour_mask]
    rgb_list = centres[colour_mask]
    cells = [["empty"] * cols for _ in range(rows)]
    for r in range(rows):
        for c in range(cols):
            if blocker[r, c]:
                cells[r][c] = str(blocker[r, c])
            elif framed is not None and framed.outside[r, c]:
                cells[r][c] = OUTSIDE_CELL
    out_palette: Dict[str, Tuple[int, int, int]] = {}
    ambiguous = 0
    if len(lab_list):
        if palette:
            names = list(palette)
            ref_lab = rgb_to_lab(np.array([palette[n] for n in names], dtype=float))
            dist = np.sqrt(((lab_list[:, None, :] - ref_lab[None, :, :]) ** 2).sum(axis=2))
            labels = dist.argmin(axis=1)
            far = dist.min(axis=1) > 2 * COLOR_MERGE_DELTA_E
            if far.any():
                problems.append("%d cell(s) match no known colour" % int(far.sum()))
            centroid_rgb = np.array([palette[n] for n in names], dtype=float)
            centroid_lab = ref_lab
        else:
            labels, centroid_lab = cluster_colours(lab_list, max_colors=max_colors)
            centroid_rgb = np.array([np.median(rgb_list[labels == k], axis=0)
                                     for k in range(len(centroid_lab))])
            names = name_clusters(centroid_rgb)
            if max_colors is not None and len(centroid_lab) >= 2:
                pts = centroid_lab
                d = np.sqrt(((pts[:, None] - pts[None]) ** 2).sum(axis=2))
                np.fill_diagonal(d, np.inf)
                diagnostics["min_cluster_gap"] = float(d.min())
        if len(centroid_lab) >= 2:
            dist = np.sqrt(((lab_list[:, None, :] - centroid_lab[None, :, :]) ** 2).sum(axis=2))
            ordered = np.sort(dist, axis=1)
            ambiguous = int(((ordered[:, 1] - ordered[:, 0]) < COLOR_AMBIGUOUS_MARGIN).sum())
        for (r, c), k in zip(idx, labels):
            cells[r][c] = names[k]
            out_palette[names[k]] = tuple(int(round(v)) for v in centroid_rgb[k])
    if ambiguous:
        problems.append("%d cell(s) lie between two colours" % ambiguous)

    color_counts: Dict[str, int] = {}
    blocker_counts: Dict[str, int] = {}
    empty = 0
    for row in cells:
        for label in row:
            if label == "empty":
                empty += 1
            elif label == OUTSIDE_CELL:
                continue
            elif icons and label in icons:
                blocker_counts[label] = blocker_counts.get(label, 0) + 1
            else:
                color_counts[label] = color_counts.get(label, 0) + 1
    skip = ["empty", OUTSIDE_CELL] + list(icons or {})
    hinted = bool(rows_hint) and bool(cols_hint)
    if grid is None and not hinted and seen_empty_style == "none":
        row_room = not rows_hint and lat_rows > rows
        col_room = not cols_hint and lat_cols > cols
        # share of empty cells if one more (all-empty) row or column belonged to the board
        share_with_row = (empty + cols) / float(rows * cols + cols)
        share_with_col = (empty + rows) / float(rows * cols + rows)
        hidden_row_risk = share_with_row ** cols if row_room else 0.0
        hidden_col_risk = share_with_col ** rows if col_room else 0.0
        diagnostics["hidden_line_risk"] = max(hidden_row_risk, hidden_col_risk)
        if max(hidden_row_risk, hidden_col_risk) >= HIDDEN_LINE_RISK:
            problems.append("many cells are empty and empty cells look like the background: "
                            "an empty outer row or column would not be seen")
    diagnostics["empty_style_" + seen_empty_style] = 1.0
    confidence = "low" if problems else "high"
    return Measurement(rows, cols, cells, color_counts, blocker_counts, count_groups(cells, skip),
                  empty, confidence, problems, found_grid, out_palette,
                  {k: v.tolist() for k, v in scores.items()}, diagnostics)


def reconcile_axes(rgb: np.ndarray, fit_x: AxisFit, fit_y: AxisFit, cols_hint: Optional[int],
                   rows_hint: Optional[int], problems: List[str]) -> Tuple[AxisFit, AxisFit]:
    """Cells are normally square: let the clearer axis rescue the other one.

    An axis with few occupied columns (or very thin gaps) can lock onto a wrong spacing.
    When the two spacings disagree, the axis that saw more gap lines is trusted and its
    spacing is tried on the other axis; it is taken over when it fits there too.
    """
    if fit_x.pitch <= 0 and fit_y.pitch <= 0:
        problems.append("the grid spacing is unclear on both axes")
        return fit_x, fit_y
    agree = fit_x.pitch > 0 and fit_y.pitch > 0 \
        and abs(fit_x.pitch / fit_y.pitch - 1.0) <= SQUARE_TOLERANCE
    x_leads = (fit_x.ok, fit_x.gap_lines, fit_x.depth) >= (fit_y.ok, fit_y.gap_lines, fit_y.depth)
    if agree and fit_x.ok and fit_y.ok:
        # Nearly equal spacings: the axis with fewer gap lines has the less exact pitch
        # (two lines 60 px apart pin it to about 1 percent), so it takes the other's.
        if abs(fit_x.pitch / fit_y.pitch - 1.0) > SQUARE_SNAP_MIN and fit_x.gap_lines != fit_y.gap_lines:
            if x_leads:
                snapped = fit_axis(crossing_profile(rgb, 1), rows_hint, forced_pitch=fit_x.pitch,
                                   forced_tolerance=SQUARE_SNAP_TOLERANCE)
                fit_y = snapped if snapped.ok else fit_y
            else:
                snapped = fit_axis(crossing_profile(rgb, 0), cols_hint, forced_pitch=fit_y.pitch,
                                   forced_tolerance=SQUARE_SNAP_TOLERANCE)
                fit_x = snapped if snapped.ok else fit_x
        return fit_x, fit_y
    if not agree:
        if x_leads:
            retry = fit_axis(crossing_profile(rgb, 1), rows_hint, forced_pitch=fit_x.pitch)
            if retry.pitch > 0 and retry.depth >= MIN_VALLEY_DEPTH:
                fit_y = retry
        else:
            retry = fit_axis(crossing_profile(rgb, 0), cols_hint, forced_pitch=fit_y.pitch)
            if retry.pitch > 0 and retry.depth >= MIN_VALLEY_DEPTH:
                fit_x = retry
    if fit_x.pitch > 0 and fit_y.pitch > 0:
        if abs(fit_x.pitch / fit_y.pitch - 1.0) > SQUARE_TOLERANCE:
            problems.append("cells are not square (%.1f x %.1f px)" % (fit_x.pitch, fit_y.pitch))
    if not fit_x.ok or not fit_y.ok:
        problems.append("the gaps between cells are faint; the grid spacing is uncertain")
    return fit_x, fit_y


def visible_empty_cells(centres_lab: np.ndarray, corners_lab: np.ndarray,
                        occupied: np.ndarray) -> Tuple[np.ndarray, str]:
    """Unoccupied lattice cells that can still be seen to belong to the board.

    Two looks are recognised.
    "slot": an empty cell is drawn as its own (dim) square, so its centre differs from all
    four of its corners.
    "panel": the board lies on a plate.  Starting from the gap colour between occupied cells,
    the plate is followed from cell to cell while the colour stays the same; it counts as a
    plate only if that walk stops somewhere, i.e. flat cells of another colour (the real
    outside) remain.  Following neighbours instead of comparing with one global colour keeps
    a background gradient from looking like a plate edge.
    When empties look exactly like the background neither applies and nothing is returned.
    """
    rows, cols = occupied.shape
    quads = np.stack([corners_lab[:-1, :-1], corners_lab[:-1, 1:],
                      corners_lab[1:, :-1], corners_lab[1:, 1:]])
    distances = np.sqrt(((quads - centres_lab[None]) ** 2).sum(axis=3))
    nearest_corner = distances.min(axis=0)
    slot = ~occupied & (nearest_corner >= VISIBLE_MIN_DELTA_E)
    flat = nearest_corner < 0.5 * VISIBLE_MIN_DELTA_E

    # Seeds: empty cells next to a block whose colour equals the gap colour right there
    # (the two lattice corners they share with that block).
    reached = np.zeros_like(occupied)
    stack = []
    for r in range(rows):
        for c in range(cols):
            if not occupied[r, c]:
                continue
            shared = {(r - 1, c): ((r, c), (r, c + 1)), (r + 1, c): ((r + 1, c), (r + 1, c + 1)),
                      (r, c - 1): ((r, c), (r + 1, c)), (r, c + 1): ((r, c + 1), (r + 1, c + 1))}
            for (nr, nc), corner_pair in shared.items():
                if not (0 <= nr < rows and 0 <= nc < cols) or occupied[nr, nc] or reached[nr, nc]:
                    continue
                steps = [float(np.sqrt(((centres_lab[nr, nc] - corners_lab[k]) ** 2).sum()))
                         for k in corner_pair]
                if min(steps) < PANEL_STEP_DELTA_E:
                    reached[nr, nc] = True
                    stack.append((nr, nc))
    while stack:
        r, c = stack.pop()
        for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if not (0 <= nr < rows and 0 <= nc < cols) or occupied[nr, nc] or reached[nr, nc]:
                continue
            step = float(np.sqrt(((centres_lab[nr, nc] - centres_lab[r, c]) ** 2).sum()))
            if step < PANEL_STEP_DELTA_E:
                reached[nr, nc] = True
                stack.append((nr, nc))
    outside = ~occupied & ~reached & flat
    if slot.any() and slots_are_the_rule(slot, occupied):
        return slot, "slot"
    if reached.any() and outside.sum() >= PANEL_MIN_OUTSIDE_CELLS:
        # A plate must also look different from the outside as a whole; otherwise the walk
        # merely stopped at a faint edge on one side of the board.
        plate = np.median(centres_lab[reached], axis=0)
        beyond = np.median(centres_lab[outside], axis=0)
        if float(np.sqrt(((plate - beyond) ** 2).sum())) >= VISIBLE_MIN_DELTA_E:
            return reached, "panel"
    return np.zeros_like(occupied), "none"


def slots_are_the_rule(slot: np.ndarray, occupied: np.ndarray) -> bool:
    """True when most empty cells between the blocks are drawn as slots.

    In a game that draws empty cells as slots, every hole inside the board is one.  A few
    isolated "slots" among plain holes are colour bleeding from bright neighbours into narrow
    gaps and must not switch the board to slot style.
    """
    rows_any = np.nonzero(occupied.any(axis=1))[0]
    cols_any = np.nonzero(occupied.any(axis=0))[0]
    inside = np.zeros_like(occupied)
    inside[rows_any[0]:rows_any[-1] + 1, cols_any[0]:cols_any[-1] + 1] = True
    holes = inside & ~occupied
    if not holes.any():
        return True
    return float(slot[holes].mean()) >= SLOT_MIN_SHARE_OF_HOLES


def note_plate_at_box_edge(occupied: np.ndarray, window: Tuple[int, int, int, int],
                           rows_hint: Optional[int], cols_hint: Optional[int],
                           problems: List[str]) -> None:
    """Flag a board that grew beyond its blocks along a plate that runs to the box edge.

    A plate is trusted because its end is visible.  When the empty plate cells that extend
    the board touch the edge of the lattice, the end is not visible on that side (the plate
    may simply have the colour of the background there).
    """
    lat_rows, lat_cols = occupied.shape
    r0, c0, rows, cols = window
    block_rows = np.nonzero(occupied.any(axis=1))[0]
    block_cols = np.nonzero(occupied.any(axis=0))[0]
    grew_up = r0 < block_rows[0] and r0 == 0
    grew_down = r0 + rows - 1 > block_rows[-1] and r0 + rows == lat_rows
    grew_left = c0 < block_cols[0] and c0 == 0
    grew_right = c0 + cols - 1 > block_cols[-1] and c0 + cols == lat_cols
    if (not rows_hint and (grew_up or grew_down)) or (not cols_hint and (grew_left or grew_right)):
        problems.append("empty cells on the board's plate reach the edge of the board box; "
                        "the number of outer rows or columns is uncertain")


def choose_window(occupied: np.ndarray, members: np.ndarray, rows_hint: Optional[int],
                  cols_hint: Optional[int], problems: List[str]) -> Tuple[int, int, int, int]:
    """Which lattice rows/columns are the board: (first row, first col, rows, cols).

    Without a hint an axis spans every cell that visibly belongs to the board (occupied or a
    visible empty).  With a hint the declared number of cells is placed so that it covers all
    occupied cells and as many visible empties as possible.
    """
    if not occupied.any():
        return (0, 0, 0, 0)
    r0, rows = span_for_axis(occupied.any(axis=1), members.sum(axis=1), rows_hint, "rows",
                             problems)
    c0, cols = span_for_axis(occupied.any(axis=0), members.sum(axis=0), cols_hint, "columns",
                             problems)
    return (r0, c0, rows, cols)


def span_for_axis(occupied_lines: np.ndarray, member_counts: np.ndarray, wanted: Optional[int],
                  what: str, problems: List[str]) -> Tuple[int, int]:
    """First index and length of the board along one axis of the lattice."""
    available = len(occupied_lines)
    with_members = np.nonzero(member_counts > 0)[0]
    if not wanted:
        return int(with_members[0]), int(with_members[-1] - with_members[0] + 1)
    with_blocks = np.nonzero(occupied_lines)[0]
    first, last = int(with_blocks[0]), int(with_blocks[-1])
    seen = last - first + 1
    if seen > wanted:
        problems.append("found blocks in %d %s but the rules say %d" % (seen, what, wanted))
        return first, seen
    if available < wanted:
        problems.append("only %d %s fit in the board box but the rules say %d"
                        % (available, what, wanted))
        return int(with_members[0]), int(with_members[-1] - with_members[0] + 1)
    lowest = max(0, last - wanted + 1)
    highest = min(first, available - wanted)
    centred = (available - wanted) / 2.0
    best_start, best_key = lowest, None
    for start in range(lowest, highest + 1):
        covered = int(member_counts[start:start + wanted].sum())
        key = (covered, -abs(start - centred))
        if best_key is None or key > best_key:
            best_start, best_key = start, key
    ties = [s for s in range(lowest, highest + 1)
            if int(member_counts[s:s + wanted].sum()) == best_key[0]]
    if len(ties) > 1:
        problems.append("%d outer %s are empty and cannot be seen; assumed the board is "
                        "centred in the box" % (wanted - seen, what))
    return best_start, wanted


# ---------------------------------------------------------------- schematic
def draw_schematic(layout: Measurement, icons: Optional[Dict[str, Image.Image]] = None) -> Image.Image:
    """Small picture of the detected board: coloured squares, icons, outlined empty cells."""
    step = SCHEMATIC_CELL_PX + SCHEMATIC_GAP_PX
    width = 2 * SCHEMATIC_MARGIN_PX + layout.cols * step - SCHEMATIC_GAP_PX
    height = 2 * SCHEMATIC_MARGIN_PX + layout.rows * step - SCHEMATIC_GAP_PX
    image = Image.new("RGB", (width, height), (32, 34, 44))
    draw = ImageDraw.Draw(image)
    for r in range(layout.rows):
        for c in range(layout.cols):
            x = SCHEMATIC_MARGIN_PX + c * step
            y = SCHEMATIC_MARGIN_PX + r * step
            box = [x, y, x + SCHEMATIC_CELL_PX - 1, y + SCHEMATIC_CELL_PX - 1]
            label = layout.cells[r][c]
            if label == OUTSIDE_CELL:
                continue
            if label == "empty":
                draw.rounded_rectangle(box, 4, outline=(78, 82, 100), width=1)
            elif icons and label in icons:
                thumb = icons[label].convert("RGB").resize((SCHEMATIC_CELL_PX, SCHEMATIC_CELL_PX),
                                                           Image.LANCZOS)
                image.paste(thumb, (x, y))
            else:
                draw.rounded_rectangle(box, 4, fill=layout.palette.get(label, (200, 200, 200)))
    return image


# ---------------------------------------------------------------- the product interface
def _hex(rgb: Sequence[int]) -> str:
    return "#%02x%02x%02x" % tuple(int(value) for value in rgb)


def _rgb(text: str) -> Tuple[int, int, int]:
    return int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16)


def analyse_board(image_path: str, board_rules: object, icons: Dict[str, "Image.Image"],
                  frame: FrameRef, thresholds: Optional[Dict[str, float]] = None,
                  grid: Optional[BoardGrid] = None, start: Optional[BoardLayout] = None
                  ) -> BoardLayout:
    """Describe the board in a board crop (a PNG written by grab).

    `board_rules` is the rules' BoardRule (rows, cols, max_colors, colors). For the last frame
    of an attempt, pass the attempt's start layout as `start`: the board is then measured on
    the same lattice and with the same colour names, because a mostly cleared board no longer
    shows its grid (the probe found the grid alone in 59 % of end frames, versus exact
    cleared counts on all of them with the start lattice reused).
    """
    require_imaging()
    with Image.open(image_path) as picture:
        crop = picture.convert("RGB")
    palette = None
    declared = getattr(board_rules, "colors", {}) or {}
    if declared:
        palette = {name: _rgb(value) for name, value in declared.items()}
    lattice = None
    framed = None
    has_frame = bool(getattr(board_rules, "frame_color", ""))
    if start is not None and start.grid is not None and start.rows and start.cols:
        lattice = _lattice_on(crop, start)
        palette = {name: _rgb(value) for name, value in start.palette.items()} or palette
    if has_frame:
        framed = read_frame(np.asarray(crop), _rgb(board_rules.frame_color),
                            _rgb(board_rules.empty_color), board_rules.frame_cells,
                            getattr(board_rules, "rows", None), getattr(board_rules, "cols", None),
                            lattice, start.cells if lattice is not None else None)
        if framed.grid is None:
            layout = BoardLayout(frame, 0, 0, [], {}, {}, 0, 0)
            for problem in framed.problems:
                layout.flag(problem, "low")
            return layout
        lattice = framed.grid
    measured = analyse_crop(crop, rows_hint=getattr(board_rules, "rows", None),
                            cols_hint=getattr(board_rules, "cols", None), icons=icons,
                            thresholds=thresholds, grid=lattice, palette=palette,
                            max_colors=getattr(board_rules, "max_colors", None),
                            framed=framed)
    layout = BoardLayout(frame=frame, rows=measured.rows, cols=measured.cols, cells=measured.cells,
                         color_counts=measured.color_counts, blocker_counts=measured.blocker_counts,
                         object_count=measured.object_count, empty_cells=measured.empty_cells,
                         palette={name: _hex(rgb) for name, rgb in measured.palette.items()})
    if measured.grid is not None:
        layout.grid = BoardGrid(x0=measured.grid.x0, y0=measured.grid.y0,
                                pitch_x=measured.grid.pitch_x, pitch_y=measured.grid.pitch_y,
                                crop_width=crop.width, crop_height=crop.height)
    for problem in (framed.problems if framed is not None else []) + measured.problems:
        layout.flag(problem, "low")
    if layout.grid is not None and start is None and framed is None:
        ring = frame_like_ring(layout)
        sized = (getattr(board_rules, "rows", None), getattr(board_rules, "cols", None)) == \
            (layout.rows, layout.cols)
        if ring and not sized and ring not in declared:
            layout.flag("the outer ring of cells is mostly one colour (%s) that the cells inside "
                        "do not have; it may be a frame around the board, not cells (if they are "
                        "cells, give the board's rows and cols, or its colors, in the rules)"
                        % ring, "low")
        cut = sides_cut_off(np.asarray(crop), layout)
        bands = sides_with_band(np.asarray(crop), layout, cut)
        if bands:
            layout.flag("what sticks out at the %s edge of the board box runs on in one colour "
                        "for more than a cell: it is probably a frame or the background, not "
                        "cells, so do not make the box larger for it (frame_color describes a "
                        "thick frame)" % " and ".join(bands), "low")
        for side in [side for side in cut if side not in bands]:
            layout.flag("the board seems to continue past the %s edge of the board box, so part "
                        "of it may be cut off: make the board box in the rules larger, or "
                        "describe the frame there if it is one (frame_color)" % side, "low")
    return layout


# ---------------------------------------------------------------- boards inside a declared frame
@dataclass
class FramedCells:
    """The grid of a board inside a declared frame, and what each cell is."""
    grid: Optional[Lattice] = None
    outside: Optional[np.ndarray] = None    # cells of the grid that are not board (L shapes)
    occupied: Optional[np.ndarray] = None   # board cells that do not show the empty colour
    problems: List[str] = field(default_factory=list)


def lab_distance(rgb: np.ndarray, colour: Sequence[float]) -> np.ndarray:
    """Colour distance of every pixel (or cell) to one colour."""
    difference = rgb_to_lab(rgb) - rgb_to_lab(np.array(colour, dtype=float))
    return np.sqrt((difference ** 2).sum(axis=-1))


def frame_bounds(mask: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
    """Outer edges (left, top, right, bottom) of the frame pixels."""
    across = np.nonzero(mask.mean(axis=0) >= FRAME_LINE_SHARE)[0]
    down = np.nonzero(mask.mean(axis=1) >= FRAME_LINE_SHARE)[0]
    if not len(across) or not len(down):
        return None
    return int(across[0]), int(down[0]), int(across[-1]) + 1, int(down[-1]) + 1


def frame_thickness(mask: np.ndarray) -> float:
    """Typical thickness in pixels of the frame that touches the sides of `mask`.

    Coloured gates in the frame give no run at all and the corners give a run as long as the
    side; neither says how thick the frame is.
    """
    longest = 0.3 * min(mask.shape)
    runs = []
    for side in (mask, mask[:, ::-1], mask.T, mask.T[:, ::-1]):
        lengths = np.where(side.all(axis=1), side.shape[1], np.argmin(side, axis=1))
        runs.append(lengths[(lengths > 0) & (lengths < longest)])
    lengths = np.concatenate(runs)
    if not len(lengths):
        return 0.0
    # Bevel lines give runs of a pixel or two.
    return float(np.median(lengths[lengths >= 0.5 * np.percentile(lengths, 90)]))


def mixed_cells(lab: np.ndarray, frame_share: np.ndarray, grid: Lattice) -> np.ndarray:
    """Cells that are neither one colour nor clearly a piece of the frame.

    A block may cover many cells without a gap, so only this tells a right grid from a
    slightly wrong one: a cell of a wrong grid lies across the edge of two blocks.
    """
    mixed = np.zeros((grid.rows, grid.cols), dtype=bool)
    margin = (1.0 - FRAMED_CELL_SHARE) / 2.0
    steps = (margin, 0.5, 1.0 - margin)
    for r in range(grid.rows):
        for c in range(grid.cols):
            if frame_share[r, c] >= FRAMED_FRAME_CELL:
                continue
            xs = [int(round(grid.x0 + (c + s) * grid.pitch_x)) for s in steps]
            ys = [int(round(grid.y0 + (r + s) * grid.pitch_y)) for s in steps]
            quarters = [lab[ys[j]:ys[j + 1]:2, xs[i]:xs[i + 1]:2] for j in (0, 1) for i in (0, 1)]
            quarters = np.array([np.median(part.reshape(-1, 3), axis=0) for part in quarters])
            spread = np.sqrt(((quarters[:, None] - quarters[None]) ** 2).sum(axis=2)).max()
            mixed[r, c] = spread > FRAMED_CELL_DELTA_E or frame_share[r, c] > FRAMED_CLEAN_CELL
    return mixed


def frame_shares(mask: np.ndarray, grid: Lattice) -> np.ndarray:
    """Share of frame pixels in every cell."""
    xs = [int(round(grid.x0 + c * grid.pitch_x)) for c in range(grid.cols + 1)]
    ys = [int(round(grid.y0 + r * grid.pitch_y)) for r in range(grid.rows + 1)]
    return np.array([[float(mask[ys[r]:ys[r + 1], xs[c]:xs[c + 1]].mean())
                      for c in range(grid.cols)] for r in range(grid.rows)])


def framed_grids(bounds: Tuple[int, int, int, int], thickness: float, frame_cells: float,
                 rows_hint: Optional[int], cols_hint: Optional[int]) -> List[Lattice]:
    """Every grid of square cells that fits between the outer edges of the frame."""
    left, top, right, bottom = bounds
    grids = []
    for rows in ([rows_hint] if rows_hint else range(1, MAX_CELLS_PER_SIDE + 1)):
        for cols in ([cols_hint] if cols_hint else range(1, MAX_CELLS_PER_SIDE + 1)):
            pitch_x = (right - left) / (cols + 2.0 * frame_cells)
            pitch_y = (bottom - top) / (rows + 2.0 * frame_cells)
            pitch = (pitch_x + pitch_y) / 2.0
            if min(pitch_x, pitch_y) < MIN_PITCH_PX \
                    or abs(pitch_x / pitch_y - 1.0) > FRAMED_PITCH_TOLERANCE \
                    or abs(thickness / (frame_cells * pitch) - 1.0) > FRAME_THICKNESS_TOLERANCE:
                continue
            grids.append(Lattice(left + frame_cells * pitch_x, top + frame_cells * pitch_y,
                                 pitch_x, pitch_y, rows, cols))
    return grids


def read_frame(rgb: np.ndarray, frame_rgb: Sequence[int], empty_rgb: Sequence[int],
               frame_cells: float, rows_hint: Optional[int] = None,
               cols_hint: Optional[int] = None, start_grid: Optional[Lattice] = None,
               start_cells: Optional[List[List[str]]] = None) -> FramedCells:
    """Find the board inside its frame, whatever its size and place in the box.

    The outer edges of the frame and its thickness in cells leave a few possible grids; the
    one whose cells are each one colour is taken. For the last frame of an attempt the start
    grid is given: blocks may be anywhere then, but the frame must still be there.
    """
    found = FramedCells()
    lab = rgb_to_lab(rgb)
    to_frame = lab - rgb_to_lab(np.array(frame_rgb, dtype=float))
    mask = np.sqrt((to_frame ** 2).sum(axis=2)) <= FRAME_DELTA_E
    bounds = frame_bounds(mask)
    if bounds is None:
        found.problems.append("the board's frame (frame_color) is not in the board box")
        return found
    left, top, right, bottom = bounds
    if start_grid is not None:
        out_x, out_y = frame_cells * start_grid.pitch_x, frame_cells * start_grid.pitch_y
        expected = (start_grid.x0 - out_x, start_grid.y0 - out_y,
                    start_grid.x0 + start_grid.cols * start_grid.pitch_x + out_x,
                    start_grid.y0 + start_grid.rows * start_grid.pitch_y + out_y)
        if max(abs(a - b) for a, b in zip(bounds, expected)) > 0.25 * start_grid.pitch_x:
            found.problems.append("the board's frame is not where it was at the start")
            return found
        found.grid = start_grid
        found.outside = np.array([[label == OUTSIDE_CELL for label in row]
                                  for row in start_cells])
        found.occupied = ~found.outside & not_empty(rgb, start_grid, empty_rgb)
        return found

    height, width = mask.shape
    if left < CUT_OFF_MIN_STRIP_PX or top < CUT_OFF_MIN_STRIP_PX \
            or width - right < CUT_OFF_MIN_STRIP_PX or height - bottom < CUT_OFF_MIN_STRIP_PX:
        found.problems.append("the board's frame reaches the edge of the board box, so part of "
                              "the board may be cut off")
    thickness = frame_thickness(mask[top:bottom, left:right])
    scored = []
    for grid in framed_grids(bounds, thickness, frame_cells, rows_hint, cols_hint):
        shares = frame_shares(mask, grid)
        mixed = mixed_cells(lab, shares, grid)
        scored.append((1.0 - float(mixed.mean()), grid, shares, mixed))
    scored.sort(key=lambda item: -item[0])
    if not scored or scored[0][0] < FRAMED_MIN_SCORE:
        found.problems.append("no grid of one-coloured cells fits inside the board's frame "
                              "(pictures or numbers on the blocks cannot be read)")
        return found
    score, grid, shares, mixed = scored[0]
    found.grid = grid
    if len(scored) > 1 and score - scored[1][0] < FRAMED_MIN_LEAD:
        found.problems.append("two grids fit inside the board's frame (%dx%d and %dx%d)" % (
            grid.cols, grid.rows, scored[1][1].cols, scored[1][1].rows))
    if mixed.any():
        found.problems.append("%d cell(s) are not one colour" % int(mixed.sum()))
    is_frame = shares >= FRAMED_FRAME_CELL
    blocks = ~is_frame & not_empty(rgb, grid, empty_rgb)
    found.outside = is_frame | beyond_frame(rgb, grid, frame_cells, is_frame, blocks, frame_rgb,
                                            empty_rgb, found.problems)
    found.occupied = blocks & ~found.outside
    doubtful = frame_coloured_cells(rgb, grid, frame_cells, is_frame, found.outside, frame_rgb)
    if doubtful:
        found.problems.append("%d cell(s) inside the board have the frame's colour; they may be "
                              "blocks, not a piece of the frame" % doubtful)
    hidden = sides_beyond_frame(rgb, bounds, thickness)
    if hidden:
        found.problems.append("something lies outside the %s edge of the frame that was found; "
                              "a part of the board may be missing" % " and ".join(hidden))
    if rooms_without_blocks(found.outside, found.occupied):
        found.problems.append("a closed-off part of the grid holds no block; it may not belong "
                              "to the board")
    return found


def rooms_without_blocks(outside: np.ndarray, occupied: np.ndarray) -> bool:
    """True when board cells cannot be reached from any block (a hole in a ring-shaped board
    shows the background, which can look like empty cells)."""
    reached = occupied.copy()
    stack = [tuple(cell) for cell in np.argwhere(occupied)]
    while stack:
        r, c = stack.pop()
        for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if 0 <= nr < reached.shape[0] and 0 <= nc < reached.shape[1] \
                    and not reached[nr, nc] and not outside[nr, nc]:
                reached[nr, nc] = True
                stack.append((nr, nc))
    return bool((~reached & ~outside).any())


def not_empty(rgb: np.ndarray, grid: Lattice, empty_rgb: Sequence[int]) -> np.ndarray:
    """Cells whose middle does not have the colour of an empty cell."""
    xs = [grid.x0 + c * grid.pitch_x for c in range(grid.cols + 1)]
    ys = [grid.y0 + r * grid.pitch_y for r in range(grid.rows + 1)]
    centres, _ = cell_colours(rgb, xs, ys)
    return lab_distance(centres, empty_rgb) >= OCCUPIED_MIN_DELTA_E


def beyond_frame(rgb: np.ndarray, grid: Lattice, frame_cells: float, is_frame: np.ndarray,
                 blocks: np.ndarray, frame_rgb: Sequence[int], empty_rgb: Sequence[int],
                 problems: List[str]) -> np.ndarray:
    """Cells of the grid that lie outside the frame (the open corner of an L-shaped board).

    They often look like empty cells. The outermost cells of the board have the frame or a
    gate next to them; a cell with only background there is outside, and so are the cells
    without blocks that it touches.
    """
    beyond = np.zeros_like(is_frame)
    background = border_colour(rgb)
    away = 0.5 + 0.5 * frame_cells
    stack = []
    for r in range(grid.rows):
        for c in range(grid.cols):
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                if is_frame[r, c] or (0 <= r + dr < grid.rows and 0 <= c + dc < grid.cols):
                    continue
                x = grid.x0 + (c + 0.5 + dc * away) * grid.pitch_x
                y = grid.y0 + (r + 0.5 + dr * away) * grid.pitch_y
                reach = 0.15 * grid.pitch_x
                colour = patch_median(rgb, x - reach, y - reach, x + reach, y + reach)
                if lab_distance(colour, frame_rgb) > OCCUPIED_MIN_DELTA_E \
                        and min(lab_distance(colour, background),
                                lab_distance(colour, empty_rgb)) < OCCUPIED_MIN_DELTA_E:
                    stack.append((r, c))
    while stack:
        r, c = stack.pop()
        if beyond[r, c] or is_frame[r, c]:
            continue
        if blocks[r, c]:
            if NO_FRAME_AT_BLOCK not in problems:
                problems.append(NO_FRAME_AT_BLOCK)
            continue
        beyond[r, c] = True
        stack += [(nr, nc) for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1))
                  if 0 <= nr < grid.rows and 0 <= nc < grid.cols]
    return beyond


def frame_coloured_cells(rgb: np.ndarray, grid: Lattice, frame_cells: float,
                         is_frame: np.ndarray, outside: np.ndarray,
                         frame_rgb: Sequence[int]) -> int:
    """How many frame-coloured cells may be blocks: a frame that follows the shape of the board
    has the background behind it, in the same cell, beside it or in the next cell outside."""
    background = border_colour(rgb)
    away = 0.5 + 0.5 * frame_cells

    def is_background(r: float, c: float) -> bool:
        x, y = grid.x0 + (c + 0.5) * grid.pitch_x, grid.y0 + (r + 0.5) * grid.pitch_y
        reach = 0.1 * grid.pitch_x
        colour = patch_median(rgb, x - reach, y - reach, x + reach, y + reach)
        return bool(lab_distance(colour, background)
                    < min(OCCUPIED_MIN_DELTA_E, lab_distance(colour, frame_rgb)))

    spots = [(dr, dc) for dr in (-0.3, 0.0, 0.3) for dc in (-0.3, 0.0, 0.3)]
    behind = outside & ~is_frame
    for r, c in np.argwhere(is_frame):
        beside = [spot for on_edge, line in (
            (r == 0, [(-away, dc) for dc in (-0.3, 0.0, 0.3)]),
            (r == grid.rows - 1, [(away, dc) for dc in (-0.3, 0.0, 0.3)]),
            (c == 0, [(dr, -away) for dr in (-0.3, 0.0, 0.3)]),
            (c == grid.cols - 1, [(dr, away) for dr in (-0.3, 0.0, 0.3)])) if on_edge
            for spot in line]
        behind[r, c] = any(is_background(r + dr, c + dc) for dr, dc in spots + beside)
    return sum(1 for r, c in np.argwhere(is_frame)
               if not behind[max(0, r - 1):r + 2, max(0, c - 1):c + 2].any())


def sides_beyond_frame(rgb: np.ndarray, bounds: Tuple[int, int, int, int], thickness: float
                       ) -> List[str]:
    """The sides where something other than the background lies outside the frame that was found,
    over a good part of its length: gates that hide the frame, and the blocks they face. The
    first half of a frame's thickness is left out, a frame may have a dark rim or a shadow."""
    left, top, right, bottom = bounds
    near = int(round(thickness / 2.0))
    far = near + max(CUT_OFF_MIN_STRIP_PX, near)
    strips = {"top": rgb[max(0, top - far):max(0, top - near), left:right],
              "bottom": rgb[bottom + near:bottom + far, left:right],
              "left": rgb[top:bottom, max(0, left - far):max(0, left - near)],
              "right": rgb[top:bottom, right + near:right + far]}
    background = border_colour(rgb)
    return [side for side, strip in strips.items() if strip.size
            and (np.abs(strip.astype(int) - background).max(axis=2)
                 > CUT_OFF_PIXEL_STEP).mean() > CUT_OFF_SHARE]


NO_FRAME_AT_BLOCK = "blocks lie at the edge of the board without a frame next to them"


# A strip outside the grid counts as board when this share of its pixels differs clearly from
# the background around the board (a cut-off row of blocks, not a little colour bleed).
CUT_OFF_PIXEL_STEP = 40       # largest channel difference (0-255) from the background
CUT_OFF_SHARE = 0.3
CUT_OFF_MIN_STRIP_PX = 3
FRAME_PX = 2                  # the crop's outer pixels give the background colour


def sides_cut_off(rgb: "np.ndarray", layout: BoardLayout) -> List[str]:
    """The sides (top, bottom, left, right) where blocks continue past the found grid to the
    edge of the board crop: the board box is too small and the board was cut.

    Found when a level's board was bigger than the one the box was drawn from: the analysis
    then saw a smaller, complete-looking grid and said nothing.
    """
    background = border_colour(rgb)
    strips = strips_beside(rgb, layout)
    cut = []
    for side, strip in strips.items():
        if strip.size == 0 or min(strip.shape[:2]) < CUT_OFF_MIN_STRIP_PX:
            continue
        different = np.abs(strip.astype(int) - background).max(axis=2) > CUT_OFF_PIXEL_STEP
        if different.mean() > CUT_OFF_SHARE:
            cut.append(side)
    return cut


def border_colour(rgb: "np.ndarray") -> "np.ndarray":
    """The background colour: what most of the outer pixels of the crop show."""
    frame = np.concatenate([rgb[:FRAME_PX].reshape(-1, 3), rgb[-FRAME_PX:].reshape(-1, 3),
                            rgb[:, :FRAME_PX].reshape(-1, 3), rgb[:, -FRAME_PX:].reshape(-1, 3)])
    return np.median(frame, axis=0)


def strips_beside(rgb: "np.ndarray", layout: BoardLayout) -> Dict[str, "np.ndarray"]:
    """The parts of the crop between the found grid and each edge of the crop."""
    grid = layout.grid
    height, width = rgb.shape[:2]
    left = int(max(0, grid.x0))
    top = int(max(0, grid.y0))
    right = int(min(width, grid.x0 + layout.cols * grid.pitch_x))
    bottom = int(min(height, grid.y0 + layout.rows * grid.pitch_y))
    return {"top": rgb[:top, left:right], "bottom": rgb[bottom:, left:right],
            "left": rgb[top:bottom, :left], "right": rgb[top:bottom, right:]}


# What sticks out beside the grid is taken for a frame when one colour runs on, without a gap,
# for this many cells; cells of a grid with gaps give runs of at most one cell.
FRAME_BAND_CELLS = 1.8
FRAME_BAND_SHARE = 0.1        # share of another side that must show the same colour
# An outer ring of cells may be a frame when one colour, seen in all four corners, fills this
# share of it and at most RING_MAX_INSIDE of the cells inside.
RING_MIN_SHARE = 0.5
RING_MAX_INSIDE = 0.1


def sides_with_band(rgb: "np.ndarray", layout: BoardLayout, sides: Sequence[str]) -> List[str]:
    """The sides where what sticks out runs on in one colour like a frame does, or shows the
    colour of such a band on another side (between coloured gates in the frame)."""
    if not sides:
        return []
    strips = strips_beside(rgb, layout)
    background = border_colour(rgb)
    lines = {side: np.median(strips[side], axis=0 if side in ("top", "bottom") else 1)
             for side in sides}
    bands = []
    for side, line in lines.items():
        pitch = layout.grid.pitch_x if side in ("top", "bottom") else layout.grid.pitch_y
        visible = np.abs(line - background).max(axis=1) > CUT_OFF_PIXEL_STEP
        start = 0
        for i in range(len(line)):
            if not visible[i] or np.abs(line[i] - line[start]).max() > UNIFORM_CHANNEL_TOLERANCE:
                start = i
            if visible[i] and i - start + 1 >= FRAME_BAND_CELLS * pitch:
                bands.append(line[start])
                break
    return [side for side in sides
            if any((np.abs(lines[side] - colour).max(axis=1) <= UNIFORM_CHANNEL_TOLERANCE).mean()
                   >= FRAME_BAND_SHARE for colour in bands)]


def frame_like_ring(layout: BoardLayout) -> str:
    """The colour of the outer ring of cells when that ring may be a frame ("" otherwise).

    An outer row and column of one colour are an ordinary board: the colour must fill most of
    the ring, all four corners (gates are never there) and be (nearly) missing inside.
    """
    rows, cols, cells = layout.rows, layout.cols, layout.cells
    if rows < 4 or cols < 4:
        return ""
    corners = [cells[0][0], cells[0][-1], cells[-1][0], cells[-1][-1]]
    ring = cells[0] + cells[-1] + [row[k] for row in cells[1:-1] for k in (0, -1)]
    inside = [label for row in cells[1:-1] for label in row[1:-1]]
    for colour in layout.color_counts:
        if ring.count(colour) >= RING_MIN_SHARE * len(ring) \
                and corners.count(colour) == 4 \
                and inside.count(colour) <= RING_MAX_INSIDE * len(inside):
            return colour
    return ""


def _lattice_on(crop: "Image.Image", start: BoardLayout) -> Lattice:
    """The start layout's lattice, scaled when this crop has another size."""
    grid = start.grid
    scale_x = crop.width / float(grid.crop_width) if grid.crop_width else 1.0
    scale_y = crop.height / float(grid.crop_height) if grid.crop_height else 1.0
    return Lattice(grid.x0 * scale_x, grid.y0 * scale_y, grid.pitch_x * scale_x,
                   grid.pitch_y * scale_y, start.rows, start.cols)


def occupied_cells(layout: BoardLayout) -> int:
    """Cells that hold a block or a blocker."""
    outside = sum(row.count(OUTSIDE_CELL) for row in layout.cells)
    return layout.rows * layout.cols - layout.empty_cells - outside


def cleared_cells(start: BoardLayout, end: BoardLayout) -> Optional[int]:
    """Blocks gone between the start and the end of an attempt (None when the two layouts
    do not describe the same grid). Counting occupied cells, not positions, keeps the number
    right in games where blocks fall down."""
    if not start.rows or (start.rows, start.cols) != (end.rows, end.cols):
        return None
    return max(0, occupied_cells(start) - occupied_cells(end))


def same_layout(first: BoardLayout, second: BoardLayout) -> bool:
    """True when two layouts show the same board (used to wait until the board holds still)."""
    return (first.rows, first.cols, first.cells) == (second.rows, second.cols, second.cells) \
        and first.rows > 0


# Two crops show the same still picture when at most this share of the pixels differs by more
# than codec noise (EDGE_MIN_STEP). One cell of a 20 x 20 board is 0.0025; still frames of
# compressed recordings measured 0.0005 at most.
STILL_MAX_SHARE = 0.001


def same_picture(first_path: str, second_path: str) -> bool:
    """True when nothing moved between two crops of the same box."""
    with Image.open(first_path) as first, Image.open(second_path) as second:
        if first.size != second.size:
            return False
        step = np.abs(np.asarray(first.convert("RGB")).astype(int)
                      - np.asarray(second.convert("RGB"))).max(axis=2)
    return float((step > EDGE_MIN_STEP).mean()) <= STILL_MAX_SHARE


def write_schematic(layout: BoardLayout, path: str, icons: Dict[str, "Image.Image"]) -> str:
    """Draw the small schematic picture of a layout to `path` (PNG)."""
    require_imaging()
    measured = Measurement(layout.rows, layout.cols, layout.cells, layout.color_counts,
                           layout.blocker_counts, layout.object_count, layout.empty_cells,
                           palette={name: _rgb(value) for name, value in layout.palette.items()})
    picture = draw_schematic(measured, icons)
    temporary = path + ".tmp.png"
    picture.save(temporary)
    os.replace(temporary, path)
    return path
