"""The rules file: everything GameDecon knows about one game.

Every game looks different, so nothing about a game lives in the code. A small JSON file
says which texts mark which screen, where the level label and the counters are, which
boosters and blockers exist and which columns the workbook should have. This module reads
that file into typed objects (`load_rules`) and checks it thoroughly on the way: a typing
mistake in a rules file would otherwise show up as silently missing data hours later.

All problems of a file are reported together, in plain words, as one `RulesError`. Keys
that begin with an underscore (for example "_comment") are comments: they are allowed in
every object and ignored. Every rules file written for GameDecon 0.1 is still valid.
"""
import difflib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Match, Optional, Pattern, Sequence, Tuple

from .model import DIFFICULTIES, SCREEN_ROLES, Box, MetricColumn, Text
from .numbers import (DEFAULT_SUFFIXES, SUFFIX_MULTIPLIERS, TIMER_FORMATS, ParsedNumber,
                      compile_pattern, parse_number, parse_timer)

# --- Defaults. Each is what the file means when the key is left out. ---------------------

DEFAULT_SCREEN_WITH_LEVEL = "play"  # 0.1.0 default: a frame with a level label is play
DEFAULT_SCREEN = "other"            # 0.1.0 default: a frame no rule matches
DEFAULT_FIRST_LEVEL = 1             # where counting starts when no level number is shown
DEFAULT_MIN_PLAY_MS = 750           # the 0.1.0 default of 3 frames at 4 frames per second
DEFAULT_MAX_GAP_MS = 1500           # the 0.1.0 default
DEFAULT_FLICKER_MS = 750            # rule T2: a misread shorter than this is smoothed
DEFAULT_COVERAGE_GAP_MS = 3000      # brief: report "gaps longer than a few seconds"
DEFAULT_MIN_CONF = 0.3              # the 0.1.0 default of the ocr tool (--min-conf)
DEFAULT_SETTLE_MS = 750             # changes closer than this are one animation
DEFAULT_COUNTER_KIND = "currency"   # brief item 2: every change of a counter is an event
DEFAULT_DIFFICULTY = "Normal"       # brief: "leave it as Normal otherwise"
DEFAULT_MATCH_THRESHOLD = 0.6       # blocker icon score, measured in the layout probe
DEFAULT_MAX_COLORS = 8              # most block puzzles use fewer colours than this
DEFAULT_METRICS_TITLE = "Level Metrics"
DEFAULT_AUDIO_WINDOW_MS = 100       # the window of the audio tool
DEFAULT_AUDIO_SPIKE_RATIO = 3.0     # a jingle is this many times louder than the noise bed
DEFAULT_AUDIO_MIN_RMS = 0.02        # below this the track counts as silent
DEFAULT_AUDIO_CONFIRM_WITHIN_MS = 1500  # a jingle belongs to a result this close to it

# Scanned regions are grown by this share of the frame width and height on every side, so
# a text that sticks out of its rule box a little is still read whole (measured in the OCR
# probe: tight crops cut texts and return confident but wrong numbers).
REGION_PADDING = 0.03
BOX_DECIMALS = 4                    # region boxes are rounded to 1/10000 of the frame

# --- Fixed vocabularies. ----------------------------------------------------------------

COUNTER_KINDS = ("currency", "timer", "moves", "other")
# Which way a currency counts up or down to a new value on screen. Most games count rewards
# up and take spends at once, so by default only rises are merged: several quick purchases in
# a row then stay separate events.
COUNTER_ANIMATIONS = ("up", "both", "none")
DEFAULT_COUNTER_ANIMATION = "up"
BOOSTER_TYPES = ("Gameplay", "Pre-Level")
BOOSTER_COUNTER_PREFIX = "booster:"  # a booster's count is read as counter "booster:<name>"
EMPTY_CELL = "empty"
# Colour names the layout analysis gives to hues. A blocker may not use one as its name.
COLOR_NAMES = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink",
               "brown", "white", "gray", "black")

# Rules key of each role list and the role it gives (docs/DESIGN_RULES.md, T1).
ROLE_LISTS = (
    ("play_screens", "play"), ("win_screens", "win"), ("fail_screens", "fail"),
    ("shop_screens", "shop"), ("ad_screens", "ad"), ("menu_screens", "menu"),
    ("overlay_screens", "overlay"), ("continue_screens", "continue"),
)
DEFAULT_ROLE = "other"

# What a level metric column can show.
METRIC_SOURCES = (
    "play_seconds", "total_seconds", "attempts", "continues", "timer_start", "timer_end",
    "board_size", "rows", "cols", "color_count", "object_count", "empty_cells",
    "blocker_count", "cleared_cells", "manual",
)
# Sources written as "<source>:<name>", and what the name must be.
METRIC_SOURCES_BY_NAME = {
    "blocker_count": "blocker", "cells": "colour",
    "counter_start": "counter", "counter_end": "counter", "counter_delta": "counter",
}
TEXT_METRIC_SOURCES = ("board_size", "manual")            # every other source is a number
SECONDS_METRIC_SOURCES = ("play_seconds", "total_seconds")  # shown with one decimal
SECONDS_NUMBER_FORMAT = "0.0"
WHOLE_NUMBER_FORMAT = "0"

# The columns used when the rules file has no "level_metrics".
PLAY_TIME_METRIC = ("Level Play Time (sec)", "play_seconds")
TIMER_METRICS = (("Level Timer (sec)", "timer_start"),
                 ("Time Remaining at Completion", "timer_end"))
BOARD_METRICS = (("Board Size", "board_size"), ("Color Count", "color_count"))
ATTEMPTS_METRIC = ("Attempts", "attempts")

# --- The keys each object of the file may have. -------------------------------------------

_TOP_KEYS = (
    "game", "author", "level", "screens", "default_with_level", "default",
    "play_screens", "win_screens", "fail_screens", "shop_screens", "ad_screens",
    "menu_screens", "overlay_screens", "continue_screens",
    "min_play_ms", "min_play_frames", "max_gap_ms", "flicker_ms", "coverage_gap_ms",
    "min_conf", "settle_ms", "spike_max_ms",
    "regions", "counters", "difficulty", "boosters", "blockers", "tutorial", "board",
    "level_metrics", "level_metrics_title", "audio", "reset_screens",
)
_LEVEL_KEYS = ("pattern", "box", "first_level", "none", "next_level_is_win")
_SCREEN_KEYS = ("name", "text", "box", "only_without_level", "all", "reward")
_REWARD_KEYS = ("counter", "source", "pattern", "box")
_REGION_KEYS = ("name", "box")
_COUNTER_KEYS = ("name", "box", "kind", "pattern", "format", "decimals", "suffixes", "screens",
                 "animation", "reset_screens", "boxes", "stale_ms", "only_rises", "zoom")
_DIFFICULTY_KEYS = ("box", "default", "labels")
_BOOSTER_KEYS = ("name", "type", "icon_box", "count_box", "count_pattern", "overlay_text",
                 "overlay_box", "price", "design_purpose", "screens", "zoom")
_PRICE_KEYS = ("counter", "amount")
_BLOCKER_KEYS = ("name", "icon", "placement", "description", "match_threshold")
_TUTORIAL_KEYS = ("screens", "box")
_BOARD_KEYS = ("box", "rows", "cols", "max_colors", "colors", "frame_color", "frame_cells",
               "empty_color")
_BOARD_FRAME_KEYS = {"frame_color": "the colour of the frame around the board",
                     "frame_cells": "how thick the frame is, in cells",
                     "empty_color": "the colour of an empty cell"}
_METRIC_KEYS = ("header", "source", "highlight_at_or_below")
_AUDIO_KEYS = ("window_ms", "spike_ratio", "min_rms", "confirm_within_ms")

_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")

# Examples shown in messages, as they would be written in the rules file.
_LEVEL_PATTERN_EXAMPLE = "^Level\\s*(\\d+)"
_NUMBER_PATTERN_EXAMPLE = "x\\s*({number})"
_ESCAPED_SIGN_EXAMPLE = "WHAT\\?"

