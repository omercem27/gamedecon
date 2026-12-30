"""The agent's eyes: contact sheets of any stretch, and the counted grids drawn over their frames.

`look` puts many frames on one picture, in reading order, each with its recording and time in
seconds above it. The agent copies those numbers into answers.json, so every time is that of the
sampled frame really shown (the frame whose text was read), never the one that was asked for.
One sheet is as large as a vision model sees without shrinking it; what does not fit is spread
evenly over several sheets. What belongs together - a stretch of --ranges, the frames around an
edge of --edges - is a strip with a title. Every call is remembered in OUT/looked.jsonl, so that
`--unseen` and `gamedecon check` know what nobody has looked at.

`draw_boards` draws each board of answers.json as it was counted. A wrong count is hard to see
in a number and easy to see in a picture: the lines run through the cells.
"""
import bisect
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from .answers import BoardAnswer, Clock, LevelAnswer, load_answers
from .edges import LEGEND, Strip, chosen_edges, edge_strips, inside, unseen_edges
from .framecmd import parse_box
from .media import grab
from .model import Box, ScanData, VideoInfo
from .sheets import BACKGROUND, JPEG_QUALITY, LABEL_COLOR
from .stretch import (Stretch, check_recordings, chosen_stretches, command, read_text_of,
                      recording_path, seconds, typed_moment)
from .textline import text_changes  # noqa: F401  (`gamedecon text` looks for it here)
from .tools import read_json_lines

LOOKED_NAME = "looked.jsonl"
BOARDS_CHECKED_NAME = "boards_checked.json"
LOOK_FOLDER = "look"

SHEET_SIDE = 1900             # pixels; vision models shrink larger pictures
GAP = 5
LABEL_STRIP = 19              # above each picture, so the time never covers the game
LABEL_SIZE = 15
NORMAL_AREA = 43000           # pixels of one picture: 140 x 310 for a tall phone, 65 on a sheet
MOST_WIDTH = 640              # a few pictures are shown larger, up to this width
SMALLEST_SHARE = 0.85         # of the normal width, when this saves a whole sheet
TITLE_STRIP = 21              # above the times of a strip with a title
STRIP_GAP = 14                # more space between two strips
BORDER = 4                    # around a marked picture; it fits into GAP
LEAST_WIDTH = 80              # narrower than this the time does not fit above the picture
MOST_ENLARGED = 6.0           # a crop of a few pixels stays blurred however large it is made
STEPS = (0.25, 0.5, 1.0, 2.0)  # seconds between two pictures, the finest that fits one sheet
LEAST_STEP = 0.25
UNSEEN_MS = 10000             # a stretch longer than this without a picture was not looked at
SHEETS_AT_ONCE = 3            # more do not get faster: decoding is the narrow part
JUMP_MS = 1500                # nearer frames are reached by decoding on, others faster by a jump
GRAB_JUMPS_MS = 5000          # but grab decodes everything between two moments up to this far apart
JUMP_S = 0.16                 # measured on phone recordings (M4): one jump, and
DECODE_S = 0.15               # decoding one second of the recording
LONG_S = 20                   # from here on say how long the sheets will take
FALLBACK_SIZE = (1080, 2340)  # recordings read by GameDecon 0.1 do not say their size


# --- What to show -------------------------------------------------------------------------

@dataclass
class Tiles:
    """How the pictures of a sheet are laid out."""
    width: int
    height: int
    columns: int
    per_sheet: int


def frame_size(video: VideoInfo) -> Tuple[int, int]:
    """Width and height of the recording in pixels."""
    if video.native_width and video.native_height:
        return video.native_width, video.native_height
    return FALLBACK_SIZE


