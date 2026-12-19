"""How fast each way of reading text is, and whether it finds the same as the baseline.

usage: python3 tools/bench.py VIDEO --rules RULES [--rounds 3] [--out demo/bench/runs]

`make bench` runs it on a full-width (1170 px) demo. Each variant reads the whole video at
4 frames per second; the best of `--rounds` interleaved rounds is reported (single runs on a
busy Mac vary by about 30 %). The legacy path is GameDecon 0.1: extract writes JPEGs, ocr reads
them back. Every GameDecon 0.2 variant is also compared with one every-frame reference run,
the same comparison `gamedecon verify` makes, so a speed-up is only reported together with its
verdict.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from gamedecon.pipeline import RunOptions, run  # noqa: E402
from gamedecon.tools import ScanSettings, build_tool  # noqa: E402
from gamedecon.verify import compare  # noqa: E402

BRIEF_TARGET = 3.0          # brief item 1: "at least 3x faster OCR on a full-width recording"
SAMPLING_FPS = 4

LEGACY = "legacy extract + ocr (0.1)"
DEFAULT = "scan, 4 processes (default)"
VARIANTS = (
    # name, folder, settings, jobs, regions
    ("scan, one process", "serial", ScanSettings(), 1, False),
    (DEFAULT, "default", ScanSettings(), 4, False),
    ("+ skip unchanged", "skip", ScanSettings(skip_unchanged=True), 4, False),
    ("+ regions (--quick)", "quick", ScanSettings(skip_unchanged=True), 4, True),
    ("fast OCR (--fast-ocr)", "fast", ScanSettings(fast=True), 4, False),
)


def quiet(_line: str) -> None:
    """Swallow progress lines."""


def legacy_seconds(video: str, folder: str) -> Tuple[float, int]:
    """GameDecon 0.1: extract JPEGs at 4 fps, then read them back with ocr."""
    shutil.rmtree(folder, ignore_errors=True)
    frames = os.path.join(folder, "frames")
    started = time.time()
    subprocess.run([build_tool("extract"), video, frames, "--fps", str(SAMPLING_FPS),
                    "--width", "100000"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run([build_tool("ocr"), frames, os.path.join(folder, "ocr.jsonl")], check=True,
                   stdout=subprocess.DEVNULL)
    return time.time() - started, len(os.listdir(frames))


def variant_seconds(video: str, rules: str, folder: str, settings: ScanSettings, jobs: int,
                    regions: bool):
    shutil.rmtree(folder, ignore_errors=True)
    started = time.time()
    analysis = run(RunOptions(videos=[video], rules_path=rules, out_dir=folder,
                              settings=ScanSettings(**settings.__dict__), jobs=jobs,
                              regions=regions), say=quiet)
    with open(os.path.join(folder, "run.json"), encoding="utf-8") as handle:
        seconds = float(json.load(handle).get("scan_seconds", time.time() - started))
    return seconds, analysis


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("video")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--out", default=os.path.join(ROOT, "demo", "bench", "runs"))
    args = parser.parse_args()
    print("Reference: every frame, full width, accurate OCR (for the verdicts) ...", flush=True)
    reference = run(RunOptions(videos=[args.video], rules_path=args.rules,
                               out_dir=os.path.join(args.out, "reference"),
                               settings=ScanSettings(fps=0), jobs=4), say=quiet)
    best: Dict[str, float] = {}
    frames: Dict[str, int] = {}
    verdicts: Dict[str, str] = {}
    calls: Dict[str, int] = {}
    for round_number in range(1, args.rounds + 1):
        print("Round %d of %d ..." % (round_number, args.rounds), flush=True)
        seconds, count = legacy_seconds(args.video, os.path.join(args.out, "legacy"))
        best[LEGACY] = min(seconds, best.get(LEGACY, seconds))
        frames[LEGACY] = calls[LEGACY] = count
        for name, folder, settings, jobs, regions in VARIANTS:
            seconds, analysis = variant_seconds(args.video, args.rules,
                                                os.path.join(args.out, folder), settings, jobs,
                                                regions)
            best[name] = min(seconds, best.get(name, seconds))
            frames[name] = len(analysis.frames)
            calls[name] = sum(video.read for video in analysis.videos)
            differences = compare(reference, analysis, 1000 // SAMPLING_FPS)
            verdicts[name] = "DIFFERENT" if differences else "IDENTICAL"
    legacy = best[LEGACY]
    print("")
    print("| Variant | Frames | OCR reads | Best time (s) | Frames per second | vs 0.1 | Verify |")
    print("|---|---:|---:|---:|---:|---:|---|")
    for name in [LEGACY] + [variant[0] for variant in VARIANTS]:
        print("| %s | %d | %d | %.1f | %.1f | %.2fx | %s |" % (
            name, frames[name], calls[name], best[name], frames[name] / best[name],
            legacy / best[name], verdicts.get(name, "-")))
    default = best[DEFAULT]
    ratio = legacy / default
    print("")
    print("Brief target: at least %gx on a full-width recording: %s (%.1fx with the default "
          "settings)" % (BRIEF_TARGET, "reached" if ratio >= BRIEF_TARGET else "not reached", ratio))
    return 0


if __name__ == "__main__":
    sys.exit(main())