# An old balance shown for longer than this is not a page catching up any more: a larger
# "stale_ms" would start to hide real spends.
MAX_STALE_MS = 10000
# How a popup writes the amount of a reward when its "reward" gives no pattern ("+50,000").
DEFAULT_REWARD_PATTERN = "^\\+?\\s*({number})"


class RulesError(Exception):
    """The rules file cannot be used. `problems` lists every reason, in plain words."""

    def __init__(self, problems: Sequence[str], path: str = "") -> None:
        self.problems = list(problems)
        self.path = path
        super().__init__(_format_problems(self.problems, path))


def _format_problems(problems: Sequence[str], path: str) -> str:
    """Turn the list of problems into the message the owner reads in the terminal."""
    name = "The rules file %s" % path if path else "The rules"
    if len(problems) == 1:
        return "%s cannot be used: %s" % (name, problems[0])
    lines = ["%s cannot be used. It has %d problems:" % (name, len(problems))]
    for number, problem in enumerate(problems, 1):
        lines.append("  %d. %s" % (number, problem))
    lines.append("Fix them and run the command again.")
    return "\n".join(lines)


# --- The typed rules. -------------------------------------------------------------------

@dataclass(frozen=True)
class TextPattern:
    """One text pattern of the rules file, ready to be matched against recognised text.

    `source` is the pattern as written, `regex` its compiled, case-insensitive form with
    "{number}" expanded. `anchored` is True when the pattern uses ^ or $: such a pattern
    describes the whole text, so it must not match a text that was cut off at the edge of
    a scanned region.
    """
    source: str
    regex: Pattern[str]
    anchored: bool

    def search(self, text: Text) -> Optional[Match[str]]:
        """Match one recognised text; a clipped text never matches an anchored pattern."""
        if text.clipped and self.anchored:
            return None
        return self.regex.search(text.s.strip())

    def found_in(self, texts: Sequence[Text]) -> bool:
        """True when any of `texts` matches."""
        return any(self.search(text) is not None for text in texts)


@dataclass
class LevelRule:
    """Where the level number is shown. Without a pattern the game shows none."""
    pattern: Optional[TextPattern] = None  # its first group captures the number
    box: Optional[Box] = None
    first_level: int = DEFAULT_FIRST_LEVEL  # used when levels have to be counted
    # The game has no levels at all (a hub or rewarded app): play screens count as play time,
    # but no attempts and no level rows are made. Only when the rules say so.
    none: bool = False
    # An attempt that ends without a result screen because the next level opened is a win.
    # Only when the rules say so: other games let the player pick or skip a level.
    next_level_is_win: bool = False


@dataclass
class RewardRule:
    """What a reward popup says: which counter it adds to, where the reward comes from and,
    when `pattern` or `box` is set, how much it is."""
    counter: str
    source: str
    pattern: Optional[TextPattern] = None  # its first group captures the amount
    box: Optional[Box] = None              # where the amount is; None = anywhere on the frame

    def shows_amount(self) -> bool:
        """True when the rules say how to read the amount on the popup."""
        return self.pattern is not None


@dataclass
class ScreenRule:
    """One screen rule: the texts that mark a screen. The first matching rule wins.

    Several rules may share a name (two ways to recognise the same screen).
    """
    name: str
    text: List[TextPattern] = field(default_factory=list)
    box: Optional[Box] = None            # only texts whose centre lies here count
    only_without_level: bool = False     # skip this rule on frames that show a level number
    match_all: bool = False              # rules key "all": every pattern must match
    reward: Optional[RewardRule] = None  # this screen is a popup that names a reward


@dataclass
class Region:
    """An extra area to read in --regions mode, on top of the boxes the rules look at."""
    name: str
    box: Box


@dataclass
class CounterRule:
    """A number on screen that is followed over time: coins, a timer, moves."""
    name: str
    kind: str = DEFAULT_COUNTER_KIND     # one of COUNTER_KINDS
    box: Optional[Box] = None
    pattern: Optional[TextPattern] = None  # locates the number; the default is the first one
    format: str = ""                     # timers: "m:ss", "seconds" or "" (decide per text)
    decimals: bool = False
    suffixes: str = DEFAULT_SUFFIXES
    screens: Optional[List[str]] = None  # where it is expected; None = learned from the data
    animation: str = DEFAULT_COUNTER_ANIMATION  # currencies: which changes count up/down
    # Screens where this currency is taken away without being spent (a prestige reset).
    # None = the top-level "reset_screens".
    reset_screens: Optional[List[str]] = None
    # A box per screen, for a counter that sits elsewhere on some screens; `box` is used on
    # every other screen.
    boxes: Dict[str, Box] = field(default_factory=dict)
    stale_ms: Optional[int] = None       # how long an old balance may show; None = the default
    only_rises: bool = False             # nothing can be bought with it: it never falls
    zoom: bool = False                   # read the box again, enlarged, where it holds no text

    def box_on(self, screen: str) -> Optional[Box]:
        """Where this counter is on a screen."""
        return self.boxes.get(screen, self.box)

    def parse(self, text: str) -> ParsedNumber:
        """Read this counter's value from one recognised text, by this counter's settings.

        The one place that decides between number and timer reading, so every module reads
        a counter the same way.
        """
        regex = self.pattern.regex if self.pattern else None
        if self.kind == "timer":
            return parse_timer(text, pattern=regex, timer_format=self.format,
                               decimals=self.decimals)
        return parse_number(text, pattern=regex, decimals=self.decimals, suffixes=self.suffixes)


@dataclass
class DifficultyRule:
    """Where the difficulty banner is and which on-screen texts mean which difficulty.

    The names are free: "Hard" and "Very Hard" as in the owner's format, or the game's own
    words ("Easy", "Medium"). `default` is written when no banner is shown; "" leaves the
    cell empty."""
    box: Optional[Box] = None
    default: str = DEFAULT_DIFFICULTY
    labels: Dict[str, List[TextPattern]] = field(default_factory=dict)  # name -> its texts

    def names(self) -> List[str]:
        """Every difficulty a level can get: the default first, then the labels. With only
        the usual names they come in the usual order (rules list "Very Hard" before "Hard" so
        the longer text is tried first); with the game's own names, in the order written."""
        others = [name for name in self.labels if name != self.default]
        if all(name in DIFFICULTIES for name in others):
            others = [name for name in DIFFICULTIES if name in others]
        return ([self.default] if self.default else []) + others


@dataclass
class BoosterPrice:
    """What one use of a booster costs."""
    counter: str
    amount: float


@dataclass
class BoosterRule:
    """One booster: where its icon and count are and how its use shows on screen."""
    name: str
    type: str = ""                       # "Gameplay" or "Pre-Level" ("" = for the owner)
    icon_box: Optional[Box] = None
    count_box: Optional[Box] = None
    count_pattern: Optional[TextPattern] = None
    overlay_text: List[TextPattern] = field(default_factory=list)
    overlay_box: Optional[Box] = None
    price: Optional[BoosterPrice] = None
    design_purpose: str = ""
    # The screens where the count is shown; None = learned from the recording. Small badges
    # are not read on every frame, so learning can throw good readings away: declare them.
    screens: Optional[List[str]] = None
    zoom: bool = False                   # read count_box again, enlarged, where it holds no text

    def counter_name(self) -> str:
        """The name under which this booster's count is read as a counter."""
        return BOOSTER_COUNTER_PREFIX + self.name

    def count_rule(self) -> Optional[CounterRule]:
        """The counter that reads this booster's remaining count, if it is on screen."""
        if self.count_box is None and self.count_pattern is None:
            return None
        return CounterRule(name=self.counter_name(), kind="other", box=self.count_box,
                           pattern=self.count_pattern, suffixes="", screens=self.screens,
                           zoom=self.zoom)


@dataclass
class BlockerRule:
    """One blocker type and the picture it is recognised by."""
    name: str
    icon: str = ""                       # as written, relative to the rules file
    icon_path: str = ""                  # the same file as an absolute path
    placement: str = ""
    description: str = ""
    match_threshold: float = DEFAULT_MATCH_THRESHOLD


@dataclass
class TutorialRule:
    """Which screens are tutorial popups and where their text is."""
    screens: List[str] = field(default_factory=list)
    box: Optional[Box] = None


