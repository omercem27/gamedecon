"""Writing the plain results: CSV files, summary.json, report.md and clips.html.

The tables come from columns.py (shared with the workbook). Every file is written to a
temporary name first and then renamed, so a crash never leaves a half-written file that
looks finished.
"""
import csv
import dataclasses
import html
import json
import os
from typing import Callable, Dict, List, Optional, Sequence

from .columns import (Table, attempts_table, counters_table, coverage_table, economy_table,
                      frames_table, levels_table, screens_table)
from .data import timecode
from .model import Analysis, CurrencyTotals, Cycle, Summary, level_text

DECIMALS = 6          # of an amount; what lies behind them is the noise of adding
MOST_SOURCES = 10     # report.md names this many of the largest sources; the workbook all


def write_atomically(path: str, write: Callable[[object], None],
                     newline: Optional[str] = None) -> None:
    """Write a text file through a temporary file, so it is either complete or absent.

    `newline=""` is what the csv module needs; other files use the platform default.
    """
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline=newline) as handle:
        write(handle)
    os.replace(temporary, path)


def write_csv(path: str, table: Table) -> None:
    """A table as CSV; None becomes an empty cell, booleans TRUE/FALSE like the workbook."""
    headers, rows = table

    def write(handle: object) -> None:
        writer = csv.writer(handle)  # type: ignore[arg-type]
        writer.writerow(headers)
        for row in rows:
            writer.writerow([_csv_value(value) for value in row])
    write_atomically(path, write, newline="")


def _csv_value(value: object) -> object:
    if value is None:
        return ""
    if value is True:
        return "TRUE"
    if value is False:
        return "FALSE"
    return value


# --- report.md ----------------------------------------------------------------------------

def exact_amount(value: object, sign: bool = False) -> str:
    """An amount as the workbook has it: every digit, and never as 1.2e+06."""
    if value is None:
        return "-"
    number = round(float(value), DECIMALS) or 0.0  # type: ignore[arg-type]
    text = ("%.*f" % (DECIMALS, number)).rstrip("0").rstrip(".")
    return "+" + text if sign and number > 0 else text


def _time_section(analysis: Analysis) -> List[str]:
    summary = analysis.summary
    split = summary.time_split
    session = sum(split.parts()) or 1.0
    lines = ["## Where the time went", "", "| Part | Seconds | Share |", "|---|---:|---:|"]
    for label, seconds in (("Playing", split.play), ("Menus", split.menus), ("Shop", split.shop),
                           ("Ads", split.ads), ("Result screens", split.results),
                           ("Popups and offers", split.overlays),
                           ("Other screens", round(split.other - split.unrecognised, 1)),
                           ("Unrecognised", split.unrecognised)):
        lines.append("| %s | %.1f | %.0f%% |" % (label, seconds, 100 * seconds / session))
    lines += ["", "Ads watched: %d (%s)." % (
        summary.ad_views, "one that went on after the player looked away counts once")]
    if summary.ads_by_kind:
        lines.append("By kind: %s." % ", ".join("%d %s" % (count, kind) for kind, count
                                                in summary.ads_by_kind.items()))
    lines += ["", "| Screen | Seconds | Share |", "|---|---:|---:|"]
    for screen, seconds in summary.screen_seconds.items():
        lines.append("| %s | %.1f | %.0f%% |" % (screen, seconds,
                                                  summary.screen_share[screen] * 100))
    return lines


def _levels_section(analysis: Analysis) -> List[str]:
    names = {level_text(attempt.level, attempt.game): attempt.name()
             for attempt in analysis.timeline.attempts}
    lines = ["## Levels", "", "| Level | Attempts | Wins | Fails | Avg attempt (s) |",
             "|---:|---:|---:|---:|---:|"]
    for level, entry in analysis.summary.levels.items():
        lines.append("| %s | %d | %d | %d | %.1f |" % (
            names.get(level, level), entry["attempts"], entry["wins"], entry["fails"],
            entry["avg_attempt_s"]))
    return lines


