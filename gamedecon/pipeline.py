"""The whole run: read the recordings, analyse them, write every result.

`run` reads the text of the recordings (the slow, resumable part) and then calls `analyze`,
which does everything else in seconds to a minute: the timeline, counters, economy, boards,
evidence, clips and the written results. `analyze` can be run again on its own after the
rules were edited.

Nothing here is game-specific and nothing is dropped silently: every step that cannot be
done (a missing optional package, a video that moved, a clip that failed) becomes a coverage
item, and the coverage report is the last thing printed.
"""
import dataclasses
import hashlib
import json
import os
import shutil
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import __version__
from .answers import ANSWERS_NAME
from .audio import confirm_results
from .classify import classify_frames
from .counters import read_counters
from .coverage import build_coverage, coverage_lines
from .cycles import reset_cycles
from .data import load_scan, timecode
from .economy import build_events, currency_totals
from .features import (add_price_uses, board_requests, build_rows, file_safe, fill_attempts,
                       play_frames)
from .look import BOARDS_CHECKED_NAME, LOOKED_NAME
from .media import ClipRequest, audio, clips, grab
from .model import (Analysis, Attempt, BoardLayout, Box, Coverage, CoverageItem, FrameRef,
                    ScanData, Timeline)
from .report import write_reports
from .rules import Rules, box_contains, load_rules, parse_rules
from .sheets import sheet_frames, write_contact_sheets
from .stretch import command
from .summary import build_summary
from .timeline import build_timeline
from .tools import ScanSettings, ToolError, scan_videos
from .zoom import CACHE_FILE as ZOOM_FILE
from .zoom import read_enlarged

Say = Callable[[str], None]

MANIFEST = "run.json"
EVIDENCE_LEDGER = "evidence.json"
REGIONS_FILE = "regions.json"
CLIP_LEAD_MS = 1000               # a clip starts this long before the first play frame
CLIP_TAIL_MS = 2000               # and ends this long after the result screen
CLIP_MODES = ("short", "full", "none")
DEFAULT_CLIP_SECONDS = 60         # "short" clips: a longer attempt keeps its start and its end
CLIP_SPACE_MARGIN = 2 * 1024 ** 3  # clips are skipped unless this much disk stays free
TERMINAL_COVERAGE_ITEMS = 25      # the terminal shows this many items; the files show all
OUTPUT_FILES = ("summary.json", "report.md", "deconstruction.xlsx", "clips.html")
RUN_FOLDERS = ("scan-parts", "audio", "frames", "boards", "icons", "clips", "sheets", "look")


class PipelineError(Exception):
    """The run cannot go on. The message says what went wrong and what to do."""


# --- The manifest (run.json) --------------------------------------------------------------

def _video_entries(videos: Sequence[str]) -> List[Dict[str, object]]:
    entries = []
    for number, path in enumerate(videos, 1):
        if not os.path.exists(path):
            raise PipelineError("Cannot find the recording %s. Check the path and try again."
                                % path)
        status = os.stat(path)
        entries.append({"name": "v%d" % number, "path": os.path.abspath(path),
                        "size": status.st_size, "mtime": int(status.st_mtime)})
    return entries


def _read_json(path: str) -> Dict[str, object]:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: str, data: object) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
    os.replace(temporary, path)


def _describe_difference(old: Dict[str, object], new: Dict[str, object]) -> str:
    """The first difference between two manifests, in words."""
    if old.get("videos") != new.get("videos"):
        return "it was made from other recordings (or the recordings changed)"
    old_settings = old.get("settings", {})
    new_settings = new.get("settings", {})
    for key, value in new_settings.items():  # type: ignore[union-attr]
        if old_settings.get(key) != value:  # type: ignore[union-attr]
            return "it was made with %s %s, you asked for %s" % (
                key, old_settings.get(key), value)  # type: ignore[union-attr]
    return "it was made with other settings"