@dataclass
class BoardRule:
    """Where the board is. `rows` and `cols` only for games with one fixed board size."""
    box: Box
    rows: Optional[int] = None
    cols: Optional[int] = None
    max_colors: int = DEFAULT_MAX_COLORS
    colors: Dict[str, str] = field(default_factory=dict)  # colour name -> "#rrggbb"
    frame_color: str = ""        # "#rrggbb" of a frame drawn around the board, "" = no frame
    frame_cells: float = 0.0     # how thick that frame is, in cells
    empty_color: str = ""        # "#rrggbb" of an empty cell inside the frame


@dataclass
class AudioRule:
    """How loud and how close a jingle must be to confirm a result screen."""
    window_ms: int = DEFAULT_AUDIO_WINDOW_MS
    spike_ratio: float = DEFAULT_AUDIO_SPIKE_RATIO
    min_rms: float = DEFAULT_AUDIO_MIN_RMS
    confirm_within_ms: int = DEFAULT_AUDIO_CONFIRM_WITHIN_MS


@dataclass
class Rules:
    """A whole rules file, checked and typed. Field names follow the keys of the file."""
    game: str = ""
    author: str = ""
    level: LevelRule = field(default_factory=LevelRule)
    screens: List[ScreenRule] = field(default_factory=list)
    default_with_level: str = DEFAULT_SCREEN_WITH_LEVEL
    default: str = DEFAULT_SCREEN
    play_screens: List[str] = field(default_factory=lambda: [DEFAULT_SCREEN_WITH_LEVEL])
    win_screens: List[str] = field(default_factory=list)
    fail_screens: List[str] = field(default_factory=list)
    shop_screens: List[str] = field(default_factory=list)
    ad_screens: List[str] = field(default_factory=list)
    menu_screens: List[str] = field(default_factory=list)
    overlay_screens: List[str] = field(default_factory=list)
    continue_screens: List[str] = field(default_factory=list)
    min_play_ms: int = DEFAULT_MIN_PLAY_MS
    min_play_frames: Optional[int] = None  # only in 0.1.0 files; see min_play_ms_at
    max_gap_ms: int = DEFAULT_MAX_GAP_MS
    flicker_ms: int = DEFAULT_FLICKER_MS
    coverage_gap_ms: int = DEFAULT_COVERAGE_GAP_MS
    min_conf: float = DEFAULT_MIN_CONF
    settle_ms: int = DEFAULT_SETTLE_MS
    spike_max_ms: Optional[int] = None   # None = two sampling steps, at most a second
    regions: List[Region] = field(default_factory=list)
    counters: List[CounterRule] = field(default_factory=list)
    difficulty: DifficultyRule = field(default_factory=DifficultyRule)
    boosters: List[BoosterRule] = field(default_factory=list)
    blockers: List[BlockerRule] = field(default_factory=list)
    tutorial: TutorialRule = field(default_factory=TutorialRule)
    board: Optional[BoardRule] = None    # None = the rules declare no board
    level_metrics: List[MetricColumn] = field(default_factory=list)
    level_metrics_title: str = DEFAULT_METRICS_TITLE
    # Screens where a currency is taken away without being spent (a prestige or rebirth
    # reset). A fall there is labelled "reset" and not counted as spent. A counter's own
    # "reset_screens" replace these for that counter.
    reset_screens: List[str] = field(default_factory=list)

    def resets_of(self, counter: str) -> List[str]:
        """The reset screens that apply to one counter."""
        for rule in self.counters:
            if rule.name == counter and rule.reset_screens is not None:
                return rule.reset_screens
        return self.reset_screens
    audio: AudioRule = field(default_factory=AudioRule)
    warnings: List[str] = field(default_factory=list)  # worth telling the owner; not errors
    path: str = ""                       # the file these rules were loaded from
    min_play_ms_is_set: bool = False     # True when the file gives "min_play_ms" itself

    def role_of(self, screen: str) -> str:
        """The role of a screen name: play, win, fail, overlay, continue, shop, ad, menu
        or other. Roles are how the timeline stays free of game-specific names."""
        for key, role in ROLE_LISTS:
            if screen in getattr(self, key):
                return role
        return DEFAULT_ROLE

    def screen_names(self) -> List[str]:
        """Every screen name a frame can get: the rule names, then the two defaults."""
        names: List[str] = []
        for name in [rule.name for rule in self.screens] + [self.default_with_level, self.default]:
            if name not in names:
                names.append(name)
        return names

    def min_play_ms_at(self, step_ms: int) -> int:
        """The shortest play stretch that counts as an attempt, for one sampling step.

        A file that sets "min_play_ms" means exactly that. A 0.1.0 file that only has
        "min_play_frames" meant "at least N sampled frames": that is a time only once the
        sampling step is known, so the timeline asks here per video (and reports the
        conversion as a `rules_warning`). The threshold lies half a step below N steps, so
        N lines always pass and N - 1 never do, also when the steps are not all equal.
        """
        if self.min_play_ms_is_set or self.min_play_frames is None or step_ms <= 0:
            return self.min_play_ms
        return max(0, (2 * self.min_play_frames - 1) * step_ms // 2)

    def counters_to_read(self) -> List[CounterRule]:
        """The declared counters, then one "booster:<name>" counter per booster count."""
        counters = list(self.counters)
        for booster in self.boosters:
            count_rule = booster.count_rule()
            if count_rule is not None:
                counters.append(count_rule)
        return counters

    def rule_boxes(self) -> List[Tuple[str, Box]]:
        """Every box in which a rule reads text, with a plain name for messages.

        These are the boxes as written (not merged, not padded): the level label, screen
        rules, counters, the difficulty banner, booster counts and overlays, tutorial
        popups and the explicit "regions". The board and booster icons are not in the
        list: they are looked at as pictures, not read as text.
        """
        candidates: List[Tuple[str, Optional[Box]]] = [("level", self.level.box)]
        for screen in self.screens:
            candidates.append(('screen "%s"' % screen.name, screen.box))
            if screen.reward is not None:
                candidates.append(('screen "%s" reward' % screen.name, screen.reward.box))
        for counter in self.counters:
            candidates.append(('counter "%s"' % counter.name, counter.box))
            for screen, box in counter.boxes.items():
                candidates.append(('counter "%s" on "%s"' % (counter.name, screen), box))
        candidates.append(("difficulty", self.difficulty.box))
        for booster in self.boosters:
            candidates.append(('booster "%s" count' % booster.name, booster.count_box))
            candidates.append(('booster "%s" overlay' % booster.name, booster.overlay_box))
        candidates.append(("tutorial", self.tutorial.box))
        for region in self.regions:
            candidates.append(('region "%s"' % region.name, region.box))
        return [(name, box) for name, box in candidates if box is not None]

    def region_boxes(self) -> List[Tuple[str, Box]]:
        """The areas to read in --regions mode, as (name, box), from top to bottom.

        Built from `rule_boxes`: a box inside another is dropped, boxes that overlap or
        touch become their bounding box, and each result is grown by REGION_PADDING on
        every side (kept inside the frame). Growing can make two regions overlap; those are
        merged as well, so no text is ever read twice. Names are "r1", "r2", ...
        """
        merged = merge_boxes([box for _, box in self.rule_boxes()])
        padded = merge_boxes([pad_box(box, REGION_PADDING) for box in merged])
        ordered = sorted(padded, key=lambda box: (box[1], box[0], box[3], box[2]))
        return [("r%d" % number, box) for number, box in enumerate(ordered, 1)]

    def rules_without_box(self) -> List[str]:
        """The rules that read text but have no box, by name.

        Such a rule looks at the whole frame, so reading only regions would miss its text.
        `run --regions` names these and falls back to reading the whole frame.
        """
        names: List[str] = []
        if self.level.pattern is not None and self.level.box is None:
            names.append("level")
        for screen in self.screens:
            if screen.text and screen.box is None:
                names.append('screen "%s"' % screen.name)
            if screen.reward is not None and screen.reward.shows_amount() \
                    and screen.reward.box is None:
                names.append('screen "%s" reward' % screen.name)
        for counter in self.counters:
            if counter.box is None and not counter.boxes:
                names.append('counter "%s"' % counter.name)
        if self.difficulty.labels and self.difficulty.box is None:
            names.append("difficulty")
        for booster in self.boosters:
            if booster.count_pattern is not None and booster.count_box is None:
                names.append('booster "%s" count' % booster.name)
            if booster.overlay_text and booster.overlay_box is None:
                names.append('booster "%s" overlay' % booster.name)
        if self.tutorial.screens and self.tutorial.box is None:
            names.append("tutorial")
        return names


# --- Boxes. -------------------------------------------------------------------------------

def box_contains(outer: Box, inner: Box) -> bool:
    """True when `inner` lies completely inside `outer` (edges may coincide)."""
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and inner[2] <= outer[2] and inner[3] <= outer[3])


