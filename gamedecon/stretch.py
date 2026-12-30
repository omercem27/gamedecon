"""What --out, --video, --from, --to and --box mean, for every command that looks at a part of a
recording (look, text, track): the read text of the folder, and the stretches asked for.
"""
import json
import os
import re
import shlex
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .data import FRAME_NAME, VIDEO_NUMBER, load_scan
from .model import Box, Frame, ScanData, VideoInfo

OCR_NAME = "ocr.jsonl"
RUN_NAME = "run.json"
CONVERTED_FOLDER = "converted"

# A mail address, also one that was read without its dot or with spaces in it. Accounts are named
# by one. "by @studio" is none.
_ADDRESS = re.compile(r"[^\s@]*\w@\w[^\s@]*|[^\s@]*\w\s?@\s?\w[^\s@]*\s?\.\s?\w+")


@dataclass(frozen=True)
class Stretch:
    """A part of one recording, in that recording's own time."""
    video: str
    start_ms: int
    end_ms: int

    @property
    def length_ms(self) -> int:
        return self.end_ms - self.start_ms


def read_text_of(out_dir: str) -> ScanData:
    """The text that `gamedecon read` wrote into the folder."""
    path = os.path.join(out_dir, OCR_NAME)
    if not os.path.exists(path):
        raise ValueError("There is no read text in %s. First run: python3 -m gamedecon read VIDEO "
                         "--out %s" % (out_dir, shlex.quote(out_dir)))
    scan = load_scan(path)
    if not scan.frames:
        raise ValueError("%s holds no frames. Read the recording again: python3 -m gamedecon read "
                         "VIDEO --out %s --fresh" % (path, shlex.quote(out_dir)))
    return scan


def recording_path(video: VideoInfo) -> str:
    """Where the recording lies. Raises ValueError when it is not there any more."""
    if not video.path or not os.path.exists(video.path):
        raise ValueError("The recording %s is not at %s any more. Put it back there to see its "
                         "pictures." % (video.name, video.path or "the place it was read from"))
    return video.path