def _attempts_section(analysis: Analysis) -> List[str]:
    lines = ["## Attempts", "", "| # | Video | Level | Try | Start | End | Play (s) | Result | "
             "Difficulty | Timer | Boosters | Confidence |",
             "|---:|---|---:|---:|---|---|---:|---|---|---|---|---|"]
    for attempt in analysis.timeline.attempts:
        timer = ""
        if attempt.timer_start is not None:
            timer = "%s -> %s" % (exact_amount(attempt.timer_start),
                                  exact_amount(attempt.timer_end))
        boosters = ", ".join(sorted({use.name for use in attempt.boosters_used}))
        result = attempt.result + (" (%s)" % attempt.end_reason if attempt.end_reason else "")
        lines.append("| %d | %s | %s | %d | %s | %s | %.1f | %s | %s | %s | %s | %s |" % (
            attempt.index, attempt.start.video, attempt.name(),
            attempt.try_number, timecode(attempt.start.ms), timecode(attempt.end.ms),
            attempt.play_ms / 1000.0,
            result, attempt.difficulty, timer, boosters, attempt.confidence))
    return lines


def _balance_check(totals: CurrencyTotals) -> str:
    """Start + earned - spent - resets (+ changes between files) against the end balance."""
    if totals.start_balance is None or totals.end_balance is None:
        return "no start or end balance was read"
    expected = (totals.start_balance + (totals.earned or 0) - (totals.spent or 0) - totals.reset
                + totals.between_recordings)
    verdict = "matches" if abs(expected - totals.end_balance) < 1e-6 else \
        "does not match: %s unaccounted (no money entry says why)" % (
            exact_amount(totals.end_balance - expected))
    return "%s + %s - %s%s%s = %s; the end balance %s %s" % (
        exact_amount(totals.start_balance), exact_amount(totals.earned or 0),
        exact_amount(totals.spent or 0),
        " - %s reset" % exact_amount(totals.reset) if totals.reset else "",
        " + %s between files" % exact_amount(totals.between_recordings)
        if totals.between_recordings else "",
        exact_amount(expected), exact_amount(totals.end_balance), verdict)


def _source_lines(totals: CurrencyTotals) -> List[str]:
    """What paid the currency, and what it paid for, as the answers name it."""
    lines = ["- Earned through: " + ", ".join(
        "%s: %s" % item for item in sorted((label, exact_amount(paid)) for label, paid
                                           in totals.earned_by_label.items()))] \
        if totals.earned_by_label else []
    for title, total, by_source in (
            ("Earned by source", totals.earned, totals.earned_by_source),
            ("Spent, and what for", totals.spent, totals.spent_by_source)):
        if not by_source or total is None:
            continue
        largest = sorted(by_source.items(), key=lambda item: -item[1])
        parts = ["%s: %s" % (source, exact_amount(paid)) for source, paid in largest[:MOST_SOURCES]]
        if len(largest) > MOST_SOURCES:
            parts.append("%d more (all in the Summary sheet): %s" % (
                len(largest) - MOST_SOURCES,
                exact_amount(sum(paid for _, paid in largest[MOST_SOURCES:]))))
        rest = round(total - sum(by_source.values()), 9)
        if rest:
            parts.append("no source named: %s" % exact_amount(rest))
        lines.append("- %s: %s" % (title, "; ".join(parts)))
    return lines


def _balance_line(totals: CurrencyTotals, analysis: Analysis) -> str:
    line = "- Balance: %s at the start, %s at the end" % (exact_amount(totals.start_balance),
                                                          exact_amount(totals.end_balance))
    readings = analysis.readings[totals.counter]
    if readings:
        # A balance can show for the first time long after the recording began.
        line += " (first seen at %s %s, last at %s %s)" % tuple(
            part for reading in (readings[0], readings[-1])
            for part in (reading.frame.video, timecode(reading.frame.ms)))
    return line


