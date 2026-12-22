"""Synthetic boards for the layout tests: a grid of coloured cells on a dark background,
with empty slots and two kinds of blocker, optionally degraded like a video frame."""
import io
import random
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter

BACKGROUND = (22, 26, 48)
EMPTY_SLOT = (46, 52, 82)
COLOURS = {"red": (220, 60, 60), "yellow": (235, 200, 40), "green": (60, 180, 80),
           "blue": (60, 110, 230), "purple": (160, 80, 210)}
PITCH = 40
GAP = 6
MARGIN = 30


def draw_cell(draw: ImageDraw.ImageDraw, label: str, x: int, y: int) -> None:
    size = PITCH - GAP
    box = [x, y, x + size - 1, y + size - 1]
    if label == "empty":
        draw.rectangle(box, fill=EMPTY_SLOT)
    elif label == "Ice":
        draw.rectangle(box, fill=(175, 225, 242))
        draw.line([x + 8, y + 8, x + size - 8, y + size - 8], fill=(40, 90, 150), width=3)
        draw.line([x + size - 8, y + 8, x + 8, y + size - 8], fill=(40, 90, 150), width=3)
    elif label == "Chain":
        draw.rectangle(box, fill=(120, 120, 132))
        draw.ellipse([x + 5, y + 9, x + 21, y + 27], outline=(30, 30, 36), width=3)
        draw.ellipse([x + 15, y + 9, x + 31, y + 27], outline=(30, 30, 36), width=3)
    else:
        draw.rectangle(box, fill=COLOURS[label])


def random_cells(rows: int, cols: int, seed: int, colours: int = 4, empty: int = 3,
                 ice: int = 0, chain: int = 0) -> List[List[str]]:
    """A board whose outer rows and columns are never entirely empty."""
    generator = random.Random(seed)
    names = list(COLOURS)[:colours]
    cells = [[generator.choice(names) for _ in range(cols)] for _ in range(rows)]
    inner = [(row, col) for row in range(1, rows - 1) for col in range(1, cols - 1)]
    generator.shuffle(inner)
    for label, count in (("empty", empty), ("Ice", ice), ("Chain", chain)):
        for _ in range(count):
            row, col = inner.pop()
            cells[row][col] = label
    return cells


def board_image(cells: List[List[str]], jpeg_quality: Optional[int] = None,
                blur: float = 0.0) -> Image.Image:
    rows, cols = len(cells), len(cells[0])
    image = Image.new("RGB", (cols * PITCH + 2 * MARGIN, rows * PITCH + 2 * MARGIN), BACKGROUND)
    draw = ImageDraw.Draw(image)
    for row in range(rows):
        for col in range(cols):
            draw_cell(draw, cells[row][col], MARGIN + col * PITCH, MARGIN + row * PITCH)
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    if jpeg_quality:
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=jpeg_quality)
        buffer.seek(0)
        image = Image.open(buffer).convert("RGB")
    return image


FRAME = (110, 90, 170)
PLATE = (34, 38, 70)          # an empty cell inside a frame


def framed_image(cells: List[List[str]], pitch: int, frame_px: int, size: Tuple[int, int],
                 gates: Tuple[Tuple[int, int, str], ...] = (), edge: int = 0,
                 radius: int = 0) -> Image.Image:
    """Blocks without gaps inside a one-colour frame, centred on a dark background; `edge`
    pixels of each cell are the dark rim of a block with rounded sides, `radius` rounds the
    outer corners of the whole frame.

    "" is a cell that is not part of the board: the frame follows the shape. A gate
    (row, column, colour) colours the frame beside a board cell; row -1 is the top frame.
    """
    rows, cols = len(cells), len(cells[0])
    image = Image.new("RGB", size, BACKGROUND)
    draw = ImageDraw.Draw(image)
    x0, y0 = (size[0] - cols * pitch) // 2, (size[1] - rows * pitch) // 2
    board = [(row, col) for row in range(rows) for col in range(cols) if cells[row][col]]
    for row, col in board:
        x, y = x0 + col * pitch, y0 + row * pitch
        draw.rectangle([x - frame_px, y - frame_px, x + pitch + frame_px - 1,
                        y + pitch + frame_px - 1], fill=FRAME)
    for row, col, colour in gates:
        x, y = x0 + col * pitch, y0 + row * pitch
        left = x + pitch - frame_px if col < 0 else x
        top = y + pitch - frame_px if row < 0 else y
        right = x + frame_px if col >= cols else x + pitch
        bottom = y + frame_px if row >= rows else y + pitch
        draw.rectangle([left, top, right - 1, bottom - 1], fill=COLOURS[colour])
    for row, col in board:
        x, y = x0 + col * pitch, y0 + row * pitch
        label = cells[row][col]
        draw.rectangle([x, y, x + pitch - 1, y + pitch - 1], fill=PLATE)
        if label != "empty":
            draw.rectangle([x + edge, y + edge, x + pitch - edge - 1, y + pitch - edge - 1],
                           fill=COLOURS[label])
    if radius:
        inside = Image.new("L", size, 0)
        ImageDraw.Draw(inside).rounded_rectangle(
            [x0 - frame_px, y0 - frame_px, x0 + cols * pitch + frame_px - 1,
             y0 + rows * pitch + frame_px - 1], radius, fill=255)
        image = Image.composite(image, Image.new("RGB", size, BACKGROUND), inside)
    return image


def icon(label: str) -> Image.Image:
    """One cell holding the blocker, from gap centre to gap centre."""
    image = Image.new("RGB", (PITCH, PITCH), BACKGROUND)
    draw_cell(ImageDraw.Draw(image), label, GAP // 2, GAP // 2)
    return image


def icons() -> Dict[str, Image.Image]:
    return {"Ice": icon("Ice"), "Chain": icon("Chain")}


def counts(cells: List[List[str]]) -> Tuple[Dict[str, int], Dict[str, int], int]:
    colours: Dict[str, int] = {}
    blockers: Dict[str, int] = {}
    empty = 0
    for row in cells:
        for label in row:
            if label == "empty":
                empty += 1
            elif label in ("Ice", "Chain"):
                blockers[label] = blockers.get(label, 0) + 1
            else:
                colours[label] = colours.get(label, 0) + 1
    return colours, blockers, empty
