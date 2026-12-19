"""Evidence from the recordings: frames, crops, clips and loudness, through the Swift tools.

Everything here is resumable: files that already exist are kept, so running the pipeline
again only makes what is missing. Failures come back per item (a missing frame, a clip that
could not be cut) so the pipeline can list them in the coverage report and carry on.
"""
import os
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .model import Box
from .tools import EXIT_MEDIA, EXIT_NO_AUDIO, EXIT_OK, ToolError, run_tool


@dataclass
class GrabResult:
    """What a grab call produced: one path per time it could write, and the times it could not."""
    paths: Dict[int, str] = field(default_factory=dict)
    missing: List[int] = field(default_factory=list)
    problem: str = ""


@dataclass
class ClipRequest:
    """One clip: the output file and its segments as (video path, start ms, end ms)."""
    output: str
    segments: List[Tuple[str, int, int]]


@dataclass
class ClipResult:
    output: str
    ok: bool
    problem: str = ""


def frame_file_name(prefix: str, ms: int, suffix: str = "", fmt: str = "jpg") -> str:
    """The file name grab writes for one frame (the same rule as scan's frame names)."""
    return "%s_%08d%s.%s" % (prefix, ms, suffix, fmt)


def box_argument(box: Box) -> str:
    """A box as the tools expect it: "x1,y1,x2,y2"."""
    return ",".join("%.6g" % value for value in box)


def grab(video_path: str, prefix: str, times_ms: Sequence[int], out_dir: str,
         box: Optional[Box] = None, width: int = 0, fmt: str = "jpg", suffix: str = "",
         nearest: bool = False) -> GrabResult:
    """Write the frames named by `times_ms` (optionally cropped) into `out_dir`.

    One grab process handles all times. Frames that already exist are not made again.
    """
    result = GrabResult()
    wanted = sorted(set(int(ms) for ms in times_ms))
    if not wanted:
        return result
    os.makedirs(out_dir, exist_ok=True)
    handle = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
    try:
        handle.write("\n".join(str(ms) for ms in wanted) + "\n")
        handle.close()
        args = [video_path, out_dir, "--prefix", prefix, "--times-file", handle.name,
                "--format", fmt]
        if box is not None:
            args += ["--box", box_argument(box)]
        if width:
            args += ["--width", str(width)]
        if suffix:
            args += ["--suffix", suffix]
        if nearest:
            args.append("--nearest")
        process = run_tool("grab", args, allowed=(EXIT_OK, EXIT_MEDIA))
    finally:
        os.remove(handle.name)
    for ms in wanted:
        path = os.path.join(out_dir, frame_file_name(prefix, ms, suffix, fmt))
        if os.path.exists(path):
            result.paths[ms] = path
        else:
            result.missing.append(ms)
    if process.returncode != EXIT_OK:
        result.problem = process.stderr.strip()
    return result


def clips(requests: Sequence[ClipRequest]) -> List[ClipResult]:
    """Cut every requested clip that does not exist yet, in one clip process."""
    todo = [request for request in requests if not os.path.exists(request.output)]
    errors: Dict[str, str] = {}
    if todo:
        handle = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        try:
            for request in todo:
                os.makedirs(os.path.dirname(request.output) or ".", exist_ok=True)
                fields = [request.output] + ["%s:%d:%d" % segment for segment in request.segments]
                handle.write("\t".join(fields) + "\n")
            handle.close()
            process = run_tool("clip", ["--list", handle.name], allowed=(EXIT_OK, EXIT_MEDIA))
        finally:
            os.remove(handle.name)
        errors = _clip_errors(process.stderr)
    results = []
    for request in requests:
        if os.path.exists(request.output):
            results.append(ClipResult(request.output, True))
        else:
            name = os.path.basename(request.output)
            results.append(ClipResult(request.output, False,
                                      errors.get(name, "the clip could not be cut")))
    return results


def _clip_errors(stderr: str) -> Dict[str, str]:
    """The clip tool's error lines ("clip: <name>: <reason>") by clip file name."""
    errors = {}
    for line in stderr.splitlines():
        body = line.split(": ", 1)[1] if line.startswith("clip: ") else line
        name, _, reason = body.partition(": ")
        if reason:
            errors[name] = reason
    return errors


def audio(video_path: str, out_csv: str, window_ms: int) -> str:
    """Write the loudness of a recording to `out_csv`. Returns "written", "exists" or "no_audio"."""
    if os.path.exists(out_csv):
        return "exists"
    os.makedirs(os.path.dirname(out_csv) or ".", exist_ok=True)
    temporary = out_csv + ".tmp"
    process = run_tool("audio", [video_path, "--window", str(window_ms), "--out", temporary],
                       allowed=(EXIT_OK, EXIT_NO_AUDIO))
    if process.returncode == EXIT_NO_AUDIO:
        if os.path.exists(temporary):
            os.remove(temporary)
        return "no_audio"
    if not os.path.exists(temporary):
        raise ToolError("The audio tool finished but wrote no file for %s." % video_path)
    os.replace(temporary, out_csv)
    return "written"
