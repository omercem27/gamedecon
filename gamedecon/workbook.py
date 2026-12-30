"""The deconstruction workbook (deconstruction.xlsx), the main product of GameDecon.

The layout follows the level-by-level deconstruction format the owner works with: a cover
page, one row per level with metrics, boosters used and blockers present, and an overview
of every blocker and booster, followed by the detailed sheets (Summary, Attempts, Economy,
Screens, Coverage). Every value comes from the analysed recording, the rules file or the
owner; nothing is copied from a reference workbook.

openpyxl is optional for GameDecon as a whole; `write_workbook` raises WorkbookUnavailable
with the install command when it is missing. Icons also need Pillow: without it the
workbook is written with names only.

Recipes that are not obvious from openpyxl alone were measured in the workbook probe
(Excel for Mac, Numbers and Quick Look): a "<= 30" highlight paints empty cells green
unless a "blanks stay white" rule comes first; showDropDown must stay False; a picture needs
an explicit size and offset; text that starts with "=" must be kept as text.
"""
import os
from typing import Dict, List, Optional, Sequence, Tuple

try:
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.formatting.rule import CellIsRule, ColorScaleRule, Rule
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.styles.differential import DifferentialStyle
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
except ImportError:  # reported by write_workbook
    Workbook = None  # type: ignore[assignment,misc]

from .columns import (LEVEL_TITLE, Table, attempts_table, coverage_table, cycles_table, economy_table,
                      level_headers, level_values, screen_totals, screens_table)
from .model import Analysis, MetricColumn, OverviewRow

WORKBOOK_NAME = "deconstruction.xlsx"
SHEET_NAMES = ("Introduction", "Level Design Deconstruction", "Level Blockers Overview",
               "Boosters Overview", "Summary", "Attempts", "Economy", "Screens", "Coverage")
CYCLES_SHEET = "Cycles"           # after Economy, only when the summary has cycles

# Colours (RRGGBB).
HEADER_FILL = "999999"            # brief item 3: column headers on a grey fill
GROUP_FILL = "CCCCCC"             # row-1 group headers
TITLE_FILL = "333333"
HIGHLIGHT_FILL = "B7E1CD"         # close calls: a light green
BLANK_FILL = "FFFFFF"             # an empty cell in the highlighted column stays white
LINK_COLOR = "0563C1"             # Excel's standard hyperlink blue
SCALE_COLORS = ("F8696B", "FFEB84", "63BE7B")   # Excel's stock red-yellow-green scale

# Sizes (Excel column widths are in characters, row heights in points).
FIRST_DATA_ROW = 3                # rows 1 and 2 hold the headers of the reference sheets
HEADER_ROW_HEIGHT = 78.0          # room for a 40 px icon above two lines of header text
ICON_MAX_PX = 40
ICON_TOP_PX = 5
ICON_COLUMN_WIDTH = 12.0
OVERVIEW_ICON_MAX_PX = 48
OVERVIEW_ROW_HEIGHT = 45.0
PIXELS_PER_CHAR = 7.0             # Calibri 11 in Excel for Mac
LEVEL_COLUMN_WIDTH = 22.0
METRIC_COLUMN_WIDTH = 14.0
NOTES_COLUMN_WIDTH = 70.0
DESCRIPTION_COLUMN_WIDTH = 80.0
DETAIL_COLUMN_WIDTH = 14.0
WIDE_DETAIL_COLUMNS = {"problems": 50.0, "detail": 90.0, "text": 60.0}

# The cover page: three boxes side by side between spacer columns.
INTRO_MARGIN_WIDTH = 3.0
INTRO_BOX_COLUMN_WIDTH = 14.0
INTRO_BOXES = (("B", "E"), ("G", "J"), ("L", "O"))
INTRO_BOX_HEADING_ROW = 12
INTRO_BOX_BODY_ROWS = (13, 22)
FOOTER = ("This document is a personal deconstruction. It is not affiliated with or endorsed "
          "by the game or its publisher.")