def fitting(width: int, shape: float) -> Tiles:
    """Pictures of this width (`shape` = height / width) on one sheet."""
    height = max(1, int(round(width * shape)))
    columns = max(1, (SHEET_SIDE - GAP) // (width + GAP))
    rows = max(1, (SHEET_SIDE - GAP) // (height + LABEL_STRIP + GAP))
    return Tiles(width, height, columns, columns * rows)


def tile_widths(size: Tuple[int, int], box: Optional[Box], width: int) -> Tuple[int, int, float]:
    """The normal and the largest width of a picture, and its shape. `width`: what was asked for."""
    shown = (size[0] * (box[2] - box[0]), size[1] * (box[3] - box[1])) if box else size
    shape = shown[1] / float(shown[0])
    most = int(min(SHEET_SIDE - 2 * GAP, (SHEET_SIDE - 2 * GAP - LABEL_STRIP - TITLE_STRIP) / shape))
    if width:
        if width < LEAST_WIDTH:
            raise ValueError("--width must be at least %d; the time must fit above the picture."
                             % LEAST_WIDTH)
        return min(width, most), min(width, most), shape
    normal = max(LEAST_WIDTH, min(most, int(math.sqrt(NORMAL_AREA / shape))))
    return normal, min(most, max(normal, min(MOST_WIDTH, int(shown[0] * MOST_ENLARGED)))), shape


@dataclass
class Piece:
    """The pictures of one strip in one row of a sheet, `left` pixels from its edge."""
    strip: Strip
    times: List[int]
    left: int


Page = List[List[Piece]]      # the rows of one sheet


def rows_of(strips: Sequence[Strip], tiles: Tiles) -> List[List[Piece]]:
    """The strips one after the other. A strip begins in a new row when the rest of the row is too
    short for it, and runs over several rows when it is longer than one."""
    across = tiles.width + GAP
    rows: List[List[Piece]] = []
    left = SHEET_SIDE
    for strip in strips:
        if left + len(strip.times) * across > SHEET_SIDE:
            left = GAP
            rows.append([])
        for at in range(0, len(strip.times), tiles.columns):
            if at:
                left = GAP
                rows.append([])
            times = strip.times[at:at + tiles.columns]
            rows[-1].append(Piece(strip, times, left))
            left += len(times) * across + STRIP_GAP
    return rows


def plan_pages(strips: Sequence[Strip], size: Tuple[int, int], box: Optional[Box], width: int
               ) -> Tuple[Tiles, List[Page]]:
    """How large the pictures are and what is on which sheet.

    Few pictures are shown as large as one sheet holds them. Many keep the normal size; a little
    less when that saves a sheet. Their rows are spread evenly, so that no sheet holds the last
    two or three pictures only."""
    normal, largest, shape = tile_widths(size, box, width)

    def laid_out(width: int) -> Tuple[Tiles, List[Page]]:
        tiles = fitting(width, shape)
        rows = rows_of(strips, tiles)
        title = TITLE_STRIP if any(strip.title for strip in strips) else 0
        most = max(1, (SHEET_SIDE - GAP) // (tiles.height + LABEL_STRIP + title + GAP))
        sheets = max(1, -(-len(rows) // most))
        return tiles, [rows[len(rows) * number // sheets:len(rows) * (number + 1) // sheets]
                       for number in range(sheets)]

    def pieces(pages: List[Page]) -> int:
        return sum(len(row) for page in pages for row in page)

    best = laid_out(normal)
    if len(best[1]) > 1 and not width:
        for smaller in range(normal - 1, max(LEAST_WIDTH, int(normal * SMALLEST_SHARE)) - 1, -1):
            tried = laid_out(smaller)
            if len(tried[1]) < len(best[1]):
                best = tried
        return best
    while normal < largest:
        normal += 1
        tried = laid_out(normal)
        # A strip with a title is easier to follow in one row than with larger pictures.
        if len(tried[1]) > 1 or strips[0].title and pieces(tried[1]) > pieces(best[1]):
            break
        best = tried
    return best


def step_for(length_ms: int, per_sheet: int) -> float:
    """The finest step with which a stretch fits one sheet, but never too coarse for a short
    screen to be seen (a long stretch gets several sheets instead)."""
    for step in STEPS:
        if length_ms / (step * 1000.0) + 1 <= per_sheet:
            return step
    return STEPS[-1]


def sampled_times(clock: Clock, part: Stretch, step_s: float) -> List[int]:
    """The times of the sampled frames shown every `step_s` seconds in a stretch."""
    start_ms = clock.ref(part.video, part.start_ms / 1000.0).ms
    count = int((part.end_ms - start_ms) / (step_s * 1000.0) + 1e-6)
    wanted = [start_ms + int(round(number * step_s * 1000)) for number in range(count + 1)]
    return sorted(set(clock.ref(part.video, ms / 1000.0).ms for ms in wanted))


def moment_of(clock: Clock, text: str, video: str) -> Tuple[str, int]:
    """The recording and time that a typed moment names. One past the end becomes the end."""
    named, ms = typed_moment(text)
    name = named or video or next(iter(clock.videos))
    if name in clock.videos and ms > clock.videos[name].duration_ms:
        length = clock.videos[name].duration_ms
        print("%s is only %s s long: its last frame is shown for %s s." % (
            name, seconds(length), seconds(ms)))
        ms = length
    return name, clock.ref(name, ms / 1000.0).ms


def moments(clock: Clock, text: str, video: str) -> Dict[str, List[Strip]]:
    """--at: the sampled frames of these moments, by recording."""
    found: Dict[str, set] = {}
    for part in text.split(","):
        if part.strip():
            name, ms = moment_of(clock, part, video)
            found.setdefault(name, set()).add(ms)
    if not found:
        raise ValueError("--at names no moment. Write for example --at 12.5,v2:30")
    return {name: [Strip(sorted(times))] for name, times in found.items()}


def ranges(clock: Clock, text: str, video: str, box: Optional[Box], width: int
           ) -> Dict[str, List[Strip]]:
    """--ranges "53-58/0.25,120-150/2": one strip for each, by recording."""
    asked = []
    for part in text.split(","):
        if not part.strip():
            continue
        span, _, step_text = part.partition("/")
        start, _, end = span.partition("-")
        try:
            step = float(step_text) if step_text else 0.0
        except ValueError:
            raise ValueError("--ranges: %r is no step. Write for example 53-58/0.25,120-150/2"
                             % step_text)
        if step_text and step < LEAST_STEP:
            raise ValueError("--ranges: a step must be at least %s." % LEAST_STEP)
        name, start_ms = moment_of(clock, start, video)
        last, end_ms = moment_of(clock, end, name) if end.strip() else (name, start_ms)
        if last != name or end_ms < start_ms:
            raise ValueError("--ranges: %s must begin before it ends, in one recording."
                             % part.strip())
        asked.append((Stretch(name, start_ms, end_ms), step))
    if not asked:
        raise ValueError("--ranges names no stretch. Write for example 53-58/0.25,120-150/2")
    found: Dict[str, List[Strip]] = {}
    for part, step in asked:
        step = step or _step_of([one for one, given in asked if not given], clock, box, width)
        times = sampled_times(clock, part, step)
        title = "%s-%s s, every %g s" % (seconds(times[0]), seconds(times[-1]), step) \
            if len(times) > 1 else "%s s" % seconds(times[0])
        found.setdefault(part.video, []).append(Strip(times, [(title, LABEL_COLOR)]))
    return found


# --- What was looked at -------------------------------------------------------------------

def looked_times(out_dir: str) -> Dict[str, List[int]]:
    """The times at which a whole frame was shown, by recording. Crops do not count: whoever
    looks at a counter does not see the screen around it."""
    seen: Dict[str, set] = {}
    for line in read_json_lines(os.path.join(out_dir, LOOKED_NAME)):
        if not line.get("box"):
            seen.setdefault(str(line["video"]), set()).update(line["at_ms"])  # type: ignore
    return {name: sorted(times) for name, times in seen.items()}


def unseen_stretches(parts: Sequence[Stretch], seen: Dict[str, List[int]]) -> List[Stretch]:
    """The parts of the stretches where no picture was shown for more than UNSEEN_MS."""
    found = []
    for part in parts:
        times = seen.get(part.video, [])
        inside = times[bisect.bisect_left(times, part.start_ms):
                       bisect.bisect_right(times, part.end_ms)]
        edges = [part.start_ms] + inside + [part.end_ms]
        found += [Stretch(part.video, before, after) for before, after in zip(edges, edges[1:])
                  if after - before > UNSEEN_MS]
    return found


def remember(out_dir: str, video: str, times: Sequence[int], box: Optional[Box], width: int,
             sheet: str) -> None:
    line = {"video": video, "at_ms": list(times), "box": list(box) if box else None,
            "width": width, "sheet": sheet}
    with open(os.path.join(out_dir, LOOKED_NAME), "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


# --- Making a sheet -----------------------------------------------------------------------

def require_pillow() -> None:
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise ValueError("Pictures need the Python package Pillow. Install it with: "
                         "python3 -m pip install pillow")


def label_font(size: int = LABEL_SIZE):
    """Pillow's own font, in this size where Pillow can (from version 10.1)."""
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except (TypeError, ImportError, OSError):
        return ImageFont.load_default()


def compose(pictures: Sequence[Tuple[str, object]], tiles: Tiles):
    """One sheet of (label, picture), in reading order."""
    from PIL import Image, ImageDraw
    columns = min(tiles.columns, len(pictures))
    rows = (len(pictures) + columns - 1) // columns
    across, down = tiles.width + GAP, tiles.height + LABEL_STRIP + GAP
    sheet = Image.new("RGB", (columns * across + GAP, rows * down + GAP), BACKGROUND)
    draw, font = ImageDraw.Draw(sheet), label_font()
    for number, (label, picture) in enumerate(pictures):
        left, top = GAP + number % columns * across, GAP + number // columns * down
        draw.text((left + 1, top), label, fill=LABEL_COLOR, font=font)
        sheet.paste(picture, (left, top + LABEL_STRIP))
    return sheet


def compose_page(page: Page, pictures: Dict[int, object], tiles: Tiles, video: str):
    """One sheet: rows of strips, a time above every picture. `pictures` by their time."""
    from PIL import Image, ImageDraw
    across = tiles.width + GAP
    title = TITLE_STRIP if any(piece.strip.title for row in page for piece in row) else 0
    down = title + LABEL_STRIP + tiles.height + GAP
    width = max(piece.left + len(piece.times) * across for row in page for piece in row)
    sheet = Image.new("RGB", (width, len(page) * down + GAP), BACKGROUND)
    draw, font = ImageDraw.Draw(sheet), label_font()
    for number, row in enumerate(page):
        for piece in row:
            top = GAP + number * down
            if title:
                sheet.paste(_title(piece, len(piece.times) * across - GAP, font), (piece.left, top))
            for place, ms in enumerate(piece.times):
                left, above = piece.left + place * across, top + title + LABEL_STRIP
                marks = piece.strip.marks.get(ms, [])
                draw.text((left + 1, above - LABEL_STRIP - (BORDER - 1 if marks else 0)),
                          "%s %s" % (video, seconds(ms)), fill=(marks or [LABEL_COLOR])[0], font=font)
                if ms in pictures:
                    # Two edges on one frame: the border has both colours, side by side.
                    share = (tiles.width + 2 * BORDER) / float(max(1, len(marks)))
                    for number_of_mark, color in enumerate(marks):
                        begin = left - BORDER + int(number_of_mark * share)
                        draw.rectangle((begin, above - BORDER, begin + int(share) - 1,
                                        above + tiles.height + BORDER - 1), fill=color)
                    sheet.paste(pictures[ms], (left, above))
                else:
                    draw.text((left + 4, above + 4), "no picture", fill=LABEL_COLOR, font=font)
    return sheet


def _title(piece: Piece, width: int, font):
    """The title of a strip, in the colours of its parts, over a line as long as its pictures."""
    from PIL import Image, ImageDraw
    picture = Image.new("RGB", (width, TITLE_STRIP - 2), BACKGROUND)
    draw, left = ImageDraw.Draw(picture), 1
    draw.line((0, TITLE_STRIP - 4, width, TITLE_STRIP - 4), fill=LABEL_COLOR)
    parts = piece.strip.title
    if piece.times[0] != piece.strip.times[0]:
        parts = [("(goes on)", LABEL_COLOR)]
    for text, color in parts:
        draw.text((left, 0), text, fill=color, font=font)
        left += int(draw.textlength(text + "   ", font=font))
    return picture


def save_sheet(sheet, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = "%s.%d.tmp.jpg" % (path, os.getpid())
    sheet.save(temporary, quality=JPEG_QUALITY)
    os.replace(temporary, path)


@dataclass
class Sheet:
    """One sheet to make: frames of one recording."""
    video: VideoInfo
    page: Page
    box: Optional[Box]
    tiles: Tiles
    path: str
    missing: List[int] = field(default_factory=list)

    @property
    def times(self) -> List[int]:
        return sorted(set(ms for row in self.page for piece in row for ms in piece.times))


def sheet_path(out_dir: str, video: str, page: Page, box: Optional[Box], width: int, what: str
               ) -> str:
    """The name says what is on the sheet and is different for every other set of pictures, so
    two agents who look at the same time never overwrite each other's sheets."""
    pieces = [(piece.times, piece.strip.title) for row in page for piece in row]
    times = [ms for shown, _ in pieces for ms in shown]
    key = hashlib.sha1(repr((pieces, box, width)).encode()).hexdigest()[:6]
    span = "-".join(seconds(ms) for ms in sorted({min(times), max(times)}))
    return os.path.join(out_dir, LOOK_FOLDER, "%s_%s%ss%s_%s.jpg" % (
        video, what, span, "_box" if box else "", key))


def grab_calls(times: Sequence[int]) -> List[List[int]]:
    """The moments, dealt out to as few calls of grab as make it jump where jumping is faster.

    grab decodes everything between two moments up to 5 s apart. A picture every 2 s would so
    mean decoding the whole recording; dealt out in turn to three calls, each one jumps."""
    calls: List[List[int]] = []
    for ms in times:
        near = [call for call in calls if ms - call[-1] <= JUMP_MS]
        far = [call for call in calls if ms - call[-1] > GRAB_JUMPS_MS]
        if near or far:
            (near or far)[0].append(ms)
        else:
            calls.append([ms])
    return calls


def seconds_needed(times: Sequence[int]) -> float:
    """About how long it takes to decode these frames."""
    gaps = [after - before for before, after in zip(times, times[1:])]
    return JUMP_S + sum(JUMP_S if gap > JUMP_MS else DECODE_S * gap / 1000.0 for gap in gaps)


def make_sheet(sheet: Sheet) -> Sheet:
    """Decode the frames of one sheet and write it. Frames that cannot be shown are listed."""
    from PIL import Image
    folder = tempfile.mkdtemp(prefix="gamedecon-look-")
    pictures: Dict[int, object] = {}
    size = (sheet.tiles.width, sheet.tiles.height)
    try:
        part = sheet.box[2] - sheet.box[0] if sheet.box else 1.0
        for times in grab_calls(sheet.times):
            result = grab(recording_path(sheet.video), sheet.video.name, times, folder,
                          box=sheet.box, width=int(math.ceil(size[0] / part)), nearest=True)
            for ms, path in result.paths.items():
                with Image.open(path) as picture:
                    pictures[ms] = picture.convert("RGB").resize(size, Image.LANCZOS)
            sheet.missing += result.missing
        if pictures:
            save_sheet(compose_page(sheet.page, pictures, sheet.tiles, sheet.video.name), sheet.path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return sheet


def make_sheets(sheets: Sequence[Sheet]) -> Iterator[Sheet]:
    """Every sheet as soon as it and those before it are ready."""
    with ThreadPoolExecutor(SHEETS_AT_ONCE) as pool:
        for sheet in pool.map(make_sheet, sheets):
            yield sheet


def plan_sheets(out_dir: str, video: VideoInfo, strips: Sequence[Strip], box: Optional[Box],
                width: int, what: str = "") -> List[Sheet]:
    tiles, pages = plan_pages(strips, frame_size(video), box, width)
    return [Sheet(video, page, box, tiles,
                  sheet_path(out_dir, video.name, page, box, tiles.width, what)) for page in pages]


# --- gamedecon look -----------------------------------------------------------------------

def look(out_dir: str, video: str = "", start: str = "", end: str = "", box: str = "",
         step: float = 0.0, at: str = "", width: int = 0, unseen: bool = False,
         several: str = "", edges: str = "", answers_path: str = "") -> int:
    """Make the contact sheets that were asked for and say where they are."""
    require_pillow()
    crop = parse_box(box) if box else None
    if step and step < LEAST_STEP:
        raise ValueError("--step must be at least %s: the recording was sampled that finely."
                         % LEAST_STEP)
    if (at or several) and (start or end or step or unseen or edges or at and several):
        raise ValueError("--at shows single moments and --ranges several stretches; use one of them, "
                         "without --from, --to, --step, --edges and --unseen.")
    if edges and (step or unseen):
        raise ValueError("--edges chooses its own moments; use it without --step and --unseen "
                         "(but there is --edges unseen).")
    scan = read_text_of(out_dir)
    check_recordings(out_dir, scan.videos)
    clock, chosen, what = Clock(scan), 0.0, ""
    if start and end and typed_moment(start)[1] == typed_moment(end)[1] \
            and typed_moment(end)[0] in (None, typed_moment(start)[0]) and not edges:
        at = start
    if at:
        strips = moments(clock, at, video)
    elif several:
        strips, what = ranges(clock, several, video, crop, width), "ranges_"
    elif edges:
        found = inside(chosen_edges(load_answers(answers_path, scan), edges),
                       chosen_stretches(scan, video, start, end))
        if edges == "unseen":
            found = unseen_edges(found, looked_times(out_dir))
        if not found:
            print("Every edge has a whole picture close by." if edges == "unseen"
                  else "There is no %s in %s here." % (
                      "break with an edge of its own" if edges == "breaks" else
                      "level, ad or break", answers_path))
            return 0
        strips, what = edge_strips(found, clock), "edges_"
        print("%d edges in %d strips. %s" % (len(found), sum(map(len, strips.values())), LEGEND))
    else:
        parts = chosen_stretches(scan, video, start, end)
        seen = looked_times(out_dir) if unseen else {}
        if unseen:
            parts = unseen_stretches(parts, seen)
            if not parts:
                print("Everything was looked at: no stretch longer than %d s without a picture."
                      % (UNSEEN_MS // 1000))
                return 0
        times, chosen = _times_of(clock, parts, crop, step, width)
        strips = {name: [Strip([ms for ms in all_times if ms not in set(seen.get(name, []))]
                               or all_times)] for name, all_times in times.items()}
    videos = {item.name: item for item in scan.videos}
    sheets = [sheet for name, mine in strips.items()
              for sheet in plan_sheets(out_dir, videos[name], mine, crop, width, what)]
    _announce(out_dir, sheets, chosen, resumable=not (crop or at or several or edges))
    shown = 0
    for sheet in make_sheets(sheets):
        shown += _report(out_dir, sheet, crop, chosen, len(sheets) > 1)
    if not what:
        _suggest(out_dir, scan, sheets, crop, chosen)
    return 0 if shown else 1


def _step_of(parts: Sequence[Stretch], clock: Clock, box: Optional[Box], width: int) -> float:
    """The step for these stretches together, so that every sheet of a request has the same."""
    normal, _, shape = tile_widths(frame_size(clock.videos[parts[0].video]), box, width)
    return step_for(sum(part.length_ms for part in parts), fitting(normal, shape).per_sheet)


def _times_of(clock: Clock, parts: Sequence[Stretch], box: Optional[Box], step: float, width: int
              ) -> Tuple[Dict[str, List[int]], float]:
    """The times to show, by recording, and the step between them."""
    step = step or _step_of(parts, clock, box, width)
    times: Dict[str, List[int]] = {}
    for part in parts:
        times.setdefault(part.video, []).extend(sampled_times(clock, part, step))
    return {name: sorted(set(found)) for name, found in times.items()}, step


def _announce(out_dir: str, sheets: Sequence[Sheet], step: float, resumable: bool) -> None:
    """Before the work: how many sheets, where, and how long it takes."""
    if len(sheets) > 1:
        print("%d sheets, %d pictures of %dx%d%s, in %s" % (
            len(sheets), sum(len(sheet.times) for sheet in sheets), sheets[0].tiles.width,
            sheets[0].tiles.height, " every %g s" % step if step else "", os.path.abspath(out_dir)))
    needed = sum(seconds_needed(sheet.times) for sheet in sheets)
    if needed >= LONG_S:
        print("This takes about %d s, longer while other commands read video. It can run in the "
              "background%s." % (round(needed, -1),
                                 "; stopped, --unseen goes on with the rest" if resumable else ""))
    sys.stdout.flush()


def _report(out_dir: str, sheet: Sheet, box: Optional[Box], step: float, listed: bool) -> int:
    """Say what is on a finished sheet and remember it. Returns the number of pictures."""
    shown = [ms for ms in sheet.times if ms not in sheet.missing]
    if sheet.missing:
        print("  no picture could be made of %s at %s s" % (
            sheet.video.name, ", ".join(seconds(ms) for ms in sheet.missing)))
    if not shown:
        return 0
    name = os.path.relpath(sheet.path, out_dir)
    remember(out_dir, sheet.video.name, shown, box, sheet.tiles.width, name)
    if listed:                       # the name says the recording and the times
        print("  %s  (%d)" % (name, len(shown)), flush=True)
    else:
        print("%s  %s %s-%s s, %s%d pictures of %dx%d" % (
            sheet.path, sheet.video.name, seconds(shown[0]), seconds(shown[-1]),
            "every %g s, " % step if step else "", len(shown), sheet.tiles.width,
            sheet.tiles.height), flush=True)
    return len(shown)


def _suggest(out_dir: str, scan: ScanData, sheets: Sequence[Sheet], box: Optional[Box],
             step: float) -> None:
    """The commands that are useful next."""
    first = sheets[0]
    if step > LEAST_STEP:
        near = first.times[len(first.times) // 2]
        print("To find the exact moment of a change (several at once, comma separated): %s" % command(
            "look", out_dir, "--video %s --ranges %s-%s/0.25" % (
                first.video.name, seconds(max(0, near - 2000)), seconds(near + 2000))))
    elif box is None:
        print("To read something small: %s" % command("look", out_dir, (
            "--video %s --at %s --box x1,y1,x2,y2" % (first.video.name, seconds(first.times[0])))))
    left = unseen_stretches(chosen_stretches(scan), looked_times(out_dir))
    if left:
        print("Not looked at yet: %d stretch(es), %s s in all: %s" % (
            len(left), seconds(sum(part.length_ms for part in left)),
            command("look", out_dir, "--unseen")))


# --- gamedecon boards ---------------------------------------------------------------------

BOARD_WIDTH = 610             # one board on a sheet: three next to each other
BOARD_MARGIN = 0.04           # of the frame around the box, so a line outside the board shows
RULER = 18                    # the strip with the numbers of the columns and rows
LINE_DARK = (0, 0, 0)
LINE_LIGHT = (255, 255, 255)
SQUARE_ENOUGH = 1.12          # cells longer than this in one direction deserve a second look


def draw_boards(out_dir: str, answers_path: str) -> int:
    """Draw every counted board over its frame, and say which boards lack a box."""
    require_pillow()
    scan = read_text_of(out_dir)
    check_recordings(out_dir, scan.videos)
    videos = {item.name: item for item in scan.videos}
    levels = [level for level in load_answers(answers_path, scan).levels if level.board]
    grids = [level for level in levels if level.board.cols]
    drawable = [level for level in grids if level.board.box]
    if len(grids) < len(levels):
        print("%d board(s) without cols and rows: pieces on no grid, nothing to draw."
              % (len(levels) - len(grids)))
    for level in grids:
        if not level.board.box:
            print('%s has no "box": add the outer edge of its cells to "board" as [left, top, '
                  'right, bottom] in fractions of the frame, to see your %d x %d over the picture.'
                  % (_board_name(level), level.board.cols, level.board.rows))
    if not levels:
        print('No level in %s has a "board" yet.' % answers_path)
    if not grids:
        return 0 if levels else 1
    pictures, checked, before = [], {}, _drawn_before(out_dir)
    changed = []
    folder = tempfile.mkdtemp(prefix="gamedecon-boards-")
    try:
        frames = _board_frames(videos, drawable, folder)
        for level in drawable:
            board = level.board
            path = frames.get((board.at.video, board.at.ms))
            if path is None:
                print("%s: no picture could be made of %s at %s s." % (
                    _board_name(level), board.at.video, seconds(board.at.ms)))
                continue
            pictures.append((_board_name(level), draw_board(path, board)))
            key = "%s@%d" % (board.at.video, board.at.ms)
            checked[key] = {"cols": board.cols, "rows": board.rows, "box": list(board.box)}
            if checked[key] != before.get(key):
                changed.append("levels[%d]" % level.index)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    for number, page in enumerate(board_pages(pictures), 1):
        path = os.path.join(out_dir, LOOK_FOLDER, "boards_%d.jpg" % number)
        tiles = Tiles(max(picture.width for _, picture in page),
                      max(picture.height for _, picture in page),
                      (SHEET_SIDE - GAP) // (max(picture.width for _, picture in page) + GAP), 0)
        save_sheet(compose(page, tiles), path)
        print("%s  %d board(s): %s" % (path, len(page), "; ".join(name for name, _ in page)))
    temporary = os.path.join(out_dir, BOARDS_CHECKED_NAME + ".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(checked, handle, indent=1)
    os.replace(temporary, os.path.join(out_dir, BOARDS_CHECKED_NAME))
    for level in drawable:
        _doubt_cells(level, videos[level.board.at.video])
    if before and checked:
        print("New or changed since the last drawing: %s." % (", ".join(changed) or "none"))
    if checked:
        print("Look at every board: every line must fall between two cells, every field of the "
              "grid must hold exactly one cell, and the outer lines must lie on the edge of the board. "
              "Otherwise the count or the box is wrong.")
    return 0 if checked else 1


def _drawn_before(out_dir: str) -> Dict[str, object]:
    """The grids of the last drawing."""
    try:
        with open(os.path.join(out_dir, BOARDS_CHECKED_NAME), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _board_name(level: LevelAnswer) -> str:
    board = level.board
    return "levels[%d] %s: %d x %d, %s %s s" % (level.index, level.name(), board.cols, board.rows,
                                               board.at.video, seconds(board.at.ms))


def _board_frames(videos: Dict[str, VideoInfo], levels: Sequence[LevelAnswer], folder: str
                  ) -> Dict[Tuple[str, int], str]:
    """The whole frames of the boards, by (recording, ms)."""
    found = {}
    for name in sorted(set(level.board.at.video for level in levels)):
        times = [level.board.at.ms for level in levels if level.board.at.video == name]
        result = grab(recording_path(videos[name]), name, times, folder, nearest=True)
        found.update({(name, ms): path for ms, path in result.paths.items()})
    return found


def draw_board(frame_path: str, board: BoardAnswer):
    """The part of the frame around the board with its grid, columns and rows numbered."""
    from PIL import Image, ImageDraw
    with Image.open(frame_path) as opened:
        frame = opened.convert("RGB")
    box = board.box
    around = (max(0, int((box[0] - BOARD_MARGIN) * frame.width)),
              max(0, int((box[1] - BOARD_MARGIN) * frame.height)),
              min(frame.width, int((box[2] + BOARD_MARGIN) * frame.width) + 1),
              min(frame.height, int((box[3] + BOARD_MARGIN) * frame.height) + 1))
    scale = min((BOARD_WIDTH - RULER) / float(around[2] - around[0]),
                (SHEET_SIDE - 2 * GAP - LABEL_STRIP - RULER) / float(around[3] - around[1]))
    size = (int((around[2] - around[0]) * scale), int((around[3] - around[1]) * scale))
    picture = Image.new("RGB", (size[0] + RULER, size[1] + RULER), BACKGROUND)
    picture.paste(frame.crop(around).resize(size, Image.LANCZOS), (RULER, RULER))
    left, right = [RULER + (box[side] * frame.width - around[0]) * scale for side in (0, 2)]
    top, bottom = [RULER + (box[side] * frame.height - around[1]) * scale for side in (1, 3)]
    columns = [left + (right - left) * number / board.cols for number in range(board.cols + 1)]
    rows = [top + (bottom - top) * number / board.rows for number in range(board.rows + 1)]
    draw, font = ImageDraw.Draw(picture), label_font(12)
    for color, width in ((LINE_DARK, 3), (LINE_LIGHT, 1)):
        for x in columns:
            draw.line((x, top, x, bottom), fill=color, width=width)
        for y in rows:
            draw.line((left, y, right, y), fill=color, width=width)
    for number, (x, following) in enumerate(zip(columns, columns[1:]), 1):
        draw.text(((x + following) / 2 - 4, 1), str(number), fill=LABEL_COLOR, font=font)
    for number, (y, following) in enumerate(zip(rows, rows[1:]), 1):
        draw.text((1, (y + following) / 2 - 7), str(number), fill=LABEL_COLOR, font=font)
    return picture


def board_pages(pictures: Sequence[Tuple[str, object]]) -> List[List[Tuple[str, object]]]:
    """The boards spread over sheets: as many as fit, in the order of the levels."""
    pages: List[List[Tuple[str, object]]] = []
    for item in pictures:
        page = pages[-1] + [item] if pages else [item]
        width = max(picture.width for _, picture in page) + GAP       # type: ignore
        height = max(picture.height for _, picture in page) + LABEL_STRIP + GAP  # type: ignore
        room = max(1, (SHEET_SIDE - GAP) // width) * max(1, (SHEET_SIDE - GAP) // height)
        if pages and len(page) <= room:
            pages[-1] = page
        else:
            pages.append([item])
    return pages


def _doubt_cells(level: LevelAnswer, video: VideoInfo) -> None:
    """Say it when the cells are not square: nearly every board has square cells."""
    board, (width, height) = level.board, frame_size(video)
    cell = ((board.box[2] - board.box[0]) * width / board.cols,
            (board.box[3] - board.box[1]) * height / board.rows)
    if max(cell) / min(cell) > SQUARE_ENOUGH:
        print("%s: its cells are %.0f x %.0f pixels, not square. Look twice at the count and the "
              "box." % (_board_name(level), cell[0], cell[1]))
