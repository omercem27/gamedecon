"""Contact sheets: one picture per attempt with evenly spaced frames and their times.

A contact sheet is the quickest way to check an attempt against the video: each thumbnail
shows the video and the time it was taken at, so the owner can compare it with the Attempts
sheet. Needs Pillow; without it no sheets are made (and the build says so).
"""
import os
from typing import Dict, List, Sequence

from .data import timecode
from .model import Attempt, Frame

PER_SHEET = 12            # thumbnails per attempt
COLUMNS = 6
THUMBNAIL_SIZE = (240, 520)
SPACING = 6
BACKGROUND = (24, 23, 20)
LABEL_COLOR = (255, 255, 255)
LABEL_HEIGHT = 18         # a strip above each thumbnail, so the label never covers the game
LABEL_MARGIN = 4
JPEG_QUALITY = 85


def file_safe(name: str) -> str:
    """A name as part of a file name: ASCII letters, digits and underscores only."""
    return "".join(character if character.isascii() and character.isalnum() else "_"
                   for character in name).lower()


def sheet_frames(attempt: Attempt, frames: Sequence[Frame]) -> List[Frame]:
    """Evenly spaced frames from the start of the attempt to its result screen."""
    inside = [frame for frame in frames
              if any(start <= frame.session_ms <= end for start, end in attempt.shown)]
    if len(inside) <= PER_SHEET:
        return inside
    step = (len(inside) - 1) / float(PER_SHEET - 1)
    return [inside[int(round(number * step))] for number in range(PER_SHEET)]


def sheet_name(attempt: Attempt) -> str:
    level = file_safe(attempt.level) if isinstance(attempt.level, str) else attempt.level
    return "attempt_%03d_level_%s_try_%d_%s.jpg" % (attempt.index, level, attempt.try_number,
                                                    attempt.result)


def write_contact_sheets(attempts: Sequence[Attempt], frames: Sequence[Frame],
                         frame_files: Dict[str, str], out_dir: str) -> int:
    """One sheet per attempt from the exported frames (`frame_files`: name -> path).

    Returns how many sheets were written. Raises ImportError without Pillow.
    """
    from PIL import Image, ImageDraw
    os.makedirs(out_dir, exist_ok=True)
    made = 0
    for attempt in attempts:
        thumbnails = []
        for frame in sheet_frames(attempt, frames):
            path = frame_files.get(frame.video + "/" + frame.file)
            if path is None or not os.path.exists(path):
                continue
            with Image.open(path) as picture:
                thumbnail = picture.convert("RGB")
            thumbnail.thumbnail(THUMBNAIL_SIZE)
            labelled = Image.new("RGB", (thumbnail.width, thumbnail.height + LABEL_HEIGHT),
                                 BACKGROUND)
            labelled.paste(thumbnail, (0, LABEL_HEIGHT))
            ImageDraw.Draw(labelled).text((LABEL_MARGIN, LABEL_MARGIN),
                                          "%s %s" % (frame.video, timecode(frame.ms)),
                                          fill=LABEL_COLOR)
            thumbnails.append(labelled)
        if not thumbnails:
            continue
        columns = min(COLUMNS, len(thumbnails))
        rows = (len(thumbnails) + columns - 1) // columns
        width = max(thumbnail.width for thumbnail in thumbnails)
        height = max(thumbnail.height for thumbnail in thumbnails)
        sheet = Image.new("RGB", (columns * (width + SPACING) + SPACING,
                                  rows * (height + SPACING) + SPACING), BACKGROUND)
        for number, thumbnail in enumerate(thumbnails):
            sheet.paste(thumbnail, (SPACING + (number % columns) * (width + SPACING),
                                    SPACING + (number // columns) * (height + SPACING)))
        path = os.path.join(out_dir, sheet_name(attempt))
        sheet.save(path + ".tmp.jpg", quality=JPEG_QUALITY)
        os.replace(path + ".tmp.jpg", path)
        made += 1
    return made
