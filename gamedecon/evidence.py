"""What `gamedecon build` makes from the recordings, and the writing of every result: frames,
icons, contact sheets, clips, CSV files, summary.json, report.md and the workbook.

Nothing is dropped silently: what cannot be made (a missing optional package, a video that moved,
a clip that failed) becomes a coverage item, and the coverage report is the last thing printed.
"""
import os
import shutil
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import __version__
from .coverage import coverage_lines
from .data import timecode
from .media import ClipRequest, clips, grab
from .model import Analysis, Attempt, Box, Coverage, CoverageItem, FrameRef, ScanData
from .reading import EVIDENCE_LEDGER, OUTPUT_FILES, Say, read_json, update_manifest, write_json
from .report import write_reports
from .sheets import sheet_frames, write_contact_sheets
from .stretch import replaced_recordings

CLIP_LEAD_MS = 1000               # a clip starts this long before the first play frame
CLIP_TAIL_MS = 2000               # and ends this long after the result screen
CLIP_SPACE_MARGIN = 2 * 1024 ** 3  # clips are skipped unless this much disk stays free
TERMINAL_COVERAGE_ITEMS = 25      # the terminal shows this many items; the files show all

Segment = Tuple[str, int, int]    # video path, start ms, end ms


class Evidence:
    """Remembers what every evidence file was made from, so a file made for an older
    analysis (an attempt that now ends elsewhere, a changed board box) is made again instead
    of being kept because its name still exists."""

    def __init__(self, out_dir: str) -> None:
        self.out_dir = out_dir
        self.path = os.path.join(out_dir, EVIDENCE_LEDGER)
        self.old = read_json(self.path)
        self.new: Dict[str, str] = {}

    def want(self, relative: str, made_from: str) -> bool:
        """Register a file; return True when it has to be made (missing or outdated)."""
        full = os.path.join(self.out_dir, relative)
        if os.path.exists(full) and self.old.get(relative) not in (None, made_from):
            os.remove(full)
        self.new[relative] = made_from
        return not os.path.exists(full)

    def finish(self) -> None:
        """Delete evidence the current analysis no longer refers to, and save the ledger."""
        for relative in self.old:
            if relative not in self.new:
                full = os.path.join(self.out_dir, relative)
                if os.path.exists(full):
                    os.remove(full)
        write_json(self.path, self.new)


