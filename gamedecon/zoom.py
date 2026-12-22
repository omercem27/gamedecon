"""The second, enlarged reading of small counter boxes (rules key "zoom").

A small digit on its own, such as the "3" in a booster's badge, is often not found when the
whole frame is read, although it is perfectly sharp. For counters and boosters whose rules say
`"zoom": true`, `read_enlarged` reads the box again, enlarged, on every frame of the counter's
screens on which its box holds no text. The texts are kept apart from those of the scan (in
`Frame.enlarged`), so nothing but that counter sees them, and counters.py uses them only where
the scan found nothing in the box: an existing reading is never replaced.

The work is done from the recordings by the `zoom` tool and kept in OUT/zoom.jsonl, one line per
recording and box, so an analysis with the same boxes does not read anything twice. Recordings
that cannot be reached only cost the readings that are not in that file, with a warning.
"""
import json
import os
import subprocess
import tempfile
from typing import Callable, Dict, List, Sequence, Tuple

from .classify import texts_in_box
from .model import Box, CoverageItem, Frame, Text, VideoInfo
from .rules import CounterRule, Rules
from .tools import (DEFAULT_JOBS, EXIT_OK, ToolError, build_tool, explain_failure,
                    read_json_lines)

CACHE_FILE = "zoom.jsonl"
METHOD = 1                      # raise when swift/zoom reads differently: old results are dropped
MIN_FRAMES_PER_JOB = 200        # fewer frames than this are not worth another process

Wanted = Dict[Tuple[str, str], List[Frame]]           # (video, box) -> frames in time order
Cache = Dict[Tuple[str, str], Dict[str, List[list]]]  # (video, box) -> {ms: texts}


def box_key(box: Box) -> str:
    """A box as the tool takes it and as it is named in the cache."""
    return ",".join("%.6g" % value for value in box)


def needs_enlarging(frame: Frame, rule: CounterRule) -> bool:
    """True when the counter should be on this frame and its box holds no text at all."""
    if not rule.zoom or frame.error or frame.assumed == "ad":
        return False
    box = rule.box_on(frame.screen)
    return (box is not None and frame.screen in (rule.screens or [])
            and not texts_in_box(frame.texts, box))


def read_enlarged(frames: Sequence[Frame], videos: Sequence[VideoInfo], rules: Rules, out_dir: str,
                  say: Callable[[str], None]) -> List[CoverageItem]:
    """Fill `Frame.enlarged` for every counter with "zoom". Returns what could not be read."""
    counters = [rule for rule in rules.counters_to_read() if rule.zoom]
    if not counters:
        return []
    asked = [(frame, rule) for frame in frames for rule in counters if needs_enlarging(frame, rule)]
    wanted: Wanted = {}
    for frame, rule in asked:
        wanted.setdefault((frame.video, box_key(rule.box_on(frame.screen))), []).append(frame)
    path = os.path.join(out_dir, CACHE_FILE)
    header = _header(videos)
    cache = _load(path, header)
    items = _read_missing(wanted, cache, videos, say)
    _save(path, header, {key: cache[key] for key in cache if key in wanted})
    unread = 0
    for frame, rule in asked:
        box = rule.box_on(frame.screen)
        found = cache.get((frame.video, box_key(box)), {}).get(str(frame.ms))
        if found is None:
            unread += 1
            continue
        frame.enlarged[rule.name] = [
            Text(str(item[0]), *[float(value) for value in item[1:6]],
                 clipped=len(item) > 6 and bool(item[6])) for item in found]
    if unread:
        items.append(CoverageItem(
            kind="evidence_unavailable", severity="warning", count=unread,
            detail="%d small counter boxes (\"zoom\" in the rules) were not read a second time, so "
                   "their counts may be missing." % unread))
    return items


# --- The cache ----------------------------------------------------------------------------

def _header(videos: Sequence[VideoInfo]) -> Dict[str, object]:
    """What the results depend on besides the frame and the box."""
    settings = {video.name: [_languages(video), video.path, video.recorded, video.duration_ms]
                for video in videos}
    return {"zoom": METHOD, "videos": settings}


def _languages(video: VideoInfo) -> str:
    """The recognition languages of the scan, as the tools take them."""
    languages = video.settings.get("lang") or ["en-US"]
    return languages if isinstance(languages, str) else ",".join(languages)  # type: ignore


