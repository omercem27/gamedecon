"""answers.json: what an agent found in a recording, as typed and checked objects.

The agent looks at the recording and decides; it writes its findings into one file per game,
`answers.json` (every key: docs/ANSWERS.md). This module reads that file. It checks the shape
only - known keys, right types, times inside the recording, names that exist - and reports all
problems of a file together. Whether the findings agree with each other and with the recording
is the business of check.py; the workbook is made from them by deliver.py.

Times in the file are seconds inside one recording file ("video", v1 when left out). In the
objects every moment is a `FrameRef` of the sampled frame shown at that time, so everything
downstream has the video, the frame name and the session time at hand.
"""
import bisect
import json
import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .model import Box, Frame, FrameRef, ScanData

ANSWERS_NAME = "answers.json"

LEVEL_RESULTS = ("win", "fail", "quit", "unfinished")
AD_KINDS = ("forced", "rewarded", "unknown")
BREAK_KINDS = ("menu", "shop", "popup", "result", "loading", "other_app", "play", "other")
PLAY = "play"                  # playing a game that has no levels
WHY = ("level_reward", "ad_reward", "gain", "purchase", "continue", "booster",
       "in_level_spend", "spend", "reset", "between_recordings")
RISES = ("level_reward", "ad_reward", "gain")          # reasons that can only add
FALLS = ("purchase", "continue", "booster", "in_level_spend", "spend", "reset")

# A time this far outside a recording is a slip of rounding, not a mistake.
EDGE_MS = 1000
DECIMALS = 6