def boxes_touch(first: Box, second: Box) -> bool:
    """True when two boxes overlap or share an edge or a corner."""
    return (first[0] <= second[2] and second[0] <= first[2]
            and first[1] <= second[3] and second[1] <= first[3])


def bounding_box(first: Box, second: Box) -> Box:
    """The smallest box that holds both boxes."""
    return (min(first[0], second[0]), min(first[1], second[1]),
            max(first[2], second[2]), max(first[3], second[3]))


def pad_box(box: Box, padding: float) -> Box:
    """Grow a box by `padding` (a share of the frame) on every side, kept inside the frame."""
    return (round(max(0.0, box[0] - padding), BOX_DECIMALS),
            round(max(0.0, box[1] - padding), BOX_DECIMALS),
            round(min(1.0, box[2] + padding), BOX_DECIMALS),
            round(min(1.0, box[3] + padding), BOX_DECIMALS))


def merge_boxes(boxes: Sequence[Box]) -> List[Box]:
    """Merge boxes until no two overlap or touch.

    Two boxes that touch are replaced by their bounding box (which drops a box that lies
    inside another). A new bounding box can touch a third box, so this repeats until
    nothing changes. One recognition call per region has a fixed cost, so fewer, larger
    regions are also faster than many small ones.
    """
    merged = [tuple(box) for box in boxes]
    pair = _first_touching_pair(merged)
    while pair is not None:
        first, second = pair
        merged[first] = bounding_box(merged[first], merged[second])
        del merged[second]
        pair = _first_touching_pair(merged)
    return merged


def _first_touching_pair(boxes: Sequence[Box]) -> Optional[Tuple[int, int]]:
    """The positions of the first two boxes that touch, or None when none do."""
    for first in range(len(boxes)):
        for second in range(first + 1, len(boxes)):
            if boxes_touch(boxes[first], boxes[second]):
                return first, second
    return None


# --- Reading and checking the file. -------------------------------------------------------

def load_rules(path: str) -> Rules:
    """Read and check a rules file.

    Raises `RulesError` when the file is missing, is not valid JSON or has any problem; the
    message lists all problems at once so the owner can fix them in one go.
    """
    config = _read_json(path)
    base_dir = os.path.dirname(os.path.abspath(path))
    return parse_rules(config, base_dir=base_dir, path=path)


def parse_rules(config: object, base_dir: str = "", path: str = "") -> Rules:
    """Check a rules file that is already loaded (a dict) and build the typed `Rules`.

    `base_dir` is the folder that icon paths are relative to. Tests and tools that build
    rules in memory use this directly; `load_rules` is the entry point for files.
    """
    problems = _Problems()
    top = _Section(config, "Top level", _TOP_KEYS, problems)
    rules = Rules(path=path)
    rules.game = top.text("game")
    rules.author = top.text("author")
    rules.level = _load_level(top, problems)
    rules.screens = _load_screens(top, problems)
    rules.default_with_level = top.text("default_with_level", DEFAULT_SCREEN_WITH_LEVEL)
    rules.default = top.text("default", DEFAULT_SCREEN)
    _load_thresholds(top, rules, problems)
    _load_roles(top, rules, problems)
    rules.regions = _load_regions(top, problems)
    rules.counters = _load_counters(top, rules, problems)
    _check_rewards(rules, problems)
    rules.difficulty = _load_difficulty(top, problems)
    rules.boosters = _load_boosters(top, rules, problems)
    rules.board = _load_board(top, problems)
    rules.blockers = _load_blockers(top, rules, base_dir, problems)
    rules.tutorial = _load_tutorial(top, rules, problems)
    rules.level_metrics = _load_level_metrics(top, rules, problems)
    rules.level_metrics_title = top.text("level_metrics_title", DEFAULT_METRICS_TITLE)
    rules.reset_screens = top.strings("reset_screens")
    _check_screen_names(rules.reset_screens, "reset_screens", rules, top)
    rules.audio = _load_audio(top, problems)
    rules.warnings = problems.warnings
    if problems.errors:
        raise RulesError(problems.errors, path)
    return rules


def _read_json(path: str) -> object:
    """Read the JSON of a rules file, turning every way this can fail into a RulesError."""
    duplicates: List[str] = []

    def keep_pairs(pairs: List[Tuple[str, object]]) -> Dict[str, object]:
        seen: Dict[str, object] = {}
        for key, value in pairs:
            if key in seen and not key.startswith("_") and key not in duplicates:
                duplicates.append(key)
            seen[key] = value
        return seen

    def reject_constant(name: str) -> object:
        raise _NotANumber(name)

    try:
        with open(path, encoding="utf-8-sig") as handle:
            config = json.load(handle, object_pairs_hook=keep_pairs,
                               parse_constant=reject_constant)
    except FileNotFoundError as error:
        raise RulesError(["the file does not exist. Check the path after --rules."],
                         path) from error
    except OSError as error:
        raise RulesError(["the file could not be read (%s)." % error.strerror], path) from error
    except UnicodeDecodeError as error:
        raise RulesError(["the file is not plain text in UTF-8. Save it again as UTF-8."],
                         path) from error
    except json.JSONDecodeError as error:
        raise RulesError([
            "it is not valid JSON: %s at line %d, column %d. Look there, and just before it, "
            "for a missing or extra comma, quote or bracket."
            % (error.msg, error.lineno, error.colno)], path) from error
    except _NotANumber as error:
        raise RulesError(['it contains %s, which is not a number GameDecon can use.' % error],
                         path) from error
    if duplicates:
        raise RulesError(['the key "%s" is written twice in the same object; only one of them '
                          'would be used. Remove or rename one.' % key for key in duplicates],
                         path)
    return config


class _NotANumber(ValueError):
    """Raised while reading JSON that contains NaN or Infinity."""


class _Problems:
    """Collects everything wrong with a rules file so it can be reported in one go."""

    def __init__(self) -> None:
        self.errors: List[str] = []
        self.warnings: List[str] = []

    def error(self, where: str, message: str) -> None:
        """Record something that makes the file unusable."""
        self.errors.append("%s: %s" % (where, message))

    def warn(self, where: str, message: str) -> None:
        """Record something the owner should know that does not stop the run."""
        self.warnings.append("%s: %s" % (where, message))


def _quote(value: object) -> str:
    """Show a value the way it is written in the rules file."""
    return json.dumps(value, ensure_ascii=False)


def _did_you_mean(word: str, choices: Sequence[str]) -> str:
    """Return ' Did you mean "x"?' for the choice nearest to `word`, or ''."""
    by_lower = {choice.lower(): choice for choice in choices}
    if word.lower() in by_lower:
        return ' Did you mean "%s"?' % by_lower[word.lower()]
    close = difflib.get_close_matches(word, list(choices), n=1)
    if close:
        return ' Did you mean "%s"?' % close[0]
    return ""


