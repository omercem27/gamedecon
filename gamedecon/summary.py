"""The headline numbers of one analysis, built once and only formatted by the writers."""
from collections import Counter, OrderedDict
from typing import Dict, List, Optional, Sequence

from . import __version__
from .model import (UNEXPLAINED, Coverage, CurrencyTotals, Cycle, ScanData, Summary, TimeSplit,
                    Timeline, level_text)

# Which screen role counts as which part of the session's time.
TIME_SPLIT_ROLES = {"play": "play", "menu": "menus", "shop": "shop", "ad": "ads",
                    "result": "results", "overlay": "overlays", "other": "other"}


def time_split(timeline: Timeline) -> TimeSplit:
    """Seconds of the session by role: playing, menus, shop, ads, results, overlays, other;
    and, inside other, the time that no answer explains."""
    seconds: Dict[str, float] = Counter()
    unrecognised = 0.0
    for run in timeline.runs:
        seconds[TIME_SPLIT_ROLES[run.role]] += run.duration_ms / 1000.0
        if run.screen == UNEXPLAINED:
            unrecognised += run.duration_ms / 1000.0
    return TimeSplit(unrecognised=round(unrecognised, 1),
                     **{part: round(seconds[part], 1) for part in TIME_SPLIT_ROLES.values()})


def level_summary(timeline: Timeline) -> Dict[str, Dict[str, float]]:
    """Per level: attempts, wins, fails, play seconds and the average attempt."""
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
                  cycles: Optional[List[Cycle]], ad_kinds: Sequence[str]) -> Summary:
    """Session totals, the time split, results, per-level numbers, economy and coverage.
    `ad_kinds`: the kind of every ad that counts."""
    screen_ms: Dict[str, int] = Counter()
    for run in timeline.runs:
        screen_ms[run.screen] += run.duration_ms
    total = sum(screen_ms.values()) or 1
    ordered = screen_ms.most_common()
    results = Counter(attempt.result for attempt in timeline.attempts)
    decided = results["win"] + results["fail"]
    return Summary(
        gamedecon=__version__, analysis_id=analysis_id, frames=len(scan.frames),
        videos=[video.name for video in scan.videos],
        session_seconds=round(sum(video.duration_ms for video in scan.videos) / 1000.0, 1),
        screen_seconds=OrderedDict((screen, round(ms / 1000.0, 1)) for screen, ms in ordered),
        screen_share=OrderedDict((screen, round(ms / float(total), 3)) for screen, ms in ordered),
        time_split=time_split(timeline), attempts=len(timeline.attempts),
        wins=results["win"], fails=results["fail"], unknown=results["unknown"],
        open=results["open"],
        win_rate=round(results["win"] / float(decided), 3) if decided else None,
        levels=level_summary(timeline), economy=list(economy), coverage=dict(coverage.stats),
        cycles=cycles, ad_views=len(ad_kinds),
        ads_by_kind=dict(Counter(ad_kinds)) if set(ad_kinds) - {"unknown"} else None)