def _load(path: str, header: Dict[str, object]) -> Cache:
    try:
        lines = read_json_lines(path)
        if not lines or lines[0] != header:
            return {}
        return {(line["video"], line["box"]): line["frames"] for line in lines[1:]}
    except (ValueError, KeyError, TypeError):
        return {}               # a damaged file is made again


def _save(path: str, header: Dict[str, object], cache: Cache) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(header, ensure_ascii=False) + "\n")
        for (video, box), found in sorted(cache.items()):
            handle.write(json.dumps({"video": video, "box": box, "frames": found},
                                    ensure_ascii=False) + "\n")
    os.replace(temporary, path)


# --- Reading ------------------------------------------------------------------------------

def _read_missing(wanted: Wanted, cache: Cache, videos: Sequence[VideoInfo],
                  say: Callable[[str], None]) -> List[CoverageItem]:
    """Read what the cache does not hold yet; the results are added to the cache."""
    items: List[CoverageItem] = []
    jobs = []
    for video in videos:
        boxes = sorted(box for name, box in wanted if name == video.name)
        requests: Dict[int, List[int]] = {}
        for number, box in enumerate(boxes):
            known = cache.get((video.name, box), {})
            for frame in wanted[(video.name, box)]:
                if str(frame.ms) not in known:
                    requests.setdefault(frame.ms, []).append(number)
        if not requests:
            continue
        if not video.path or not os.path.exists(video.path):
            items.append(CoverageItem(
                kind="evidence_unavailable", severity="warning",
                detail="The recording %s is no longer at the path it was read from, so its small "
                       "counter boxes could not be read a second time." % video.name))
            continue
        times = sorted(requests)
        pieces = max(1, min(DEFAULT_JOBS, len(times) // MIN_FRAMES_PER_JOB))
        for piece in range(pieces):
            part = times[len(times) * piece // pieces:len(times) * (piece + 1) // pieces]
            jobs.append((video, boxes, [(ms, requests[ms]) for ms in part]))
    if jobs:
        say("Reading small counter boxes again, enlarged (%d frames) ..."
            % sum(len(requests) for _, _, requests in jobs))
        try:
            problems = _run(jobs, cache)
        except (ToolError, OSError) as error:
            problems = [str(error)]
        items += [CoverageItem(kind="evidence_unavailable", severity="warning",
                               detail="Small counter boxes could not all be read a second time: %s"
                                      % problem) for problem in problems]
    return items


def _run(jobs: Sequence[tuple], cache: Cache) -> List[str]:
    """Run one zoom process per job, at most DEFAULT_JOBS at a time. Returns the failures."""
    exe = build_tool("zoom")
    problems = []
    with tempfile.TemporaryDirectory(prefix="gamedecon-zoom-") as folder:
        waiting = list(enumerate(jobs))
        running: List[tuple] = []
        try:
            while waiting or running:
                while waiting and len(running) < DEFAULT_JOBS:
                    number, job = waiting.pop(0)
                    running.append((job, os.path.join(folder, "%d.jsonl" % number),
                                    _start(exe, job, os.path.join(folder, str(number)))))
                job, output, process = running[0]
                _, errors = process.communicate()
                running.pop(0)
                if process.returncode != EXIT_OK:
                    problems.append(explain_failure("zoom", process.returncode, errors))
                video, boxes, _ = job
                for line in read_json_lines(output):
                    key = (video.name, boxes[int(line["box"])])  # type: ignore
                    cache.setdefault(key, {})[str(line["ms"])] = line["t"]  # type: ignore
        finally:
            for _, _, process in running:
                process.kill()
                process.communicate()
    return problems


def _start(exe: str, job: tuple, stem: str) -> subprocess.Popen:
    video, boxes, requests = job
    with open(stem + ".txt", "w", encoding="utf-8") as handle:
        for ms, numbers in requests:
            handle.write("%d %s\n" % (ms, " ".join(str(number) for number in numbers)))
    command = [exe, video.path, stem + ".jsonl", "--requests", stem + ".txt",
               "--lang", _languages(video)]
    for box in boxes:
        command += ["--box", box]
    return subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            universal_newlines=True)