def _is_number(value: object) -> bool:
    """True for JSON numbers (true and false are not numbers)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_anchored(source: str) -> bool:
    """True when a pattern uses ^ or $ (or \\A, \\Z) outside a character class.

    Escaped characters and the inside of [...] are skipped, so "[^0-9]" and "\\$" are not
    anchors.
    """
    position = 0
    in_class = False
    while position < len(source):
        character = source[position]
        if character == "\\":
            if not in_class and source[position + 1:position + 2] in ("A", "Z"):
                return True
            position += 2
            continue
        if in_class:
            in_class = character != "]"
        elif character == "[":
            in_class = True
            # "]" directly after "[" or "[^" is a literal bracket, not the end of the class.
            if source[position + 1:position + 2] == "^":
                position += 1
            if source[position + 1:position + 2] == "]":
                position += 1
        elif character in "^$":
            return True
        position += 1
    return False


class _Section:
    """One object of the rules file while it is being read.

    Creating a section reports unknown keys; each getter checks the type of one value,
    reports a problem in plain words when it is wrong, and returns the default instead so
    reading can go on and find every other problem too.
    """

    def __init__(self, data: object, where: str, keys: Sequence[str],
                 problems: _Problems) -> None:
        self.where = where
        self.problems = problems
        self.values: Dict[str, object] = {}
        if not isinstance(data, dict):
            self.error("this must be an object in curly brackets { }, found %s." % _quote(data))
            return
        for key, value in data.items():
            if key.startswith("_"):
                continue  # a comment
            if key not in keys:
                self.error('unknown key "%s".%s' % (key, self._key_hint(key, keys)))
            elif value is not None:
                self.values[key] = value

    @staticmethod
    def _key_hint(key: str, keys: Sequence[str]) -> str:
        hint = _did_you_mean(key, keys)
        if hint:
            return hint
        return " The keys allowed here are: %s." % ", ".join(keys)

    def error(self, message: str) -> None:
        """Report a problem in this object."""
        self.problems.error(self.where, message)

    def warn(self, message: str) -> None:
        """Report a warning about this object."""
        self.problems.warn(self.where, message)

    def has(self, key: str) -> bool:
        """True when the key is present (and not null)."""
        return key in self.values

    def require(self, key: str, why: str) -> bool:
        """Report a missing required key. `why` says what the key is for."""
        if key in self.values:
            return True
        self.error('the key "%s" is missing (%s).' % (key, why))
        return False

    def text(self, key: str, default: str = "") -> str:
        """A string value."""
        value = self.values.get(key, default)
        if isinstance(value, str):
            return value
        self.error('"%s" must be text in double quotes, found %s.' % (key, _quote(value)))
        return default

    def choice(self, key: str, choices: Sequence[str], default: str) -> str:
        """A string that must be one of `choices`."""
        if key not in self.values:
            return default
        value = self.values[key]
        if isinstance(value, str) and value in choices:
            return value
        hint = _did_you_mean(value, choices) if isinstance(value, str) else ""
        self.error('"%s" must be one of %s, found %s.%s'
                   % (key, ", ".join(choices), _quote(value), hint))
        return default

    def boolean(self, key: str) -> bool:
        """A true/false value (false when absent)."""
        value = self.values.get(key, False)
        if isinstance(value, bool):
            return value
        self.error('"%s" must be true or false (without quotes), found %s.' % (key, _quote(value)))
        return False

    def number(self, key: str, default: float, minimum: float = 0.0,
               maximum: Optional[float] = None) -> float:
        """A number within [minimum, maximum]."""
        if key not in self.values:
            return default
        value = self.values[key]
        if not _is_number(value):
            self.error('"%s" must be a number, found %s.' % (key, _quote(value)))
            return default
        too_small = value < minimum
        too_large = maximum is not None and value > maximum
        if too_small or too_large:
            if maximum is None:
                allowed = "%g or more" % minimum
            else:
                allowed = "between %g and %g" % (minimum, maximum)
            self.error('"%s" must be %s, found %s.' % (key, allowed, _quote(value)))
            return default
        return float(value)

    def integer(self, key: str, default: int, minimum: int = 0) -> int:
        """A whole number of at least `minimum` (`default` when absent or wrong)."""
        value = self.optional_integer(key, minimum)
        return default if value is None else value

    def optional_integer(self, key: str, minimum: int = 0) -> Optional[int]:
        """A whole number of at least `minimum`, or None when absent or wrong."""
        if key not in self.values:
            return None
        value = self.values[key]
        is_whole = _is_number(value) and (isinstance(value, int) or value.is_integer())
        if not is_whole or value < minimum:
            self.error('"%s" must be a whole number of %d or more, found %s.'
                       % (key, minimum, _quote(value)))
            return None
        return int(value)

    def box(self, key: str) -> Optional[Box]:
        """A box [x1, y1, x2, y2] in fractions of the frame, or None when absent."""
        if key not in self.values:
            return None
        value = self.values[key]
        is_four_numbers = (isinstance(value, list) and len(value) == 4
                           and all(_is_number(number) for number in value))
        if not is_four_numbers:
            self.error('"%s" must be four numbers [x1, y1, x2, y2] between 0 and 1, found %s.'
                       % (key, _quote(value)))
            return None
        x1, y1, x2, y2 = (float(number) for number in value)
        valid = True
        if min(x1, y1, x2, y2) < 0 or max(x1, y1, x2, y2) > 1:
            self.error('"%s" %s reaches outside the frame: every number must be between 0 '
                       '(left or top edge) and 1 (right or bottom edge).' % (key, _quote(value)))
            valid = False
        if x1 >= x2:
            self.error('"%s" %s has no width: x1 (%s) must be smaller than x2 (%s). A box is '
                       '[x1, y1, x2, y2] from the top-left corner.'
                       % (key, _quote(value), _quote(value[0]), _quote(value[2])))
            valid = False
        if y1 >= y2:
            self.error('"%s" %s has no height: y1 (%s) must be smaller than y2 (%s). A box is '
                       '[x1, y1, x2, y2] from the top-left corner.'
                       % (key, _quote(value), _quote(value[1]), _quote(value[3])))
            valid = False
        return (x1, y1, x2, y2) if valid else None

    def strings(self, key: str) -> List[str]:
        """A list of strings (empty when absent)."""
        return self.string_list(key, self.values.get(key, []))

    def string_list(self, key: str, value: object) -> List[str]:
        """Check that `value` (found under `key`) is a list of strings and return it."""
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return list(value)
        example = '["%s"]' % value if isinstance(value, str) else '["first", "second"]'
        self.error('"%s" must be a list of texts in square brackets, for example %s; found %s.'
                   % (key, example, _quote(value)))
        return []

    def items(self, key: str) -> List[object]:
        """A list of objects (empty when absent)."""
        value = self.values.get(key, [])
        if isinstance(value, list):
            return value
        self.error('"%s" must be a list in square brackets [ ], found %s.' % (key, _quote(value)))
        return []

    def mapping(self, key: str) -> Dict[str, object]:
        """An object with free keys (comments removed; empty when absent)."""
        value = self.values.get(key, {})
        if isinstance(value, dict):
            return {name: item for name, item in value.items() if not name.startswith("_")}
        self.error('"%s" must be an object in curly brackets { }, found %s.' % (key, _quote(value)))
        return {}

    def pattern(self, key: str, group_example: str = "") -> Optional[TextPattern]:
        """One text pattern, or None when absent or invalid.

        A non-empty `group_example` means the pattern must capture a number in round
        brackets; the example is shown when it does not.
        """
        if key not in self.values:
            return None
        return self.compile(key, self.values[key], group_example)

    def patterns(self, key: str) -> List[TextPattern]:
        """A list of text patterns; invalid ones are reported and left out."""
        return self.compile_all(key, self.strings(key))

    def compile_all(self, key: str, sources: Sequence[str]) -> List[TextPattern]:
        """Compile several patterns found under `key`, leaving out the invalid ones."""
        compiled = [self.compile(key, source) for source in sources]
        return [pattern for pattern in compiled if pattern is not None]

    def compile(self, key: str, source: object,
                group_example: str = "") -> Optional[TextPattern]:
        """Compile one pattern found under `key`, reporting what is wrong with it."""
        if not isinstance(source, str):
            self.error('the pattern in "%s" must be text in double quotes, found %s.'
                       % (key, _quote(source)))
            return None
        try:
            regex = compile_pattern(source)
        except re.error as error:
            self.error('the pattern %s in "%s" is not a valid regular expression (%s). To '
                       'match a sign such as ( ) [ ] . * + ? itself, write two backslashes '
                       'before it, for example %s.'
                       % (_quote(source), key, error, _quote(_ESCAPED_SIGN_EXAMPLE)))
            return None
        if group_example and regex.groups < 1:
            self.error('the pattern %s in "%s" must put the number in round brackets, for '
                       'example %s.' % (_quote(source), key, _quote(group_example)))
            return None
        return TextPattern(source=source, regex=regex, anchored=_is_anchored(source))


def _item_where(kind: str, number: int, item: object) -> str:
    """Name one entry of a list for messages: 'Screen "shop"' or 'Screen 3'."""
    if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]:
        return '%s "%s"' % (kind, item["name"])
    return "%s %d" % (kind, number)


def _report_duplicates(names: Sequence[str], what: str, problems: _Problems) -> None:
    """Report every name that is used more than once in a list that needs unique names."""
    reported: List[str] = []
    for name in names:
        if name and names.count(name) > 1 and name not in reported:
            reported.append(name)
            problems.error("Top level", 'the %s name "%s" is used %d times; every %s needs its '
                           'own name.' % (what, name, names.count(name), what))


def _check_screen_names(names: Sequence[str], key: str, rules: Rules, section: _Section) -> None:
    """Report names in a list of screens that no rule and no default produces."""
    known = rules.screen_names()
    for name in names:
        if name not in known:
            section.error('"%s" names the screen "%s", but there is no screen rule with that '
                          'name.%s' % (key, name, _did_you_mean(name, known)))


def _load_level(top: _Section, problems: _Problems) -> LevelRule:
    if not top.has("level"):
        return LevelRule()
    section = _Section(top.values["level"], '"level"', _LEVEL_KEYS, problems)
    rule = LevelRule(pattern=section.pattern("pattern", group_example=_LEVEL_PATTERN_EXAMPLE),
                     box=section.box("box"),
                     first_level=section.integer("first_level", DEFAULT_FIRST_LEVEL),
                     none=section.boolean("none"),
                     next_level_is_win=section.boolean("next_level_is_win"))
    if rule.none and (rule.pattern is not None or section.has("first_level")):
        section.warn('"none": true means the game has no levels; "pattern" and "first_level" '
                     'are not used.')
    if rule.next_level_is_win and (rule.none or rule.pattern is None):
        section.warn('"next_level_is_win" does nothing here: it needs the level number, so a '
                     '"pattern" and no "none": true.')
    return rule


def _load_screens(top: _Section, problems: _Problems) -> List[ScreenRule]:
    screens: List[ScreenRule] = []
    for number, item in enumerate(top.items("screens"), 1):
        section = _Section(item, _item_where("Screen", number, item), _SCREEN_KEYS, problems)
        section.require("name", "every screen rule needs a name, for example \"shop\"")
        rule = ScreenRule(name=section.text("name"), text=section.patterns("text"),
                          box=section.box("box"),
                          only_without_level=section.boolean("only_without_level"),
                          match_all=section.boolean("all"),
                          reward=_load_reward(section))
        if section.values.get("text", []) == []:
            section.warn('it has no "text" patterns, so it can never match.')
        screens.append(rule)
    names = [screen.name for screen in screens]
    for name in sorted({name for name in names if names.count(name) > 1}):
        problems.warn('"screens"', '%d screen rules share the name "%s". That is right for '
                      'one screen recognised in two ways (two boxes, two texts); if not, '
                      'check the spelling.' % (names.count(name), name))
    return screens


def _load_reward(section: _Section) -> Optional[RewardRule]:
    """A screen's "reward": {"counter": ..., "source": ..., "pattern": ..., "box": ...}."""
    if not section.has("reward"):
        return None
    inner = _Section(section.values["reward"], '%s "reward"' % section.where, _REWARD_KEYS,
                     section.problems)
    if not isinstance(section.values["reward"], dict):
        return None
    named = inner.require("counter", "the name of the currency the reward is added to")
    named = inner.require("source", "where the reward comes from, for example \"wheel\"") and named
    pattern = inner.pattern("pattern", group_example=_NUMBER_PATTERN_EXAMPLE)
    if inner.has("box") and not inner.has("pattern"):
        pattern = inner.compile("pattern", DEFAULT_REWARD_PATTERN)
    reward = RewardRule(counter=inner.text("counter"), source=inner.text("source").strip(),
                        pattern=pattern, box=inner.box("box"))
    if named and isinstance(inner.values["source"], str) and not reward.source:
        inner.error('"source" must not be empty: it is the name shown in the economy.')
    return reward if named else None


