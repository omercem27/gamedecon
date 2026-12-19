"""The headline numbers of one analysis, built once and only formatted by the writers."""
from collections import Counter, OrderedDict
from typing import Dict, List, Sequence

from . import __version__
from .model import Coverage, CurrencyTotals, ScanData, Summary, TimeSplit, Timeline

# Which screen roles count as which part of the session's time.
TIME_SPLIT_ROLES = {"play": "play", "menu": "menus", "shop": "shop", "ad": "ads",
                    "win": "results", "fail": "results", "overlay": "overlays",
                    "continue": "overlays", "other": "other"}


def time_split(timeline: Timeline) -> TimeSplit:
    """Seconds of the session by role: playing, menus, shop, ads, results, overlays, other."""
    seconds: Dict[str, float] = Counter()
    for run in timeline.runs:
        seconds[TIME_SPLIT_ROLES.get(run.role, "other")] += run.duration_ms / 1000.0
    return TimeSplit(**{field: round(seconds[field], 1) for field in
                        ("play", "menus", "shop", "ads", "results", "overlays", "other")})


def level_summary(timeline: Timeline) -> Dict[str, Dict[str, float]]:
    """Per level: attempts, wins, fails, play seconds and the average attempt (0.1.0 shape)."""
    levels: "OrderedDict[str, Dict[str, float]]" = OrderedDict()
    for attempt in timeline.attempts:
        key = str(attempt.level) if attempt.level is not None else "unknown"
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
                  economy: Sequence[CurrencyTotals], coverage: Coverage) -> Summary:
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
        time_split=time_split(timeline), attempts=len(timeline.attempts),
        wins=results["win"], fails=results["fail"], unknown=results["unknown"],
        open=results["open"],
        win_rate=round(results["win"] / float(decided), 3) if decided else None,
        levels=level_summary(timeline), economy=list(economy), coverage=dict(coverage.stats))
