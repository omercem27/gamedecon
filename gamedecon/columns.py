"""The tables of a run: column names and rows, shared by the CSV files and the workbook.

Each `*_table` function returns (headers, rows) with plain values (text, numbers, None for an
empty cell). report.py writes them as CSV and workbook.py as sheets, so the two can never
show different numbers. Every row that describes something that happened carries the video,
the time in that video, the time in the whole session and the frame name, so any number can
be traced back to the exact frame it came from.

A fact that was looked for but could not be determined is written as "unknown"; a fact that
does not apply (no timer in this game, no sound) is left empty.
"""
from collections import OrderedDict
from typing import Dict, List, Optional, Sequence, Tuple

from .data import timecode
from .model import (Analysis, Attempt, BoardLayout, CounterEvent, CoverageItem, Cycle, FrameRef,
                    LevelRow, MetricColumn)
from .shown import counter_text

Table = Tuple[List[str], List[List[object]]]
UNKNOWN = "unknown"


def _time(ref: Optional[FrameRef]) -> str:
    return timecode(ref.ms) if ref is not None else ""


def _session(ref: Optional[FrameRef]) -> str:
    return timecode(ref.session_ms) if ref is not None else ""


def _video(ref: Optional[FrameRef]) -> str:
    return ref.video if ref is not None else ""


def _file(ref: Optional[FrameRef]) -> str:
    return ref.file if ref is not None else ""


def _seconds(ms: int) -> float:
    return round(ms / 1000.0, 1)


def _number(value: Optional[float]) -> object:
    """Whole numbers without ".0", so coin values read as coins."""
    if value is None:
        return None
    return int(value) if float(value).is_integer() else value


# --- frames, screens ----------------------------------------------------------------------

def frames_table(analysis: Analysis) -> Table:
    headers = ["video", "ms", "time", "session_time", "frame", "observed_screen", "screen",
               "observed_level", "level", "text", "problems"]
    rows = []
    for frame in analysis.frames:
        problems = []
        if frame.error:
            problems.append(frame.error)
        if frame.audit_mismatches:
            problems.append("audit mismatch in " + ", ".join(frame.audit_mismatches))
        rows.append([frame.video, frame.ms, timecode(frame.ms), timecode(frame.session_ms),
                     frame.file, frame.observed_screen, frame.screen, frame.observed_level,
                     frame.level, " | ".join(text.s for text in frame.texts), "; ".join(problems)])
    return headers, rows


def screens_table(analysis: Analysis) -> Table:
    headers = ["video", "start", "end", "end_video", "session_start", "session_end", "seconds",
               "frames", "screen", "role", "level", "inferred_frames", "frame"]
    rows = []
    for run in analysis.timeline.runs:
        rows.append([run.start.video, _time(run.start), _time(run.end), run.end.video,
                     _session(run.start), _session(run.end), _seconds(run.duration_ms),
                     run.frames, run.screen, run.role, run.level, run.inferred_frames,
                     run.start.file])
    return headers, rows


# --- attempts -----------------------------------------------------------------------------

ATTEMPT_HEADERS = [
    "attempt", "video", "level", "try", "start", "end", "play_seconds", "segments", "result",
    "level_source", "end_video", "session_start", "session_end", "total_seconds", "result_time",
    "result_video", "end_reason", "continues", "difficulty", "timer_start", "timer_end",
    "boosters_used", "blockers", "grid", "color_count", "colors", "blocker_counts",
    "object_count", "empty_cells", "cleared_cells", "audio_confirmed", "confidence", "problems",
    "start_frame", "result_frame", "timer_start_frame", "timer_end_frame", "difficulty_frame",
    "board_frame", "board_image", "schematic", "clip",
]


def _boosters_text(attempt: Attempt) -> str:
    names = []
    for use in attempt.boosters_used:
        if use.name not in names:
            names.append(use.name)
    if names:
        return ", ".join(names)
    return "" if attempt.boosters_known else UNKNOWN


def _layout_values(layout: Optional[BoardLayout], has_board: bool) -> List[object]:
    """grid, color_count, colors, blocker_counts, object_count, empty_cells."""
    if layout is None or layout.rows == 0:
        filler = UNKNOWN if has_board else ""
        return [filler] * 6
    colors = "; ".join("%s=%d" % item for item in sorted(layout.color_counts.items()))
    blockers = "; ".join("%s=%d" % item for item in sorted(layout.blocker_counts.items()))
    return [layout.size(), layout.color_count(), colors, blockers,
            layout.object_count, layout.empty_cells]