def _check_rewards(rules: Rules, problems: _Problems) -> None:
    """Every "reward" must add to a declared currency, and one popup can name only one source
    per currency."""
    currencies = [counter.name for counter in rules.counters if counter.kind == "currency"]
    seen: List[Tuple[str, str]] = []
    for screen in rules.screens:
        if screen.reward is None:
            continue
        where = 'Screen "%s" "reward"' % screen.name
        if screen.reward.counter not in currencies:
            problems.error(where, '"counter" names "%s", but there is no counter of kind '
                           '"currency" with that name.%s' % (
                               screen.reward.counter,
                               _did_you_mean(screen.reward.counter, currencies)))
        key = (screen.name, screen.reward.counter)
        if key in seen:
            problems.error(where, 'the screen "%s" has two rewards for the counter "%s"; give '
                           'the two popups different screen names.' % key)
        seen.append(key)


def _load_thresholds(top: _Section, rules: Rules, problems: _Problems) -> None:
    """Read the timing thresholds and the confidence limit into `rules`."""
    rules.min_play_ms_is_set = top.has("min_play_ms")
    rules.min_play_ms = top.integer("min_play_ms", DEFAULT_MIN_PLAY_MS)
    rules.min_play_frames = top.optional_integer("min_play_frames", minimum=1)
    rules.max_gap_ms = top.integer("max_gap_ms", DEFAULT_MAX_GAP_MS)
    rules.flicker_ms = top.integer("flicker_ms", DEFAULT_FLICKER_MS)
    rules.coverage_gap_ms = top.integer("coverage_gap_ms", DEFAULT_COVERAGE_GAP_MS)
    rules.settle_ms = top.integer("settle_ms", DEFAULT_SETTLE_MS)
    rules.spike_max_ms = top.optional_integer("spike_max_ms")
    rules.min_conf = top.number("min_conf", DEFAULT_MIN_CONF, minimum=0.0, maximum=1.0)
    if rules.min_play_ms_is_set and rules.min_play_frames is not None:
        problems.warn("Top level", '"min_play_frames" is ignored because "min_play_ms" is set. '
                      'Remove "min_play_frames".')


def _load_roles(top: _Section, rules: Rules, problems: _Problems) -> None:
    """Read the role lists into `rules` and check that no screen has two roles."""
    lists_of_screen: Dict[str, List[str]] = {}
    for key, _ in ROLE_LISTS:
        if key == "play_screens" and not top.has(key):
            names = [rules.default_with_level]
            label = 'play_screens (by default, because it is "default_with_level")'
        else:
            names = top.strings(key)
            label = key
            _check_screen_names(names, key, rules, top)
        setattr(rules, key, names)
        for name in names:
            lists_of_screen.setdefault(name, [])
            if label not in lists_of_screen[name]:
                lists_of_screen[name].append(label)
    for name, labels in lists_of_screen.items():
        if len(labels) > 1:
            problems.error("Top level", 'the screen "%s" is in more than one role list: %s. A '
                           'screen can have only one role.' % (name, " and ".join(labels)))


def _load_regions(top: _Section, problems: _Problems) -> List[Region]:
    regions: List[Region] = []
    for number, item in enumerate(top.items("regions"), 1):
        section = _Section(item, _item_where("Region", number, item), _REGION_KEYS, problems)
        box = section.box("box")
        if section.require("box", "a region is an area to read: [x1, y1, x2, y2]") and box:
            regions.append(Region(name=section.text("name", "region %d" % number), box=box))
    _report_duplicates([region.name for region in regions], "region", problems)
    return regions


def _load_counters(top: _Section, rules: Rules, problems: _Problems) -> List[CounterRule]:
    counters: List[CounterRule] = []
    for number, item in enumerate(top.items("counters"), 1):
        section = _Section(item, _item_where("Counter", number, item), _COUNTER_KEYS, problems)
        counters.append(_load_counter(section, rules))
    _report_duplicates([counter.name for counter in counters], "counter", problems)
    return counters


