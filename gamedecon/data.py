"""Loading ocr.jsonl, the raw text evidence of a run, and writing times for people.

ocr.jsonl has one line per sampling instant of each video, plus (from version 2 on) a header
line that says how the video was read and a "done" line when the video was read completely.
`load_scan` turns it into frames that know their place in the whole session and how much
time each one stands for. Anything in the file that cannot be used is listed in plain words
in `ScanData.problems`; nothing is dropped without a trace.
"""
import json
import re
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .model import Frame, ScanData, Text, VideoInfo

FRAME_NAME = re.compile(r"^(?P<video>.+)_(?P<ms>\d+)\.jpg$")
VIDEO_NUMBER = re.compile(r"^v(\d+)$")

# A file boundary whose recorded start lies more than this before the end of the previous
# file cannot be right (clocks differ, or the dates are file dates), so the gap is unknown.
IMPLAUSIBLE_OVERLAP_MS = 1000

MS_PER_TENTH = 100
TENTHS_PER_MINUTE = 600


class ScanFileError(Exception):
    """ocr.jsonl cannot be read at all. The message says what to do."""


def timecode(ms: int) -> str:
    """A time as "M:SS.s", for people to read.

    Built from whole tenths rounded half up, with carry, so 59.96 s is "1:00.0" (not
    "0:60.0"). The frame name, not this text, is the exact key of a moment.
    """
    tenths = (int(ms) + MS_PER_TENTH // 2) // MS_PER_TENTH
    minutes, rest = divmod(tenths, TENTHS_PER_MINUTE)
    return "%d:%02d.%d" % (minutes, rest // 10, rest % 10)


def parse_moment(text: str) -> Tuple[Optional[str], int]:
    """Read a moment as typed by the owner: "12:34.5", "754.5", "v1:12500" or a frame name.

    Returns (video name or None, milliseconds in that video).
    """
    text = text.strip()
    name = FRAME_NAME.match(text if text.endswith(".jpg") else text + ".jpg")
    if name and "_" in text:
        return name.group("video"), int(name.group("ms"))
    if ":" in text:
        head, _, tail = text.rpartition(":")
        if VIDEO_NUMBER.match(head) and tail.isdigit():
            return head, int(tail)
    try:
        seconds = 0.0
        for part in text.split(":"):
            seconds = seconds * 60 + float(part)
    except ValueError:
        raise ValueError("%r is not a time. Write it like 12:34.5 (minutes:seconds), v1:12500 "
                         "(video and milliseconds) or as a frame name like v1_00012500.jpg."
                         % text)
    return None, int(round(seconds * 1000))


def video_sort_key(name: str) -> Tuple[int, str]:
    """Videos are ordered v1, v2, ..., v10 by number, never by text."""
    number = VIDEO_NUMBER.match(name)
    return (int(number.group(1)), "") if number else (10 ** 9, name)


def _parse_text(item: List[object]) -> Text:
    """One text item: [text, x, y, w, h, confidence(, region(, clipped))]."""
    region = str(item[6]) if len(item) > 6 else ""
    clipped = bool(item[7]) if len(item) > 7 else False
    return Text(str(item[0]), float(item[1]), float(item[2]), float(item[3]), float(item[4]),
                float(item[5]), region, clipped)


def _parse_time(text: str) -> Optional[datetime]:
    """An ISO 8601 time as written by scan, or None."""
    try:
        return datetime.strptime(text.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


class _Loader:
    """Reads the lines of one ocr.jsonl and keeps what it learns."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.videos: Dict[str, VideoInfo] = {}
        self.frames: List[Frame] = []
        self.problems: List[str] = []
        self.seen: Dict[Tuple[str, int], bool] = {}
        self.has_headers = False

    def video(self, name: str) -> VideoInfo:
        if name not in self.videos:
            self.videos[name] = VideoInfo(name=name)
        return self.videos[name]

    def read(self) -> None:
        try:
            handle = open(self.path, encoding="utf-8")
        except OSError as error:
            raise ScanFileError("Cannot read %s (%s). Run `python3 -m gamedecon run` first, or "
                                "check the --out folder." % (self.path, error.strerror))
        with handle:
            for number, line in enumerate(handle, 1):
                if line.strip():
                    self.read_line(number, line)

    def read_line(self, number: int, line: str) -> None:
        try:
            data = json.loads(line)
        except ValueError:
            self.problems.append("Line %d of %s is not complete JSON and was skipped (a scan "
                                 "that stopped mid-line leaves this)." % (number, self.path))
            return
        if "scan" in data:
            self.read_header(data["scan"])
        elif "done" in data:
            self.read_done(data["done"])
        elif "f" in data:
            self.read_frame(number, data)
        else:
            self.problems.append("Line %d of %s has no frame, header or done entry and was "
                                 "skipped." % (number, self.path))

    def read_header(self, header: Dict[str, object]) -> None:
        self.has_headers = True
        video = self.video(str(header["video"]))
        video.settings = dict(header)
        video.path = str(header.get("path", ""))
        video.duration_ms = int(header.get("duration_ms", 0))
        video.start_ms = int(header.get("start_ms", 0))
        video.end_ms = int(header.get("end_ms", video.duration_ms))
        video.recorded = str(header.get("recorded", ""))
        video.recorded_source = str(header.get("recorded_source", ""))
        video.native_width = int(header.get("native_width", 0))
        video.native_height = int(header.get("native_height", 0))
        video.native_fps = float(header.get("native_fps", 0.0))
        video.frame_width = int(header.get("frame_width", 0))
        video.frame_height = int(header.get("frame_height", 0))
        fps = float(header.get("fps", 0))
        video.step_ms = int(round(1000.0 / fps)) if fps > 0 else 0

    def read_done(self, done: Dict[str, object]) -> None:
        video = self.video(str(done["video"]))
        video.complete = True
        video.lines = int(done.get("lines", 0))
        video.read = int(done.get("read", 0))
        video.copied = int(done.get("copied", 0))
        video.errors = int(done.get("errors", 0))
        video.stored_frames = int(done.get("stored_frames", 0))
        video.longest_hold_ms = int(done.get("longest_hold_ms", 0))
        video.scan_seconds = float(done.get("seconds", 0.0))

    def read_frame(self, number: int, data: Dict[str, object]) -> None:
        match = FRAME_NAME.match(str(data["f"]))
        if not match:
            self.problems.append("Line %d of %s names a frame %r that does not follow the "
                                 "<video>_<milliseconds>.jpg rule; skipped."
                                 % (number, self.path, data["f"]))
            return
        name, ms = match.group("video"), int(match.group("ms"))
        if (name, ms) in self.seen:
            self.problems.append("Frame %s appears twice in %s; the first line was kept."
                                 % (data["f"], self.path))
            return
        self.seen[(name, ms)] = True
        self.video(name)
        try:
            texts = [_parse_text(item) for item in data.get("t", [])]
        except (IndexError, TypeError, ValueError):
            self.problems.append("Line %d of %s has a text entry in an unknown shape; the frame "
                                 "was kept without text." % (number, self.path))
            texts = []
            data["err"] = data.get("err") or "text entries could not be read"
        self.frames.append(Frame(
            file=str(data["f"]), video=name, ms=ms, texts=texts, error=str(data.get("err", "")),
            copied_regions=[str(region) for region in data.get("c", [])],
            audit_mismatches=[str(region) for region in data.get("audit", [])]))

    def finish(self) -> ScanData:
        ordered = sorted(self.videos.values(), key=lambda video: video_sort_key(video.name))
        self.frames.sort(key=lambda frame: (video_sort_key(frame.video), frame.ms))
        by_video: Dict[str, List[Frame]] = {video.name: [] for video in ordered}
        for frame in self.frames:
            by_video[frame.video].append(frame)
        for index, video in enumerate(ordered):
            video.index = index
            self.complete_video(video, by_video[video.name])
        self.place_in_session(ordered)
        return ScanData(frames=self.frames, videos=ordered, problems=self.problems)

    def complete_video(self, video: VideoInfo, frames: List[Frame]) -> None:
        """Fill what a version-1 file does not say, and the time each line stands for."""
        if not video.settings:
            self.estimate_without_header(video, frames)
        elif not video.complete:
            self.problems.append("The text of %s was not read to the end (the scan stopped "
                                 "early); only %d frames are available." % (video.name, len(frames)))
        if video.complete and video.lines and video.lines != len(frames):
            self.problems.append("%s should have %d frames but ocr.jsonl holds %d."
                                 % (video.name, video.lines, len(frames)))
        end = video.end_ms if video.settings else video.duration_ms
        if not video.complete and frames:
            end = frames[-1].ms + video.step_ms
        for frame, following in zip(frames, frames[1:] + [None]):
            stop = following.ms if following is not None else max(end, frame.ms)
            frame.duration_ms = stop - frame.ms

    def estimate_without_header(self, video: VideoInfo, frames: List[Frame]) -> None:
        gaps = Counter(b.ms - a.ms for a, b in zip(frames, frames[1:]) if b.ms > a.ms)
        video.step_ms = gaps.most_common(1)[0][0] if gaps else 0
        last = frames[-1].ms if frames else 0
        video.duration_ms = video.end_ms = last + video.step_ms
        video.complete = True
        video.lines = len(frames)
        if not self.has_headers:
            self.problems.append("ocr.jsonl was written by GameDecon 0.1, which does not record "
                                 "the length of %s; it was taken as %s." % (video.name,
                                                                            timecode(video.duration_ms)))

    def place_in_session(self, videos: List[VideoInfo]) -> None:
        """Session offsets, session times, and the pause between consecutive files."""
        offsets: Dict[str, int] = {}
        offset = 0
        previous: Optional[VideoInfo] = None
        for video in videos:
            video.offset_ms = offset
            offsets[video.name] = offset
            video.gap_before_ms = self.gap_between(previous, video)
            offset += video.duration_ms
            previous = video
        for frame in self.frames:
            frame.session_ms = offsets[frame.video] + frame.ms

    @staticmethod
    def gap_between(previous: Optional[VideoInfo], video: VideoInfo) -> Optional[int]:
        """The pause between two recording files, when both start times are trustworthy."""
        if previous is None:
            return None
        if previous.recorded_source != "metadata" or video.recorded_source != "metadata":
            return None
        start_previous = _parse_time(previous.recorded)
        start = _parse_time(video.recorded)
        if start_previous is None or start is None:
            return None
        gap = int(round((start - start_previous).total_seconds() * 1000)) - previous.duration_ms
        return gap if gap >= -IMPLAUSIBLE_OVERLAP_MS else None


def load_scan(path: str) -> ScanData:
    """Read ocr.jsonl (version 1 or 2) into frames ordered by (video, time).

    Raises ScanFileError when the file cannot be opened; everything smaller is reported in
    `ScanData.problems` instead.
    """
    loader = _Loader(path)
    loader.read()
    return loader.finish()
