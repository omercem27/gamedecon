"""The data shapes shared by every GameDecon module.

Every dataclass that crosses a module boundary lives here, so the scan loader, the timeline,
the counters, the layout analysis and the writers all mean the same thing by "a frame", "an
attempt" or "a coverage item". The classes hold data; the only behaviour is small and obvious
(a text knows whether it lies in a box, a frame can name itself, a confidence can only go
down).

Conventions used throughout:

* Times are whole milliseconds. ``ms`` counts from the start of one video file,
  ``session_ms`` from the start of the whole session (all files in order).
* Boxes are ``(x1, y1, x2, y2)`` in fractions of the frame, origin at the top-left corner.
* A value that could not be determined is ``None`` (never 0 and never ``False``), so the
  writers can leave the cell empty instead of inventing a number.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple, Union

Box = Tuple[float, float, float, float]  # x1, y1, x2, y2; 0-1; origin top-left

# A level as the game names it: its number, or (only from answers.json) a word like "BOSS".
LevelName = Union[int, str]

# Confidence words, from least to most trusted. The order is what `lower_confidence` uses.
CONFIDENCE_LEVELS = ("low", "medium", "high")

# What a screen means to the timeline. The rules file sorts its screens into these roles;
# a screen in no role list is "other".
SCREEN_ROLES = ("play", "win", "fail", "overlay", "continue", "shop", "ad", "menu", "other")

# How an attempt can end. "unknown": it ended without a result screen. "open": the recording
# (or a recording file followed by a pause) ended first.
ATTEMPT_RESULTS = ("win", "fail", "unknown", "open")

# The workbook's fixed difficulty list (the drop-down of the Difficulty column).
DIFFICULTIES = ("Normal", "Hard", "Very Hard")

# Every status a counter reading can have (see CounterReading.status).
READING_STATUSES = ("ok", "repaired", "missing", "hidden", "unparsed", "clipped",
                    "low_confidence", "spike_removed", "stale", "out_of_order", "animating",
                    "suspect")

# Coverage items: how serious, and the fixed vocabulary of kinds.
SEVERITIES = ("info", "warning", "problem")
COVERAGE_KINDS = (
    "unmatched_frames", "timeline_gap", "attempt_without_result", "counter_unreadable",
    "frame_error", "scan_incomplete", "state_correction", "skip_audit_mismatch",
    "level_assumed", "result_without_play", "short_play_ignored", "recording_boundary",
    "layout_uncertain", "evidence_unavailable", "missing_dependency", "clip_failed",
    "no_audio", "audio_unconfirmed", "rules_warning", "popup_unassigned", "counter_rounded",
    "attempt_cut_by_recording", "counter_out_of_order", "ad_may_continue",
    # Only from answers.json (deliver.py):
    "answer_not_sure", "answer_note", "answer_incomplete", "answers_unchecked", "question_open",
    "question_settled",
)

# The keys of Coverage.stats, in the order they are reported.
COVERAGE_STATS = (
    "frames_total", "frames_unmatched", "share_unmatched", "frames_failed",
    "gaps_over_threshold", "attempts_total", "attempts_without_result",
    "results_without_play", "attempts_low_confidence", "counter_values_unreadable",
    "events_low_confidence", "state_corrections", "frames_copied", "skip_audit_mismatches",
)


def lower_confidence(current: str, other: str) -> str:
    """Return the less trusted of two confidence words ("low" < "medium" < "high").

    Several modules judge the same attempt or event; whoever is least sure decides, so a
    later module can never talk a doubt away.
    """
    if CONFIDENCE_LEVELS.index(other) < CONFIDENCE_LEVELS.index(current):
        return other
    return current


def _flagged_confidence(problems: List[str], current: str, problem: str, confidence: str) -> str:
    """Record a problem and return the confidence that remains.

    Shared by every `flag` method. The problem is added once (repeating the same sentence
    tells the reader nothing new), and the confidence can only stay or go down.
    """
    if confidence and confidence not in CONFIDENCE_LEVELS:
        raise ValueError("confidence must be one of %s, not %r"
                         % (", ".join(CONFIDENCE_LEVELS), confidence))
    if problem and problem not in problems:
        problems.append(problem)
    if confidence:
        return lower_confidence(current, confidence)
    return current


def level_text(level: Optional[LevelName], game: str = "") -> str:
    """A level in running text: "3", or "Game 3" when the recording holds several games."""
    return "%s %s" % (game, level) if game else "%s" % level


@dataclass
class Text:
    """One piece of text recognised on a frame.

    `x, y, w, h` is its box in fractions of the full frame (origin top-left) and `conf` the
    recogniser's confidence from 0 to 1. `region` names the scanned region it was read from
    (empty when the whole frame was read). `clipped` is True when the text touches the edge of
    that region, which means part of it may be cut off and must not be trusted as complete.
    """
    s: str
    x: float
    y: float
    w: float
    h: float
    conf: float
    region: str = ""
    clipped: bool = False

    def inside(self, box: Sequence[float]) -> bool:
        """True when the centre of the text lies in `box` = (x1, y1, x2, y2), edges included.

        Rules decide by the centre so that a text sticking a little out of its box still
        counts, and so that the answer is the same whether the whole frame or only a region
        was read.
        """
        centre_x = self.x + self.w / 2
        centre_y = self.y + self.h / 2
        return box[0] <= centre_x <= box[2] and box[1] <= centre_y <= box[3]


@dataclass(frozen=True)
class FrameRef:
    """The exact moment a row of output came from: video, time and frame name.

    `file` is the key into ocr.jsonl and the name `gamedecon frame` regenerates; `session_ms`
    places the moment in the whole session when the recording is split into several files.
    """
    video: str
    ms: int
    session_ms: int
    file: str


@dataclass
class Frame:
    """One line of ocr.jsonl: what was on screen at one sampling instant of one video.

    `duration_ms` is the time this line stands for (until the next line of the same video).
    `observed_screen` and `observed_level` are what the rules saw on this line alone;
    `screen` and `level` are the final answer after the timeline's state machine.
    """
    file: str
    video: str
    ms: int
    texts: List[Text] = field(default_factory=list)
    session_ms: int = 0
    duration_ms: int = 0
    error: str = ""                    # why the frame could not be decoded or read ("" = fine)
    copied_regions: List[str] = field(default_factory=list)    # regions not read again ("c")
    audit_mismatches: List[str] = field(default_factory=list)  # copies an audit read disproved
    observed_screen: str = ""
    observed_level: Optional[int] = None
    screen: str = ""
    level: Optional[LevelName] = None
    # True when the level number was only readable after repairing
    # look-alike characters ("Level 1O" read as 10). The timeline caps such attempts at
    # medium confidence.
    level_repaired: bool = False
    # What the state machine had to assume about this frame: "play" (an unreadable stretch
    # before a result taken as play) or "ad" (an unreadable stretch between a result and the
    # same result shown again). Counters are not read on "ad" frames.
    assumed: str = ""
    # True for a short recognised screen that the state machine kept between two unmatched
    # stretches (rule T2, games without levels). It may be a misread, so it decides nothing.
    restored: bool = False
    # Counter name -> the texts of its box read again, enlarged (rules key "zoom", see zoom.py).
    enlarged: Dict[str, List[Text]] = field(default_factory=dict)

    def ref(self) -> FrameRef:
        """The reference that output rows carry to point back at this frame."""
        return FrameRef(video=self.video, ms=self.ms, session_ms=self.session_ms, file=self.file)


@dataclass
class VideoInfo:
    """One recording file of the session and how it was scanned.

    Filled from the scan header and the "done" line of ocr.jsonl. For files written by
    GameDecon 0.1 (no header) the loader estimates what it can and says so in
    `ScanData.problems`.
    """
    name: str                          # "v1", "v2", ... in command-line order
    index: int = 0                     # position in the session, starting at 0
    path: str = ""
    duration_ms: int = 0               # length of the video file
    offset_ms: int = 0                 # where this video starts in the session
    start_ms: int = 0                  # scanned range, in this video's own time
    end_ms: int = 0
    recorded: str = ""                 # start of the recording, ISO 8601
    recorded_source: str = ""          # "metadata" (trustworthy) or "file" (a guess)
    gap_before_ms: Optional[int] = None  # pause since the previous file; None = unknown
    native_width: int = 0
    native_height: int = 0
    native_fps: float = 0.0
    frame_width: int = 0
    frame_height: int = 0
    step_ms: int = 0                   # sampling step (0 = every stored frame)
    settings: Dict[str, object] = field(default_factory=dict)  # the scan header as written
    complete: bool = False             # a "done" line was seen
    lines: int = 0
    read: int = 0
    copied: int = 0
    errors: int = 0
    stored_frames: int = 0
    longest_hold_ms: int = 0
    # How long the scan took ("seconds" of the done line), so the
    # benchmark and verify can report frames per second without reading the file again.
    scan_seconds: float = 0.0


@dataclass
class ScanData:
    """Everything loaded from one ocr.jsonl.

    `frames` are ordered by (video index, ms). `problems` lists, in plain words, everything
    in the file that could not be used or looked wrong; nothing is dropped without an entry.
    """
    frames: List[Frame]
    videos: List[VideoInfo]
    problems: List[str]


@dataclass
class CoverageItem:
    """One thing the run could not read, had to assume, or wants the owner to check."""
    kind: str                          # one of COVERAGE_KINDS
    severity: str                      # one of SEVERITIES
    detail: str                        # a plain sentence
    frame: Optional[FrameRef] = None
    end: Optional[FrameRef] = None
    count: int = 1
    level: Optional[LevelName] = None
    attempt_index: Optional[int] = None


@dataclass
class Coverage:
    """The coverage report: fixed statistics (COVERAGE_STATS) plus every single item.

    `headline` replaces the first lines of the printed report; a workbook made from answers
    has other numbers to state than one made with rules."""
    stats: Dict[str, float]
    items: List[CoverageItem]
    headline: List[str] = field(default_factory=list)


@dataclass
class Correction:
    """A stretch of lines whose screen the state machine changed, and why."""
    start: FrameRef
    end: FrameRef
    frames: int
    observed: str
    corrected: str
    observed_level: Optional[int]
    corrected_level: Optional[int]
    reason: str


@dataclass
class ScreenRun:
    """Consecutive lines of one video that show the same screen."""
    screen: str
    role: str                          # one of SCREEN_ROLES, filled by the timeline
    start: FrameRef                    # first line of the run
    end: FrameRef                      # last line of the run
    duration_ms: int                   # sum of the lines' durations
    frames: int
    level: Optional[LevelName] = None
    inferred_frames: int = 0           # lines whose screen the state machine set
    restored: bool = False             # see Frame.restored


@dataclass
class BoosterUse:
    """One use of a booster and what gave it away."""
    name: str
    frame: FrameRef
    evidence: str                      # "count_drop" | "overlay" | "price_paid"
    detail: str = ""


@dataclass
class BoardGrid:
    """Where the cells of a board lie, in pixels of the board crop."""
    x0: float
    y0: float
    pitch_x: float
    pitch_y: float
    crop_width: int
    crop_height: int


@dataclass
class BoardLayout:
    """What one board looked like on one frame."""
    frame: FrameRef
    rows: Optional[int]                # 0: no grid was found; None: the pieces lie on no grid
    cols: Optional[int]                # (only answers.json says that), the counts still hold
    cells: List[List[str]]             # colour name, blocker name, or "empty"; none when the
    #                                    board was counted by eye (answers.json)
    color_counts: Dict[str, int]
    blocker_counts: Dict[str, int]
    object_count: Optional[int]        # 4-connected same-colour groups of blocks
    empty_cells: Optional[int]
    confidence: str = "high"
    problems: List[str] = field(default_factory=list)
    image: str = ""                    # paths relative to the output folder
    schematic: str = ""
    grid: Optional[BoardGrid] = None
    palette: Dict[str, str] = field(default_factory=dict)  # colour name -> "#rrggbb" as measured
    counted_colors: Optional[int] = None   # only for a board counted by eye
    missing_cells: Optional[int] = None    # the same: cells of the grid that are no board

    def size(self) -> Optional[str]:
        """"9x8" (columns x rows), or None when the pieces lie on no grid."""
        return "%dx%d" % (self.cols, self.rows) if self.cols and self.rows else None

    def color_count(self) -> Optional[int]:
        """How many colours the board has (None = nobody counted them)."""
        return len(self.color_counts) if self.cells else self.counted_colors

    def flag(self, problem: str, confidence: str = "") -> None:
        """Record a problem with this layout; the confidence can only stay or go down."""
        self.confidence = _flagged_confidence(self.problems, self.confidence, problem, confidence)


@dataclass
class Attempt:
    """One try at one level: from its first play line to its result.

    The timeline fills the first block of fields; features, layout and audio fill the rest.
    `confidence` and `problems` are changed only through `flag`.
    """
    index: int                         # 1-based, session order
    level: Optional[LevelName]
    level_source: str                  # "label" | "carried" | "counted" | "answered"
    try_number: int
    start: FrameRef                    # first play line
    end: FrameRef                      # last play line
    play_ms: int                       # play-role time only
    total_ms: int                      # from start to the result (or to end without one)
    segments: int
    result: str                        # one of ATTEMPT_RESULTS
    end_reason: str = ""  # "" | level_changed | left_to_menu | recording_ended | continue_declined
    #                       | next_level_opened (a win without a result screen, rules)
    result_frame: Optional[FrameRef] = None   # first line of the result run
    result_end: Optional[FrameRef] = None     # last line of the result run
    result_screen: str = ""
    window_start: Optional[FrameRef] = None   # first line after the previous attempt's
    #                                           result run or menu run
    continues: int = 0
    confidence: str = "high"
    problems: List[str] = field(default_factory=list)
    # Filled by features.py, the layout analysis and the audio check:
    difficulty: str = ""
    counters_start: Dict[str, float] = field(default_factory=dict)
    counters_end: Dict[str, float] = field(default_factory=dict)
    timer_start: Optional[float] = None
    timer_end: Optional[float] = None
    boosters_used: List[BoosterUse] = field(default_factory=list)
    boosters_known: bool = True        # False = a booster count could not be read
    blockers: Optional[List[str]] = None  # None = could not be determined
    layout: Optional[BoardLayout] = None
    final_layout: Optional[BoardLayout] = None
    cleared_cells: Optional[int] = None
    audio_confirmed: Optional[bool] = None  # None = no audio to check
    # Evidence frames by fact: difficulty, timer_start, timer_end, blocker:<name>,
    # counter_start:<name>, counter_end:<name>.
    evidence: Dict[str, FrameRef] = field(default_factory=dict)
    clip: str = ""                     # path relative to the output folder
    # The boosters whose count could not be read during this attempt,
    # so one unreadable badge does not blank the other boosters' columns.
    boosters_unreadable: List[str] = field(default_factory=list)
    # Filled only from answers.json (deliver.py):
    game: str = ""                     # set only when the recording holds several games
    label: str = ""                    # what the game shows instead of the number ("BOSS")
    reward: Dict[str, float] = field(default_factory=dict)  # what the level paid, per currency
    # The stretches (session ms) that clip and contact sheet show; empty = from start to result.
    shown: List[Tuple[int, int]] = field(default_factory=list)

    def flag(self, problem: str, confidence: str = "") -> None:
        """Record a problem with this attempt; the confidence can only stay or go down.

        Every module that doubts an attempt calls this instead of assigning the fields, so
        no module can raise what another one lowered.
        """
        self.confidence = _flagged_confidence(self.problems, self.confidence, problem, confidence)

    def name(self) -> str:
        """The level in running text, with what the game shows instead of its number."""
        shown = level_text(self.level, self.game)
        return "%s (%s)" % (shown, self.label) if self.label else shown


@dataclass
class Timeline:
    """What happened in the session: screen runs, attempts and what had to be corrected."""
    runs: List[ScreenRun]
    attempts: List[Attempt]
    corrections: List[Correction]
    items: List[CoverageItem]          # what the timeline wants reported


@dataclass
class CounterReading:
    """The value of one counter on one line, as read and after cleaning."""
    counter: str
    frame: FrameRef
    raw_text: str = ""
    raw_value: Optional[float] = None
    value: Optional[float] = None      # after cleaning
    status: str = "ok"                 # one of READING_STATUSES
    resolution: float = 1.0            # smallest step the text can show: 100 for "12.5K"


@dataclass
class CounterEvent:
    """One change of a counter: when, by how much, and what it most likely was."""
    counter: str
    frame: FrameRef                    # first line that shows the change
    settled: FrameRef                  # first line that shows the final value
    delta: float
    before: float
    after: float
    screen: str
    level: Optional[LevelName]
    attempt_index: Optional[int]
    label: str
    confidence: str = "high"
    problems: List[str] = field(default_factory=list)
    previous: Optional[FrameRef] = None  # last line that showed `before`
    hidden_ms: int = 0                 # how long the counter was not visible
    source: str = ""                   # what a reward popup named as its source ("reward" rules)
    game: str = ""                     # as Attempt.game

    def flag(self, problem: str, confidence: str = "") -> None:
        """Record a problem with this event; the confidence can only stay or go down."""
        self.confidence = _flagged_confidence(self.problems, self.confidence, problem, confidence)


@dataclass
class Popup:
    """One tutorial popup and the blocker or booster it introduces."""
    kind: str                          # "blocker" | "booster" | ""
    name: str                          # the name in the rules ("" = unassigned)
    text: str
    frame: FrameRef
    level: Optional[int]


@dataclass
class FeatureFacts:
    """Session-wide facts that features.py reads from the text."""
    popups: List[Popup]
    booster_uses: List[BoosterUse]
    items: List[CoverageItem]
    booster_first_level: Dict[str, Optional[int]]
    booster_icon_frames: Dict[str, FrameRef]
    # Boosters whose first level may be earlier: their count was not read on this frame before
    booster_unread_before: Dict[str, FrameRef] = field(default_factory=dict)


@dataclass
class BoardRequest:
    """A board crop the layout analysis needs from the video."""
    attempt_index: int
    purpose: str                       # "start" | "end"
    frame: FrameRef
    box: Box


@dataclass
class MetricColumn:
    """One level metric column of the workbook, as declared in the rules."""
    header: str
    source: str
    numeric: bool
    number_format: str = "0"
    highlight_at_or_below: Optional[float] = None


@dataclass
class LevelRow:
    """One row of the "Level Design Deconstruction" sheet."""
    level: Optional[LevelName]
    attempts: int
    final_attempt: Attempt
    difficulty: str
    metrics: Dict[str, object]         # column header -> value (None = blank)
    boosters: Dict[str, Optional[bool]]  # None = could not be determined: a blank cell
    blockers: Dict[str, Optional[bool]]  # plus a sentence in the notes
    notes: str = ""
    clip: str = ""


@dataclass
class OverviewRow:
    """One blocker or booster in the overview sheets."""
    name: str
    icon: str = ""                     # icon path relative to the output folder ("" = none)
    first_level: Optional[LevelName] = None
    kind: str = ""                     # blocker placement, or booster type
    description: str = ""
    description_source: str = ""       # "rules" | "tutorial_popup" | "answers" | ""
    first_frame: Optional[FrameRef] = None
    or_earlier: bool = False           # first_level is only the latest it can be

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
    other: float                       # every screen with no role, recognised or not ...
    unrecognised: float = 0.0          # ... of which this matched no screen rule at all

    def parts(self) -> List[float]:
        """The parts that add up to the session (unrecognised is inside other)."""
        return [self.play, self.menus, self.shop, self.ads, self.results, self.overlays,
                self.other]


@dataclass
class CurrencyTotals:
    """The economy of one currency counter over the session."""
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
    reset: float = 0.0              # taken away by resets (prestige), not spent
    between_recordings: float = 0.0  # net change between recording files, in no total
    # Earned per source named by a reward popup; None = no "reward" rule adds to this counter.
    earned_by_source: Optional[Dict[str, float]] = None
    # The same for what was paid: only from answers.json, where "source" names what was bought.
    spent_by_source: Optional[Dict[str, float]] = None
    # Only from answers.json: what the balance moved without a "money" entry; None = nothing.
    unexplained: Optional[float] = None
    # Only from answers.json: why the sums are less certain than they look, one sentence each.
    remarks: Optional[List[str]] = None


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
    levels: Dict[str, Dict[str, float]]  # 0.1.0 shape: attempts, wins, fails, play_s, avg
    economy: List[CurrencyTotals]
    coverage: Dict[str, float]
    gamedecon: str = ""          # the GameDecon version that wrote this analysis
    ad_views: int = 0            # ads watched: runs of ad screens, short gaps joined; from
    #                              answers.json: the ads there, a resumed one not again
    cycles: Optional[List[Cycle]] = None  # only for games without levels that have resets
    ads_by_kind: Optional[Dict[str, int]] = None  # forced, rewarded ...; only from answers.json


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
    game: str = ""
    author: str = ""
    metrics_title: str = "Level Metrics"   # row-1 title over the metric columns
    difficulties: List[str] = field(default_factory=lambda: list(DIFFICULTIES))
    answered: bool = False             # made from answers.json (deliver.py), not with rules
