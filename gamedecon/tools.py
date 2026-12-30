"""Building and running the Swift tools, and reading the text of whole recordings with them.

The heavy lifting (decoding video, recognising text, cutting clips) is done by small Swift
programs in swift/, compiled into bin/ on first use. This module is the only place that
builds or starts them, so every caller gets the same plain-language errors.

Reading text is the slow step. Apple's text recognition works on one queue per process
(measured: one thread is as fast as ten), so `scan_videos` cuts every video into time
slices on whole sampling instants and runs one serial `scan` process per slice, several at
a time. When all slices of a video are finished they are merged into ocr.jsonl. The merged
file has exactly the lines a single scan would write, because the sampling instants never
move. Each slice file is itself resumable, so an interrupted run continues where it stopped.
"""
import contextlib
import fcntl
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin")
SWIFT = os.path.join(ROOT, "swift")
SWIFT_COMMON = os.path.join(SWIFT, "common")
SWIFT_COMPILER = ["swiftc", "-O"]  # the same command as the Makefile

# Exit codes shared by all Swift tools (swift/common/Failure.swift).
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_SETTINGS_MISMATCH = 2
EXIT_MEDIA = 3
EXIT_NO_AUDIO = 4

# A slice shorter than this is not worth its own process: starting one and loading the
# recognition model takes 0.15-0.45 s (measured in the OCR probe).
MIN_SLICE_MS = 10000
DEFAULT_JOBS = 4               # measured best on an M4: 4 processes gave 3.0x, 8 no more
PROGRESS_INTERVAL_S = 10.0     # how often the terminal hears about a long scan
POLL_INTERVAL_S = 0.2

PARTS_FOLDER = "scan-parts"
PLAN_FILE = "plan.json"


class ToolError(Exception):
    """A Swift tool could not be built or failed. The message is meant for the owner."""


# --- Building and running -----------------------------------------------------------------

def tool_sources(name: str) -> List[str]:
    """The Swift files a tool is compiled from: the shared helpers and its own main.swift."""
    main = os.path.join(SWIFT, name, "main.swift")
    if not os.path.exists(main):
        raise ToolError("GameDecon has no tool called %r (looked for %s)." % (name, main))
    return sorted(glob.glob(os.path.join(SWIFT_COMMON, "*.swift"))) + [main]


def tool_is_outdated(name: str) -> bool:
    """True when the compiled tool is missing or older than any of its sources."""
    exe = os.path.join(BIN, name)
    if not os.path.exists(exe):
        return True
    built = os.path.getmtime(exe)
    return any(os.path.getmtime(source) > built for source in tool_sources(name))


_building = threading.Lock()


def build_tool(name: str) -> str:
    """Return the path of a compiled Swift tool, compiling it first when needed.

    Compiling needs the Xcode command line tools; without them the owner gets the one
    command that installs them. Threads and other commands that need the same tool wait for the
    one that compiles it, and a tool is put into its place in one step, so none is started or
    overwritten half-written.
    """
    exe = os.path.join(BIN, name)
    if not tool_is_outdated(name):
        return exe
    os.makedirs(BIN, exist_ok=True)
    with _building:
        folder = os.open(BIN, os.O_RDONLY)
        try:
            fcntl.flock(folder, fcntl.LOCK_EX)
            if tool_is_outdated(name):
                _compile(name, exe)
        finally:
            os.close(folder)               # this also gives the lock back
    return exe


def _compile(name: str, exe: str) -> None:
    if shutil.which("swiftc") is None:
        raise ToolError("The Swift compiler is missing. Install the Xcode command line tools "
                        "with: xcode-select --install")
    print("Building the %s tool (only needed once) ..." % name, flush=True)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=BIN) as folder:
        built = os.path.join(folder, name)
        result = subprocess.run(SWIFT_COMPILER + tool_sources(name) + ["-o", built],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                universal_newlines=True)
        if result.returncode != 0:
            raise ToolError("Building the %s tool failed:\n%s" % (name, result.stdout.strip()))
        os.replace(built, exe)


