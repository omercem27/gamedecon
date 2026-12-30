"""How fast the text of recordings is read, next to the usual way: frames to disk, then OCR.

    python3 tools/bench.py VIDEO [VIDEO ...]        (make bench runs it on a full-width demo)

Every way reads the same frames (4 per second, full size) with the same text recognition. The best
of three rounds counts, because single runs on a busy Mac vary by about 30 %.
"""
import os
import subprocess
import sys
import tempfile
import time
from typing import Dict, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from gamedecon.media import grab  # noqa: E402
from gamedecon.tools import (DEFAULT_JOBS, ScanSettings, build_tool, describe_video,  # noqa: E402
                             instant_count, sampling_instant, scan_videos)

ROUNDS = 3
SETTINGS = ScanSettings()


def through_disk(videos: Sequence[str], folder: str) -> None:
    """The usual way: every frame becomes a JPEG file, and then each file is read."""
    for number, path in enumerate(videos, 1):
        name = "v%d" % number
        length = describe_video(name, path, SETTINGS).duration_ms
        grab(path, name, [sampling_instant(index, SETTINGS.fps)
                          for index in range(instant_count(length, SETTINGS.fps))], folder)
    subprocess.run([build_tool("ocr_files"), folder], check=True)


def in_memory(videos: Sequence[str], folder: str, jobs: int) -> None:
    scan_videos([("v%d" % number, path) for number, path in enumerate(videos, 1)], folder, SETTINGS,
                jobs, say=lambda line: None)


def main(videos: Sequence[str]) -> None:
    ways = (("Frames to disk, then OCR", through_disk),
            ("In memory, one process", lambda *where: in_memory(*where, jobs=1)),
            ("In memory, %d processes (gamedecon read)" % DEFAULT_JOBS,
             lambda *where: in_memory(*where, jobs=DEFAULT_JOBS)))
    for name in ("grab", "scan", "ocr_files"):
        build_tool(name)
    frames = sum(instant_count(describe_video("v1", path, SETTINGS).duration_ms, SETTINGS.fps)
                 for path in videos)
    best: Dict[str, float] = {}
    for number in range(1, ROUNDS + 1):
        for name, read in ways:
            print("Round %d of %d: %s ..." % (number, ROUNDS, name), flush=True)
            with tempfile.TemporaryDirectory(prefix="gamedecon-bench-") as folder:
                started = time.time()
                read(videos, folder)
                seconds = time.time() - started
            best[name] = min(seconds, best.get(name, seconds))
    print("\n%d frames\n\n| | Seconds | Frames per second | Speed |\n|---|---:|---:|---:|" % frames)
    for name, _ in ways:
        print("| %s | %.1f | %.1f | %.1fx |" % (name, best[name], frames / best[name],
                                               best[ways[0][0]] / best[name]))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
