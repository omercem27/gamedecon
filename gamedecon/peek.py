"""`gamedecon read --peek`: one sheet of the whole session before its text is read.

Reading takes minutes, and it reads the wrong thing when it does not know the script of the game:
Apple's text recognition decides by the first language it is given. The agent sees the language on
a dozen pictures.
"""
import os
import shlex
import shutil
import tempfile
from typing import Callable, List, Sequence, Tuple

from .look import LOOK_FOLDER, compose, fitting, require_pillow, save_sheet, tile_widths
from .media import grab
from .stretch import seconds
from .tools import ScanSettings, VideoScan, describe_video

PICTURES = 12
ENLARGED = 1.5                 # larger than on other sheets: a language is known by small letters


def peek_times(lengths: Sequence[int], count: int = PICTURES) -> List[Tuple[int, int]]:
    """Moments spread evenly over recordings of these lengths, as (recording, ms in it); at least
    one in every recording."""
    total, found = sum(lengths), []
    for number, length in enumerate(lengths):
        mine = max(1, int(round(count * length / float(total)))) if total else 1
        found += [(number, int(length * (2 * place + 1) / (2 * mine))) for place in range(mine)]
    return found


def peek(paths: Sequence[str], names: Sequence[str], out_dir: str, say: Callable[[str], None] = print
         ) -> str:
    """Make the sheet from `paths` and say how to go on with the recordings `names`."""
    require_pillow()
    from PIL import Image
    videos = [describe_video("v%d" % number, path, ScanSettings())
              for number, path in enumerate(paths, 1)]
    times = peek_times([video.duration_ms for video in videos])
    size = _size(videos[0])
    tiles = fitting(int(tile_widths(size, None, 0)[0] * ENLARGED), size[1] / float(size[0]))
    pictures = []
    folder = tempfile.mkdtemp(prefix="gamedecon-peek-")
    try:
        for number, video in enumerate(videos):
            mine = [ms for which, ms in times if which == number]
            found = grab(video.path, video.prefix, mine, folder, width=tiles.width, nearest=True)
            for ms, path in sorted(found.paths.items()):
                with Image.open(path) as picture:
                    small = picture.convert("RGB")
                    small.thumbnail((tiles.width, tiles.height))   # recordings may differ in shape
                    pictures.append(("%s %s" % (video.prefix, seconds(ms)), small))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if not pictures:
        raise ValueError("No picture could be made of the recording. The file may be damaged.")
    sheet = os.path.join(out_dir, LOOK_FOLDER, "peek.jpg")
    save_sheet(compose(pictures, tiles), sheet)
    again = "python3 -m gamedecon read %s --out %s" % (
        " ".join(shlex.quote(name) for name in names), shlex.quote(out_dir))
    say("%s  %d pictures of the whole session\n"
        "In which language does the game write? Read the recording accordingly:\n"
        "  English:   %s\n"
        "  another:   the same with --lang and that language first, for example --lang ja-JP,en-US\n"
        "             (Korean ko-KR, Chinese zh-Hans or zh-Hant, Arabic ar-SA, Russian ru-RU, "
        "Turkish tr-TR ...)" % (sheet, len(pictures), again))
    return sheet


def _size(video: VideoScan) -> Tuple[int, int]:
    return int(video.header["native_width"]), int(video.header["native_height"])   # type: ignore
