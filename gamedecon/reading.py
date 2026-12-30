"""`gamedecon read`: the text of the recordings, read into an output folder.

This is the slow part, and it can be interrupted: the same command goes on where it stopped.
run.json remembers from which recordings and with which settings the folder was made, so that
two runs are never mixed.
"""
import dataclasses
import json
import os
import shutil
import time
from typing import Callable, Dict, List, Sequence

from . import __version__
from .answers import ANSWERS_NAME
from .convert import readable_recordings
from .look import BOARDS_CHECKED_NAME, LOOKED_NAME
from .peek import peek
from .stretch import OCR_NAME, RUN_NAME, command
from .tools import ScanSettings, check_settings, scan_videos

Say = Callable[[str], None]

EVIDENCE_LEDGER = "evidence.json"
OUTPUT_FILES = ("summary.json", "report.md", "deconstruction.xlsx", "clips.html")
# "audio" holds the loudness that `read` measured until version 0.3.
RUN_FOLDERS = ("scan-parts", "audio", "frames", "boards", "icons", "clips", "sheets", "look")
# Settings that `read` no longer has, with the value that made no difference.
OLD_DEFAULTS = {"regions_file": "", "skip_unchanged": False, "audit_ms": 2000, "changes": 0.0}


def _video_entries(videos: Sequence[str]) -> List[Dict[str, object]]:
    entries = []
    for number, path in enumerate(videos, 1):
        if not os.path.exists(path):
            raise ValueError("Cannot find the recording %s. Check the path and try again." % path)
        status = os.stat(path)
        entries.append({"name": "v%d" % number, "path": os.path.abspath(path),
                        "size": status.st_size, "mtime": int(status.st_mtime)})
    return entries


def read_json(path: str) -> Dict[str, object]:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: str, data: object) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
    os.replace(temporary, path)


def _settings_of(manifest: Dict[str, object]) -> Dict[str, object]:
    settings: Dict[str, object] = manifest.get("settings", {})  # type: ignore[assignment]
    return {key: value for key, value in settings.items()
            if key not in OLD_DEFAULTS or value != OLD_DEFAULTS[key]}


def _describe_difference(old: Dict[str, object], new: Dict[str, object]) -> str:
    """The first difference between two manifests, in words."""
    if old.get("videos") != new.get("videos"):
        return "it was made from other recordings (or the recordings changed)"
    old_settings = _settings_of(old)
    for key, value in _settings_of(new).items():
        if old_settings.get(key) != value:
            return "it was made with %s %s, you asked for %s" % (key, old_settings.get(key), value)
    return "it was made with other settings"


def clear_run(out_dir: str) -> None:
    """Remove everything an earlier run wrote into the folder (--fresh). Converted recordings stay:
    `readable_recordings` knows which of them still fit."""
    for name in RUN_FOLDERS:
        shutil.rmtree(os.path.join(out_dir, name), ignore_errors=True)
    for name in (OCR_NAME, RUN_NAME, EVIDENCE_LEDGER, LOOKED_NAME, BOARDS_CHECKED_NAME) \
            + OUTPUT_FILES:
        path = os.path.join(out_dir, name)
        if os.path.exists(path):
            os.remove(path)


def check_manifest(out_dir: str, manifest: Dict[str, object], fresh: bool, say: Say) -> None:
    """Stop when the folder holds a run of other recordings or settings (never mix them)."""
    path = os.path.join(out_dir, RUN_NAME)
    old = read_json(path)
    same = old.get("videos") == manifest["videos"] and _settings_of(old) == _settings_of(manifest)
    if old and not same and not fresh:
        raise ValueError(
            "The folder %s already holds another run: %s. Use a new --out folder, or add "
            "--fresh to start over in this one." % (out_dir, _describe_difference(old, manifest)))
    if old and fresh:
        say("Starting over in %s (--fresh)." % out_dir)
        clear_run(out_dir)
    merged = dict(old) if same else {}
    merged.update(manifest)
    write_json(path, merged)


def update_manifest(out_dir: str, **values: object) -> None:
    path = os.path.join(out_dir, RUN_NAME)
    manifest = read_json(path)
    manifest.update(values)
    write_json(path, manifest)


def peek_recordings(videos: Sequence[str], out_dir: str, say: Say = print) -> None:
    """One sheet of the session, before its text is read (--peek)."""
    old, now = read_json(os.path.join(out_dir, RUN_NAME)), {"videos": _video_entries(videos)}
    if old and old.get("videos") != now["videos"]:
        raise ValueError("The folder %s already holds another run: %s. Use a new --out folder."
                         % (out_dir, _describe_difference(old, now)))
    peek(readable_recordings(videos, out_dir, say), videos, out_dir, say)


def read_recordings(videos: Sequence[str], out_dir: str, settings: ScanSettings, jobs: int,
                    fresh: bool = False, say: Say = print) -> None:
    """Read the text of the recordings and say what comes next."""
    os.makedirs(out_dir, exist_ok=True)
    manifest = {"gamedecon": __version__, "videos": _video_entries(videos),
                "settings": dataclasses.asdict(settings)}
    check_settings(videos[0], settings)            # before the folder is marked with them
    check_manifest(out_dir, manifest, fresh, say)
    readable = readable_recordings(videos, out_dir, say)
    named = [("v%d" % number, path) for number, path in enumerate(readable, 1)]
    started = time.time()
    if scan_videos(named, out_dir, settings, jobs, say):
        update_manifest(out_dir, scan_seconds=round(time.time() - started, 1))
    update_manifest(out_dir, scan="complete")
    say("The recordings are read. Next:\n"
        "  1. Look at them: %s\n"
        "  2. Read what changes on screen: %s\n"
        "  3. Write what you found into %s (every key: docs/ANSWERS.md)\n"
        "  4. Have your answers checked: %s"
        % (command("look", out_dir), command("text", out_dir),
           os.path.join(os.path.dirname(os.path.abspath(out_dir)), ANSWERS_NAME),
           command("check", out_dir)))
