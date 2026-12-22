"""Proving a speed-up: the same recording read completely and read faster must give the same
results.

The reference reads every stored frame at full size with accurate recognition and nothing
skipped (the brief's baseline). The candidate uses the settings being proven, the default
included. Both are ordinary runs in their own folders, so both are resumable. They are then
compared on what the owner's analysis uses: screens, attempts, results, counter events,
level rows and overview rows must be equal; times may differ by one sampling step of the
coarser run; the candidate's coverage must not be worse. verify.md also lists what the
recording exercised, because a setting is only proven for what actually happened in it.
"""
import json
import os
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Callable, Dict, List, Sequence, Tuple

from .data import timecode
from .model import Analysis
from .pipeline import RunOptions, run
from .rules import load_rules
from .tools import ScanSettings

# Coverage numbers the candidate must not make worse.
COVERAGE_KEYS = ("attempts_without_result", "results_without_play", "frames_failed",
                 "gaps_over_threshold")
# Metric sources that are durations and may differ by one sampling step.
TIMED_SOURCES = ("play_seconds", "total_seconds")


@dataclass
class RunFacts:
    """How a run went: its analysis, its sampling step and how fast it read."""
    label: str
    settings: ScanSettings
    analysis: Analysis
    seconds: float
    frames: int

    @property
    def step_ms(self) -> int:
        steps = [video.step_ms or int(round(1000.0 / max(video.native_fps, 1.0)))
                 for video in self.analysis.videos]
        return max(steps) if steps else 0

    @property
    def frames_per_second(self) -> float:
        return self.frames / self.seconds if self.seconds > 0 else 0.0


@dataclass
class VerifyResult:
    verdict: str
    differences: List[str] = field(default_factory=list)
    report: str = ""


def _scan_seconds(out_dir: str) -> float:
    """Wall-clock time the text reading took (all processes together), from run.json."""
    path = os.path.join(out_dir, "run.json")
    if not os.path.exists(path):
        return 0.0
    with open(path, encoding="utf-8") as handle:
        return float(json.load(handle).get("scan_seconds", 0.0))


def run_once(label: str, videos: Sequence[str], rules_path: str, out_dir: str,
             settings: ScanSettings, regions: bool, jobs: int, say: Callable[[str], None]
             ) -> RunFacts:
    say("== %s run (%s) ==" % (label, describe(settings, regions)))
    analysis = run(RunOptions(videos=list(videos), rules_path=rules_path, out_dir=out_dir,
                              settings=settings, jobs=jobs, regions=regions),
                   say=lambda line: say("  " + line))
    elapsed = _scan_seconds(out_dir)
    return RunFacts(label, settings, analysis, elapsed, len(analysis.frames))


def describe(settings: ScanSettings, regions: bool) -> str:
    parts = ["every frame" if settings.fps == 0 else "%g fps" % settings.fps]
    parts.append("full width" if not settings.width else "width %d" % settings.width)
    parts.append("fast OCR" if settings.fast else "accurate OCR")
    if regions:
        parts.append("regions")
    if settings.skip_unchanged:
        parts.append("skip unchanged")
    if settings.changes:
        parts.append("changes %g" % settings.changes)
    return ", ".join(parts)


# --- Comparison ---------------------------------------------------------------------------

def _close(first: int, second: int, tolerance: int) -> bool:
    return abs(first - second) <= tolerance