def explain_failure(name: str, code: int, stderr: str) -> str:
    """Turn a tool's exit code and error output into a message for the owner."""
    details = stderr.strip() or "(it printed nothing)"
    if code < 0:
        return "The %s tool crashed (signal %d). Its last words:\n%s" % (name, -code, details)
    if code not in (EXIT_USAGE, EXIT_SETTINGS_MISMATCH, EXIT_MEDIA, EXIT_NO_AUDIO):
        return "The %s tool stopped unexpectedly (exit code %d):\n%s" % (name, code, details)
    return details


def run_tool(name: str, args: Sequence[str], allowed: Sequence[int] = (EXIT_OK,)
             ) -> subprocess.CompletedProcess:
    """Run a Swift tool to completion and return its result.

    An exit code outside `allowed` raises ToolError with the tool's own message, which is
    written for the owner.
    """
    exe = build_tool(name)
    result = subprocess.run([exe] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True)
    if result.returncode not in allowed:
        raise ToolError(explain_failure(name, result.returncode, result.stderr))
    return result


# --- Scan settings and slices -------------------------------------------------------------

@dataclass
class ScanSettings:
    """How text is read. The defaults are the complete baseline (see `gamedecon verify`)."""
    fps: float = 4.0
    width: int = 0
    lang: str = "en-US"
    fast: bool = False
    regions_file: str = ""
    skip_unchanged: bool = False
    audit_ms: int = 2000
    changes: float = 0.0

    def arguments(self) -> List[str]:
        """The scan command-line options for these settings."""
        args = ["--fps", _number_text(self.fps), "--width", str(self.width),
                "--lang", self.lang]
        if self.fast:
            args.append("--fast")
        if self.regions_file:
            args += ["--regions-file", self.regions_file]
        if self.skip_unchanged:
            args += ["--skip-unchanged", "--audit-ms", str(self.audit_ms)]
        if self.changes:
            args += ["--changes", _number_text(self.changes)]
        return args


def _number_text(value: float) -> str:
    """A number as the tools expect it: "4" rather than "4.0"."""
    return str(int(value)) if float(value).is_integer() else str(value)


@dataclass
class Slice:
    """One time slice of one video, scanned by one process into its own part file."""
    prefix: str
    number: int
    start_ms: int
    end_ms: int
    part: str
    instants: int  # lines this slice will write (0 when unknown: --fps 0)


@dataclass
class VideoScan:
    """One video of the session and its header as scan would write it."""
    prefix: str
    path: str
    header: Dict[str, object] = field(default_factory=dict)

    @property
    def duration_ms(self) -> int:
        return int(self.header["duration_ms"])


def sampling_instant(index: int, fps: float) -> int:
    """The time of sampling instant `index` in ms; the same rule as swift/common/FrameTime.swift."""
    return int(index * 1000.0 / fps + 0.5)


def instant_count(duration_ms: int, fps: float) -> int:
    """How many sampling instants lie before `duration_ms`."""
    count = int(duration_ms * fps / 1000.0)
    while sampling_instant(count, fps) < duration_ms:
        count += 1
    while count > 0 and sampling_instant(count - 1, fps) >= duration_ms:
        count -= 1
    return count