def _summary_values(summary: Summary) -> Dict[str, object]:
    """summary.json; keys that only some games have are left out when empty."""
    values = dataclasses.asdict(summary)
    for part, keys in [(totals, ("earned_by_source", "spent_by_source", "unexplained", "remarks"))
                       for totals in values["economy"]] + [(values, ("cycles", "ads_by_kind"))]:
        for key in keys:
            if part[key] is None:
                del part[key]
    return values


def _currency_lines(totals: CurrencyTotals, analysis: Analysis) -> List[str]:
    by_level = ", ".join("level %s: %s" % (level, exact_amount(amount))
                         for level, amount in totals.earned_by_level.items()) or "-"
    spent = ", ".join("%s: %s" % (label, exact_amount(amount))
                      for label, amount in sorted(totals.spent_by_label.items())) or "-"
    return [
        "### %s" % totals.counter, "",
        _balance_line(totals, analysis),
        "- Earned: %s; spent: %s%s%s" % (
            exact_amount(totals.earned), exact_amount(totals.spent),
            "; taken by resets: %s" % exact_amount(totals.reset) if totals.reset else "",
            "; changed between recording files: %s" % exact_amount(totals.between_recordings)
            if totals.between_recordings else ""),
        "- Check: %s" % _balance_check(totals)] + [
        "- Not certain: %s" % remark for remark in totals.remarks or []] + [
        "- Earned per level: %s" % by_level] + _source_lines(totals) + [
        "- Spent on: %s" % spent,
        "- Typical spend per failed attempt: %s" % exact_amount(totals.spend_per_fail),
        "- Typical price of a continue: %s" % exact_amount(totals.typical_continue_price),
        "- Per minute of play: earned %s, spent %s" % (
            exact_amount(totals.earned_per_play_minute), exact_amount(totals.spent_per_play_minute)),
        "",
    ]


def _economy_section(analysis: Analysis) -> List[str]:
    lines = ["## Economy", ""]
    if not analysis.summary.economy:
        return lines + ["No currency is listed in the answers.", ""]
    for totals in analysis.summary.economy:
        lines += _currency_lines(totals, analysis)
    lines += ["| Time | Counter | Change | Balance | Screen | Level | Label | Confidence |",
              "|---|---|---:|---:|---|---:|---|---|"]
    for event in analysis.events:
        lines.append("| %s %s | %s | %s | %s | %s | %s | %s | %s |" % (
            event.frame.video, timecode(event.frame.ms), event.counter,
            exact_amount(event.delta, sign=True), exact_amount(event.after), event.screen,
            level_text(event.level, event.game) if event.level is not None else "",
            event.label, event.confidence))
    return lines


def _cycles_section(cycles: Sequence[Cycle]) -> List[str]:
    """The stretches between the resets of a currency, for games without levels."""
    names = sorted({name for cycle in cycles for name in cycle.earned})
    lines = ["## Cycles", "",
             "From one reset of a currency to the next. Seconds are recorded time. \"Cut\" names "
             "the ends that are not in the recording. A reset between two recording files is "
             "only seen when the balance is lower afterwards.", "",
             "| Currency | # | Start | End | Length (s) | Play (s) | Ads (s) | Ads watched | "
             "Balance | %sEnded by | Cut |" % "".join("Earned: %s | " % name for name in names),
             "|---|---:|---|---|---:|---:|---:|---:|---|" + "---:|" * len(names) + "---|---|"]
    for cycle in cycles:
        lines.append("| %s | %d | %s %s | %s %s | %.1f | %.1f | %.1f | %d | %s -> %s | %s%s | %s |"
                     % (cycle.counter, cycle.number, cycle.start.video, timecode(cycle.start.ms),
                        cycle.end.video, timecode(cycle.end.ms), cycle.recorded_seconds,
                        cycle.play_seconds, cycle.ad_seconds, cycle.ads_watched,
                        exact_amount(cycle.start_balance), exact_amount(cycle.end_balance),
                        "".join("%s | " % exact_amount(cycle.earned.get(name)) for name in names),
                        cycle.ended_by, cycle.cut_by_recording))
    return lines