class EvidenceMaker:
    """Frames, icons and clips of one analysis, and the coverage items its steps leave."""

    def __init__(self, out_dir: str, scan: ScanData, say: Say) -> None:
        self.out_dir = out_dir
        self.scan = scan
        self.say = say
        self.items: List[CoverageItem] = []
        self.evidence = Evidence(out_dir)
        replaced = [video.name for video in replaced_recordings(out_dir, scan.videos)]
        self.video_paths = {video.name: video.path for video in scan.videos
                            if video.path and os.path.exists(video.path)
                            and video.name not in replaced}
        if replaced:
            detail = ("Another file lies where the recording(s) %s were read from (the size changed), "
                      "so no frames, boards or clips were made from them." % ", ".join(replaced))
            self.items.append(CoverageItem(kind="evidence_unavailable", severity="warning",
                                           detail=detail))
            say(detail)
        missing = [video.name for video in scan.videos
                   if video.name not in self.video_paths and video.name not in replaced]
        if missing:
            self.items.append(CoverageItem(
                kind="evidence_unavailable", severity="warning",
                detail="The recording(s) %s are no longer at the path they were read from, so "
                       "no frames, boards or clips could be made from them." % ", ".join(missing)))

    def missing(self, package_hint: str, what: str) -> None:
        detail = "%s were not made. Install the missing package with: %s" % (what, package_hint)
        self.items.append(CoverageItem(kind="missing_dependency", severity="warning",
                                       detail=detail))
        self.say(detail)

    # Frames from the video.

    def grab_frames(self, refs: Sequence[FrameRef], folder: str, fmt: str = "jpg",
                    box: Optional[Box] = None, suffix: str = "") -> Dict[str, str]:
        """Export frames (optionally cropped); returns "<video>/<frame file>" -> path."""
        by_video: Dict[str, List[FrameRef]] = {}
        for ref in refs:
            by_video.setdefault(ref.video, []).append(ref)
        paths: Dict[str, str] = {}
        for video, wanted in by_video.items():
            if video not in self.video_paths:
                continue
            todo = []
            for ref in wanted:
                relative = os.path.join(folder, "%s_%08d%s.%s" % (video, ref.ms, suffix, fmt))
                if self.evidence.want(relative, "%s@%d box=%s" % (video, ref.ms, box)):
                    todo.append(ref.ms)
            result = grab(self.video_paths[video], video, todo, os.path.join(self.out_dir, folder),
                          box=box, fmt=fmt, suffix=suffix)
            for ms in result.missing:
                self.items.append(CoverageItem(kind="evidence_unavailable", severity="warning",
                                               detail="The frame at %s of %s could not be "
                                                      "exported." % (timecode(ms), video)))
            for ref in wanted:
                relative = os.path.join(folder, "%s_%08d%s.%s" % (video, ref.ms, suffix, fmt))
                if os.path.exists(os.path.join(self.out_dir, relative)):
                    paths[video + "/" + ref.file] = os.path.join(self.out_dir, relative)
        return paths

    def cut_icon(self, name: str, ref: FrameRef, box: Box) -> str:
        """Cut icons/<name>.png out of a frame. Returns its path in the output folder, or ""."""
        paths = self.grab_frames([ref], "icons", fmt="png", box=box, suffix="_" + name)
        source = paths.get(ref.video + "/" + ref.file)
        if source is None:
            return ""
        relative = os.path.join("icons", name + ".png")
        self.evidence.want(relative, "icon from %s" % ref.file)
        shutil.copyfile(source, os.path.join(self.out_dir, relative))
        return relative

    def export_frames(self, analysis: Analysis) -> Dict[str, str]:
        """The frames named by output rows, and those of the contact sheets."""
        refs: List[FrameRef] = []
        for attempt in analysis.timeline.attempts:
            refs += [ref for ref in (attempt.start, attempt.end, attempt.result_frame) if ref]
            refs += [frame.ref() for frame in sheet_frames(attempt, analysis.frames)]
        refs += [event.frame for event in analysis.events]
        refs += [item.frame for item in analysis.coverage.items if item.frame is not None]
        return self.grab_frames(refs, "frames")

    # Clips.

    def plan_clips(self, attempts: Sequence[Attempt], mode: str, max_ms: int
                   ) -> List[Tuple[Attempt, ClipRequest]]:
        """One clip per attempt, from a second before play to two seconds after the result.

        "short" keeps a long attempt's first and last `max_ms / 2`; "full" keeps all of it;
        "none" cuts no clips. Clips are skipped, with a coverage item, when they would leave less
        than `CLIP_SPACE_MARGIN` of free disk."""
        if mode == "none":
            return []
        requests = []
        for attempt in attempts:
            segments = self.clip_segments(attempt)
            if mode == "short":
                segments = shorten_segments(segments, max_ms)
            if not segments:
                continue
            name = "attempt_%03d_level_%03d_try_%d.mp4" % (attempt.index, attempt.level,
                                                          attempt.try_number) \
                if isinstance(attempt.level, int) else "attempt_%03d.mp4" % attempt.index
            relative = "clips/" + name
            self.evidence.want(relative, repr(segments))
            requests.append((attempt, ClipRequest(os.path.join(self.out_dir, relative), segments)))
            attempt.clip = relative
        needed = sum(self.clip_bytes(request) for _, request in requests
                     if not os.path.exists(request.output))
        free = shutil.disk_usage(self.out_dir).free
        if requests and needed + CLIP_SPACE_MARGIN > free:
            for attempt, _ in requests:
                attempt.clip = ""
            self.items.append(CoverageItem(
                kind="clips_skipped", severity="warning",
                detail="The clips were not cut: they need about %.1f GB and %.1f GB of disk is "
                       "free. Free some space, or use --clips short --clip-seconds 30, or "
                       "--clips none." % (needed / 1024.0 ** 3, free / 1024.0 ** 3)))
            return []
        return requests

    def clip_bytes(self, request: ClipRequest) -> int:
        """About how large a clip will be: the bytes per second of its recordings."""
        total = 0.0
        durations = {self.video_paths[video.name]: video.duration_ms
                     for video in self.scan.videos if video.name in self.video_paths}
        for path, start, end in request.segments:
            total += os.path.getsize(path) * (end - start) / float(durations[path])
        return int(total)

    def clip_segments(self, attempt: Attempt) -> List[Segment]:
        """What the clip of an attempt shows, as segments of the recordings."""
        if attempt.start.video not in self.video_paths or attempt.last.video not in self.video_paths:
            return []
        last_video = next(video for video in self.scan.videos if video.name == attempt.last.video)
        spans = [list(part) for part in attempt.shown]
        spans[0][0] -= min(CLIP_LEAD_MS, attempt.start.ms)
        spans[-1][1] = min(spans[-1][1] + CLIP_TAIL_MS,
                           last_video.offset_ms + last_video.duration_ms)
        return [(self.video_paths[video.name], max(0, start - video.offset_ms),
                 min(video.duration_ms, end - video.offset_ms))
                for video in self.scan.videos if video.name in self.video_paths
                for start, end in spans
                if start < video.offset_ms + video.duration_ms and end > video.offset_ms]

    def cut_clips(self, requests: Sequence[Tuple[Attempt, ClipRequest]]) -> bool:
        """Cut the planned clips; True when any failed (its link is then removed)."""
        failed = False
        for (attempt, _), result in zip(requests, clips([request for _, request in requests])):
            if not result.ok:
                failed = True
                attempt.clip = ""
                self.items.append(CoverageItem(kind="clip_failed", severity="warning",
                                               detail="The clip of attempt %d could not be cut: %s"
                                                      % (attempt.index, result.problem),
                                               frame=attempt.start, attempt_index=attempt.index))
        return failed