def attempt_row(attempt: Attempt, has_timer: bool, has_board: bool) -> List[object]:
    """One row of attempts.csv (the first nine columns keep their 0.1.0 meaning)."""
    timer_missing = UNKNOWN if has_timer else None
    blockers: object = ", ".join(attempt.blockers) if attempt.blockers is not None else \
        (UNKNOWN if has_board else "")
    layout = attempt.layout
    audio = "" if attempt.audio_confirmed is None else ("yes" if attempt.audio_confirmed else "no")
    return [
        attempt.index, attempt.start.video, attempt.level, attempt.try_number,
        _time(attempt.start), _time(attempt.end), _seconds(attempt.play_ms), attempt.segments,
        attempt.result, attempt.level_source, attempt.end.video, _session(attempt.start),
        _session(attempt.end), _seconds(attempt.total_ms), _time(attempt.result_frame),
        _video(attempt.result_frame), attempt.end_reason, attempt.continues,
        attempt.difficulty or UNKNOWN,
        _number(attempt.timer_start) if attempt.timer_start is not None else timer_missing,
        _number(attempt.timer_end) if attempt.timer_end is not None else timer_missing,
        _boosters_text(attempt), blockers,
    ] + _layout_values(layout, has_board) + [
        attempt.cleared_cells if attempt.cleared_cells is not None else
        (UNKNOWN if has_board else ""),
        audio, attempt.confidence, "; ".join(attempt.problems),
        attempt.start.file, _file(attempt.result_frame),
        _file(attempt.evidence.get("timer_start")), _file(attempt.evidence.get("timer_end")),
        _file(attempt.evidence.get("difficulty")),
        layout.frame.file if layout is not None else "",
        layout.image if layout is not None else "",
        layout.schematic if layout is not None else "", attempt.clip,
    ]


def _answered_columns(attempts: Sequence[Attempt]) -> List[Tuple[str, List[object]]]:
    """What answers.json says about a try and the columns above have no place for, as
    (header, one value per attempt); only columns that hold a value."""
    columns: List[Tuple[str, List[object]]] = [
        ("shown_as", [a.label or None for a in attempts]),
        ("moves_start", [_number(a.counters_start.get("moves")) for a in attempts]),
        ("moves_left", [_number(a.counters_end.get("moves")) for a in attempts]),
        ("missing_cells", [a.layout.missing_cells if a.layout else None for a in attempts])]
    for name in OrderedDict.fromkeys(name for attempt in attempts for name in attempt.reward):
        columns.append(("reward: " + name, [_number(a.reward.get(name)) for a in attempts]))
    return [(header, values) for header, values in columns
            if any(value is not None for value in values)]


def with_games(table: Table, games: Sequence[str]) -> Table:
    """The table with a "game" column before "level", when the recording holds several games."""
    if not any(games):
        return table
    headers, rows = table
    at = headers.index("level")
    return (headers[:at] + ["game"] + headers[at:],
            [row[:at] + [game or None] + row[at:] for row, game in zip(rows, games)])


def attempts_table(analysis: Analysis, has_timer: bool, has_board: bool) -> Table:
    attempts = analysis.timeline.attempts
    headers = list(ATTEMPT_HEADERS)
    rows = [attempt_row(attempt, has_timer, has_board) for attempt in attempts]
    if analysis.answered:
        for header, values in _answered_columns(attempts):
            headers.append(header)
            rows = [row + [value] for row, value in zip(rows, values)]
    return with_games((headers, rows), [attempt.game for attempt in attempts])


# --- counters, economy --------------------------------------------------------------------

def counters_table(analysis: Analysis) -> Table:
    """Every reading of every counter. `raw_text` leaves out words that are no part of a number
    (a notification over the counter); frames.csv has the whole text."""
    headers = ["counter", "video", "ms", "time", "session_time", "frame", "raw_text",
               "raw_value", "value", "status"]
    rows = []
    for name, series in analysis.readings.items():
        for reading in series:
            if reading.status in ("hidden", "missing") and not reading.raw_text:
                continue
            frame = reading.frame
            rows.append([name, frame.video, frame.ms, timecode(frame.ms),
                         timecode(frame.session_ms), frame.file,
                         counter_text(reading.raw_text, reading.raw_value),
                         _number(reading.raw_value), _number(reading.value), reading.status])
    return headers, rows


ECONOMY_HEADERS = ["counter", "video", "time", "session_time", "frame", "settled_video",
                   "settled_time", "settled_frame", "before_frame", "hidden_seconds", "delta",
                   "before", "after", "balance", "screen", "level", "attempt", "label",
                   "confidence", "problems"]