def markdown(analysis: Analysis, coverage_report: Sequence[str]) -> str:
    """The whole report.md."""
    summary = analysis.summary
    title = "# GameDecon report" + (": %s" % analysis.game if analysis.game else "")
    lines = [title, "",
             "Videos: %s · session %.1f s · frames analysed: %d · level attempts: %d" % (
                 ", ".join(summary.videos), summary.session_seconds, summary.frames,
                 summary.attempts),
             "Results: %d won, %d failed, %d without a result" % (
                 summary.wins, summary.fails, summary.unknown + summary.open)]
    if summary.win_rate is not None:
        lines.append("Win rate over decided attempts: %.0f%%" % (summary.win_rate * 100))
    lines += ["Analysis id: %s (GameDecon %s)" % (summary.analysis_id, summary.gamedecon), ""]
    lines += _time_section(analysis) + [""] + _levels_section(analysis) + [""]
    if summary.cycles is not None:
        lines += _cycles_section(summary.cycles) + [""]
    lines += _attempts_section(analysis) + [""] + _economy_section(analysis) + [""]
    lines += ["## Coverage", "", "```"] + list(coverage_report) + ["```", ""]
    return "\n".join(lines)


# --- clips.html ---------------------------------------------------------------------------

def clips_page(analysis: Analysis) -> str:
    """A plain page that links every attempt's clip. Excel for Mac can refuse to open files it
    was not given access to, and Numbers drops file links; a browser always works."""
    rows = []
    for attempt in analysis.timeline.attempts:
        link = '<a href="%s">%s</a>' % (html.escape(attempt.clip), html.escape(attempt.clip)) \
            if attempt.clip else "no clip"
        rows.append("<tr><td>%d</td><td>%s</td><td>%d</td><td>%s</td><td>%s %s</td><td>%s</td></tr>"
                    % (attempt.index, html.escape(attempt.name()),
                       attempt.try_number, html.escape(attempt.result),
                       attempt.start.video, timecode(attempt.start.ms), link))
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\"><title>GameDecon clips</title>"
            "<style>body{font-family:-apple-system,sans-serif;margin:2em}td,th{padding:4px 12px;"
            "text-align:left}</style></head><body>\n<h1>Clips of every attempt</h1>\n<table>\n"
            "<tr><th>#</th><th>Level</th><th>Try</th><th>Result</th><th>Start</th><th>Clip</th>"
            "</tr>\n" + "\n".join(rows) + "\n</table>\n</body></html>\n")


# --- everything ---------------------------------------------------------------------------

def write_reports(analysis: Analysis, out_dir: str, has_timer: bool, has_board: bool,
                  coverage_report: Sequence[str]) -> None:
    """Write the CSVs, summary.json, report.md and clips.html."""
    os.makedirs(out_dir, exist_ok=True)
    tables: Dict[str, Table] = {
        "frames.csv": frames_table(analysis), "screens.csv": screens_table(analysis),
        "attempts.csv": attempts_table(analysis, has_timer, has_board),
        "counters.csv": counters_table(analysis), "economy.csv": economy_table(analysis),
        "levels.csv": levels_table(analysis), "coverage.csv": coverage_table(analysis),
    }
    for name, table in tables.items():
        write_csv(os.path.join(out_dir, name), table)
    write_atomically(os.path.join(out_dir, "summary.json"), lambda handle: json.dump(
        _summary_values(analysis.summary), handle, indent=2, ensure_ascii=False))
    write_atomically(os.path.join(out_dir, "report.md"),
                     lambda handle: handle.write(markdown(analysis, coverage_report)))
    write_atomically(os.path.join(out_dir, "clips.html"),
                     lambda handle: handle.write(clips_page(analysis)))