def shorten_segments(segments: Sequence[Segment], max_ms: int) -> List[Segment]:
    """Keep at most `max_ms` of a clip: its first and its last half, in order."""
    total = sum(end - start for _, start, end in segments)
    if max_ms <= 0 or total <= max_ms:
        return list(segments)
    head = _take(segments, max_ms // 2)
    tail = [(path, -end, -start) for path, start, end in
            _take([(path, -end, -start) for path, start, end in reversed(segments)],
                  max_ms - max_ms // 2)]
    return head + list(reversed(tail))


def _take(segments: Sequence[Segment], wanted: int) -> List[Segment]:
    """The first `wanted` ms of a list of segments."""
    kept = []
    for path, start, end in segments:
        if wanted <= 0:
            break
        length = min(end - start, wanted)
        kept.append((path, start, start + length))
        wanted -= length
    return kept


# --- Every result -------------------------------------------------------------------------

def check_packages(worker: EvidenceMaker) -> Dict[str, bool]:
    """Which optional packages are there; a missing one becomes a coverage item now, before
    the coverage report is built."""
    packages = {"imaging": True, "workbook": True}
    try:
        import PIL  # noqa: F401
    except ImportError:
        packages["imaging"] = False
        worker.missing("python3 -m pip install --user pillow", "Contact sheets and workbook icons")
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        packages["workbook"] = False
        worker.missing("python3 -m pip install --user openpyxl", "The Excel workbook")
    return packages


def finish_outputs(worker: EvidenceMaker, analysis: Analysis,
                   planned: Sequence[Tuple[Attempt, ClipRequest]], packages: Dict[str, bool],
                   has_timer: bool, has_board: bool, cover: Callable[[], Coverage]) -> None:
    """Export the frames, write every result, and cut the clips last, so that a clip that cannot
    be cut (a full disk) never costs the analysis. `cover` then builds the coverage report again."""
    out_dir = worker.out_dir
    frame_files = worker.export_frames(analysis)
    write_outputs(analysis, out_dir, has_timer, has_board, frame_files, packages, worker.say)
    if planned and worker.cut_clips(planned):
        # Some clips could not be cut: write the results again without their links.
        for row in analysis.levels:
            row.clip = row.final_attempt.clip
        analysis.coverage = cover()
        write_outputs(analysis, out_dir, has_timer, has_board, frame_files, packages, worker.say)
    worker.evidence.finish()
    update_manifest(out_dir, analysis_id=analysis.summary.analysis_id, outputs="complete",
                    analyzed_with=__version__)


def write_outputs(analysis: Analysis, out_dir: str, has_timer: bool, has_board: bool,
                  frame_files: Dict[str, str], packages: Dict[str, bool], say: Say) -> None:
    """CSVs, summary.json, report.md, clips.html, contact sheets and the workbook.

    The old summary, report and workbook are removed first, so an output that cannot be made
    this time (a missing package) is absent instead of stale.
    """
    for name in OUTPUT_FILES:
        path = os.path.join(out_dir, name)
        if os.path.exists(path):
            os.remove(path)
    report_lines = coverage_lines(analysis.coverage)
    write_reports(analysis, out_dir, has_timer, has_board, report_lines)
    sheets = 0
    if packages["imaging"]:
        sheets = write_contact_sheets(analysis.timeline.attempts, analysis.frames, frame_files,
                                      os.path.join(out_dir, "sheets"))
    if packages["workbook"]:
        from .workbook import write_workbook
        write_workbook(analysis, out_dir, packages["imaging"], has_timer, has_board, report_lines)
    summary = analysis.summary
    say("%d frames, %d screen runs, %d level attempts (%d won, %d failed, %d without a result)"
        % (summary.frames, len(analysis.timeline.runs), summary.attempts, summary.wins,
           summary.fails, summary.unknown + summary.open))
    say("Results in %s: %s%sreport.md, CSV files%s" % (
        out_dir, "deconstruction.xlsx, " if packages["workbook"] else "", "clips/, " if any(
            attempt.clip for attempt in analysis.timeline.attempts) else "",
        ", %d contact sheets" % sheets if sheets else ""))
    for line in coverage_lines(analysis.coverage, TERMINAL_COVERAGE_ITEMS):
        say(line)
    if not packages["workbook"]:
        say("The Excel workbook was not made. Install openpyxl with: "
            "python3 -m pip install --user openpyxl")
