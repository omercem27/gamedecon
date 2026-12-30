"""Loading ocr.jsonl, the text that was read from the recordings, and writing times for people.

ocr.jsonl has for each video a header line that says how it was read, one line per sampling
instant, and a "done" line when it was read to the end.
`load_scan` turns it into frames that know their place in the whole session and how much
time each one stands for. Anything in the file that cannot be used is listed in plain words
in `ScanData.problems`; nothing is dropped without a trace.
"""
import json
import re
from typing import Dict, List, Set, Tuple

from .model import Frame, ScanData, Text, VideoInfo

FRAME_NAME = re.compile(r"^(?P<video>.+)_(?P<ms>\d+)\.jpg$")
VIDEO_NUMBER = re.compile(r"^v(\d+)$")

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


def video_sort_key(name: str) -> Tuple[int, str]:
    """Videos are ordered v1, v2, ..., v10 by number, never by text."""
    number = VIDEO_NUMBER.match(name)
    return (int(number.group(1)), "") if number else (10 ** 9, name)


def _parse_text(item: List[object]) -> Text:
    """One text item: [text, x, y, w, h, confidence]; where only parts of the frame were read
    (until version 0.3), also the name of the part and whether the text touches its edge."""
    return Text(str(item[0]), float(item[1]), float(item[2]), float(item[3]), float(item[4]),
                float(item[5]), clipped=len(item) > 7 and bool(item[7]))


class _Loader:
    """Reads the lines of one ocr.jsonl and keeps what it learns."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.videos: Dict[str, VideoInfo] = {}
        self.frames: List[Frame] = []
        self.problems: List[str] = []
        self.seen: Set[Tuple[str, int]] = set()
        self.headers: Set[str] = set()

    def video(self, name: str) -> VideoInfo:
        if name not in self.videos:
            self.videos[name] = VideoInfo(name=name)
        return self.videos[name]

    def read(self) -> None:
        try:
            handle = open(self.path, encoding="utf-8")
        except OSError as error:
            raise ScanFileError("Cannot read %s (%s). Run `python3 -m gamedecon read` first, or "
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
        video = self.video(str(header["video"]))
        self.headers.add(video.name)
        video.path = str(header.get("path", ""))
        video.duration_ms = int(header.get("duration_ms", 0))
        video.start_ms = int(header.get("start_ms", 0))
        video.end_ms = int(header.get("end_ms", video.duration_ms))
        video.recorded = str(header.get("recorded", ""))
        video.native_width = int(header.get("native_width", 0))
        video.native_height = int(header.get("native_height", 0))
        fps = float(header.get("fps", 0))
        video.step_ms = int(round(1000.0 / fps)) if fps > 0 else 0

    def read_done(self, done: Dict[str, object]) -> None:
        video = self.video(str(done["video"]))
        video.complete = True
        video.lines = int(done.get("lines", 0))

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
        self.seen.add((name, ms))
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
            copied=bool(data.get("c"))))

    def finish(self) -> ScanData:
        ordered = sorted(self.videos.values(), key=lambda video: video_sort_key(video.name))
        self.frames.sort(key=lambda frame: (video_sort_key(frame.video), frame.ms))
        by_video: Dict[str, List[Frame]] = {video.name: [] for video in ordered}
        for frame in self.frames:
            by_video[frame.video].append(frame)
        for video in ordered:
            self.complete_video(video, by_video[video.name])
        self.place_in_session(ordered)
        return ScanData(frames=self.frames, videos=ordered, problems=self.problems)

    def complete_video(self, video: VideoInfo, frames: List[Frame]) -> None:
        """Compare the video with what the file says about it, and give each line the time it
        stands for."""
        if video.name not in self.headers:
            raise ScanFileError("%s does not say how %s was read. Read the recording again, into a "
                                "new --out folder: python3 -m gamedecon read VIDEO --out FOLDER"
                                % (self.path, video.name))
        if not video.complete:
            self.problems.append("The text of %s was not read to the end (the scan stopped "
                                 "early); only %d frames are available." % (video.name, len(frames)))
        if video.complete and video.lines and video.lines != len(frames):
            self.problems.append("%s should have %d frames but ocr.jsonl holds %d."
                                 % (video.name, video.lines, len(frames)))
        end = video.end_ms
        if not video.complete and frames:
            end = frames[-1].ms + video.step_ms
        for frame, following in zip(frames, frames[1:] + [None]):
            stop = following.ms if following is not None else max(end, frame.ms)
            frame.duration_ms = stop - frame.ms

    def place_in_session(self, videos: List[VideoInfo]) -> None:
        """Where every video and every frame lies in the session."""
        offsets: Dict[str, int] = {}
        offset = 0
        for video in videos:
            video.offset_ms = offsets[video.name] = offset
            offset += video.duration_ms
        for frame in self.frames:
            frame.session_ms = offsets[frame.video] + frame.ms


def load_scan(path: str) -> ScanData:
    """Read ocr.jsonl into frames ordered by (video, time).

    Raises ScanFileError when the file cannot be opened or has no header for a video; everything
    smaller is reported in `ScanData.problems` instead.
    """
    loader = _Loader(path)
    loader.read()
    return loader.finish()