def clear_run(out_dir: str) -> None:
    """Remove everything an earlier run wrote into the folder (--fresh)."""
    for name in RUN_FOLDERS:
        shutil.rmtree(os.path.join(out_dir, name), ignore_errors=True)
    for name in ("ocr.jsonl", MANIFEST, EVIDENCE_LEDGER, REGIONS_FILE, ZOOM_FILE, LOOKED_NAME,
                 BOARDS_CHECKED_NAME) + OUTPUT_FILES:
        path = os.path.join(out_dir, name)
        if os.path.exists(path):
            os.remove(path)


def check_manifest(out_dir: str, manifest: Dict[str, object], fresh: bool, say: Say) -> None:
    """Stop when the folder holds a run of other recordings or settings (never mix them)."""
    path = os.path.join(out_dir, MANIFEST)
    old = _read_json(path)
    same = old.get("videos") == manifest["videos"] and old.get("settings") == manifest["settings"]
    if old and not same:
        if not fresh:
            raise PipelineError(
                "The folder %s already holds another run: %s. Use a new --out folder, or add "
                "--fresh to start over in this one." % (out_dir, _describe_difference(old, manifest)))
        say("Starting over in %s (--fresh)." % out_dir)
        clear_run(out_dir)
    elif fresh and old:
        say("Starting over in %s (--fresh)." % out_dir)
        clear_run(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    merged = dict(old) if same else {}
    merged.update(manifest)
    _write_json(path, merged)


def _update_manifest(out_dir: str, **values: object) -> None:
    path = os.path.join(out_dir, MANIFEST)
    manifest = _read_json(path)
    manifest.update(values)
    _write_json(path, manifest)


# --- Evidence files -----------------------------------------------------------------------

class Evidence:
    """Remembers what every evidence file was made from, so a file made for an older
    analysis (an attempt that now ends elsewhere, a changed board box) is made again instead
    of being kept because its name still exists."""

    def __init__(self, out_dir: str) -> None:
        self.out_dir = out_dir
        self.path = os.path.join(out_dir, EVIDENCE_LEDGER)
        self.old = _read_json(self.path)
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
        _write_json(self.path, self.new)


# --- Reading the recordings ---------------------------------------------------------------

@dataclasses.dataclass
class RunOptions:
    videos: List[str]
    rules_path: str
    out_dir: str
    settings: ScanSettings
    jobs: int
    regions: bool = False
    author: str = ""
    fresh: bool = False
    clips: str = "short"
    clip_seconds: int = DEFAULT_CLIP_SECONDS


def plan_regions(rules: Rules, out_dir: str, settings: ScanSettings, say: Say) -> List[str]:
    """Decide how --regions is read: the regions file, or the whole frame (with a warning)
    when a rule needs it. Returns warnings for the coverage report."""
    missing = rules.rules_without_box()
    if missing:
        message = ("--regions was asked for, but these rules have no box and need the whole "
                   "frame: %s. The whole frame was read instead." % ", ".join(missing))
        say(message)
        settings.regions_file = ""
        return [message]
    settings.regions_file = os.path.join(out_dir, REGIONS_FILE)
    return []


def write_regions(rules: Rules, path: str) -> None:
    """The merged, padded boxes the rules look at, for scan --regions-file."""
    _write_json(path, [{"name": name, "box": list(box)} for name, box in rules.region_boxes()])


def run(options: RunOptions, say: Say = print) -> Optional[Analysis]:
    """Read the text of the recordings (resumable) and analyse them.

    Without a rules file only the text and sound are read: the first step for a new game,
    followed by `discover` or `agent` to write the rules.
    """
    if not options.rules_path and options.regions:
        raise PipelineError("--regions needs a rules file: it reads only the areas the rules "
                            "look at.")
    rules = load_rules(options.rules_path) if options.rules_path else parse_rules({})
    os.makedirs(options.out_dir, exist_ok=True)
    warnings: List[str] = []
    if options.regions:
        warnings = plan_regions(rules, options.out_dir, options.settings, say)
    _read_text_and_sound(options, rules, warnings, say)
    if not options.rules_path:
        say("The text of the recording is read. Next, write the rules: python3 -m gamedecon agent "
            "--out %s (or python3 -m gamedecon discover --out %s to start by hand)."
            % (options.out_dir, options.out_dir))
        return None
    return analyze(options.out_dir, options.rules_path, options.author, say=say,
                   clips=options.clips, clip_seconds=options.clip_seconds)


def read_recordings(options: RunOptions, say: Say = print) -> None:
    """`gamedecon read`: the text and sound of the recordings (resumable), for an agent that
    looks and answers itself."""
    _read_text_and_sound(options, parse_rules({}), [], say)
    say("The recordings are read. Next:\n"
        "  1. Look at them: %s\n"
        "  2. Read what changes on screen: %s\n"
        "  3. Write what you found into %s (every key: docs/ANSWERS.md)\n"
        "  4. Have your answers checked: %s"
        % (command("look", options.out_dir), command("text", options.out_dir),
           os.path.join(os.path.dirname(os.path.abspath(options.out_dir)), ANSWERS_NAME),
           command("check", options.out_dir)))


def _read_text_and_sound(options: RunOptions, rules: Rules, warnings: List[str], say: Say) -> None:
    """The slow part that every way of working begins with: manifest, text, loudness."""
    os.makedirs(options.out_dir, exist_ok=True)
    manifest = {"gamedecon": __version__, "videos": _video_entries(options.videos),
                "settings": dataclasses.asdict(options.settings), "warnings": warnings}
    check_manifest(options.out_dir, manifest, options.fresh, say)
    if options.settings.regions_file:
        write_regions(rules, options.settings.regions_file)
    videos = [("v%d" % number, os.path.abspath(path))
              for number, path in enumerate(options.videos, 1)]
    started = time.time()
    if scan_videos(videos, options.out_dir, options.settings, options.jobs, say):
        _update_manifest(options.out_dir, scan_seconds=round(time.time() - started, 1))
    _update_manifest(options.out_dir, scan="complete")
    read_loudness(videos, options.out_dir, rules, say)


def read_loudness(videos: Sequence[Tuple[str, str]], out_dir: str, rules: Rules, say: Say) -> None:
    """The loudness of every recording (for the jingle check); kept when already made."""
    for name, path in videos:
        target = os.path.join(out_dir, "audio", name + ".csv")
        try:
            outcome = audio(path, target, rules.audio.window_ms)
        except ToolError as error:
            say("The sound of %s could not be read (%s); results are not checked against "
                "jingles." % (name, error))
            continue
        if outcome == "no_audio":
            say("%s has no sound track; results are not checked against jingles." % name)


# --- Analysis -----------------------------------------------------------------------------

def analysis_id(ocr_path: str, rules_path: str) -> str:
    """A short fingerprint of what an analysis was made from (text, rules, GameDecon)."""
    digest = hashlib.sha1()
    digest.update(__version__.encode())
    with open(rules_path, "rb") as handle:
        digest.update(handle.read())
    with open(ocr_path, "rb") as handle:
        for line in handle:
            if line.startswith(b'{"done"') or line.startswith(b'{"scan"'):
                digest.update(line)
    digest.update(str(os.path.getsize(ocr_path)).encode())
    return digest.hexdigest()[:10]


def check_scanned_regions(scan: ScanData, rules: Rules) -> None:
    """A scan made with --regions only holds text inside its regions. Stop when the rules
    now look somewhere that was not read, instead of quietly finding nothing there."""
    for video in scan.videos:
        if video.settings.get("mode") != "regions":
            continue
        regions = [tuple(region["box"]) for region in video.settings.get("regions", [])]  # type: ignore
        outside = [name for name, box in rules.rule_boxes()
                   if not any(box_contains(region, box) for region in regions)]
        outside += rules.rules_without_box()
        if outside:
            raise PipelineError(
                "These rules look at areas that were not read in this scan (%s). Run again with "
                "--fresh, or without --regions." % ", ".join(outside))


def _imaging_problem() -> str:
    """'' when numpy and Pillow are installed, otherwise the install hint."""
    try:
        import numpy  # noqa: F401
        import PIL  # noqa: F401
    except ImportError:
        return "python3 -m pip install --user numpy pillow"
    return ""


class EvidenceMaker:
    """Frames, icons and clips of one analysis, and the coverage items its steps leave."""

    def __init__(self, out_dir: str, scan: ScanData, say: Say) -> None:
        self.out_dir = out_dir
        self.scan = scan
        self.say = say
        self.items: List[CoverageItem] = []
        self.evidence = Evidence(out_dir)
        self.video_paths = {video.name: video.path for video in scan.videos
                            if video.path and os.path.exists(video.path)}
        self.missing_videos = [video.name for video in scan.videos
                               if video.name not in self.video_paths]
        if self.missing_videos:
            self.items.append(CoverageItem(
                kind="evidence_unavailable", severity="warning",
                detail="The recording(s) %s are no longer at the path they were read from, so "
                       "no frames, boards or clips could be made from them." %
                       ", ".join(self.missing_videos)))

    def missing(self, package_hint: str, what: str) -> None:
        self.items.append(CoverageItem(kind="missing_dependency", severity="warning",
                                       detail="%s were not made. Install the missing package "
                                              "with: %s" % (what, package_hint)))
        self.say("%s were not made. Install the missing package with: %s" % (what, package_hint))

    # Frames from the video.

    def grab_frames(self, refs: Sequence[FrameRef], folder: str, fmt: str = "jpg",
                    box: Optional[Tuple[float, float, float, float]] = None,
                    suffix: str = "") -> Dict[str, str]:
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

    # Icons.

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

    # Clips.

    def plan_clips(self, timeline: Timeline, mode: str, max_ms: int
                   ) -> List[Tuple[Attempt, ClipRequest]]:
        """One clip per attempt, from a second before play to two seconds after the result.

        "short" (the default) keeps a long attempt's first and last `max_ms / 2`; "full" keeps
        all of it; "none" cuts no clips. Clips are skipped, with a coverage item, when they
        would leave less than `CLIP_SPACE_MARGIN` of free disk."""
        if mode == "none":
            return []
        videos = {video.name: video for video in self.scan.videos}
        requests = []
        for attempt in timeline.attempts:
            segments = self.clip_segments(attempt, videos)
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
            duration = durations.get(path) or 0
            if duration and os.path.exists(path):
                total += os.path.getsize(path) * (end - start) / float(duration)
        return int(total)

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

    def clip_segments(self, attempt: Attempt, videos: Dict[str, object]
                      ) -> List[Tuple[str, int, int]]:
        last = attempt.result_end or attempt.end
        first_video, last_video = attempt.start.video, last.video
        if first_video not in self.video_paths or last_video not in self.video_paths:
            return []
        if attempt.shown:
            return self.shown_segments(attempt, last)
        start = max(0, attempt.start.ms - CLIP_LEAD_MS)
        if first_video == last_video:
            end = min(getattr(videos[last_video], "duration_ms"), last.ms + CLIP_TAIL_MS)
            return [(self.video_paths[first_video], start, end)]
        first_end = getattr(videos[first_video], "duration_ms")
        second_end = min(getattr(videos[last_video], "duration_ms"), last.ms + CLIP_TAIL_MS)
        return [(self.video_paths[first_video], start, first_end),
                (self.video_paths[last_video], 0, second_end)]

    def shown_segments(self, attempt: Attempt, last: FrameRef) -> List[Tuple[str, int, int]]:
        """`attempt.shown` as segments of the recordings, with the same lead and tail."""
        last_video = next(video for video in self.scan.videos if video.name == last.video)
        spans = [list(part) for part in attempt.shown]
        spans[0][0] -= min(CLIP_LEAD_MS, attempt.start.ms)
        spans[-1][1] = min(spans[-1][1] + CLIP_TAIL_MS,
                           last_video.offset_ms + last_video.duration_ms)
        return [(self.video_paths[video.name], max(0, start - video.offset_ms),
                 min(video.duration_ms, end - video.offset_ms))
                for video in self.scan.videos if video.name in self.video_paths
                for start, end in spans
                if start < video.offset_ms + video.duration_ms and end > video.offset_ms]

    # Evidence frames.

    def export_frames(self, analysis: Analysis) -> Dict[str, str]:
        """The frames named by output rows, and those of the contact sheets."""
        refs: List[FrameRef] = []
        for attempt in analysis.timeline.attempts:
            refs += [ref for ref in (attempt.start, attempt.end, attempt.result_frame) if ref]
            refs += [frame.ref() for frame in sheet_frames(attempt, analysis.frames)]
        for event in analysis.events:
            refs += [ref for ref in (event.frame, event.settled, event.previous) if ref]
        for item in analysis.coverage.items:
            if item.frame is not None:
                refs.append(item.frame)
        for correction in analysis.timeline.corrections:
            refs.append(correction.start)
        return self.grab_frames(refs, "frames")


class _Analyzer(EvidenceMaker):
    """One analysis with a rules file: the evidence, plus the boards and icons of the rules."""

    def __init__(self, out_dir: str, rules: Rules, scan: ScanData, say: Say) -> None:
        super().__init__(out_dir, scan, say)
        self.rules = rules

    # Boards.

    def read_boards(self, timeline: Timeline) -> Dict[str, object]:
        """Board layouts of every attempt (start, end, cleared cells, blockers)."""
        rules = self.rules
        if rules.board is None:
            return {}
        problem = _imaging_problem()
        if problem:
            self.missing(problem, "Board layouts")
            return {}
        from .icons import load_icons
        from .layout import (analyse_board, cleared_cells, same_layout, same_picture,
                             write_schematic)
        icons = load_icons(rules.blockers)
        thresholds = {blocker.name: blocker.match_threshold for blocker in rules.blockers}
        requests = board_requests(timeline, self.scan.frames, rules)
        crops = self.grab_frames([request.frame for request in requests], "boards", fmt="png",
                                 box=rules.board.box, suffix="_board")
        for attempt in timeline.attempts:
            mine = [request for request in requests if request.attempt_index == attempt.index]
            starts = [request for request in mine if request.purpose == "start"]
            ends = [request for request in mine if request.purpose == "end"]

            def analyse(ref: FrameRef, start: Optional[BoardLayout] = None) -> Optional[BoardLayout]:
                path = crops.get(ref.video + "/" + ref.file)
                if path is None:
                    return None
                layout = analyse_board(path, rules.board, icons, ref, thresholds, start=start)
                layout.image = os.path.relpath(path, self.out_dir)
                return layout

            start = self.settled_layout(
                [analyse(request.frame) for request in starts], same_layout,
                lambda first, second: same_picture(os.path.join(self.out_dir, first.image),
                                                   os.path.join(self.out_dir, second.image)))
            if start is None:
                continue
            attempt.layout = start
            schematic = os.path.join("boards", "%s_%08d_schematic.png" % (start.frame.video,
                                                                          start.frame.ms))
            write_schematic(start, os.path.join(self.out_dir, schematic), icons)
            self.evidence.want(schematic, "schematic %s" % start.frame.file)
            start.schematic = schematic
            end = analyse(ends[0].frame, start) if ends else None
            attempt.final_layout = end
            attempt.cleared_cells = cleared_cells(start, end) if end is not None else None
            if start.confidence == "low":
                attempt.blockers = None
                self.items.append(CoverageItem(
                    kind="layout_uncertain", severity="warning",
                    detail="The board of attempt %d could not be read with confidence: %s." % (
                        attempt.index, "; ".join(start.problems)),
                    frame=start.frame, attempt_index=attempt.index, level=attempt.level))
                attempt.flag("the board could not be read with confidence", "medium")
            else:
                attempt.blockers = sorted(start.blocker_counts)
                for name in attempt.blockers:
                    attempt.evidence["blocker:" + name] = start.frame
        return {"icons": icons}

    @staticmethod
    def settled_layout(layouts: Sequence[Optional[BoardLayout]], same: Callable[..., bool],
                       still: Callable[..., bool]) -> Optional[BoardLayout]:
        """The first layout equal to the next one (the board holds still); else the last.

        `still` compares the pictures: only a board that really changed did not hold still.
        """
        found = [layout for layout in layouts if layout is not None]
        for first, second in zip(found, found[1:]):
            if same(first, second) and first.confidence == "high":
                return first
        if not found:
            return None
        last = found[-1]
        if len(found) > 1 and last.cells != found[-2].cells:
            last.flag("the board was read in two ways although it did not move"
                      if still(found[-2], last) else
                      "the board did not hold still at the start of the attempt", "medium")
        return last

    # Icons.

    def make_icons(self, facts: object) -> None:
        """Blocker icons from the rules and booster icons cropped from the recording."""
        os.makedirs(os.path.join(self.out_dir, "icons"), exist_ok=True)
        for blocker in self.rules.blockers:
            if blocker.icon_path and os.path.exists(blocker.icon_path):
                relative = os.path.join("icons", "blocker_%s.png" % file_safe(blocker.name))
                self.evidence.want(relative, "copy of %s" % blocker.icon_path)
                shutil.copyfile(blocker.icon_path, os.path.join(self.out_dir, relative))
        frames = getattr(facts, "booster_icon_frames")
        for booster in self.rules.boosters:
            ref = frames.get(booster.name)
            if ref is None or booster.icon_box is None:
                continue
            self.cut_icon("booster_%s" % file_safe(booster.name), ref, booster.icon_box)


def shorten_segments(segments: Sequence[Tuple[str, int, int]], max_ms: int
                     ) -> List[Tuple[str, int, int]]:
    """Keep at most `max_ms` of a clip: its first and its last half, in order."""
    total = sum(end - start for _, start, end in segments)
    if max_ms <= 0 or total <= max_ms:
        return list(segments)
    head = _take(segments, max_ms // 2)
    tail = [(path, -end, -start) for path, start, end in
            _take([(path, -end, -start) for path, start, end in reversed(segments)],
                  max_ms - max_ms // 2)]
    return head + list(reversed(tail))


def _take(segments: Sequence[Tuple[str, int, int]], wanted: int) -> List[Tuple[str, int, int]]:
    """The first `wanted` ms of a list of segments."""
    kept = []
    for path, start, end in segments:
        if wanted <= 0:
            break
        length = min(end - start, wanted)
        kept.append((path, start, start + length))
        wanted -= length
    return kept


def analyze(out_dir: str, rules_path: str, author: str = "", ocr_path: str = "",
            say: Say = print, clips: str = "short",
            clip_seconds: int = DEFAULT_CLIP_SECONDS) -> Analysis:
    """Analyse an existing ocr.jsonl and write every result into `out_dir`.

    The clips are cut last, after every table and the workbook are written, so that a clip
    that cannot be cut (a full disk) never costs the analysis."""
    rules = load_rules(rules_path)
    ocr_path = ocr_path or os.path.join(out_dir, "ocr.jsonl")
    scan = load_scan(ocr_path)
    if not scan.frames:
        raise PipelineError("%s holds no frames. Run `python3 -m gamedecon run` first." % ocr_path)
    check_scanned_regions(scan, rules)
    os.makedirs(out_dir, exist_ok=True)
    say("Analysing %d frames of %s ..." % (len(scan.frames), ", ".join(v.name for v in scan.videos)))
    worker = _Analyzer(out_dir, rules, scan, say)
    for warning in _read_json(os.path.join(out_dir, MANIFEST)).get("warnings", []):  # type: ignore
        worker.items.append(CoverageItem(kind="rules_warning", severity="warning", detail=warning))

    classify_frames(scan.frames, rules)
    timeline = build_timeline(scan, rules)
    worker.items += read_enlarged(scan.frames, scan.videos, rules, out_dir, say)
    readings = read_counters(scan.frames, rules)
    facts = fill_attempts(timeline, scan.frames, readings, rules)
    events = build_events(readings, scan.frames, timeline, scan.videos, facts.booster_uses, rules)
    add_price_uses(timeline.attempts, events, rules.settle_ms)
    worker.items += facts.items
    worker.read_boards(timeline)
    worker.make_icons(facts)
    loudness = {video.name: os.path.join(out_dir, "audio", video.name + ".csv")
                for video in scan.videos}
    worker.items += _audio_check(timeline, loudness, rules, worker)
    planned = worker.plan_clips(timeline, clips, clip_seconds * 1000)
    levels, blockers, boosters, columns = build_rows(timeline, facts, rules)

    packages = check_packages(worker)
    author = author or rules.author
    if not author:
        worker.items.append(CoverageItem(kind="rules_warning", severity="info",
                                         detail="No author is set; the workbook says \"Created "
                                                "with GameDecon\". Set \"author\" in the rules "
                                                "or pass --author \"Your Name\"."))
    coverage = build_coverage(scan, timeline, readings, events, worker.items, rules)
    summary = build_summary(analysis_id(ocr_path, rules_path), scan, timeline,
                            currency_totals(events, readings, timeline, rules), coverage,
                            unmatched_screen=rules.default,
                            cycles=reset_cycles(scan.frames, timeline, readings, events, rules))
    analysis = Analysis(videos=scan.videos, frames=scan.frames, timeline=timeline,
                        readings=readings, events=events, levels=levels, blockers=blockers,
                        boosters=boosters, metric_columns=columns, coverage=coverage,
                        summary=summary, game=rules.game, author=author,
                        metrics_title=rules.level_metrics_title,
                        difficulties=rules.difficulty.names())
    finish_outputs(worker, analysis, planned, packages,
                   has_timer=any(rule.kind == "timer" for rule in rules.counters),
                   has_board=rules.board is not None,
                   cover=lambda: build_coverage(scan, timeline, readings, events, worker.items,
                                                rules))
    return analysis


def finish_outputs(worker: EvidenceMaker, analysis: Analysis,
                   planned: Sequence[Tuple[Attempt, ClipRequest]], packages: Dict[str, bool],
                   has_timer: bool, has_board: bool, cover: Callable[[], Coverage]) -> None:
    """Export the frames, write every result, and cut the clips last. `cover` builds the
    coverage report again when clips could not be cut."""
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
    _update_manifest(out_dir, analysis_id=analysis.summary.analysis_id, outputs="complete",
                     analyzed_with=__version__)


def _audio_check(timeline: Timeline, loudness: Dict[str, str], rules: Rules,
                 worker: _Analyzer) -> List[CoverageItem]:
    """Confirm results by sound where loudness files exist."""
    present = {video: path for video, path in loudness.items() if os.path.exists(path)}
    items = []
    for video in loudness:
        if video not in present:
            items.append(CoverageItem(kind="no_audio", severity="info",
                                      detail="There is no sound for %s, so results were not "
                                             "checked against win and fail jingles." % video))
    return items + confirm_results(timeline.attempts, present, rules.audio)


def check_packages(worker: EvidenceMaker) -> Dict[str, bool]:
    """Which optional packages are there; a missing one becomes a coverage item now, before
    the coverage report is built."""
    imaging = _imaging_problem()
    if imaging and not any(item.kind == "missing_dependency" for item in worker.items):
        worker.missing(imaging, "Contact sheets, board layouts and workbook icons")
    try:
        import openpyxl  # noqa: F401
        workbook = True
    except ImportError:
        workbook = False
        worker.missing("python3 -m pip install --user openpyxl", "The Excel workbook")
    return {"imaging": not imaging, "workbook": workbook}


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
    workbook = ""
    if packages["workbook"]:
        from .workbook import write_workbook
        workbook = write_workbook(analysis, out_dir, packages["imaging"], has_timer, has_board,
                                  report_lines)
    summary = analysis.summary
    say("%d frames, %d screen runs, %d level attempts (%d won, %d failed, %d without a result)"
        % (summary.frames, len(analysis.timeline.runs), summary.attempts, summary.wins,
           summary.fails, summary.unknown + summary.open))
    say("Results in %s: %s%sreport.md, CSV files%s" % (
        out_dir, "deconstruction.xlsx, " if workbook else "", "clips/, " if any(
            attempt.clip for attempt in analysis.timeline.attempts) else "",
        ", %d contact sheets" % sheets if sheets else ""))
    for line in coverage_lines(analysis.coverage, TERMINAL_COVERAGE_ITEMS):
        say(line)
    if not packages["workbook"]:
        say("The Excel workbook was not made. Install openpyxl with: "
            "python3 -m pip install --user openpyxl")