def compare(reference: Analysis, candidate: Analysis, tolerance_ms: int) -> List[str]:
    """Every difference that matters, in plain words (empty when the runs agree)."""
    differences: List[str] = []
    ref_runs = [(run.screen, run.level) for run in reference.timeline.runs]
    can_runs = [(run.screen, run.level) for run in candidate.timeline.runs]
    if ref_runs != can_runs:
        differences.append("Screens differ: the reference has %d screen runs, the candidate %d "
                           "(first difference at run %d)." % (
                               len(ref_runs), len(can_runs), _first_difference(ref_runs, can_runs)))
    differences += _compare_attempts(reference, candidate, tolerance_ms)
    differences += _compare_events(reference, candidate)
    differences += _compare_levels(reference, candidate, tolerance_ms)
    for name, ref_rows, can_rows in (("blocker", reference.blockers, candidate.blockers),
                                     ("booster", reference.boosters, candidate.boosters)):
        if [(row.name, row.first_level_cell(), row.kind) for row in ref_rows] != \
                [(row.name, row.first_level_cell(), row.kind) for row in can_rows]:
            differences.append("The %s overview differs." % name)
    for key in COVERAGE_KEYS:
        if candidate.coverage.stats[key] > reference.coverage.stats[key]:
            differences.append("Coverage is worse: %s is %g instead of %g." % (
                key, candidate.coverage.stats[key], reference.coverage.stats[key]))
    differences += _compare_time_split(reference, candidate, tolerance_ms)
    return differences


def _first_difference(first: Sequence[object], second: Sequence[object]) -> int:
    for number, (a, b) in enumerate(zip(first, second), 1):
        if a != b:
            return number
    return min(len(first), len(second)) + 1


def _compare_attempts(reference: Analysis, candidate: Analysis, tolerance: int) -> List[str]:
    def facts(analysis: Analysis) -> List[Tuple[object, ...]]:
        return [(attempt.level, attempt.try_number, attempt.result, attempt.end_reason,
                 attempt.continues) for attempt in analysis.timeline.attempts]
    ref, can = facts(reference), facts(candidate)
    if ref != can:
        return ["Attempts differ: reference %s; candidate %s." % (ref, can)]
    differences = []
    for first, second in zip(reference.timeline.attempts, candidate.timeline.attempts):
        pairs = [("start", first.start.session_ms, second.start.session_ms),
                 ("end", first.end.session_ms, second.end.session_ms)]
        if first.result_frame and second.result_frame:
            pairs.append(("result", first.result_frame.session_ms,
                          second.result_frame.session_ms))
        for name, a, b in pairs:
            if not _close(a, b, tolerance):
                differences.append("Attempt %d: the %s is at %s in the reference and %s in the "
                                   "candidate." % (first.index, name, timecode(a), timecode(b)))
    return differences


def _compare_events(reference: Analysis, candidate: Analysis) -> List[str]:
    def facts(analysis: Analysis) -> List[Tuple[object, ...]]:
        return [(event.counter, event.delta, event.after, event.label, event.level,
                 event.attempt_index) for event in analysis.events]
    ref, can = facts(reference), facts(candidate)
    if ref == can:
        return []
    return ["Counter events differ: %d in the reference, %d in the candidate (first difference "
            "at event %d)." % (len(ref), len(can), _first_difference(ref, can))]


def _compare_levels(reference: Analysis, candidate: Analysis, tolerance: int) -> List[str]:
    if len(reference.levels) != len(candidate.levels):
        return ["The level sheet has %d rows in the reference and %d in the candidate." % (
            len(reference.levels), len(candidate.levels))]
    differences = []
    sources = {column.header: column.source for column in reference.metric_columns}
    for first, second in zip(reference.levels, candidate.levels):
        if (first.level, first.difficulty, first.boosters, first.blockers) != \
                (second.level, second.difficulty, second.boosters, second.blockers):
            differences.append("Level %s: difficulty, boosters or blockers differ." % first.level)
        for header, value in first.metrics.items():
            other = second.metrics.get(header)
            if sources.get(header) in TIMED_SOURCES and isinstance(value, (int, float)) \
                    and isinstance(other, (int, float)):
                if abs(value - other) * 1000 <= tolerance:
                    continue
            if value != other:
                differences.append("Level %s: %s is %s in the reference and %s in the "
                                   "candidate." % (first.level, header, value, other))
    return differences


