"""The data shapes shared by the GameDecon modules.

What the answers become on their way into the workbook (tries, changes of a balance, rows,
totals), and the read text of a recording, live here, so the loader, the computations and the
writers mean the same thing by "a frame", "an attempt" or "a coverage item". The classes hold
data; the only behaviour is small and obvious.

Conventions used throughout:

* Times are whole milliseconds. ``ms`` counts from the start of one video file,
  ``session_ms`` from the start of the whole session (all files in order).
* Boxes are ``(x1, y1, x2, y2)`` in fractions of the frame, origin at the top-left corner.
* A value that nobody could tell is ``None`` (never 0 and never ``False``), so the writers can
  leave the cell empty instead of inventing a number.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple, Union

Box = Tuple[float, float, float, float]  # x1, y1, x2, y2; 0-1; origin top-left

# A level as the game names it: its number, or a word like "BOSS".
LevelName = Union[int, str]

# The workbook's usual difficulty list (the drop-down of the Difficulty column).
DIFFICULTIES = ("Normal", "Hard", "Very Hard")

UNEXPLAINED = "unexplained"       # the screen of time that no level, ad or break covers
NOT_SURE = "marked as not sure"   # how the outputs call such an answer


def level_text(level: Optional[LevelName], game: str = "") -> str:
    """A level in running text: "3", or "Game 3" when the recording holds several games."""
    return "%s %s" % (game, level) if game else "%s" % level


# --- The recording and its text -------------------------------------------------------------

@dataclass
class Text:
    """One piece of text recognised on a frame.

    `x, y, w, h` is its box in fractions of the full frame (origin top-left) and `conf` the
    recogniser's confidence from 0 to 1. `clipped` is True when only a part of the frame was
    read and the text touches its edge: it may be cut off and is not trusted as complete.
    """
    s: str
    x: float
    y: float
    w: float
    h: float
    conf: float
    clipped: bool = False

    def inside(self, box: Sequence[float]) -> bool:
        """True when the centre of the text lies in `box` = (x1, y1, x2, y2), edges included, so
        that a text sticking a little out of its box still counts."""
        centre_x = self.x + self.w / 2
        centre_y = self.y + self.h / 2
        return box[0] <= centre_x <= box[2] and box[1] <= centre_y <= box[3]


@dataclass(frozen=True)
class FrameRef:
    """The exact moment a row of output came from: video, time and frame name.

    `file` is the key into ocr.jsonl; `session_ms` places the moment in the whole session when
    the recording is split into several files.
    """
    video: str
    ms: int
    session_ms: int
    file: str


@dataclass
class Frame:
    """One line of ocr.jsonl: what was on screen at one sampling instant of one video.

    `duration_ms` is the time this line stands for (until the next line of the same video).
    `screen` and `level` are what the answers say about this moment (deliver.py).
    """
    file: str
    video: str
    ms: int
    texts: List[Text] = field(default_factory=list)
    session_ms: int = 0
    duration_ms: int = 0
    error: str = ""                    # why the frame could not be decoded or read ("" = fine)
    copied: bool = False               # its text is that of an equal frame before it
    screen: str = ""
    level: Optional[LevelName] = None

    def ref(self) -> FrameRef:
        """The reference that output rows carry to point back at this frame."""
        return FrameRef(video=self.video, ms=self.ms, session_ms=self.session_ms, file=self.file)


@dataclass
class VideoInfo:
    """One recording file of the session, from the scan header and the "done" line of ocr.jsonl."""
    name: str                          # "v1", "v2", ... in command-line order
    path: str = ""
    duration_ms: int = 0               # length of the video file
    offset_ms: int = 0                 # where this video starts in the session
    start_ms: int = 0                  # scanned range, in this video's own time
    end_ms: int = 0
    recorded: str = ""                 # start of the recording, ISO 8601
    native_width: int = 0
    native_height: int = 0
    step_ms: int = 0                   # sampling step (0 = every stored frame)
    complete: bool = False             # a "done" line was seen
    lines: int = 0                     # how many frames it says there are


@dataclass
class ScanData:
    """Everything loaded from one ocr.jsonl.

    `frames` are ordered by (video, ms). `problems` lists, in plain words, everything in the
    file that could not be used or looked wrong; nothing is dropped without an entry.
    """
    frames: List[Frame]
    videos: List[VideoInfo]
    problems: List[str]


# --- What the answers become ----------------------------------------------------------------

@dataclass
class CoverageItem:
    """One thing that is open, not certain, or worth a note."""
    kind: str
    severity: str                      # "problem", "warning" or "info"
    detail: str                        # a plain sentence
    frame: Optional[FrameRef] = None
    end: Optional[FrameRef] = None
    level: Optional[LevelName] = None
    attempt_index: Optional[int] = None


@dataclass
class Coverage:
    """The coverage report: its first lines, fixed statistics, and every single item."""
    headline: List[str]
    stats: Dict[str, float]
    items: List[CoverageItem]


@dataclass
class ScreenRun:
    """A stretch of the session that shows the same screen."""
    screen: str
    role: str                          # "play", "ad", "menu", "shop", "overlay", "result", "other"
    start: FrameRef
    end: FrameRef
    duration_ms: int
    frames: int
    level: Optional[LevelName] = None


@dataclass
class BoosterUse:
    """One use of a booster."""
    name: str
    frame: FrameRef


@dataclass
class BoardLayout:
    """What was counted on the board of a level."""
    frame: FrameRef
    rows: Optional[int]                # None: the pieces lie on no grid, the counts still hold
    cols: Optional[int]
    colors: Optional[int]
    blocker_counts: Dict[str, int]
    object_count: Optional[int]
    empty_cells: Optional[int]
    missing_cells: Optional[int]       # cells of the grid that are no board
    image: str = ""                    # path relative to the output folder

    def size(self) -> Optional[str]:
        """"9x8" (columns x rows), or None when the pieces lie on no grid."""
        return "%dx%d" % (self.cols, self.rows) if self.cols and self.rows else None


class _Judged:
    """A row that can be doubted. Only `flag` changes the two fields, so a confidence that was
    lowered stays low."""
    confidence: str
    problems: List[str]

    def flag(self, problem: str, unsure: bool = False) -> None:
        """Record a problem with this row (each once); `unsure` lowers its confidence."""
        if problem not in self.problems:
            self.problems.append(problem)
        if unsure:
            self.confidence = "low"


@dataclass
class Attempt(_Judged):
    """One try at one level: from its start to its result."""
    index: int                         # 1-based, session order
    level: Optional[LevelName]
    try_number: int
    start: FrameRef
    end: FrameRef
    play_ms: int                       # play time only
    total_ms: int                      # from start to the result (or to end without one)
    segments: int                      # stretches of play between interruptions
    result: str                        # "win", "fail", "unknown" (quit) or "open" (unfinished)
    end_reason: str                    # "", "left_to_menu" or "recording_ended"
    result_frame: Optional[FrameRef]   # the result screen
    last: FrameRef                     # the result, or the end without one
    continues: int
    difficulty: str
    timer_start: Optional[float]
    timer_end: Optional[float]
    moves_start: Optional[float]
    moves_left: Optional[float]
    game: str                          # set only when the recording holds several games
    label: str                         # what the game shows instead of the number ("BOSS")
    reward: Dict[str, float]           # what the level paid, per currency
    # The stretches (session ms) that clip and contact sheet show: without ads and other games.
    shown: List[Tuple[int, int]]
    boosters_known: bool               # False = nobody said whether boosters were used
    boosters_used: List[BoosterUse] = field(default_factory=list)
    blockers: Optional[List[str]] = None  # None = nobody counted them
    layout: Optional[BoardLayout] = None
    clip: str = ""                     # path relative to the output folder
    confidence: str = "high"           # or "low"
    problems: List[str] = field(default_factory=list)

    def name(self) -> str:
        """The level in running text, with what the game shows instead of its number."""
        shown = level_text(self.level, self.game)
        return "%s (%s)" % (shown, self.label) if self.label else shown


@dataclass
class Timeline:
    """What happened in the session: a gapless list of screens, and the tries."""
    runs: List[ScreenRun]
    attempts: List[Attempt]


@dataclass
class CounterReading:
    """What a balance was at one moment."""
    frame: FrameRef
    value: float


@dataclass
class CounterEvent(_Judged):
    """One change of a balance: when, by how much, and what it was."""
    counter: str
    frame: FrameRef                    # the first frame that shows the new balance
    delta: float
    before: float
    after: float
    screen: str
    level: Optional[LevelName]
    attempt_index: Optional[int]
    label: str
    source: str                        # what paid, or what was bought
    game: str                          # as Attempt.game
    confidence: str = "high"           # or "low"
    problems: List[str] = field(default_factory=list)


# --- What the writers print -----------------------------------------------------------------

@dataclass
class MetricColumn:
    """One level metric column of the workbook."""
    header: str
    source: str                        # which value, see deliver.py
    numeric: bool
    highlight_at_or_below: Optional[float] = None
    number_format: str = "General"


@dataclass
class LevelRow:
    """One row of the "Level Design Deconstruction" sheet."""
    level: Optional[LevelName]
    final_attempt: Attempt
    difficulty: str
    metrics: Dict[str, object]         # column header -> value (None = blank)
    boosters: Dict[str, Optional[bool]]  # None = nobody could tell: a blank cell
    blockers: Dict[str, Optional[bool]]  # plus a sentence in the notes
    notes: str
    clip: str


@dataclass
class OverviewRow:
    """One blocker or booster in the overview sheets."""
    name: str
    icon: str                          # path relative to the output folder ("" = none)
    first_level: Optional[LevelName]
    or_earlier: bool                   # first_level is only the latest it can be
    kind: str                          # blocker placement, or booster type
    description: str

    def first_level_cell(self) -> object:
        """What the workbook prints: 3, "3 or earlier", or None for an empty cell."""
        if self.first_level is not None and self.or_earlier:
            return "%s or earlier" % self.first_level
        return self.first_level


@dataclass
class TimeSplit:
    """Seconds of the session by screen role."""
    play: float
    menus: float
    shop: float
    ads: float
    results: float
    overlays: float
    other: float                       # every screen with no role ...
    unrecognised: float = 0.0          # ... of which this is explained by no answer

    def parts(self) -> List[float]:
        """The parts that add up to the session (unrecognised is inside other)."""
        return [self.play, self.menus, self.shop, self.ads, self.results, self.overlays,
                self.other]


@dataclass
class CurrencyTotals:
    """The economy of one currency over the session."""
    counter: str
    earned: Optional[float]            # None: the balance moved, but no change was answered
    spent: Optional[float]
    start_balance: Optional[float]
    end_balance: Optional[float]
    earned_by_level: Dict[str, float]
    earned_by_label: Dict[str, float]
    spent_by_label: Dict[str, float]
    spend_per_fail: Optional[float]           # spent inside failed attempts / failed attempts
    typical_continue_price: Optional[float]   # median size of `continue` events
    earned_per_play_minute: Optional[float]
    spent_per_play_minute: Optional[float]
    reset: float                     # taken away by resets (prestige), not spent
    between_recordings: float        # net change between recording files, in no total
    earned_by_source: Optional[Dict[str, float]]   # None = no source was named
    spent_by_source: Optional[Dict[str, float]]    # the same: what was bought
    unexplained: Optional[float]     # what the balance moved without a money entry; None = nothing
    remarks: Optional[List[str]]     # why the sums are less certain than they look


@dataclass
class Cycle:
    """The stretch between two resets of one currency: the unit of a game without levels."""
    counter: str                    # the currency whose resets split the session
    number: int                     # from 1, per counter
    start: FrameRef                 # first line of the cycle
    end: FrameRef                   # last line of the cycle
    recorded_seconds: float         # what was recorded of it (pauses between files left out)
    play_seconds: float
    ad_seconds: float
    ads_watched: int
    start_balance: Optional[float]  # of `counter`
    end_balance: Optional[float]
    earned: Dict[str, float]        # per currency, changes between recording files left out
    ended_by: str                   # "reset" | "between_recordings" | "recording_ended"
    cut_by_recording: str           # which ends were not recorded: "", "start", "end", "both"


@dataclass
class Summary:
    """The headline numbers of one analysis (written as summary.json)."""
    analysis_id: str
    frames: int
    videos: List[str]
    session_seconds: float
    screen_seconds: Dict[str, float]
    screen_share: Dict[str, float]
    time_split: TimeSplit
    attempts: int
    wins: int
    fails: int
    unknown: int
    open: int
    win_rate: Optional[float]
    levels: Dict[str, Dict[str, float]]  # per level: attempts, wins, fails, play_s, avg_attempt_s
    economy: List[CurrencyTotals]
    coverage: Dict[str, float]
    gamedecon: str                  # the GameDecon version that wrote this analysis
    ad_views: int                   # the ads of the answers; a resumed one not again
    cycles: Optional[List[Cycle]]   # only for games without levels that have resets
    ads_by_kind: Optional[Dict[str, int]]  # forced, rewarded ...; None when no kind was named


@dataclass
class Analysis:
    """Everything the writers need, built once and only formatted afterwards."""
    videos: List[VideoInfo]
    frames: List[Frame]
    timeline: Timeline
    readings: Dict[str, List[CounterReading]]
    events: List[CounterEvent]
    levels: List[LevelRow]
    blockers: List[OverviewRow]
    boosters: List[OverviewRow]
    metric_columns: List[MetricColumn]
    coverage: Coverage
    summary: Summary
    game: str
    author: str
    difficulties: List[str]