def _load_counter(section: _Section, rules: Rules) -> CounterRule:
    section.require("name", "every counter needs a name, for example \"coins\"")
    counter = CounterRule(
        name=section.text("name"),
        kind=section.choice("kind", COUNTER_KINDS, DEFAULT_COUNTER_KIND),
        box=section.box("box"),
        pattern=section.pattern("pattern", group_example=_NUMBER_PATTERN_EXAMPLE),
        format=section.choice("format", TIMER_FORMATS, ""),
        decimals=section.boolean("decimals"),
        suffixes=_load_suffixes(section),
        screens=section.strings("screens") if section.has("screens") else None,
        animation=section.choice("animation", COUNTER_ANIMATIONS, DEFAULT_COUNTER_ANIMATION),
        reset_screens=section.strings("reset_screens") if section.has("reset_screens") else None,
        boxes=_load_screen_boxes(section),
        stale_ms=(int(section.number("stale_ms", 0, maximum=MAX_STALE_MS))
                  if section.has("stale_ms") else None),
        only_rises=section.boolean("only_rises"),
        zoom=section.boolean("zoom"),
    )
    if counter.zoom:
        _check_zoom(section, section.has("box") or section.has("boxes"), '"box"')
    _check_screen_names(list(counter.boxes), "boxes", rules, section)
    _check_screen_names(counter.reset_screens or [], "reset_screens", rules, section)
    if section.values and not section.has("box") and not section.has("pattern") \
            and not section.has("boxes"):
        section.error('it needs a "box" (where the number is on screen) or a "pattern" (the '
                      'text around the number), otherwise any number on screen would be taken.')
    if section.has("animation") and counter.kind != "currency":
        section.warn('"animation" is only used by counters of kind "currency" and is ignored '
                     'here.')
    for key in ("stale_ms", "only_rises"):
        if section.has(key) and counter.kind != "currency":
            section.warn('"%s" is only used by counters of kind "currency" and is ignored '
                         'here.' % key)
    if section.has("format") and counter.kind != "timer":
        section.warn('"format" is only used by counters of kind "timer" and is ignored here.')
    _check_screen_names(counter.screens or [], "screens", rules, section)
    return counter


def _check_zoom(section: _Section, has_box: bool, box_key: str) -> None:
    """The enlarged reading has to know where to look, and on which frames."""
    if not has_box:
        section.error('"zoom" needs %s: the small area that is enlarged and read again.' % box_key)
    if not section.values.get("screens"):
        section.error('"zoom" needs "screens", the screens that show this number, so that only '
                      'their frames are read again.')


def _load_screen_boxes(section: _Section) -> Dict[str, Box]:
    """A counter's "boxes": {"screen name": [x1, y1, x2, y2], ...}."""
    boxes: Dict[str, Box] = {}
    for screen, value in section.mapping("boxes").items():
        inner = _Section({screen: value}, '%s "boxes"' % section.where, (screen,),
                         section.problems)
        box = inner.box(screen)
        if box is not None:
            boxes[screen] = box
    return boxes


def _load_suffixes(section: _Section) -> str:
    """Read the suffix letters a counter may show ("KMk"), matched as written."""
    suffixes = section.text("suffixes", DEFAULT_SUFFIXES)
    unknown = [letter for letter in suffixes if letter.upper() not in SUFFIX_MULTIPLIERS]
    if unknown:
        section.error('"suffixes" may only contain the letters %s (upper or lower case, '
                      'matched as written), found %s.'
                      % (", ".join(sorted(SUFFIX_MULTIPLIERS)), _quote(section.values["suffixes"])))
        return DEFAULT_SUFFIXES
    return suffixes


def _load_difficulty(top: _Section, problems: _Problems) -> DifficultyRule:
    if not top.has("difficulty"):
        return DifficultyRule()
    section = _Section(top.values["difficulty"], '"difficulty"', _DIFFICULTY_KEYS, problems)
    # "default": "" leaves the cell empty where no banner is read, instead of a guess.
    rule = DifficultyRule(box=section.box("box"),
                          default=section.text("default", DEFAULT_DIFFICULTY).strip())
    for name, texts in section.mapping("labels").items():
        if not name.strip() or "," in name or '"' in name:
            section.error('the label "%s" cannot be a difficulty name: it needs a name without '
                          'commas or quotes, such as "Hard" or the word the game shows.' % name)
            continue
        close = [known for known in DIFFICULTIES if known.lower() == name.strip().lower()]
        if close and close[0] != name:
            section.warn('the label "%s" differs from the usual "%s" only in its case; it is '
                         'written as it is.' % (name, close[0]))
        key = 'labels "%s"' % name
        rule.labels[name] = section.compile_all(key, section.string_list(key, texts))
    return rule


def _load_boosters(top: _Section, rules: Rules, problems: _Problems) -> List[BoosterRule]:
    boosters: List[BoosterRule] = []
    for number, item in enumerate(top.items("boosters"), 1):
        section = _Section(item, _item_where("Booster", number, item), _BOOSTER_KEYS, problems)
        boosters.append(_load_booster(section, rules, problems))
    _report_duplicates([booster.name for booster in boosters], "booster", problems)
    count_names = [booster.counter_name() for booster in boosters if booster.count_rule()]
    for counter in rules.counters:
        if counter.name in count_names:
            problems.error("Top level", 'the counter name "%s" is also the name under which a '
                           'booster count is read. Rename the counter.' % counter.name)
    return boosters


def _load_booster(section: _Section, rules: Rules, problems: _Problems) -> BoosterRule:
    section.require("name", "every booster needs a name, for example \"Hammer\"")
    booster = BoosterRule(
        name=section.text("name"),
        type=section.text("type"),
        icon_box=section.box("icon_box"),
        count_box=section.box("count_box"),
        count_pattern=section.pattern("count_pattern",
                                      group_example=_NUMBER_PATTERN_EXAMPLE),
        overlay_text=section.patterns("overlay_text"),
        overlay_box=section.box("overlay_box"),
        design_purpose=section.text("design_purpose"),
        screens=section.strings("screens") if section.has("screens") else None,
        zoom=section.boolean("zoom"),
    )
    if booster.zoom:
        _check_zoom(section, section.has("count_box"), '"count_box"')
    _check_screen_names(booster.screens or [], "screens", rules, section)
    if booster.type and booster.type not in BOOSTER_TYPES:
        section.warn('the type "%s" is not one of %s; it is shown in the workbook as written.%s'
                     % (booster.type, ", ".join(BOOSTER_TYPES),
                        _did_you_mean(booster.type, BOOSTER_TYPES)))
    if section.has("price"):
        booster.price = _load_price(section, rules, problems)
    return booster


def _load_price(booster: _Section, rules: Rules, problems: _Problems) -> Optional[BoosterPrice]:
    section = _Section(booster.values["price"], booster.where + " price", _PRICE_KEYS, problems)
    has_counter = section.require("counter", "the name of the counter the price is paid from")
    has_amount = section.require("amount", "how much one use costs")
    counter = section.text("counter")
    amount = section.values.get("amount")
    counter_names = [rule.name for rule in rules.counters]
    valid = has_counter and has_amount
    if has_counter and counter not in counter_names:
        section.error('"counter" names "%s", but there is no counter with that name.%s'
                      % (counter, _did_you_mean(counter, counter_names)))
        valid = False
    if has_amount and not (_is_number(amount) and amount > 0):
        section.error('"amount" must be a number above 0, found %s.' % _quote(amount))
        valid = False
    return BoosterPrice(counter=counter, amount=float(amount)) if valid else None


