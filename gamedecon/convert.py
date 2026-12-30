"""Recordings that macOS cannot open, such as MKV and WebM, as MP4 files.

The Swift tools read what macOS can read. Any other recording is turned into an MP4 in
OUT/converted, by ffmpeg if the owner has it; everything after that works with the MP4. The
recording itself is never changed. A recording that macOS opens needs no ffmpeg and is not copied.
"""
import json
import os
import re
import shutil
import subprocess
from typing import Callable, Dict, List, Sequence

from .stretch import CONVERTED_FOLDER, converted_recordings
from .tools import EXIT_MEDIA, EXIT_OK, ToolError, ending_on_sigterm, run_tool

FFMPEG_PLACES = ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")   # where Homebrew puts it
# Pictures stored like this only need another container, which takes seconds and loses nothing.
COPIED = {"h264": ("yuv420p", "yuvj420p"), "hevc": ("yuv420p", "yuvj420p", "yuv420p10le")}
VIDEO_STREAM = re.compile(r"Video: (\w+)[^,\n]*, (\w+)")
KEY_FRAMES = "60"              # a clip can only begin at a key frame


def video_problem(path: str) -> str:
    """Why macOS cannot read this recording, or "" when it can."""
    result = run_tool("scan", [path, os.devnull, "--describe"], allowed=(EXIT_OK, EXIT_MEDIA))
    return result.stderr.strip() if result.returncode == EXIT_MEDIA else ""


def find_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    return found or next((path for path in FFMPEG_PLACES if os.path.exists(path)), "")


def _ways(ffmpeg: str, path: str) -> List[List[str]]:
    """The ffmpeg options to try for the pictures, the best one first."""
    told = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", path], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True, errors="replace").stdout
    stream = VIDEO_STREAM.search(told)
    ways = []
    if stream and stream.group(2) in COPIED.get(stream.group(1), ()):
        tag = ["-tag:v", "hvc1"] if stream.group(1) == "hevc" else []      # or macOS refuses it
        ways.append(["-c:v", "copy"] + tag)
    encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, universal_newlines=True).stdout
    encoder = ["libx264", "-preset", "veryfast", "-crf", "17"] if " libx264 " in encoders \
        else ["h264_videotoolbox", "-b:v", "20M"]
    ways.append(["-c:v"] + encoder + ["-pix_fmt", "yuv420p", "-g", KEY_FRAMES])
    return ways


def _convert(ffmpeg: str, path: str, target: str) -> str:
    """Write the MP4. Returns "" or what went wrong."""
    temporary = target + ".tmp.mp4"
    problem = ""
    try:
        for way in _ways(ffmpeg, path):
            result = subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-nostdin", "-i", path, "-map", "0:v:0", "-map", "0:a:0?"]
                + way + ["-c:a", "aac", temporary],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, universal_newlines=True,
                errors="replace")
            if result.returncode != 0:
                problem = (result.stderr.strip().splitlines() or ["ffmpeg failed"])[-1]
                continue
            problem = video_problem(temporary)
            if not problem:
                # Without a date inside, the end of the recording is the date of the file.
                status = os.stat(path)
                os.utime(temporary, (status.st_atime, status.st_mtime))
                os.replace(temporary, target)
                return ""
        return problem
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def _facts(path: str) -> Dict[str, object]:
    status = os.stat(path)
    return {"source": os.path.abspath(path), "source_size": status.st_size,
            "source_mtime": int(status.st_mtime)}


def readable_recordings(videos: Sequence[str], out_dir: str, say: Callable[[str], None] = print
                        ) -> List[str]:
    """The files to read, one per recording: the recording itself, or the MP4 made from it."""
    before = converted_recordings(out_dir)
    folder = os.path.join(os.path.abspath(out_dir), CONVERTED_FOLDER)
    kept: Dict[str, Dict[str, object]] = {}
    paths = []
    for number, path in enumerate(videos, 1):
        name, facts = "v%d" % number, _facts(path)
        target = os.path.join(folder, name + ".mp4")
        old = before.get(name, {})
        if os.path.exists(target) and old.get("size") == os.path.getsize(target) \
                and all(old.get(key) == value for key, value in facts.items()):
            kept[name] = old
            paths.append(target)
            continue
        problem = video_problem(path)
        if not problem:
            paths.append(os.path.abspath(path))
            continue
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise ToolError(
                "%s\nIf it plays elsewhere (MKV, WebM ...), it only has to become an MP4. With ffmpeg "
                "on this Mac (brew install ffmpeg) the same command does that by itself; OBS does it "
                "with File > Remux Recordings." % problem)
        say("macOS cannot open %s; making an MP4 of it with ffmpeg (only once) ..."
            % os.path.basename(path))
        os.makedirs(folder, exist_ok=True)
        with ending_on_sigterm():
            failed = _convert(ffmpeg, path, target)
        if failed:
            raise ToolError("%s\nffmpeg could not make an MP4 of it either: %s" % (problem, failed))
        kept[name] = dict(facts, size=os.path.getsize(target))
        _remember(folder, dict(before, **kept))       # a later one may fail; this one is done
        paths.append(target)
    if before or kept:
        for name in set(before) - set(kept):          # made from other recordings
            leftover = os.path.join(folder, name + ".mp4")
            if os.path.exists(leftover):
                os.remove(leftover)
        _remember(folder, kept)
    return paths


def _remember(folder: str, entries: Dict[str, Dict[str, object]]) -> None:
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "converted.json")
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(entries, handle, indent=1, ensure_ascii=False)
    os.replace(path + ".tmp", path)