def converted_recordings(out_dir: str) -> Dict[str, Dict[str, object]]:
    """The MP4 files that were made because macOS cannot open the recording, by its name."""
    path = os.path.join(out_dir, CONVERTED_FOLDER, "converted.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def replaced_recordings(out_dir: str, videos: Sequence[VideoInfo]) -> List[VideoInfo]:
    """The recordings at whose place another file lies now: its pictures would be shown with the
    times and the text of the old one. The date alone may change, when a file is copied."""
    try:
        with open(os.path.join(out_dir, RUN_NAME), encoding="utf-8") as handle:
            entries = json.load(handle).get("videos", [])
    except (OSError, ValueError):
        return []
    sizes = {entry["name"]: entry.get("size") for entry in entries}
    sizes.update((name, entry["size"]) for name, entry in converted_recordings(out_dir).items())
    return [video for video in videos
            if sizes.get(video.name) is not None and os.path.exists(video.path)
            and os.path.getsize(video.path) != sizes[video.name]]


def check_recordings(out_dir: str, videos: Sequence[VideoInfo]) -> None:
    """Stop when another file lies at the place of a recording."""
    for video in replaced_recordings(out_dir, videos):
        raise ValueError("The file %s is not the one whose text was read as %s: its size changed. "
                         "Put the old recording back, or read the new one into another folder."
                         % (video.path, video.name))


def seconds(ms: int) -> str:
    """A time as answers.json wants it: seconds, with one to three decimals ("12.5", "12.25",
    "1.125"), so that the copied number names the same frame."""
    text = "%.3f" % (ms / 1000.0)
    while text.endswith("0") and not text.endswith(".0"):
        text = text[:-1]
    return text


def typed_moment(text: str) -> Tuple[Optional[str], int]:
    """A moment as the agent types it, always in seconds: "754.5", "12:34.5", with the recording in
    front "v2:754.5" or "v2:12:34.5"; or a frame name. Returns (recording or None, ms in it)."""
    head, _, rest = text.strip().partition(":")
    named = head if rest and VIDEO_NUMBER.match(head) else None
    time = (rest if named else text).strip()
    frame = FRAME_NAME.match(time if time.endswith(".jpg") else time + ".jpg")
    if frame:
        return named or frame.group("video"), int(frame.group("ms"))
    try:
        total = 0.0
        for part in time.split(":"):
            total = total * 60 + float(part)
        return named, int(round(total * 1000))
    except ValueError:
        raise ValueError("%r is not a time. Write seconds (754.5) or minutes:seconds (12:34.5), with "
                         "several recordings the name in front (v2:754.5)." % text)


def parse_box(text: str) -> Box:
    """What --box says: x1,y1,x2,y2 in fractions of the frame."""
    try:
        values = tuple(float(part) for part in text.split(","))
    except ValueError:
        values = ()
    if len(values) != 4 or not (0 <= values[0] < values[2] <= 1 and 0 <= values[1] < values[3] <= 1):
        raise ValueError("--box needs four numbers from 0 to 1 as x1,y1,x2,y2, for example "
                         "0.1,0.88,0.25,0.95")
    return values  # type: ignore[return-value]


def without_addresses(text: str) -> str:
    """A text of the screen as it may be printed: mail addresses belong to a person, not to the
    game."""
    return _ADDRESS.sub("(an address)", text)


def frames_of(frames: Sequence[Frame], part: Stretch) -> List[Frame]:
    """The sampled frames of a stretch; of a single moment the frame on screen then."""
    mine = [frame for frame in frames if frame.video == part.video]
    inside = [frame for frame in mine if part.start_ms <= frame.ms <= part.end_ms]
    return inside or [frame for frame in mine if frame.ms <= part.start_ms][-1:]


def command(name: str, out_dir: str, options: str = "") -> str:
    """A command line the agent can copy."""
    return ("python3 -m gamedecon %s --out %s %s" % (name, shlex.quote(out_dir), options)).strip()


def chosen_stretches(scan: ScanData, video: str = "", start: str = "", end: str = ""
                     ) -> List[Stretch]:
    """The stretches that --video, --from and --to name, one per recording.

    Nothing given: every recording. A time counts in `video`, or in v1. It may also name its
    recording itself ("v2:12.5"), so that a stretch can run over several recordings.
    """
    videos = {item.name: item for item in scan.videos}
    names = list(videos)
    if video:
        _check_recording(videos, "", video)
    if not start and not end:
        return [Stretch(name, 0, videos[name].duration_ms)
                for name in ([video] if video else names)]
    start_video, start_ms = typed_moment(start) if start else (None, 0)
    end_video, end_ms = typed_moment(end) if end else (None, -1)
    first = start_video or (end_video if not start else None) or video or names[0]
    last = end_video or first
    for name in (first, last):
        _check_recording(videos, video, name)
    if not end:
        end_ms = videos[last].duration_ms
    if not 0 <= start_ms < videos[first].duration_ms:
        raise ValueError("%s s is outside %s, which is %s s long."
                         % (seconds(start_ms), first, seconds(videos[first].duration_ms)))
    if (names.index(last), end_ms) < (names.index(first), start_ms):
        raise ValueError("The stretch ends (%s, %s s) before it starts (%s, %s s)."
                         % (last, seconds(end_ms), first, seconds(start_ms)))
    return [Stretch(name, start_ms if name == first else 0,
                    min(end_ms, videos[name].duration_ms) if name == last
                    else videos[name].duration_ms)
            for name in names[names.index(first):names.index(last) + 1]]


def _check_recording(videos: Dict[str, VideoInfo], asked: str, name: str) -> None:
    if name not in videos:
        raise ValueError("There is no recording %r in this folder (there is %s)."
                         % (name, ", ".join(videos)))
    if asked and name != asked:
        raise ValueError("--video says %s, but a time names %s." % (asked, name))