def _compare_time_split(reference: Analysis, candidate: Analysis, tolerance: int) -> List[str]:
    runs = Counter(run.role for run in reference.timeline.runs)
    ref_split = dict(reference.summary.time_split.__dict__)
    can_split = dict(candidate.summary.time_split.__dict__)
    differences = []
    allowed_s = tolerance * (max(runs.values()) + 1 if runs else 1) / 1000.0
    for part, seconds in ref_split.items():
        if abs(seconds - can_split[part]) > allowed_s:
            differences.append("Time on %s: %.1f s in the reference, %.1f s in the candidate."
                               % (part, seconds, can_split[part]))
    return differences


# --- What the recording exercised ---------------------------------------------------------

def exercised(analysis: Analysis, rules_path: str) -> List[str]:
    """What happened in the recording, and which parts of the rules never occurred."""
    rules = load_rules(rules_path)
    screens = Counter(run.screen for run in analysis.timeline.runs)
    results = Counter(attempt.result for attempt in analysis.timeline.attempts)
    labels = Counter(event.label for event in analysis.events)
    lines = ["- Screen runs: %s" % ", ".join("%s %d" % item for item in sorted(screens.items())),
             "- Results: %s" % ", ".join("%s %d" % item for item in sorted(results.items())),
             "- Counter events: %s" % (", ".join("%s %d" % item for item in sorted(labels.items()))
                                       or "none")]
    unproven = [rule.name for rule in rules.screens if rule.name not in screens]
    used = {use.name for attempt in analysis.timeline.attempts for use in attempt.boosters_used}
    unproven += ["booster %s used" % booster.name for booster in rules.boosters
                 if booster.name not in used]
    for name, series in analysis.readings.items():
        values = {reading.value for reading in series if reading.value is not None}
        if len(values) < 2:
            unproven.append("a change of %s" % name)
    if unproven:
        lines.append("- Not proven by this recording (never happened in it): %s"
                     % ", ".join(sorted(set(unproven))))
    return lines


# --- The command --------------------------------------------------------------------------

def verify(videos: Sequence[str], rules_path: str, out_dir: str, settings: ScanSettings,
           regions: bool = False, jobs: int = 4, reference_fps: float = 0.0,
           say: Callable[[str], None] = print) -> VerifyResult:
    """Run the reference and the candidate, compare them and write DIR/verify.md."""
    os.makedirs(out_dir, exist_ok=True)
    reference_settings = ScanSettings(fps=reference_fps, lang=settings.lang)
    reference = run_once("Reference", videos, rules_path, os.path.join(out_dir, "reference"),
                         reference_settings, False, jobs, say)
    candidate = run_once("Candidate", videos, rules_path, os.path.join(out_dir, "candidate"),
                         replace(settings), regions, jobs, say)
    tolerance = max(reference.step_ms, candidate.step_ms)
    differences = compare(reference.analysis, candidate.analysis, tolerance)
    partial = "" if reference_fps == 0 else " (partial: reference at %g fps)" % reference_fps
    verdict = ("IDENTICAL" + partial) if not differences else "DIFFERENT"
    lines = ["# GameDecon verify", "",
             "Verdict: **%s**" % verdict, "",
             "| Run | Settings | Frames | Reading time (s, wall clock) | Frames per second |",
             "|---|---|---:|---:|---:|"]
    for facts, use_regions in ((reference, False), (candidate, regions)):
        timing = "%.1f | %.1f" % (facts.seconds, facts.frames_per_second) if facts.seconds \
            else "read in an earlier run | -"
        lines.append("| %s | %s | %d | %s |" % (facts.label, describe(facts.settings, use_regions),
                                                 facts.frames, timing))
    lines += ["", "Times may differ by %d ms (one sampling step of the coarser run)." % tolerance,
              "", "## What the recording exercised", ""]
    lines += exercised(reference.analysis, rules_path)
    lines += ["", "## Differences", ""]
    lines += ["- " + difference for difference in differences] or ["None."]
    report = os.path.join(out_dir, "verify.md")
    with open(report + ".tmp", "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    os.replace(report + ".tmp", report)
    say("")
    say("Verify: %s (%s)" % (verdict, report))
    for difference in differences:
        say("  - " + difference)
    return VerifyResult(verdict=verdict, differences=differences, report=report)