class AnswersError(Exception):
    """answers.json cannot be used. `problems` lists everything that is wrong with it."""

    def __init__(self, path: str, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__("%s has %d problem(s):\n%s" % (
            path, len(self.problems), "\n".join("  - " + line for line in _joined(self.problems))))


def _joined(problems: Sequence[str]) -> List[str]:
    """The same problem in many entries ("levels[3].board: ...") as one line."""
    places: Dict[str, List[str]] = {}
    for problem in problems:
        where, _, text = problem.partition(": ")
        places.setdefault(text or problem, []).append(where)
    return [("%s: %s" % (where[0], text) if len(where) == 1 else "%s and %d more places: %s"
             % (", ".join(where[:3]), len(where) - 3, text) if len(where) > 3
             else "%s: %s" % (", ".join(where), text)) if text != where[0] else text
            for text, where in places.items()]


@dataclass
class Span:
    """A stretch of the session."""
    start: FrameRef
    end: FrameRef

    @property
    def start_ms(self) -> int:
        return self.start.session_ms

    @property
    def end_ms(self) -> int:
        return self.end.session_ms

    @property
    def length_ms(self) -> int:
        return self.end_ms - self.start_ms

    def overlap_ms(self, other: "Span") -> int:
        return max(0, min(self.end_ms, other.end_ms) - max(self.start_ms, other.start_ms))


@dataclass
class IconPlace:
    """Where a picture of a booster or blocker can be cut from the recording."""
    at: FrameRef
    box: Box


@dataclass
class BoardAnswer:
    """A board as counted by eye on one frame."""
    at: FrameRef
    cols: Optional[int] = None         # both None: pieces without a regular grid
    rows: Optional[int] = None
    box: Optional[Box] = None          # the outer edge of the cells, for drawing the grid
    missing: Optional[int] = None      # cells of the full grid that are not part of the board
    colors: Optional[int] = None       # different colours of movable pieces
    objects: Optional[int] = None
    empty: Optional[int] = None
    blockers: Dict[str, int] = field(default_factory=dict)  # name -> cells or pieces
    blockers_counted: bool = False     # "blockers" is in the file: {} says there are none, a
    #                                    board without the key says nobody looked
    sure: bool = True
    note: str = ""


@dataclass
class LevelAnswer(Span):
    """One try at one level, from its first playable frame to its last piece."""
    index: int = 0                     # position in "levels", from 0
    game: str = ""
    level: Optional[int] = None
    label: str = ""                    # what the game shows when it is not a number ("BOSS")
    result: str = "unfinished"         # one of LEVEL_RESULTS
    result_at: Optional[FrameRef] = None  # first frame of the win or fail screen
    reward: Dict[str, float] = field(default_factory=dict)
    difficulty: str = ""
    timer_start: Optional[float] = None
    timer_left: Optional[float] = None
    moves_start: Optional[float] = None
    moves_left: Optional[float] = None
    continues: int = 0
    board: Optional[BoardAnswer] = None
    sure: bool = True
    note: str = ""

    def name(self) -> str:
        """How messages call it: "Game, level 3" or "level 3"."""
        shown = "level %s" % (self.level if self.level is not None else self.label or "?")
        return "%s, %s" % (self.game, shown) if self.game else shown


@dataclass
class AdAnswer(Span):
    index: int = 0
    kind: str = "unknown"              # one of AD_KINDS
    resumed: bool = False              # the ad before, continued after the player looked away
    sure: bool = True
    note: str = ""


@dataclass
class BreakAnswer(Span):
    """A stretch that is neither a level nor an ad; inside a level it interrupts the play."""
    index: int = 0
    what: str = "other"                # one of BREAK_KINDS
    game: str = ""                     # with "play": the game that is played without levels
    note: str = ""
    sure: bool = True


@dataclass
class Balance:
    """A balance as shown at a moment."""
    at: FrameRef
    value: float
    sure: bool = True
    note: str = ""


@dataclass
class CurrencyAnswer:
    name: str
    first: Optional[Balance] = None
    last: Optional[Balance] = None
    sure: bool = True
    note: str = ""


@dataclass
class MoneyAnswer:
    """One change of a balance."""
    index: int
    at: FrameRef                       # first frame that shows the new balance settled
    currency: str
    before: float
    after: float
    why: str                           # one of WHY
    level: Optional[int] = None        # position in "levels" of the try it belongs to
    booster: str = ""
    source: str = ""                   # what paid it, in the game's words ("lucky wheel")
    sure: bool = True
    note: str = ""

    @property
    def delta(self) -> float:
        return round(self.after - self.before, 9)


@dataclass
class ThingAnswer:
    """A booster or a blocker of the game."""
    name: str
    kind: str = ""                     # booster: "type"; blocker: "placement"
    game: str = ""                     # only when the recording holds several games
    description: str = ""
    design_purpose: str = ""
    first_level: Optional[int] = None
    first_seen: Optional[FrameRef] = None
    or_earlier: bool = False           # it was already there when the recording began
    icon: Optional[IconPlace] = None
    sure: bool = True
    note: str = ""


@dataclass
class UseAnswer:
    """One use of a booster."""
    index: int
    name: str
    at: FrameRef
    level: Optional[int] = None        # position in "levels"
    sure: bool = True
    until: Optional[FrameRef] = None   # a booster that lasts: when it runs out
    note: str = ""


@dataclass
class Settled:
    """A question of `gamedecon check` that the agent looked at and answered."""
    id: str
    why: str


@dataclass
class Answers:
    game: str = ""
    author: str = ""
    levels: List[LevelAnswer] = field(default_factory=list)
    ads: List[AdAnswer] = field(default_factory=list)
    breaks: List[BreakAnswer] = field(default_factory=list)
    currencies: List[CurrencyAnswer] = field(default_factory=list)
    money: List[MoneyAnswer] = field(default_factory=list)
    boosters: List[ThingAnswer] = field(default_factory=list)
    booster_uses: List[UseAnswer] = field(default_factory=list)
    blockers: List[ThingAnswer] = field(default_factory=list)
    settled: List[Settled] = field(default_factory=list)
    uses_answered: bool = False        # "booster_uses" is in the file: an empty list says that
    #                                    none was used, a missing one that nobody looked


class Clock:
    """Turns "seconds in a video" into the sampled frame shown at that moment."""

    def __init__(self, scan: ScanData) -> None:
        self.videos = {video.name: video for video in scan.videos}
        self.frames: Dict[str, List[Frame]] = {video.name: [] for video in scan.videos}
        for frame in scan.frames:
            self.frames[frame.video].append(frame)
        self._times = {name: [frame.ms for frame in frames]
                       for name, frames in self.frames.items()}

    def ref(self, video: str, seconds: float) -> FrameRef:
        """The frame on screen at that time. Raises ValueError outside the recording."""
        if video not in self.videos:
            raise ValueError("there is no recording %r (there is %s)"
                             % (video, ", ".join(self.videos)))
        ms, length = int(round(seconds * 1000)), self.videos[video].duration_ms
        if not -EDGE_MS <= ms <= length + EDGE_MS:
            raise ValueError("%s s is outside %s, which is %.1f s long"
                             % (_number(seconds), video, length / 1000.0))
        ms = min(max(ms, 0), length)
        times = self._times[video]
        if not times:
            raise ValueError("no text was read from %s" % video)
        return self.frames[video][max(0, bisect.bisect_right(times, ms) - 1)].ref()


# --- Reading the file ----------------------------------------------------------------------

_SPAN = ("video", "start_s", "end_s", "end_video")
_KEYS = {
    "": ("game", "author", "levels", "ads", "breaks", "currencies", "money", "boosters",
         "booster_uses", "blockers", "settled"),
    "levels": _SPAN + ("game", "level", "label", "result", "result_s", "reward", "difficulty",
                       "timer_start", "timer_left", "moves_start", "moves_left", "continues",
                       "board", "sure", "note"),
    "board": ("video", "at_s", "cols", "rows", "box", "missing", "colors", "objects", "empty",
              "blockers", "sure", "note"),
    "ads": _SPAN + ("kind", "resumed", "sure", "note"),
    "breaks": _SPAN + ("what", "game", "sure", "note"),
    "currencies": ("name", "first", "last", "sure", "note"),
    "balance": ("video", "at_s", "value", "sure", "note"),
    "money": ("video", "at_s", "currency", "before", "after", "why", "level", "booster",
              "source", "sure", "note"),
    "boosters": ("name", "game", "type", "description", "design_purpose", "first_level", "first_seen",
                 "or_earlier", "icon", "sure", "note"),
    "blockers": ("name", "game", "placement", "description", "first_level", "first_seen", "or_earlier",
                 "icon", "sure", "note"),
    "moment": ("video", "at_s", "note"),
    "icon": ("video", "at_s", "box", "note"),
    "booster_uses": ("name", "video", "at_s", "end_s", "end_video", "level", "sure", "note"),
    "settled": ("id", "why"),
}


def _number(value: float) -> str:
    return "%g" % value


class _Reader:
    """Reads one object of the file after another and collects every problem."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.problems: List[str] = []

    def problem(self, where: str, text: str) -> None:
        self.problems.append("%s: %s." % (where, text))

    def known(self, data: object, kind: str, where: str) -> Dict[str, object]:
        if not isinstance(data, dict):
            self.problem(where, "must be an object { }")
            return {}
        for key in data:
            if key not in _KEYS[kind] and not key.startswith("_"):
                self.problem(where, 'unknown key "%s"; known: %s' % (key, ", ".join(_KEYS[kind])))
        return data

    def items(self, data: Dict[str, object], key: str) -> List[Tuple[str, Dict[str, object]]]:
        values = data.get(key, [])
        if not isinstance(values, list):
            self.problem(key, "must be a list [ ]")
            return []
        return [("%s[%d]" % (key, number), self.known(value, key, "%s[%d]" % (key, number)))
                for number, value in enumerate(values)]

    def text(self, data: Dict[str, object], key: str, where: str, needed: bool = False) -> str:
        value = data.get(key)
        if value is None and not needed:
            return ""
        if not isinstance(value, str) or (needed and not value.strip()):
            self.problem(where, '"%s" must be a text' % key)
            return ""
        return value.strip()

    def choice(self, data: Dict[str, object], key: str, choices: Sequence[str], default: str,
               where: str) -> str:
        value = data.get(key, default)
        if value not in choices:
            self.problem(where, '"%s" is %r; it must be one of %s'
                         % (key, value, ", ".join(choices)))
            return default
        return str(value)

    def number(self, data: Dict[str, object], key: str, where: str, needed: bool = False,
               lowest: Optional[float] = None) -> Optional[float]:
        value = data.get(key)
        if value is None and not needed:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value):
            self.problem(where, '"%s" must be a number' % key)
            return None
        value = round(float(value), DECIMALS)   # 0.1 + 0.2 of a script is 0.3
        if lowest is not None and value < lowest:
            self.problem(where, '"%s" must be at least %s' % (key, _number(lowest)))
            return None
        return float(value)

    def whole(self, data: Dict[str, object], key: str, where: str, needed: bool = False,
              lowest: float = 0) -> Optional[int]:
        value = self.number(data, key, where, needed, lowest)
        if value is not None and value != int(value):
            self.problem(where, '"%s" must be a whole number' % key)
            return None
        return None if value is None else int(value)

    def flag(self, data: Dict[str, object], key: str, default: bool, where: str) -> bool:
        value = data.get(key, default)
        if not isinstance(value, bool):
            self.problem(where, '"%s" must be true or false' % key)
            return default
        return value

    def box(self, data: Dict[str, object], where: str) -> Optional[Box]:
        value = data.get("box")
        if value is None:
            return None
        if not (isinstance(value, list) and len(value) == 4
                and all(isinstance(part, (int, float)) and not isinstance(part, bool)
                        for part in value)
                and 0 <= value[0] < value[2] <= 1 and 0 <= value[1] < value[3] <= 1):
            self.problem(where, '"box" must be [left, top, right, bottom] in fractions of the '
                                'frame, from 0 to 1')
            return None
        return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))

    def moment(self, data: Dict[str, object], key: str, where: str, needed: bool = True,
               video_key: str = "video") -> Optional[FrameRef]:
        seconds = self.number(data, key, where, needed)
        if seconds is None:
            return None
        video = data.get(video_key, data.get("video", "v1"))
        try:
            return self.clock.ref(str(video), seconds)
        except ValueError as error:
            self.problem(where, '"%s": %s' % (key, error))
            return None

    def span(self, data: Dict[str, object], where: str) -> Optional[Tuple[FrameRef, FrameRef]]:
        start = self.moment(data, "start_s", where)
        end = self.moment(data, "end_s", where, video_key="end_video")
        if start is None or end is None:
            return None
        if end.session_ms < start.session_ms:
            self.problem(where, "it ends before it starts")
            return None
        return start, end

    def counts(self, data: Dict[str, object], key: str, where: str) -> Dict[str, float]:
        value = data.get(key)
        if value is None:
            return {}
        if not isinstance(value, dict) or not all(
                isinstance(part, (int, float)) and not isinstance(part, bool)
                and math.isfinite(part)
                for part in value.values()):
            self.problem(where, '"%s" must be an object of name: number' % key)
            return {}
        return {str(name): float(part) for name, part in value.items()}

    def board(self, data: object, video: object, where: str) -> Optional[BoardAnswer]:
        if data is None:
            return None
        where += ".board"
        values = dict(self.known(data, "board", where))
        values.setdefault("video", video)
        at = self.moment(values, "at_s", where)
        cols = self.whole(values, "cols", where, lowest=1)
        rows = self.whole(values, "rows", where, lowest=1)
        if (values.get("cols") is None) != (values.get("rows") is None):
            self.problem(where, 'needs both "cols" and "rows", or neither when the pieces lie '
                                "on no grid")
        blockers = self.counts(values, "blockers", where)
        for name, count in blockers.items():
            if count < 0 or count != int(count):
                self.problem(where, 'the count of the blocker "%s" must be a whole number of at '
                                    "least 0" % name)
        board = dict(box=self.box(values, where), missing=self.whole(values, "missing", where),
                     colors=self.whole(values, "colors", where),
                     objects=self.whole(values, "objects", where),
                     empty=self.whole(values, "empty", where),
                     blockers={name: int(count) for name, count in blockers.items()},
                     blockers_counted=values.get("blockers") is not None,
                     sure=self.flag(values, "sure", True, where),
                     note=self.text(values, "note", where))
        if at is None:
            return None
        return BoardAnswer(at=at, cols=cols, rows=rows, **board)  # type: ignore[arg-type]

    def thing(self, data: Dict[str, object], kind_key: str, where: str) -> ThingAnswer:
        icon = seen = None
        if data.get("icon") is not None:
            values = self.known(data["icon"], "icon", where + ".icon")
            at, box = self.moment(values, "at_s", where + ".icon"), self.box(values, where)
            if box is None and values:
                self.problem(where + ".icon", 'needs a "box"')
            icon = IconPlace(at, box) if at is not None and box is not None else None
        if data.get("first_seen") is not None:
            values = self.known(data["first_seen"], "moment", where + ".first_seen")
            seen = self.moment(values, "at_s", where + ".first_seen")
        return ThingAnswer(name=self.text(data, "name", where, needed=True),
                           game=self.text(data, "game", where),
                           kind=self.text(data, kind_key, where),
                           description=self.text(data, "description", where),
                           design_purpose=self.text(data, "design_purpose", where),
                           first_level=self.whole(data, "first_level", where), first_seen=seen,
                           or_earlier=self.flag(data, "or_earlier", False, where), icon=icon,
                           sure=self.flag(data, "sure", True, where),
                           note=self.text(data, "note", where))

    def level_index(self, data: Dict[str, object], where: str, count: int) -> Optional[int]:
        """"level" of a money or use entry: the position of the try in "levels"."""
        index = self.whole(data, "level", where)
        if index is not None and index >= count:
            self.problem(where, '"level" is %d, but "levels" has only %d entries (it is the '
                                'position in that list, from 0, not the level number)'
                         % (index, count))
            return None
        return index

    # The parts of the file.

    def level(self, data: Dict[str, object], where: str, index: int) -> Optional[LevelAnswer]:
        level = self.whole(data, "level", where)
        label = self.text(data, "label", where)
        if level is None and not label and data.get("level") is None:
            self.problem(where, 'needs "level" (a number) or "label" (what the game shows)')
        result = self.choice(data, "result", LEVEL_RESULTS, "unfinished", where)
        if "result" not in data and data:
            self.problem(where, 'needs "result": %s' % ", ".join(LEVEL_RESULTS))
        values = dict(
            game=self.text(data, "game", where), level=level, label=label, result=result,
            result_at=self.moment(data, "result_s", where, needed=False, video_key="end_video"),
            reward=self.counts(data, "reward", where),
            difficulty=self.text(data, "difficulty", where),
            timer_start=self.number(data, "timer_start", where, lowest=0),
            timer_left=self.number(data, "timer_left", where, lowest=0),
            moves_start=self.number(data, "moves_start", where, lowest=0),
            moves_left=self.number(data, "moves_left", where, lowest=0),
            continues=self.whole(data, "continues", where) or 0,
            board=self.board(data.get("board"), data.get("video", "v1"), where),
            sure=self.flag(data, "sure", True, where), note=self.text(data, "note", where))
        span = self.span(data, where)
        if span is None:
            return None
        return LevelAnswer(span[0], span[1], index=index, **values)  # type: ignore[arg-type]

    def balance(self, data: Dict[str, object], key: str, where: str) -> Optional[Balance]:
        if data.get(key) is None:
            return None
        values = self.known(data[key], "balance", "%s.%s" % (where, key))
        at = self.moment(values, "at_s", "%s.%s" % (where, key))
        value = self.number(values, "value", "%s.%s" % (where, key), needed=True)
        sure, note = self.flag(values, "sure", True, where), self.text(values, "note", where)
        return Balance(at, value, sure, note) if at is not None and value is not None else None

    def money(self, data: Dict[str, object], where: str, index: int, levels: int,
              currencies: Sequence[str], boosters: Sequence[str]) -> Optional[MoneyAnswer]:
        at = self.moment(data, "at_s", where)
        before = self.number(data, "before", where, needed=True)
        after = self.number(data, "after", where, needed=True)
        currency = self.text(data, "currency", where, needed=True)
        why = self.choice(data, "why", WHY, "gain", where)
        if "why" not in data and data:
            self.problem(where, 'needs "why": %s' % ", ".join(WHY))
        booster = self.text(data, "booster", where, needed=why == "booster")
        if currency and currency not in currencies:
            self.problem(where, 'the currency "%s" is not in "currencies"' % currency)
        if booster and booster not in boosters:
            self.problem(where, 'the booster "%s" is not in "boosters"' % booster)
        level = self.level_index(data, where, levels)
        rest = dict(source=self.text(data, "source", where), note=self.text(data, "note", where),
                    sure=self.flag(data, "sure", True, where))
        if at is None or before is None or after is None:
            return None
        if (why in RISES and after < before) or (why in FALLS and after > before):
            self.problem(where, '"%s" cannot go from %s to %s'
                         % (why, _number(before), _number(after)))
        return MoneyAnswer(index, at, currency, before, after, why, level, booster,
                           **rest)  # type: ignore[arg-type]

    def answers(self, data: object) -> Answers:
        top = self.known(data, "", "the file")
        found = Answers(game=self.text(top, "game", "the file"),
                        author=self.text(top, "author", "the file"))
        count = len(top["levels"]) if isinstance(top.get("levels"), list) else 0
        levels = [self.level(item, where, index)
                  for index, (where, item) in enumerate(self.items(top, "levels"))]
        found.levels = [level for level in levels if level is not None]
        for index, (where, item) in enumerate(self.items(top, "ads")):
            kind = self.choice(item, "kind", AD_KINDS, "unknown", where)
            sure, note = self.flag(item, "sure", True, where), self.text(item, "note", where)
            resumed = self.flag(item, "resumed", False, where)
            span = self.span(item, where)
            if span is not None:
                found.ads.append(AdAnswer(span[0], span[1], index, kind, resumed, sure, note))
        for index, (where, item) in enumerate(self.items(top, "breaks")):
            what, note = self.choice(item, "what", BREAK_KINDS, "other", where), \
                self.text(item, "note", where)
            game = self.text(item, "game", where)
            if game and what != PLAY:
                self.problem(where, '"game" belongs only to a break "play"')
            span = self.span(item, where)
            if span is not None:
                found.breaks.append(BreakAnswer(span[0], span[1], index, what, game, note,
                                                self.flag(item, "sure", True, where)))
        for where, item in self.items(top, "currencies"):
            found.currencies.append(CurrencyAnswer(
                name=self.text(item, "name", where, needed=True),
                first=self.balance(item, "first", where), last=self.balance(item, "last", where),
                sure=self.flag(item, "sure", True, where), note=self.text(item, "note", where)))
        found.boosters = [self.thing(item, "type", where)
                          for where, item in self.items(top, "boosters")]
        found.uses_answered = top.get("booster_uses") is not None
        found.blockers = [self.thing(item, "placement", where)
                          for where, item in self.items(top, "blockers")]
        self.no_twins("currencies", [currency.name for currency in found.currencies])
        self.no_twins("boosters", [booster.name for booster in found.boosters])
        self.no_twins("blockers", [blocker.name for blocker in found.blockers])
        currencies = [currency.name for currency in found.currencies]
        boosters = [booster.name for booster in found.boosters]
        blockers = [blocker.name for blocker in found.blockers]
        for level in found.levels:
            for name in level.reward:
                if name not in currencies:
                    self.problem("levels[%d]" % level.index,
                                 'the reward "%s" is not in "currencies"' % name)
            for name in level.board.blockers if level.board else ():
                if name not in blockers:
                    self.problem("levels[%d].board" % level.index,
                                 'the blocker "%s" is not in "blockers"' % name)
        for index, (where, item) in enumerate(self.items(top, "money")):
            change = self.money(item, where, index, count, currencies, boosters)
            if change is not None:
                found.money.append(change)
        for index, (where, item) in enumerate(self.items(top, "booster_uses")):
            name, at = self.text(item, "name", where, needed=True), self.moment(item, "at_s", where)
            if name and name not in boosters:
                self.problem(where, 'the booster "%s" is not in "boosters"' % name)
            level_at = self.level_index(item, where, count)
            sure, note = self.flag(item, "sure", True, where), self.text(item, "note", where)
            until = self.moment(item, "end_s", where, needed=False, video_key="end_video")
            if at is not None and until is not None and until.session_ms < at.session_ms:
                self.problem(where, "it ends before it starts")
            if name and at is not None:
                found.booster_uses.append(UseAnswer(index, name, at, level_at, sure, until, note))
        for where, item in self.items(top, "settled"):
            found.settled.append(Settled(self.text(item, "id", where, needed=True),
                                         self.text(item, "why", where, needed=True)))
        by_time: Callable[[Span], int] = lambda span: span.start_ms
        found.levels.sort(key=by_time)
        found.ads.sort(key=by_time)
        found.breaks.sort(key=by_time)
        found.money.sort(key=lambda change: change.at.session_ms)
        found.booster_uses.sort(key=lambda use: use.at.session_ms)
        return found

    def no_twins(self, where: str, names: Sequence[str]) -> None:
        for name in sorted(set(name for name in names if name and list(names).count(name) > 1)):
            self.problem(where, '"%s" is there more than once. If two games of the recording use '
                                'the same name, tell them apart: "%s (name of the game)"'
                         % (name, name))


def parse_answers(data: object, scan: ScanData, path: str = ANSWERS_NAME) -> Answers:
    """The typed answers. Raises AnswersError with every problem of the file at once."""
    reader = _Reader(Clock(scan))
    found = reader.answers(data)
    if reader.problems:
        raise AnswersError(path, reader.problems)
    return found


def _without_twins(pairs: List[Tuple[str, object]]) -> Dict[str, object]:
    """A JSON object; a key that is there twice is an error, because the first would be lost."""
    data = dict(pairs)
    if len(data) != len(pairs):
        keys = [key for key, _ in pairs]
        raise ValueError('the key "%s" is there twice in the same object; join the two'
                         % next(key for key in keys if keys.count(key) > 1))
    return data


def load_answers(path: str, scan: ScanData) -> Answers:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle, object_pairs_hook=_without_twins)
    except OSError as error:
        raise AnswersError(path, ["it cannot be read (%s)" % (error.strerror or error)])
    except ValueError as error:
        raise AnswersError(path, ["it is not valid JSON, or not clear: %s" % error])
    return parse_answers(data, scan, path)


# --- What follows from the answers ----------------------------------------------------------

def free_of(span: Span, others: Sequence[Span]) -> List[Tuple[int, int]]:
    """The parts of a span (session ms) that none of the others covers, in order."""
    left = [(span.start_ms, span.end_ms)]
    for other in others:
        left = [part for start, end in left for part in
                ((start, min(end, other.start_ms)), (max(start, other.end_ms), end))
                if part[1] > part[0]]
    return left


def levels_inside(level: LevelAnswer, answers: Answers) -> List[LevelAnswer]:
    """The levels of another game that was played before this level went on."""
    return [other for other in answers.levels
            if other is not level and other.game != level.game
            and level.start_ms <= other.start_ms and other.end_ms <= level.end_ms]


def to_result(level: LevelAnswer) -> Span:
    """A level with the time up to its result screen, which has no entry of its own."""
    late = level.result_at is not None and level.result_at.session_ms > level.end_ms
    return Span(level.start, level.result_at if late else level.end)  # type: ignore[arg-type]


def interruptions(level: LevelAnswer, answers: Answers) -> List[Span]:
    """What takes play time away from a level: ads, breaks, and the levels of another game that
    was played before this level went on."""
    return list(answers.ads) + list(answers.breaks) + [
        to_result(other) for other in levels_inside(level, answers)]


def play_ms(level: LevelAnswer, answers: Answers) -> int:
    """How long a level was really played: without what interrupted it."""
    return sum(end - start for start, end in free_of(level, interruptions(level, answers)))