POPUP_DRAFT_PREFIX = "Draft from the in-game popup: "
# Where the values come from, on the cover page: with a rules file, or from answers.json.
MEASURED_NOTE = ("Every value was read from the screen recording by GameDecon; the Coverage sheet "
                 "lists everything that could not be read or had to be assumed, with the time to "
                 "look at in the video.")
ANSWERED_NOTE = ("Every value was seen in the screen recording by an agent, or computed from what "
                 "it saw. The Coverage sheet lists every open question and every answer that is not "
                 "certain.")


class WorkbookUnavailable(Exception):
    """openpyxl is missing."""


# --- Small helpers ------------------------------------------------------------------------

def solid(rgb: str) -> "PatternFill":
    """A solid fill; both colours are set so it also works inside conditional formats."""
    return PatternFill(fill_type="solid", start_color=rgb, end_color=rgb)


def thin_border() -> "Border":
    side = Side(style="thin", color="666666")
    return Border(left=side, right=side, top=side, bottom=side)


def safe_text(value: object) -> object:
    """Text as Excel will keep it: characters openpyxl rejects are removed. Other values pass."""
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    return value


def put(ws: object, row: int, column: int, value: object) -> object:
    """Write one cell. Text that starts with "=" stays text (OCR can read "=" too)."""
    cell = ws.cell(row=row, column=column)  # type: ignore[attr-defined]
    set_value(cell, value)
    return cell


def set_value(cell: object, value: object) -> None:
    text = safe_text(value)
    cell.value = text                  # type: ignore[attr-defined]
    if isinstance(text, str) and text.startswith("="):
        cell.data_type = "s"           # type: ignore[attr-defined]


def merged(ws: object, cell_range: str, text: object, font: "Font", alignment: "Alignment",
           fill: Optional["PatternFill"] = None, border: Optional["Border"] = None) -> None:
    """Write `text` into the top-left cell of a range, style it, then merge (in that order:
    openpyxl copies the border of the top-left cell when the range is merged)."""
    first = cell_range.split(":")[0]
    cell = ws[first]  # type: ignore[index]
    set_value(cell, text)
    cell.font = font
    cell.alignment = alignment
    if fill is not None:
        cell.fill = fill
    if border is not None:
        cell.border = border
    if ":" in cell_range and cell_range.split(":")[0] != cell_range.split(":")[1]:
        ws.merge_cells(cell_range)  # type: ignore[attr-defined]


def header(ws: object, row: int, column: int, text: str, vertical: str = "center") -> None:
    """A column header: bold, centred, wrapped, on the grey fill."""
    cell = put(ws, row, column, text)
    cell.font = Font(bold=True)
    cell.fill = solid(HEADER_FILL)
    cell.alignment = Alignment(horizontal="center", vertical=vertical, wrap_text=True)
    cell.border = thin_border()


