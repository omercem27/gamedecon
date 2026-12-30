"""The headline numbers of one analysis, built once and only formatted by the writers."""
from collections import Counter, OrderedDict
from typing import Dict, List, Optional, Sequence, Tuple

from . import __version__
from .model import (Coverage, CurrencyTotals, Cycle, ScanData, ScreenRun, Summary, TimeSplit,
                    Timeline, level_text)

# Which screen roles count as which part of the session's time.
TIME_SPLIT_ROLES = {"play": "play", "menu": "menus", "shop": "shop", "ad": "ads",
                    "win": "results", "fail": "results", "result": "results",
                    "overlay": "overlays",
                    "continue": "overlays", "other": "other"}


def time_split(timeline: Timeline, unmatched_screen: str = "") -> TimeSplit:
    """Seconds of the session by role: playing, menus, shop, ads, results, overlays, other;
    and, inside other, the time that matched no screen rule at all."""
    seconds: Dict[str, float] = Counter()
    unrecognised = 0.0
    for run in timeline.runs:
        seconds[TIME_SPLIT_ROLES.get(run.role, "other")] += run.duration_ms / 1000.0
        if run.screen == unmatched_screen:
            unrecognised += run.duration_ms / 1000.0
    split = TimeSplit(**{field: round(seconds[field], 1) for field in
                         ("play", "menus", "shop", "ads", "results", "overlays", "other")})
    split.unrecognised = round(unrecognised, 1)
    return split


# Ad screens this close together, with only unrecognised screens between, are one ad view
# (a video, its end card and the store page of one ad).
AD_VIEW_GAP_MS = 3000


def ad_views(timeline: Timeline, unmatched_screen: str = "") -> int:
    """How many ads were watched: consecutive ad runs are one view, also across up to
    AD_VIEW_GAP_MS of unrecognised screens; any other screen ends the view."""
    return len(ad_view_starts(timeline, unmatched_screen))


def ad_view_starts(timeline: Timeline, unmatched_screen: str = "") -> List[ScreenRun]:
    """The first run of every ad that `ad_views` counts. A run that may be a misread inside
    unrecognised screens (`restored`) counts as one of them."""
    views = []
    open_view = False
    gap_ms = 0
    for run in timeline.runs:
        if run.role == "ad" and not run.restored:
            if not open_view or gap_ms > AD_VIEW_GAP_MS:
                views.append(run)
            open_view, gap_ms = True, 0
        elif open_view and (run.screen == unmatched_screen or run.restored):
            gap_ms += run.duration_ms
        else:
            open_view = False
    return views


# An ad that follows another one within this time may be the same ad: the player looked at
# another screen (or locked the phone) and came back.
AD_RETURN_MS = 15000
AD_RETURN_ROLES = ("menu", "other")


def returned_ads(timeline: Timeline, unmatched_screen: str = ""
                 ) -> List[Tuple[ScreenRun, ScreenRun, int]]:
    """Ads counted as new that may be the one before, continued: (last run of the ad before,
    first run of the new one, milliseconds between). Only menus and other screens may lie
    between: after play, a popup (a reward) or the shop the ad before was over."""
    starts = {id(run) for run in ad_view_starts(timeline, unmatched_screen)}
    found = []
    last: Optional[ScreenRun] = None
    between: List[ScreenRun] = []
    for run in timeline.runs:
        if run.role != "ad" or run.restored:
            between.append(run)
            continue
        gap_ms = sum(other.duration_ms for other in between)
        if (last is not None and id(run) in starts and last.end.video == run.start.video
                and gap_ms <= AD_RETURN_MS
                and all(other.role in AD_RETURN_ROLES or other.restored for other in between)):
            found.append((last, run, gap_ms))
        last, between = run, []
    return found


def level_summary(timeline: Timeline) -> Dict[str, Dict[str, float]]:
    """Per level: attempts, wins, fails, play seconds and the average attempt (0.1.0 shape)."""
    levels: "OrderedDict[str, Dict[str, float]]" = OrderedDict()
    for attempt in timeline.attempts:
        key = level_text(attempt.level, attempt.game) if attempt.level is not None else "unknown"
        entry = levels.setdefault(key, {"attempts": 0, "wins": 0, "fails": 0, "play_s": 0.0})
        entry["attempts"] += 1
        entry["wins"] += attempt.result == "win"
        entry["fails"] += attempt.result == "fail"
        entry["play_s"] += attempt.play_ms / 1000.0
    for entry in levels.values():
        entry["play_s"] = round(entry["play_s"], 1)
        entry["avg_attempt_s"] = round(entry["play_s"] / entry["attempts"], 1)
    return levels


def build_summary(analysis_id: str, scan: ScanData, timeline: Timeline,
                  economy: Sequence[CurrencyTotals], coverage: Coverage,
                  unmatched_screen: str = "", cycles: Optional[List[Cycle]] = None) -> Summary:
    """Session totals, the time split, results, per-level numbers, economy and coverage."""
    screen_ms: Dict[str, int] = Counter()
    for run in timeline.runs:
        screen_ms[run.screen] += run.duration_ms
    total = sum(screen_ms.values()) or 1
    ordered = screen_ms.most_common()
    results = Counter(attempt.result for attempt in timeline.attempts)
    decided = results["win"] + results["fail"]
    return Summary(gamedecon=__version__, 
        analysis_id=analysis_id, frames=len(scan.frames),
        videos=[video.name for video in scan.videos],
        session_seconds=round(sum(video.duration_ms for video in scan.videos) / 1000.0, 1),
        screen_seconds=OrderedDict((screen, round(ms / 1000.0, 1)) for screen, ms in ordered),
        screen_share=OrderedDict((screen, round(ms / float(total), 3)) for screen, ms in ordered),
        ad_views=ad_views(timeline, unmatched_screen),
        time_split=time_split(timeline, unmatched_screen), attempts=len(timeline.attempts),
        wins=results["win"], fails=results["fail"], unknown=results["unknown"],
        open=results["open"],
        win_rate=round(results["win"] / float(decided), 3) if decided else None,
        levels=level_summary(timeline), economy=list(economy), coverage=dict(coverage.stats),
        cycles=cycles)