def economy_row(event: CounterEvent) -> List[object]:
    return [event.counter, event.frame.video, timecode(event.frame.ms),
            timecode(event.frame.session_ms), event.frame.file, event.settled.video,
            timecode(event.settled.ms), event.settled.file, _file(event.previous),
            _seconds(event.hidden_ms), _number(event.delta), _number(event.before),
            _number(event.after), _number(event.after), event.screen, event.level,
            event.attempt_index, event.label, event.confidence, "; ".join(event.problems)]


def economy_table(analysis: Analysis) -> Table:
    headers = list(ECONOMY_HEADERS)
    rows = [economy_row(event) for event in analysis.events]
    if any(totals.earned_by_source is not None or totals.spent_by_source is not None
           for totals in analysis.summary.economy):
        # Only when a source was named: by a "reward" popup of the rules, or in the answers.
        headers.append("source")
        rows = [row + [event.source] for row, event in zip(rows, analysis.events)]
    return with_games((headers, rows), [event.game for event in analysis.events])


def cycles_table(cycles: Sequence[Cycle]) -> Table:
    """One row per stretch between two resets of a currency (cycles.py)."""
    earned = sorted({name for cycle in cycles for name in cycle.earned})
    headers = ["currency", "cycle", "video", "start", "end_video", "end", "recorded_seconds",
               "play_seconds", "ad_seconds", "ads_watched", "start_balance", "end_balance"] + \
        ["earned: " + name for name in earned] + ["ended_by", "cut_by_recording", "start_frame"]
    rows = [[cycle.counter, cycle.number, _video(cycle.start), _time(cycle.start),
             _video(cycle.end), _time(cycle.end), cycle.recorded_seconds, cycle.play_seconds,
             cycle.ad_seconds, cycle.ads_watched, _number(cycle.start_balance),
             _number(cycle.end_balance)] + [_number(cycle.earned.get(name)) for name in earned]
            + [cycle.ended_by, cycle.cut_by_recording, cycle.start.file] for cycle in cycles]
    return headers, rows


# --- levels, coverage ---------------------------------------------------------------------

LEVEL_TITLE = "# Level (Click a level number to view the recorded gameplay)"


def level_headers(columns: Sequence[MetricColumn], boosters: Sequence[str],
                  blockers: Sequence[str]) -> List[str]:
    """Row 2 of the level sheet, also the header of levels.csv."""
    return ([LEVEL_TITLE, "Difficulty"] + [column.header for column in columns]
            + list(boosters) + list(blockers) + ["Notes"])


def level_values(row: LevelRow, columns: Sequence[MetricColumn], boosters: Sequence[str],
                 blockers: Sequence[str]) -> List[object]:
    """The cells of one level row (booleans stay booleans; None stays an empty cell)."""
    values: List[object] = [row.level, row.difficulty]
    values += [row.metrics.get(column.header) for column in columns]
    values += [row.boosters.get(name) for name in boosters]
    values += [row.blockers.get(name) for name in blockers]
    values.append(row.notes)
    return values


def levels_table(analysis: Analysis) -> Table:
    boosters = [row.name for row in analysis.boosters]
    blockers = [row.name for row in analysis.blockers]
    headers = level_headers(analysis.metric_columns, boosters, blockers)
    rows = [level_values(row, analysis.metric_columns, boosters, blockers)
            for row in analysis.levels]
    return headers, rows


COVERAGE_HEADERS = ["kind", "severity", "video", "time", "session_time", "frame", "end_video",
                    "end_time", "count", "level", "attempt", "detail"]


def coverage_row(item: CoverageItem) -> List[object]:
    return [item.kind, item.severity, _video(item.frame), _time(item.frame),
            _session(item.frame), _file(item.frame), _video(item.end), _time(item.end),
            item.count, item.level, item.attempt_index, item.detail]


def coverage_table(analysis: Analysis) -> Table:
    games = {attempt.index: attempt.game for attempt in analysis.timeline.attempts}
    items = analysis.coverage.items
    return with_games((list(COVERAGE_HEADERS), [coverage_row(item) for item in items]),
                      [games.get(item.attempt_index or 0, "") for item in items])


def screen_totals(analysis: Analysis) -> Table:
    """Seconds, share and number of visits per screen, for the Screens sheet."""
    totals: Dict[str, List[object]] = {}
    session = sum(run.duration_ms for run in analysis.timeline.runs) or 1
    for run in analysis.timeline.runs:
        entry = totals.setdefault(run.screen, [run.screen, run.role, 0, 0.0, 0])
        entry[2] += run.duration_ms
        entry[4] += 1
    rows = []
    for entry in sorted(totals.values(), key=lambda item: -item[2]):
        ms = entry[2]
        rows.append([entry[0], entry[1], _seconds(ms), round(ms / float(session), 3), entry[4]])
    return ["screen", "role", "seconds", "share", "visits"], rows