def place_icon(ws: object, path: str, column: int, row: int, width_chars: float, max_px: int,
               top_px: int) -> bool:
    """Put an icon at the top of a cell, centred and scaled to fit. Returns False when the
    picture could not be used (no Pillow, or an unreadable file); the name is shown alone."""
    try:
        from openpyxl.drawing.image import Image as SheetImage
        from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
        from openpyxl.drawing.xdr import XDRPositiveSize2D
        from openpyxl.utils.units import pixels_to_EMU
        picture = SheetImage(path)
    except (ImportError, OSError, ValueError):
        return False
    room = max(1, int(width_chars * PIXELS_PER_CHAR) - 8)
    # Fit the icon into a max_px square and into the column (a picture floats above the grid
    # and would otherwise cover the neighbouring header).
    scale = min(max_px / float(picture.width), max_px / float(picture.height),
                room / float(picture.width))
    picture.width = max(1, int(round(picture.width * scale)))
    picture.height = max(1, int(round(picture.height * scale)))
    left = max(0, (int(width_chars * PIXELS_PER_CHAR) - picture.width) // 2)
    marker = AnchorMarker(col=column - 1, row=row - 1, colOff=pixels_to_EMU(left),
                          rowOff=pixels_to_EMU(top_px))
    picture.anchor = OneCellAnchor(_from=marker, ext=XDRPositiveSize2D(
        cx=pixels_to_EMU(picture.width), cy=pixels_to_EMU(picture.height)))
    ws.add_image(picture)  # type: ignore[attr-defined]
    return True


def _icon_path(out_dir: str, relative: str) -> str:
    return os.path.join(out_dir, relative) if relative else ""


# --- Sheet 1: Introduction ----------------------------------------------------------------

def _recording_date(analysis: Analysis) -> str:
    dates = sorted({video.recorded[:10] for video in analysis.videos if video.recorded})
    if not dates:
        return "an unknown date"
    return dates[0] if len(dates) == 1 else "%s to %s" % (dates[0], dates[-1])


def intro_boxes(analysis: Analysis) -> List[Tuple[str, List[str]]]:
    """Heading and bullet points of the three boxes on the cover page."""
    level_points = ["Level number, linked to a clip of the recorded gameplay", "Difficulty"]
    level_points += [column.header for column in analysis.metric_columns]
    level_points += ["Boosters used in the level", "Blockers on the board", "Notes"]
    return [
        (SHEET_NAMES[1], level_points),
        (SHEET_NAMES[2], ["Icon of each blocker", "Name", "First level it appears in",
                          "Placement", "Description"]),
        (SHEET_NAMES[3], ["Icon of each booster", "Name", "Type (Gameplay or Pre-Level)",
                          "First level it appears in", "Design purpose"]),
    ]


def build_introduction(ws: object, analysis: Analysis) -> None:
    """The cover page: no gridlines, title, credit, paragraph, three boxes, footer."""
    ws.sheet_view.showGridLines = False  # type: ignore[attr-defined]
    for letter in ("A", "F", "K", "P"):
        ws.column_dimensions[letter].width = INTRO_MARGIN_WIDTH  # type: ignore[attr-defined]
    for first, last in INTRO_BOXES:
        for index in range(ws[first + "1"].column, ws[last + "1"].column + 1):  # type: ignore
            ws.column_dimensions[get_column_letter(index)].width = INTRO_BOX_COLUMN_WIDTH  # type: ignore
    centred = Alignment(horizontal="center", vertical="center", wrap_text=True)
    count = len(analysis.levels)
    title = "%s %d Level Deconstruction" % (analysis.game, count) if analysis.game \
        else "%d Level Deconstruction" % count
    merged(ws, "B2:O4", title, Font(size=28, bold=True, color="FFFFFF"), centred,
           fill=solid(TITLE_FILL))
    for row in (2, 3, 4):
        ws.row_dimensions[row].height = 30.0  # type: ignore[attr-defined]
    credit = "Created by %s" % analysis.author if analysis.author else "Created with GameDecon"
    merged(ws, "B5:O5", credit, Font(size=14, italic=True), centred)
    ws.row_dimensions[5].height = 26.0  # type: ignore[attr-defined]
    game = analysis.game or "the recorded game"
    paragraph = ("This document is a level-by-level deconstruction of %s. It covers %d levels "
                 "from a recording made on %s. %s"
                 % (game, count, _recording_date(analysis),
                    ANSWERED_NOTE if analysis.answered else MEASURED_NOTE))
    merged(ws, "B7:O10", paragraph, Font(size=12),
           Alignment(horizontal="left", vertical="top", wrap_text=True))
    for (first, last), (heading, bullets) in zip(INTRO_BOXES, intro_boxes(analysis)):
        merged(ws, "%s%d:%s%d" % (first, INTRO_BOX_HEADING_ROW, last, INTRO_BOX_HEADING_ROW),
               heading, Font(size=12, bold=True), centred, fill=solid(HEADER_FILL),
               border=thin_border())
        merged(ws, "%s%d:%s%d" % (first, INTRO_BOX_BODY_ROWS[0], last, INTRO_BOX_BODY_ROWS[1]),
               "\n".join(u"• " + point for point in bullets), Font(size=11),
               Alignment(horizontal="left", vertical="top", wrap_text=True), border=thin_border())
    ws.row_dimensions[INTRO_BOX_HEADING_ROW].height = 22.0  # type: ignore[attr-defined]
    merged(ws, "B24:O24", FOOTER, Font(size=9, italic=True, color="666666"), centred)


# --- Sheet 2: Level Design Deconstruction -------------------------------------------------

def _groups(analysis: Analysis) -> List[Tuple[int, int, str]]:
    """Row-1 groups as (first column, last column, title); empty groups are left out."""
    metrics = len(analysis.metric_columns)
    boosters = len(analysis.boosters)
    blockers = len(analysis.blockers)
    credit = "Created by %s" % analysis.author if analysis.author else "Created with GameDecon"
    groups = [(1, 2, credit)]
    first = 3
    for size, title in ((metrics, analysis.metrics_title), (boosters, "Boosters Used"),
                        (blockers, "Level Blockers")):
        if size:
            groups.append((first, first + size - 1, title))
        first += size
    return groups


def _level_group_headers(ws: object, analysis: Analysis, notes_column: int) -> None:
    centred = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for first, last, title in _groups(analysis):
        cell_range = "%s1:%s1" % (get_column_letter(first), get_column_letter(last))
        merged(ws, cell_range, title, Font(bold=True, size=12), centred, fill=solid(GROUP_FILL),
               border=thin_border())
    above_notes = ws.cell(row=1, column=notes_column)  # type: ignore[attr-defined]
    above_notes.fill = solid(GROUP_FILL)
    above_notes.border = thin_border()
    ws.row_dimensions[1].height = 24.0  # type: ignore[attr-defined]


def _level_column_headers(ws: object, analysis: Analysis, out_dir: str, with_icons: bool
                          ) -> int:
    """Row 2 and the column widths. Returns the Notes column."""
    names = level_headers(analysis.metric_columns, [row.name for row in analysis.boosters],
                          [row.name for row in analysis.blockers])
    icons = [""] * (2 + len(analysis.metric_columns))
    icons += [row.icon for row in analysis.boosters] + [row.icon for row in analysis.blockers]
    ws.row_dimensions[2].height = HEADER_ROW_HEIGHT  # type: ignore[attr-defined]
    first_icon_column = 3 + len(analysis.metric_columns)
    for column, name in enumerate(names, 1):
        letter = get_column_letter(column)
        if column == 1:
            width = LEVEL_COLUMN_WIDTH
        elif column == len(names):
            width = NOTES_COLUMN_WIDTH
        elif column >= first_icon_column:
            width = ICON_COLUMN_WIDTH
        else:
            width = METRIC_COLUMN_WIDTH
        ws.column_dimensions[letter].width = width  # type: ignore[attr-defined]
        is_icon_column = first_icon_column <= column < len(names)
        header(ws, 2, column, name, vertical="bottom" if is_icon_column else "center")
        icon = icons[column - 1] if column - 1 < len(icons) else ""
        if is_icon_column and with_icons and icon:
            place_icon(ws, _icon_path(out_dir, icon), column, 2, width, ICON_MAX_PX, ICON_TOP_PX)
    return len(names)


def _level_rows(ws: object, analysis: Analysis, notes_column: int) -> int:
    """The data rows. Returns the last row (FIRST_DATA_ROW - 1 when there are none)."""
    boosters = [row.name for row in analysis.boosters]
    blockers = [row.name for row in analysis.blockers]
    middle = Alignment(horizontal="center", vertical="center")
    row_number = FIRST_DATA_ROW - 1
    for level_row in analysis.levels:
        row_number += 1
        values = level_values(level_row, analysis.metric_columns, boosters, blockers)
        for column, value in enumerate(values, 1):
            cell = put(ws, row_number, column, value)
            cell.alignment = middle
        level_cell = ws.cell(row=row_number, column=1)  # type: ignore[attr-defined]
        if level_row.clip:
            level_cell.hyperlink = level_row.clip.replace(os.sep, "/")
            level_cell.font = Font(color=LINK_COLOR, underline="single")
        for offset, column in enumerate(analysis.metric_columns):
            if column.numeric:
                cell = ws.cell(row=row_number, column=3 + offset)  # type: ignore[attr-defined]
                cell.number_format = column.number_format
        notes = ws.cell(row=row_number, column=notes_column)  # type: ignore[attr-defined]
        notes.alignment = Alignment(wrap_text=True, vertical="top")
    return row_number


def _difficulty_dropdown(ws: object, last_row: int, names: Sequence[str]) -> None:
    names = [str(safe_text(name)) for name in names]
    validation = DataValidation(type="list", formula1='"%s"' % ",".join(names),
                                allow_blank=True, showDropDown=False)
    validation.showErrorMessage = True
    validation.errorTitle = "Difficulty"
    validation.error = "Choose %s." % ", ".join(names)
    ws.add_data_validation(validation)  # type: ignore[attr-defined]
    validation.add("B%d:B%d" % (FIRST_DATA_ROW, last_row))


def _conditional_formats(ws: object, columns: Sequence[MetricColumn], last_row: int) -> None:
    """A colour scale on numeric metrics; close calls in green (blank cells stay white)."""
    for offset, column in enumerate(columns):
        if not column.numeric:
            continue
        letter = get_column_letter(3 + offset)
        cells = "%s%d:%s%d" % (letter, FIRST_DATA_ROW, letter, last_row)
        if column.highlight_at_or_below is None:
            ws.conditional_formatting.add(cells, ColorScaleRule(  # type: ignore[attr-defined]
                start_type="min", start_color=SCALE_COLORS[0], mid_type="percentile",
                mid_value=50, mid_color=SCALE_COLORS[1], end_type="max",
                end_color=SCALE_COLORS[2]))
            continue
        blanks = Rule(type="containsBlanks", stopIfTrue=True,
                      dxf=DifferentialStyle(fill=solid(BLANK_FILL)),
                      formula=["LEN(TRIM(%s%d))=0" % (letter, FIRST_DATA_ROW)])
        ws.conditional_formatting.add(cells, blanks)  # type: ignore[attr-defined]
        ws.conditional_formatting.add(cells, CellIsRule(  # type: ignore[attr-defined]
            operator="lessThanOrEqual", formula=["%g" % column.highlight_at_or_below],
            stopIfTrue=True, fill=solid(HIGHLIGHT_FILL)))


def build_levels(ws: object, analysis: Analysis, out_dir: str, with_icons: bool) -> None:
    notes_column = _level_column_headers(ws, analysis, out_dir, with_icons)
    _level_group_headers(ws, analysis, notes_column)
    last_row = _level_rows(ws, analysis, notes_column)
    # With several games, the first metric column names the game and stays in sight.
    several = any(attempt.game for attempt in analysis.timeline.attempts)
    ws.freeze_panes = "D3" if several else "C3"  # type: ignore[attr-defined]
    if last_row >= FIRST_DATA_ROW:
        if analysis.difficulties:
            _difficulty_dropdown(ws, last_row, analysis.difficulties)
        _conditional_formats(ws, analysis.metric_columns, last_row)


# --- Sheets 3 and 4: overviews ------------------------------------------------------------

def build_overview(ws: object, title: str, headers: Sequence[str], rows: Sequence[OverviewRow],
                   kind_first: bool, out_dir: str, with_icons: bool) -> None:
    """Title row, header row and one row per blocker or booster (icon, name, ...)."""
    merged(ws, "A1:E1", title, Font(bold=True, size=14),
           Alignment(horizontal="center", vertical="center"), fill=solid(GROUP_FILL))
    ws.row_dimensions[1].height = 26.0  # type: ignore[attr-defined]
    for column, text in enumerate(headers, 1):
        header(ws, 2, column, text)
    widths = (ICON_COLUMN_WIDTH, 18.0, 16.0, 16.0, DESCRIPTION_COLUMN_WIDTH)
    for column, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(column)].width = width  # type: ignore[attr-defined]
    for offset, row in enumerate(rows):
        number = FIRST_DATA_ROW + offset
        description = row.description
        if row.description_source == "tutorial_popup":
            description = POPUP_DRAFT_PREFIX + description
        level = row.first_level_cell()
        middle = (row.kind, level) if kind_first else (level, row.kind)
        values = [None, row.name, middle[0], middle[1], description or None]
        for column, value in enumerate(values, 1):
            cell = put(ws, number, column, value)
            cell.alignment = Alignment(horizontal="left" if column == 5 else "center",
                                       vertical="center", wrap_text=column == 5)
        lines = max(1, len(description) // int(DESCRIPTION_COLUMN_WIDTH) + 1)
        ws.row_dimensions[number].height = max(OVERVIEW_ROW_HEIGHT, 15.0 * lines)  # type: ignore
        shown = with_icons and row.icon and place_icon(
            ws, _icon_path(out_dir, row.icon), 1, number, ICON_COLUMN_WIDTH,
            OVERVIEW_ICON_MAX_PX, 4)
        if not shown:
            put(ws, number, 1, row.name).alignment = Alignment(horizontal="center",
                                                               vertical="center")
    ws.freeze_panes = "A3"  # type: ignore[attr-defined]


# --- The detail sheets --------------------------------------------------------------------

def write_table(ws: object, table: Table, first_row: int = 1, links: Optional[Dict[str, str]] = None,
                out_dir: str = "") -> int:
    """A plain table with a bold grey header row; returns the last row written.

    `links` maps a column name to the folder its file names live in: such cells become
    relative hyperlinks when the file exists.
    """
    headers, rows = table
    for column, text in enumerate(headers, 1):
        cell = put(ws, first_row, column, text)
        cell.font = Font(bold=True)
        cell.fill = solid(HEADER_FILL)
        letter = get_column_letter(column)
        width = WIDE_DETAIL_COLUMNS.get(text, DETAIL_COLUMN_WIDTH)
        ws.column_dimensions[letter].width = width  # type: ignore[attr-defined]
    for offset, row in enumerate(rows, 1):
        for column, value in enumerate(row, 1):
            cell = put(ws, first_row + offset, column, value)
            folder = (links or {}).get(headers[column - 1])
            if folder is not None and value:
                target = folder + str(value) if folder else str(value)
                if os.path.exists(os.path.join(out_dir, target)):
                    cell.hyperlink = target
                    cell.font = Font(color=LINK_COLOR, underline="single")
    return first_row + len(rows)


def build_summary(ws: object, analysis: Analysis, coverage_report: Sequence[str]) -> None:
    summary = analysis.summary
    split = summary.time_split
    rows: List[Tuple[str, object]] = [
        ("Game", analysis.game), ("Videos", ", ".join(summary.videos)),
        ("Session length (s)", summary.session_seconds), ("Frames analysed", summary.frames),
        ("Level attempts", summary.attempts), ("Won", summary.wins), ("Failed", summary.fails),
        ("Without a result", summary.unknown + summary.open),
        ("Win rate (decided attempts)", summary.win_rate),
        ("Time playing (s)", split.play), ("Time in menus (s)", split.menus),
        ("Time in the shop (s)", split.shop), ("Time on ads (s)", split.ads),
        ("Time on result screens (s)", split.results),
        ("Time on popups and offers (s)", split.overlays),
        ("Time on other screens (s)", round(split.other - split.unrecognised, 1)),
        ("Ads watched", summary.ad_views),
    ]
    rows += [("Ads watched: %s" % kind, count)
             for kind, count in (summary.ads_by_kind or {}).items()]
    rows.append(("Unrecognised time (s)", split.unrecognised))
    for totals in summary.economy:
        name = totals.counter
        rows += [("%s earned" % name, totals.earned), ("%s spent" % name, totals.spent),
                 ("%s taken by resets" % name, totals.reset),
                 ("%s at the start" % name, totals.start_balance),
                 ("%s at the end" % name, totals.end_balance),
                 ("%s spent per failed attempt" % name, totals.spend_per_fail),
                 ("%s typical continue price" % name, totals.typical_continue_price),
                 ("%s earned per minute of play" % name, totals.earned_per_play_minute),
                 ("%s spent per minute of play" % name, totals.spent_per_play_minute)]
        if totals.unexplained is not None:
            rows.append(("%s moved without an answer why" % name, totals.unexplained))
        if totals.remarks:
            rows.append(("%s: not certain" % name, " ".join(totals.remarks)))
        rows += [("%s earned from %s" % (name, source), amount)
                 for source, amount in (totals.earned_by_source or {}).items()]
        rows += [("%s spent on %s" % (name, source), amount)
                 for source, amount in (totals.spent_by_source or {}).items()]
    rows += [(key, value) for key, value in summary.coverage.items()]
    rows.append(("Analysis id", summary.analysis_id))
    rows.append(("GameDecon version", summary.gamedecon))
    last = write_table(ws, (["Item", "Value"], [list(row) for row in rows]))
    # The names of what paid and what was bought are the agent's, and longer.
    ws.column_dimensions["A"].width = 60.0 if analysis.answered else 36.0  # type: ignore
    ws.column_dimensions["B"].width = 24.0  # type: ignore[attr-defined]
    put(ws, last + 2, 1, "Coverage report").font = Font(bold=True)
    for offset, line in enumerate(coverage_report, 3):
        put(ws, last + offset, 1, line)


def build_screens(ws: object, analysis: Analysis) -> None:
    last = write_table(ws, screen_totals(analysis))
    write_table(ws, screens_table(analysis), first_row=last + 3)


# --- The workbook -------------------------------------------------------------------------

def write_workbook(analysis: Analysis, out_dir: str, with_icons: bool, has_timer: bool,
                   has_board: bool, coverage_report: Sequence[str]) -> str:
    """Write OUT/deconstruction.xlsx and return its path."""
    if Workbook is None:
        raise WorkbookUnavailable("The Excel workbook needs openpyxl. Install it with: "
                                  "python3 -m pip install --user openpyxl")
    book = Workbook()
    sheets = [book.active] + [book.create_sheet() for _ in SHEET_NAMES[1:]]
    for sheet, name in zip(sheets, SHEET_NAMES):
        sheet.title = name
    build_introduction(sheets[0], analysis)
    build_levels(sheets[1], analysis, out_dir, with_icons)
    build_overview(sheets[2], SHEET_NAMES[2], ("Level Blockers", "Name",
                                               "First Introduction Level", "Placement",
                                               "Description"),
                   analysis.blockers, False, out_dir, with_icons)
    build_overview(sheets[3], SHEET_NAMES[3], ("Booster", "Name", "Type",
                                               "First Introduction Level", "Design Purpose"),
                   analysis.boosters, True, out_dir, with_icons)
    build_summary(sheets[4], analysis, coverage_report)
    file_links = {"clip": "", "start_frame": "frames/", "result_frame": "frames/",
                  "frame": "frames/", "board_image": "", "schematic": ""}
    for sheet, table in ((sheets[5], attempts_table(analysis, has_timer, has_board)),
                         (sheets[6], economy_table(analysis)),
                         (sheets[8], coverage_table(analysis))):
        write_table(sheet, table, links=file_links, out_dir=out_dir)
        sheet.freeze_panes = "A2"
    build_screens(sheets[7], analysis)
    if analysis.summary.cycles is not None:
        sheet = book.create_sheet(CYCLES_SHEET, SHEET_NAMES.index("Economy") + 1)
        write_table(sheet, cycles_table(analysis.summary.cycles), links=file_links,
                    out_dir=out_dir)
        sheet.freeze_panes = "A2"
    path = os.path.join(out_dir, WORKBOOK_NAME)
    temporary = os.path.join(out_dir, "." + WORKBOOK_NAME + ".tmp")
    book.save(temporary)
    os.replace(temporary, path)
    return path