def _load_board(top: _Section, problems: _Problems) -> Optional[BoardRule]:
    if not top.has("board"):
        return None
    section = _Section(top.values["board"], '"board"', _BOARD_KEYS, problems)
    box = section.box("box")
    section.require("box", "the area that holds the whole board and nothing else")
    colors: Dict[str, str] = {}
    for name, value in section.mapping("colors").items():
        if isinstance(value, str) and _HEX_COLOR.fullmatch(value):
            colors[name] = value.lower()
        else:
            section.error('the colour "%s" must be written like "#d9433f" (# and six digits '
                          'from 0-9 and a-f), found %s.' % (name, _quote(value)))
    rows = section.optional_integer("rows", minimum=1)
    cols = section.optional_integer("cols", minimum=1)
    max_colors = section.integer("max_colors", DEFAULT_MAX_COLORS, minimum=1)
    frame_color, frame_cells, empty_color = _load_board_frame(section)
    if box is None:
        return None  # already reported; the other keys were still checked above
    return BoardRule(box=box, rows=rows, cols=cols, max_colors=max_colors, colors=colors,
                     frame_color=frame_color, frame_cells=frame_cells, empty_color=empty_color)


def _load_board_frame(section: _Section) -> Tuple[str, float, str]:
    """The three keys that describe a frame around the board; they only work together."""
    if not any(section.has(key) for key in _BOARD_FRAME_KEYS):
        return "", 0.0, ""
    for key, why in _BOARD_FRAME_KEYS.items():
        section.require(key, "%s; frame_color, frame_cells and empty_color go together" % why)
    found = {}
    for key in ("frame_color", "empty_color"):
        value = section.text(key)
        if section.has(key) and not _HEX_COLOR.fullmatch(value):
            section.error('"%s" must be written like "#d9433f" (# and six digits from 0-9 and '
                          'a-f), found %s.' % (key, _quote(value)))
        found[key] = value.lower()
    cells = section.number("frame_cells", 0.0, minimum=0.2, maximum=3.0)
    return found["frame_color"], cells, found["empty_color"]


def _load_blockers(top: _Section, rules: Rules, base_dir: str,
                   problems: _Problems) -> List[BlockerRule]:
    blockers: List[BlockerRule] = []
    reserved = [EMPTY_CELL] + list(COLOR_NAMES)
    if rules.board is not None:
        reserved += [name.lower() for name in rules.board.colors]
    for number, item in enumerate(top.items("blockers"), 1):
        section = _Section(item, _item_where("Blocker", number, item), _BLOCKER_KEYS, problems)
        section.require("name", "every blocker needs a name, for example \"Ice\"")
        blocker = BlockerRule(
            name=section.text("name"), icon=section.text("icon"),
            placement=section.text("placement"), description=section.text("description"),
            match_threshold=section.number("match_threshold", DEFAULT_MATCH_THRESHOLD,
                                           minimum=0.0, maximum=1.0))
        if blocker.name.lower() in reserved:
            section.error('a blocker cannot be named "%s": that word already means an empty '
                          'cell or a colour of the board. Choose another name.' % blocker.name)
        if blocker.icon:
            blocker.icon_path = os.path.normpath(os.path.join(base_dir, blocker.icon))
            if not os.path.isfile(blocker.icon_path):
                section.error('the icon file "%s" was not found (looked for %s). The path is '
                              'relative to the rules file. Cut the icon from your recording '
                              'with "python3 -m gamedecon frame ... --board-cell ROW,COL".'
                              % (blocker.icon, blocker.icon_path))
        blockers.append(blocker)
    _report_duplicates([blocker.name for blocker in blockers], "blocker", problems)
    return blockers


def _load_tutorial(top: _Section, rules: Rules, problems: _Problems) -> TutorialRule:
    if not top.has("tutorial"):
        return TutorialRule()
    section = _Section(top.values["tutorial"], '"tutorial"', _TUTORIAL_KEYS, problems)
    section.require("screens", "the names of the screens that are tutorial popups")
    rule = TutorialRule(screens=section.strings("screens"), box=section.box("box"))
    _check_screen_names(rule.screens, "screens", rules, section)
    return rule


def _load_audio(top: _Section, problems: _Problems) -> AudioRule:
    if not top.has("audio"):
        return AudioRule()
    section = _Section(top.values["audio"], '"audio"', _AUDIO_KEYS, problems)
    return AudioRule(
        window_ms=section.integer("window_ms", DEFAULT_AUDIO_WINDOW_MS, minimum=1),
        spike_ratio=section.number("spike_ratio", DEFAULT_AUDIO_SPIKE_RATIO, minimum=1.0),
        min_rms=section.number("min_rms", DEFAULT_AUDIO_MIN_RMS, minimum=0.0, maximum=1.0),
        confirm_within_ms=section.integer("confirm_within_ms", DEFAULT_AUDIO_CONFIRM_WITHIN_MS))


def metric_column(header: str, source: str,
                  highlight_at_or_below: Optional[float] = None) -> MetricColumn:
    """Build one level metric column; the source decides whether and how it is a number."""
    base = source.split(":", 1)[0]
    is_seconds = base in SECONDS_METRIC_SOURCES
    return MetricColumn(header=header, source=source, numeric=base not in TEXT_METRIC_SOURCES,
                        number_format=SECONDS_NUMBER_FORMAT if is_seconds else WHOLE_NUMBER_FORMAT,
                        highlight_at_or_below=highlight_at_or_below)


def default_level_metrics(has_timer: bool, has_board: bool) -> List[MetricColumn]:
    """The level metric columns of a rules file without "level_metrics".

    Play time and attempts are always known; the timer columns appear only when a timer
    counter is declared and the board columns only when a board is, so no column is empty
    by design.
    """
    chosen = [PLAY_TIME_METRIC]
    if has_timer:
        chosen += list(TIMER_METRICS)
    if has_board:
        chosen += list(BOARD_METRICS)
    chosen.append(ATTEMPTS_METRIC)
    return [metric_column(header, source) for header, source in chosen]


def _load_level_metrics(top: _Section, rules: Rules, problems: _Problems) -> List[MetricColumn]:
    if not top.has("level_metrics"):
        has_timer = any(counter.kind == "timer" for counter in rules.counters)
        return default_level_metrics(has_timer, rules.board is not None)
    columns: List[MetricColumn] = []
    for number, item in enumerate(top.items("level_metrics"), 1):
        header = item.get("header") if isinstance(item, dict) else None
        where = 'Level metric "%s"' % header if isinstance(header, str) else (
            "Level metric %d" % number)
        section = _Section(item, where, _METRIC_KEYS, problems)
        has_header = section.require("header", "the column title")
        has_source = section.require("source", "what the column shows, for example play_seconds")
        source = section.text("source")
        threshold = None
        if section.has("highlight_at_or_below"):
            threshold = section.number("highlight_at_or_below", 0.0, minimum=float("-inf"))
        if has_source and not _check_metric_source(source, rules, section):
            continue
        if has_header and has_source:
            columns.append(metric_column(section.text("header"), source, threshold))
    _report_duplicates([column.header for column in columns], "level metric", problems)
    return columns


def _check_metric_source(source: str, rules: Rules, section: _Section) -> bool:
    """Check one metric source; report and return False when it is not a known one."""
    if source in METRIC_SOURCES:
        return True
    base, _, name = source.partition(":")
    if base in METRIC_SOURCES_BY_NAME and name:
        return _check_metric_name(source, base, name, rules, section)
    if base in METRIC_SOURCES_BY_NAME:
        section.error('the source "%s" needs the name of a %s after a colon, for example '
                      '"%s:<name>".' % (source, METRIC_SOURCES_BY_NAME[base], base))
        return False
    by_name = [key + ":<name>" for key in METRIC_SOURCES_BY_NAME]
    hint = _did_you_mean(base, list(METRIC_SOURCES) + list(METRIC_SOURCES_BY_NAME))
    section.error('unknown source "%s".%s The sources are: %s.'
                  % (source, hint, ", ".join(list(METRIC_SOURCES) + by_name)))
    return False


def _check_metric_name(source: str, base: str, name: str, rules: Rules,
                       section: _Section) -> bool:
    """Check the name part of a source such as "counter_end:coins"."""
    what = METRIC_SOURCES_BY_NAME[base]
    if what == "blocker":
        known = [blocker.name for blocker in rules.blockers]
    elif what == "counter":
        known = [counter.name for counter in rules.counters_to_read()]
    else:
        known = list(COLOR_NAMES) + (list(rules.board.colors) if rules.board else [])
    if name in known:
        return True
    section.error('the source "%s" names the %s "%s", which the rules do not declare.%s'
                  % (source, what, name, _did_you_mean(name, known)))
    return False
