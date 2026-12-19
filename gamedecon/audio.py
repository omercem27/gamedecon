"""Sound as a second witness: win and fail jingles confirm result screens.

The audio tool writes the loudness of a recording per window. A window is a spike when it
is clearly louder than the recording's usual level (`spike_ratio` times the median) and
loud in absolute terms (`min_rms`, so a digitally silent track with faint noise does not
produce spikes everywhere). A win or fail screen with a spike close to its first frame is
confirmed. Sound never changes a result: an unconfirmed result is only listed in the
coverage report, because many players record with the sound off.
"""
import csv
import statistics
from typing import Dict, List, Sequence, Tuple

from .data import timecode
from .model import Attempt, CoverageItem
from .rules import AudioRule


def read_loudness(path: str) -> List[Tuple[float, float]]:
    """(seconds, rms) per window from a CSV written by the audio tool."""
    windows = []
    with open(path, encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            windows.append((float(row["seconds"]), float(row["rms"])))
    return windows


def spike_times_ms(windows: Sequence[Tuple[float, float]], rule: AudioRule) -> List[int]:
    """The start of every loud stretch, in ms of the video."""
    if not windows:
        return []
    median = statistics.median(rms for _, rms in windows)
    limit = max(rule.min_rms, rule.spike_ratio * median)
    starts: List[int] = []
    loud_before = False
    for seconds, rms in windows:
        loud = rms >= limit
        if loud and not loud_before:
            starts.append(int(round(seconds * 1000)))
        loud_before = loud
    return starts


def confirm_results(attempts: Sequence[Attempt], loudness_paths: Dict[str, str],
                    rule: AudioRule) -> List[CoverageItem]:
    """Set `audio_confirmed` on every attempt with a result; list the unconfirmed ones."""
    spikes = {video: spike_times_ms(read_loudness(path), rule)
              for video, path in loudness_paths.items()}
    items = []
    for attempt in attempts:
        frame = attempt.result_frame
        if frame is None or frame.video not in spikes:
            continue
        near = [ms for ms in spikes[frame.video] if abs(ms - frame.ms) <= rule.confirm_within_ms]
        attempt.audio_confirmed = bool(near)
        if not near:
            items.append(CoverageItem(
                kind="audio_unconfirmed", severity="info",
                detail="No sound spike within %.1f s of the %s screen at %s (sound off, or a "
                       "quiet result)." % (rule.confirm_within_ms / 1000.0, attempt.result,
                                          timecode(frame.ms)),
                frame=frame, attempt_index=attempt.index, level=attempt.level))
    return items