def plan_slices(prefix: str, duration_ms: int, fps: float, jobs: int, parts_dir: str) -> List[Slice]:
    """Cut one video into at most `jobs` slices whose edges are sampling instants.

    Slices shorter than MIN_SLICE_MS are not made: a short video is read by one process.
    """
    pieces = max(1, min(jobs, duration_ms // MIN_SLICE_MS))
    if fps <= 0:
        edges = [duration_ms * number // pieces for number in range(pieces + 1)]
        counts = [0] * pieces
    else:
        total = instant_count(duration_ms, fps)
        indices = [total * number // pieces for number in range(pieces + 1)]
        edges = [sampling_instant(index, fps) for index in indices[:-1]] + [duration_ms]
        counts = [indices[number + 1] - indices[number] for number in range(pieces)]
    slices = []
    for number in range(pieces):
        part = os.path.join(parts_dir, "%s_%d.jsonl" % (prefix, number + 1))
        slices.append(Slice(prefix, number + 1, edges[number], edges[number + 1], part,
                            counts[number]))
    return slices


def slice_arguments(item: Slice, video: VideoScan, settings: ScanSettings, jobs_total: int
                    ) -> List[str]:
    """The scan command line for one slice."""
    args = [video.path, item.part, "--prefix", item.prefix] + settings.arguments()
    if jobs_total > 1 or item.start_ms > 0 or item.end_ms < video.duration_ms:
        args += ["--start", "%.3f" % (item.start_ms / 1000.0),
                 "--end", "%.3f" % (item.end_ms / 1000.0)]
    return args


# --- Reading part files and merging -------------------------------------------------------

def read_json_lines(path: str) -> List[Dict[str, object]]:
    """The complete JSON lines of a file (an unfinished last line is ignored)."""
    if not os.path.exists(path):
        return []
    lines = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if not line.endswith("\n"):
                break
            if line.strip():
                lines.append(json.loads(line))
    return lines


def done_videos(ocr_path: str) -> Dict[str, Dict[str, object]]:
    """The videos whose scan is complete in ocr.jsonl, with their done lines."""
    done = {}
    for line in read_json_lines(ocr_path):
        if "done" in line:
            done[str(line["done"]["video"])] = line["done"]
    return done


def merged_done(prefix: str, parts: Sequence[List[Dict[str, object]]]) -> Dict[str, object]:
    """One done line for a whole video from the done lines of its slices."""
    total: Dict[str, object] = {"video": prefix}
    for key in ("lines", "read", "copied", "errors", "stored_frames", "ocr_calls"):
        total[key] = sum(int(_done_of(lines).get(key, 0)) for lines in parts)
    total["longest_hold_ms"] = max(int(_done_of(lines).get("longest_hold_ms", 0))
                                   for lines in parts)
    total["seconds"] = round(sum(float(_done_of(lines).get("seconds", 0.0)) for lines in parts), 1)
    total["slices"] = len(parts)
    return total


def _done_of(lines: List[Dict[str, object]]) -> Dict[str, object]:
    for line in lines:
        if "done" in line:
            return line["done"]  # type: ignore[return-value]
    return {}


def merge_parts(video: VideoScan, slices: Sequence[Slice], ocr_path: str) -> int:
    """Append one finished video (header, every line in time order, done) to ocr.jsonl.

    The file is rewritten through a temporary copy, so a crash leaves either the old or the
    new file, never half a video. Returns the number of frame lines added.
    """
    parts = [read_json_lines(item.part) for item in slices]
    frames: List[Dict[str, object]] = []
    for lines in parts:
        frames += [line for line in lines if "f" in line]
    new_lines = [{"scan": video.header}] + frames + [{"done": merged_done(video.prefix, parts)}]
    temporary = ocr_path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        if os.path.exists(ocr_path):
            with open(ocr_path, encoding="utf-8") as old:
                shutil.copyfileobj(old, handle)
        for line in new_lines:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    os.replace(temporary, ocr_path)
    for item in slices:
        os.remove(item.part)
        if os.path.exists(item.part + ".log"):
            os.remove(item.part + ".log")
    return len(frames)


def part_is_done(item: Slice) -> bool:
    """True when a slice's part file ends with its done line."""
    return any("done" in line for line in read_json_lines(item.part))


def part_line_count(item: Slice) -> int:
    """Frame lines already written to a slice's part file (for progress)."""
    if not os.path.exists(item.part):
        return 0
    with open(item.part, encoding="utf-8") as handle:
        return sum(1 for line in handle if line.startswith('{"f"'))


# --- Running all slices -------------------------------------------------------------------

_reading: Dict[str, int] = {}      # the folders this process reads into, with their open handle


@contextlib.contextmanager
def reading_lock(out_dir: str) -> Iterator[int]:
    """Only one command at a time may read recordings into a folder. The scan processes inherit
    the lock (the handle is given to them), so it also holds while some of them are left over from
    a command that was killed. It ends with the last of them; no file is left behind."""
    folder = os.path.realpath(out_dir)
    if folder in _reading:
        yield _reading[folder]
        return
    os.makedirs(folder, exist_ok=True)
    handle = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ToolError("Another command is reading recordings into %s (or its last processes are "
                            "still running). Wait until it is finished; if you stopped it, wait a "
                            "few minutes and run this again: it goes on where that one stopped."
                            % out_dir)
        _reading[folder] = handle
        yield handle
    finally:
        _reading.pop(folder, None)
        os.close(handle)


@contextlib.contextmanager
def _ending_on_sigterm() -> Iterator[None]:
    """`kill` ends the command like Ctrl-C: the scan processes are stopped too."""
    def stop(number: int, frame: object) -> None:
        raise KeyboardInterrupt
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    before = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def describe_video(prefix: str, path: str, settings: ScanSettings) -> VideoScan:
    """Ask scan for the header it would write for the whole video."""
    if not os.path.exists(path):
        raise ToolError("Cannot find the recording %s. Check the path and try again." % path)
    result = run_tool("scan", [path, os.devnull, "--prefix", prefix, "--describe"]
                      + settings.arguments())
    header = json.loads(result.stdout.strip().splitlines()[-1])["scan"]
    return VideoScan(prefix=prefix, path=path, header=header)


def _check_plan(parts_dir: str, plan: Dict[str, object], say: Callable[[str], None]) -> None:
    """Discard unfinished part files that were made with a different slice plan."""
    plan_path = os.path.join(parts_dir, PLAN_FILE)
    if os.path.exists(plan_path):
        with open(plan_path, encoding="utf-8") as handle:
            old = json.load(handle)
        if old != plan:
            say("The earlier, unfinished scan was cut into different slices; "
                "starting those slices again.")
            for path in glob.glob(os.path.join(parts_dir, "*.jsonl*")):
                os.remove(path)
    os.makedirs(parts_dir, exist_ok=True)
    temporary = plan_path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(plan, handle, indent=1)
    os.replace(temporary, plan_path)


def _format_seconds(seconds: float) -> str:
    seconds = int(round(seconds))
    return "%d:%02d" % (seconds // 60, seconds % 60)


class _Progress:
    """Prints how far the scan is, every PROGRESS_INTERVAL_S seconds."""

    def __init__(self, slices: Sequence[Slice], say: Callable[[str], None]) -> None:
        self.slices = list(slices)
        self.total = sum(item.instants for item in slices)
        self.say = say
        self.started = time.time()
        self.first_count = self.count()
        self.last_print = self.started

    def count(self) -> int:
        return sum(part_line_count(item) for item in self.slices)

    def tick(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last_print < PROGRESS_INTERVAL_S:
            return
        self.last_print = now
        done = self.count()
        elapsed = now - self.started
        if self.total <= 0:
            self.say("Reading text: %d frames, %s elapsed" % (done, _format_seconds(elapsed)))
            return
        line = "Reading text: %d%% (%d of %d frames), %s elapsed" % (
            100 * done // self.total, done, self.total, _format_seconds(elapsed))
        new = done - self.first_count
        if new > 0 and done < self.total:
            line += ", about %s left" % _format_seconds(elapsed * (self.total - done) / new)
        self.say(line)


def _start_slice(item: Slice, video: VideoScan, settings: ScanSettings, jobs_total: int
                 ) -> Tuple[subprocess.Popen, object]:
    lock = _reading.get(os.path.realpath(os.path.dirname(os.path.dirname(item.part))))
    log = open(item.part + ".log", "w", encoding="utf-8")
    process = subprocess.Popen([build_tool("scan")] + slice_arguments(item, video, settings,
                                                                      jobs_total),
                               stdout=subprocess.DEVNULL, stderr=log,
                               pass_fds=() if lock is None else (lock,))
    return process, log


def _slice_failure(item: Slice, code: int) -> ToolError:
    with open(item.part + ".log", encoding="utf-8") as handle:
        message = handle.read()
    return ToolError("Reading the text of %s (from %s s to %s s) failed. %s" % (
        item.prefix, item.start_ms / 1000.0, item.end_ms / 1000.0,
        explain_failure("scan", code, message)))


def run_slices(slices: Sequence[Slice], videos: Dict[str, VideoScan], settings: ScanSettings,
               jobs: int, say: Callable[[str], None]) -> None:
    """Run every unfinished slice, at most `jobs` processes at a time."""
    waiting = [item for item in slices if not part_is_done(item)]
    running: List[Tuple[Slice, subprocess.Popen, object]] = []
    progress = _Progress(slices, say)
    try:
        while waiting or running:
            while waiting and len(running) < jobs:
                item = waiting.pop(0)
                process, log = _start_slice(item, videos[item.prefix], settings, len(slices))
                running.append((item, process, log))
            time.sleep(POLL_INTERVAL_S)
            still_running = []
            for item, process, log in running:
                code = process.poll()
                if code is None:
                    still_running.append((item, process, log))
                    continue
                log.close()
                if code != EXIT_OK:
                    raise _slice_failure(item, code)
            running = still_running
            progress.tick()
    finally:
        for _, process, log in running:
            process.terminate()
            process.wait()
            log.close()
    progress.tick(force=True)


def scan_videos(videos: Sequence[Tuple[str, str]], out_dir: str, settings: ScanSettings,
                jobs: int = DEFAULT_JOBS, say: Callable[[str], None] = print) -> bool:
    """Read the text of every video into OUT/ocr.jsonl. Returns False when there was nothing
    left to read.

    `videos` is a list of (prefix, path). Videos already complete in ocr.jsonl are skipped;
    unfinished slices continue where they stopped.
    """
    with reading_lock(out_dir), _ending_on_sigterm():
        return _scan_videos(videos, out_dir, settings, jobs, say)


def _scan_videos(videos: Sequence[Tuple[str, str]], out_dir: str, settings: ScanSettings,
                 jobs: int, say: Callable[[str], None]) -> bool:
    ocr_path = os.path.join(out_dir, "ocr.jsonl")
    parts_dir = os.path.join(out_dir, PARTS_FOLDER)
    jobs = max(1, min(jobs, os.cpu_count() or 1))
    finished = done_videos(ocr_path)
    todo = [VideoScan(prefix, path) for prefix, path in videos if prefix not in finished]
    if not todo:
        say("Text already read for every recording (%s)." % ocr_path)
        return False
    scans = {item.prefix: describe_video(item.prefix, item.path, settings) for item in todo}
    slices: List[Slice] = []
    for prefix, video in scans.items():
        slices += plan_slices(prefix, video.duration_ms, settings.fps, jobs, parts_dir)
    plan = {"settings": asdict(settings), "jobs": jobs,
            "slices": [[item.prefix, item.start_ms, item.end_ms] for item in slices]}
    _check_plan(parts_dir, plan, say)
    say("Reading the text of %d recording(s) with %d process(es) ..." % (len(scans), jobs))
    run_slices(slices, scans, settings, jobs, say)
    for prefix, video in scans.items():
        mine = [item for item in slices if item.prefix == prefix]
        merge_parts(video, mine, ocr_path)
    os.remove(os.path.join(parts_dir, PLAN_FILE))
    if not os.listdir(parts_dir):
        os.rmdir(parts_dir)
    return True


def _main(argv: Sequence[str]) -> None:
    """`python3 -m gamedecon.tools build` builds every tool (used by the Makefile's checks)."""
    if list(argv) == ["build"]:
        for name in sorted(os.listdir(SWIFT)):
            if os.path.exists(os.path.join(SWIFT, name, "main.swift")):
                build_tool(name)


if __name__ == "__main__":
    _main(sys.argv[1:])
