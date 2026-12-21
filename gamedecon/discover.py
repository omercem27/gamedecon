"""Discovery: what a recording shows, summarised from its text, before any rules exist.

This is the first step of writing rules for a new game, for a person or for the rules agent.
It reads ocr.jsonl and answers, without guessing at meanings:

* which texts appear, where on the screen, for how long and in how many separate stretches
  (a banner shown 6 times for 2 s each is a result screen candidate; a text on 60 % of the
  frames is part of the game's HUD);
* which texts change together and form one screen;
* which texts carry numbers, and how those numbers behave: a value that counts down by one
  per second is a timer, one that steps up by one between stretches is a level number, one
  that jumps by tens or hundreds is a currency;
* a representative frame for each, so the screen can be looked at.

From that it writes a draft rules file. The draft names roles only from a short list of
generic English UI words (VICTORY, FAILED, SHOP, ...); everything else is left as
`screen_N` with the role "other", for the agent or the owner to name. The draft is a
starting point; `assess` and `check-rules` say how good it is.
"""
import json
import os
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .model import Frame, ScanData, Text
from .numbers import parse_number, parse_timer

MIN_SECONDS = 0.5            # a text seen for less than this in total is noise
HUD_SHARE = 0.35             # on more than this share of the time: part of the HUD
TOGETHER = 0.8               # texts present on the same lines this often form one screen
BOX_MARGIN = 0.03            # boxes get 3 % of the screen as margin (the rules' advice)
MAX_TEXT_GROUPS = 60         # the report lists at most this many texts (most time first)
TIMER_TICK_MS = (700, 1300)  # a timer changes once a second of play
LEVEL_MAX_STEP = 3           # a level number goes up by 1 (2-3 when a level shows no label)
MIN_TEXT_LENGTH = 2          # single characters are almost always icons read as letters
DIGITS = re.compile(r"\d+")
MOVING_SPREAD = 0.05         # a text whose centre moves more than this is in the game world
SAME_PLACE_SHARE = 0.5       # a number field on this share of a text's lines is part of it
SIMILAR_TEXT = 0.8           # texts this alike at the same place are misreads of one text
MIN_SCREEN_SECONDS = 1.0     # shorter screen candidates are left out of the list
MAX_SCREEN_CANDIDATES = 40   # the longest candidates are listed, and every one with a role
MAX_NUMBER_FIELDS = 30       # the longest-shown number fields are listed (and drafted)
MIN_NUMBER_SECONDS = 2.0     # a number field shown for less than this is noise
# An e-mail address on screen is personal data, never part of a game's rules: such texts are
# not collected at all, so they appear in no report and no draft.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# Generic words of difficulty banners; their texts become difficulty labels, not screens.
DIFFICULTY_WORDS = ("hard", "very hard", "super hard", "extreme", "insane", "expert")

# Generic UI words and the role they suggest. Only used to name draft screens; the agent or
# the owner confirms or changes them. Checked in this order.
ROLE_HINTS = (
    ("win", ("complete", "victory", "you win", "level clear", "well done", "awesome",
             "excellent", "stage clear")),
    ("fail", ("failed", "game over", "out of moves", "out of time", "you lose", "defeat")),
    ("continue", ("continue?", "keep playing", "second chance", "revive")),
    ("shop", ("shop", "store", "bundle", "offer", "purchase")),
    ("ad", ("advertisement", "install now", "sponsored", "ad ", "skip ad")),
    ("overlay", ("tutorial", "new blocker", "new booster", "tap to", "how to")),
    ("menu", ("play", "start", "settings", "home")),
)
ROLE_SCREEN_NAMES = {"win": "complete", "fail": "failed", "continue": "continue",
                     "shop": "shop", "ad": "ad", "overlay": "tutorial", "menu": "home"}


@dataclass
class TextGroup:
    """One text (digits replaced by #) and where and when it appears."""
    pattern: str                       # "Coins ####", "LEVEL COMPLETE!", "#:##"
    box: List[float]                   # median position [x1, y1, x2, y2]
    seconds: float                     # total time on screen
    share: float                       # share of the session
    stretches: int                     # separate appearances
    lines: int
    example_frame: str                 # a frame name in the middle of its longest stretch
    example_video: str
    example_ms: int
    values: List[str] = field(default_factory=list)   # a few texts as read
    kind: str = "static"               # "static", "number", "timer", "level", "hud"


@dataclass
class NumberField:
    """A place on screen that shows a changing number."""
    label: str                         # the words next to the number ("Coins", "Level", "")
    pattern: str
    key: str                           # pattern and position, as grouped
    box: List[float]
    kind: str                          # "level", "timer", "currency", "count"
    distinct_values: int
    first_values: List[float]
    seconds: float


@dataclass
class ScreenCandidate:
    """Static texts that appear together: probably one screen."""
    name: str
    role_hint: str                     # from ROLE_HINTS, or "" when nothing matched
    texts: List[str]
    box: List[float]                   # padded union of the texts' boxes
    seconds: float
    stretches: int
    shows_level_label: bool
    example_frame: str
    example_video: str
    example_ms: int


@dataclass
class Discovery:
    videos: List[str]
    session_seconds: float
    frames: int
    texts: List[TextGroup]
    numbers: List[NumberField]
    screens: List[ScreenCandidate]
    unread_share: float                # share of time with no text at all


POSITION_CELL = 0.1          # numbers at different places are different fields


def normalise(text: str) -> str:
    """A text with every number replaced by "#", so "Coins 1250" and "Coins 900" are one text."""
    return DIGITS.sub("#", text.strip())


def text_key(text: "Text") -> str:
    """How texts are grouped: by their normalised form and, for texts with a number, by where
    they are (three booster counts "x2", "x1", "x3" side by side are three fields)."""
    key = normalise(text.s)
    if "#" not in key:
        return key
    column = int((text.x + text.w / 2) / POSITION_CELL)
    row = int((text.y + text.h / 2) / POSITION_CELL)
    return "%s @%d,%d" % (key, column, row)


def pattern_of(key: str) -> str:
    """The text part of a key (without the position)."""
    return key.split(" @", 1)[0]


def _median_box(boxes: Sequence[Tuple[float, float, float, float]]) -> List[float]:
    """The median text box as [x1, y1, x2, y2]."""
    xs = statistics.median(box[0] for box in boxes)
    ys = statistics.median(box[1] for box in boxes)
    ws = statistics.median(box[2] for box in boxes)
    hs = statistics.median(box[3] for box in boxes)
    return [round(xs, 3), round(ys, 3), round(xs + ws, 3), round(ys + hs, 3)]


def _pad(box: Sequence[float]) -> List[float]:
    return [round(max(0.0, box[0] - BOX_MARGIN), 3), round(max(0.0, box[1] - BOX_MARGIN), 3),
            round(min(1.0, box[2] + BOX_MARGIN), 3), round(min(1.0, box[3] + BOX_MARGIN), 3)]


def _union(boxes: Sequence[Sequence[float]]) -> List[float]:
    return [min(box[0] for box in boxes), min(box[1] for box in boxes),
            max(box[2] for box in boxes), max(box[3] for box in boxes)]


class _Collector:
    """Per normalised text: the lines it is on, its boxes and the texts as read."""

    def __init__(self, frames: Sequence[Frame]) -> None:
        self.frames = list(frames)
        self.lines: Dict[str, List[int]] = defaultdict(list)
        self.boxes: Dict[str, List[Tuple[float, float, float, float]]] = defaultdict(list)
        self.raw: Dict[str, List[str]] = defaultdict(list)
        for number, frame in enumerate(self.frames):
            seen = set()
            for text in frame.texts:
                if text.conf < 0.3 or not text.s.strip() or EMAIL.search(text.s):
                    continue
                key = text_key(text)
                if key in seen:
                    continue
                seen.add(key)
                self.lines[key].append(number)
                self.boxes[key].append((text.x, text.y, text.w, text.h))
                self.raw[key].append(text.s.strip())

    def seconds(self, key: str) -> float:
        return sum(self.frames[n].duration_ms for n in self.lines[key]) / 1000.0

    def stretches(self, key: str) -> List[List[int]]:
        """Runs of consecutive lines (of one video) that show the text."""
        runs: List[List[int]] = []
        for number in self.lines[key]:
            if runs and runs[-1][-1] == number - 1 and \
                    self.frames[number].video == self.frames[number - 1].video:
                runs[-1].append(number)
            else:
                runs.append([number])
        return runs


def _example(collector: _Collector, key: str) -> Frame:
    longest = max(collector.stretches(key), key=len)
    return collector.frames[longest[len(longest) // 2]]


def _value_series(collector: _Collector, key: str) -> List[Tuple[int, float]]:
    """(session ms, value) of the number in a text, where it parses."""
    series = []
    for number, raw in zip(collector.lines[key], collector.raw[key]):
        timer = parse_timer(raw, timer_format="m:ss") if ":" in raw else None
        parsed = timer if timer is not None and timer.value is not None else parse_number(raw)
        value = parsed.value
        if value is None:
            # Counts such as "x3": the number is the only digits in the text.
            digits = DIGITS.findall(raw)
            value = float(digits[0]) if len(digits) == 1 else None
        if value is not None:
            series.append((collector.frames[number].session_ms, value))
    return series


def _number_kind(series: List[Tuple[int, float]], pattern: str) -> str:
    """level, timer, currency or count, from how the value behaves over time."""
    changes = [(series[n][0] - series[n - 1][0], series[n][1] - series[n - 1][1])
               for n in range(1, len(series)) if series[n][1] != series[n - 1][1]]
    if not changes:
        return "count"
    downs = [gap for gap, delta in changes if delta == -1]
    ticking = [gap for gap in downs if TIMER_TICK_MS[0] <= gap <= TIMER_TICK_MS[1]]
    # A clock has digits on both sides of the colon ("1:30"); a label such as "Score: 120" is
    # not a timer.
    if "#:#" in pattern or len(ticking) >= max(3, len(changes) // 2):
        return "timer"
    steps = [delta for _, delta in changes]
    rising = sum(1 for step in steps if 0 < step <= LEVEL_MAX_STEP)
    if rising >= 0.8 * len(steps) and any(character.isalpha() for character in pattern):
        return "level"
    if max(abs(step) for step in steps) >= 10:
        return "currency"
    return "count"


def discover(scan: ScanData, max_groups: int = MAX_TEXT_GROUPS) -> Discovery:
    """Summarise what the recording shows (see the module docstring)."""
    frames = scan.frames
    collector = _Collector(frames)
    total_ms = sum(frame.duration_ms for frame in frames) or 1
    groups: List[TextGroup] = []
    numbers: List[NumberField] = []
    for key in collector.lines:
        seconds = collector.seconds(key)
        if seconds < MIN_SECONDS or len(key.replace(" ", "")) < MIN_TEXT_LENGTH:
            continue
        example = _example(collector, key)
        group = TextGroup(pattern=pattern_of(key), box=_median_box(collector.boxes[key]),
                          seconds=round(seconds, 2),
                          share=round(seconds * 1000 / total_ms, 3),
                          stretches=len(collector.stretches(key)), lines=len(collector.lines[key]),
                          example_frame=example.file, example_video=example.video,
                          example_ms=example.ms, values=sorted(set(collector.raw[key]))[:6])
        if "#" in key:
            series = _value_series(collector, key)
            if len({value for _, value in series}) > 1:
                group.kind = _number_kind(series, group.pattern)
                label = group.pattern.replace("#", "").strip(" :x")
                numbers.append(NumberField(label=label, pattern=group.pattern, key=key,
                                           box=group.box, kind=group.kind,
                                           distinct_values=len({v for _, v in series}),
                                           first_values=[v for _, v in series[:5]],
                                           seconds=group.seconds))
            else:
                group.kind = "number"
        elif group.share > HUD_SHARE:
            group.kind = "hud"
        elif _moves(collector.boxes[key]):
            group.kind = "moving"
        elif _is_difficulty(key):
            group.kind = "difficulty"
        groups.append(group)
    groups.sort(key=lambda group: -group.seconds)
    numbers = _main_numbers(numbers)
    screens = _screen_candidates(collector, groups, numbers)
    empty = sum(frame.duration_ms for frame in frames if not frame.texts) / float(total_ms)
    return Discovery(videos=[video.name for video in scan.videos],
                     session_seconds=round(total_ms / 1000.0, 1), frames=len(frames),
                     texts=groups[:max_groups], numbers=numbers, screens=screens,
                     unread_share=round(empty, 3))


def _overlaps(first: Sequence[float], second: Sequence[float]) -> bool:
    """True when two boxes share more than half of the smaller one (the same place)."""
    width = min(first[2], second[2]) - max(first[0], second[0])
    height = min(first[3], second[3]) - max(first[1], second[1])
    if width <= 0 or height <= 0:
        return False
    smaller = min((first[2] - first[0]) * (first[3] - first[1]),
                  (second[2] - second[0]) * (second[3] - second[1]))
    return width * height > 0.5 * smaller


def _is_difficulty(text: str) -> bool:
    """True for a difficulty banner: "HARD", "Super Hard!", "Hard Level!"."""
    words = re.sub(r"[^a-z ]", "", _folded(text)).split()
    if words and words[-1] == "level":
        words = words[:-1]
    return " ".join(words) in DIFFICULTY_WORDS


def _main_numbers(numbers: Sequence[NumberField]) -> List[NumberField]:
    """The number fields worth a counter: shown long enough, misread variants of one field
    at one place merged (the longest kept), at most MAX_NUMBER_FIELDS."""
    kept: List[NumberField] = []
    for field_ in sorted(numbers, key=lambda field_: -field_.seconds):
        if field_.seconds < MIN_NUMBER_SECONDS and field_.kind not in ("level", "timer"):
            continue
        same = next((other for other in kept if _overlaps(other.box, field_.box) and
                     SequenceMatcher(None, _folded(other.pattern),
                                     _folded(field_.pattern)).ratio() >= SIMILAR_TEXT), None)
        if same is not None:
            same.seconds = round(same.seconds + field_.seconds, 2)
            continue
        kept.append(field_)
    return kept[:MAX_NUMBER_FIELDS]


def _moves(boxes: Sequence[Tuple[float, float, float, float]]) -> bool:
    """True for a text whose place changes from frame to frame: a sign in the game world,
    not part of a screen."""
    if len(boxes) < 3:
        return False
    xs = [box[0] + box[2] / 2 for box in boxes]
    ys = [box[1] + box[3] / 2 for box in boxes]
    return max(statistics.pstdev(xs), statistics.pstdev(ys)) > MOVING_SPREAD


def _folded(text: str) -> str:
    """Lower case without accents, for comparing misreads ("Reklamlärn" ~ "Reklamlarin")."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def _alike(first: "TextGroup", second: "TextGroup") -> bool:
    """Two texts at the same place that differ by a few letters: one text, misread."""
    if not _overlaps(first.box, second.box):
        return False
    return SequenceMatcher(None, _folded(first.pattern),
                           _folded(second.pattern)).ratio() >= SIMILAR_TEXT


def _role_hint(texts: Sequence[str]) -> str:
    joined = " %s " % " ".join(texts).lower()
    for role, words in ROLE_HINTS:
        if any(word in joined for word in words):
            return role
    return ""


def _screen_candidates(collector: _Collector, groups: Sequence[TextGroup],
                       numbers: Sequence[NumberField]) -> List[ScreenCandidate]:
    """Static, non-HUD texts that appear together, as screen candidates."""
    def part_of_number(group: TextGroup) -> bool:
        # The words next to a number ("Coins" in "Coins 1250") are part of that number field:
        # same place, same frames. A banner that a number elsewhere sometimes overlaps is not.
        lines = set(collector.lines[group.pattern])
        for field_ in numbers:
            if _overlaps(group.box, field_.box):
                shared = len(lines & set(collector.lines[field_.key]))
                if shared >= SAME_PLACE_SHARE * max(1, len(lines)):
                    return True
        return False

    static: List[TextGroup] = []
    variants: Dict[str, List[str]] = defaultdict(list)
    for group in sorted((group for group in groups if group.kind == "static"),
                        key=lambda group: -group.seconds):
        if part_of_number(group):
            continue
        same = next((kept for kept in static if _alike(kept, group)), None)
        if same is not None:
            variants[same.pattern].append(group.pattern)
            same.seconds = round(same.seconds + group.seconds, 2)
            continue
        static.append(group)
    line_sets = {group.pattern: set(collector.lines[group.pattern]) for group in static}
    level_lines = set()
    for field_ in numbers:
        if field_.kind == "level":
            level_lines |= set(collector.lines[field_.key])
    used = set()
    candidates: List[ScreenCandidate] = []
    names = Counter()
    for group in static:
        if group.pattern in used:
            continue
        members = [group]
        used.add(group.pattern)
        for other in static:
            if other.pattern in used:
                continue
            first, second = line_sets[group.pattern], line_sets[other.pattern]
            overlap = len(first & second) / float(max(1, min(len(first), len(second))))
            size = min(len(first), len(second)) / float(max(len(first), len(second)))
            if overlap >= TOGETHER and size >= TOGETHER:
                members.append(other)
                used.add(other.pattern)
        texts = [member.pattern for member in members]
        for member in members:
            texts += variants.get(member.pattern, [])
        role = _role_hint(texts)
        base = ROLE_SCREEN_NAMES.get(role, "screen")
        names[base] += 1
        name = base if names[base] == 1 and role else "%s_%d" % (base, names[base])
        lines = line_sets[group.pattern]
        candidates.append(ScreenCandidate(
            name=name, role_hint=role, texts=texts,
            box=_pad(_union([member.box for member in members])), seconds=group.seconds,
            stretches=group.stretches,
            shows_level_label=len(lines & level_lines) > len(lines) / 2,
            example_frame=group.example_frame, example_video=group.example_video,
            example_ms=group.example_ms))
    candidates = [candidate for candidate in candidates
                  if candidate.seconds >= MIN_SCREEN_SECONDS or candidate.role_hint]
    candidates.sort(key=lambda candidate: -candidate.seconds)
    named = [candidate for candidate in candidates if candidate.role_hint]
    unnamed = [candidate for candidate in candidates if not candidate.role_hint]
    kept = named + unnamed[:max(0, MAX_SCREEN_CANDIDATES - len(named))]
    return sorted(kept, key=lambda candidate: -candidate.seconds)


# --- The draft rules ----------------------------------------------------------------------

def _pattern_for(text: str) -> str:
    """An anchored, case-insensitive pattern for a text as discovered."""
    escaped = re.escape(text.strip()).replace(r"\#", r"\d+").replace("#", r"\d+")
    return "^%s$" % escaped


def draft_rules(found: Discovery, game: str = "") -> Dict[str, object]:
    """A first rules file from discovery: level label, counters, and one screen rule per
    candidate (roles only from generic UI words)."""
    rules: Dict[str, object] = {
        "_comment": "Draft written by `gamedecon discover`. Check every screen name and role, "
                    "then run `python3 -m gamedecon assess` to see what it finds.",
        "game": game,
    }
    levels = [field_ for field_ in found.numbers if field_.kind == "level"]
    if levels:
        level = max(levels, key=lambda field_: field_.seconds)
        word = level.label or "Level"
        rules["level"] = {"pattern": "^%s\\s*(\\d+)\\b" % re.escape(word), "box": _pad(level.box)}
    screens = []
    roles: Dict[str, List[str]] = defaultdict(list)
    order = {"win": 0, "fail": 1, "continue": 2, "overlay": 3, "shop": 4, "ad": 5, "menu": 6, "": 7}
    for candidate in sorted(found.screens, key=lambda c: order[c.role_hint]):
        if not candidate.role_hint:
            continue  # unnamed screens are left for the agent or the owner (see the report)
        rule: Dict[str, object] = {"name": candidate.name,
                                   "text": [_pattern_for(text) for text in candidate.texts[:3]],
                                   "box": candidate.box}
        if candidate.role_hint in ("menu", "shop") and not candidate.shows_level_label:
            # Not when the level number is shown on this very screen (a "Level 12" button on
            # the home screen): the screen would then never match.
            rule["only_without_level"] = True
        screens.append(rule)
        if candidate.role_hint:
            key = {"win": "win_screens", "fail": "fail_screens", "continue": "continue_screens",
                   "overlay": "overlay_screens", "shop": "shop_screens", "ad": "ad_screens",
                   "menu": "menu_screens"}[candidate.role_hint]
            if candidate.name not in roles[key]:
                roles[key].append(candidate.name)
    timers = [field_ for field_ in found.numbers if field_.kind == "timer"]
    if timers:
        # A frame that shows the level timer is play, also when no level number is shown.
        timer = max(timers, key=lambda field_: field_.seconds)
        screens.append({"name": "play", "text": ["^\\d+:\\d\\d$"], "box": _pad(timer.box)})
        roles["play_screens"] = ["play"]
    rules["screens"] = screens
    rules.update(roles)
    counters = []
    names = Counter()
    for field_ in found.numbers:
        if field_.kind not in ("currency", "timer"):
            continue
        name = re.sub(r"[^a-z0-9]+", "_", _folded(field_.label)).strip("_") or field_.kind
        names[name] += 1
        if names[name] > 1:
            name = "%s_%d" % (name, names[name])
        counter: Dict[str, object] = {"name": name, "box": _pad(field_.box), "kind": field_.kind}
        if field_.kind == "timer":
            counter["format"] = "m:ss"
        counters.append(counter)
    if counters:
        rules["counters"] = counters
    difficulty = [group for group in found.texts if group.kind == "difficulty"]
    if difficulty:
        labels: Dict[str, List[str]] = {}
        for group in difficulty:
            name = "Very Hard" if "very" in group.pattern.lower() or "super" in group.pattern.lower() \
                else "Hard"
            labels.setdefault(name, []).append(_pattern_for(group.pattern))
        rules["difficulty"] = {"box": _pad(_union([group.box for group in difficulty])),
                               "labels": labels}
    return rules


def example_frames(scan: ScanData, found: Discovery, folder: str, width: int = 540) -> List[str]:
    """Export one picture per screen candidate and per number field (plus the longest play
    frame), so a person or the agent can look at them. Returns the paths written."""
    from .media import grab
    wanted: Dict[str, List[int]] = defaultdict(list)
    for candidate in found.screens:
        wanted[candidate.example_video].append(candidate.example_ms)
    for group in found.texts:
        if group.kind in ("number", "timer", "level", "currency", "count", "difficulty"):
            wanted[group.example_video].append(group.example_ms)
    paths = []
    for video in scan.videos:
        times = sorted(set(wanted.get(video.name, [])))
        if not times or not video.path or not os.path.exists(video.path):
            continue
        result = grab(video.path, video.name, times, folder, width=width)
        paths += [result.paths[ms] for ms in times if ms in result.paths]
    return paths


def write_discovery(found: Discovery, path: str) -> None:
    """Save the discovery as JSON (atomically)."""
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(asdict(found), handle, indent=1, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def discovery_report(found: Discovery) -> str:
    """The discovery as a short plain-text report (for the terminal and the agent)."""
    lines = ["Recording: %s, %.0f s, %d frames read; %.0f%% of the time shows no text." % (
        ", ".join(found.videos), found.session_seconds, found.frames, 100 * found.unread_share),
        "", "Numbers that change:"]
    for field_ in found.numbers:
        lines.append("  - %-8s %-22r box %s, %d values, first %s" % (
            field_.kind, field_.pattern, field_.box, field_.distinct_values,
            ", ".join("%g" % value for value in field_.first_values)))
    lines += ["", "Screen candidates (texts that appear together, most time first):"]
    for candidate in found.screens:
        lines.append("  - %-10s role hint %-9s %5.1f s in %d stretches%s; texts %s; box %s; "
                     "see %s" % (candidate.name, candidate.role_hint or "-", candidate.seconds,
                                 candidate.stretches,
                                 ", with the level label" if candidate.shows_level_label else "",
                                 candidate.texts, candidate.box, candidate.example_frame))
    lines += ["", "Difficulty banners:"]
    for group in found.texts:
        if group.kind == "difficulty":
            lines.append("  - %r %.1f s, box %s" % (group.pattern, group.seconds, group.box))
    lines += ["", "HUD texts (on screen most of the time):"]
    for group in found.texts:
        if group.kind == "hud":
            lines.append("  - %r %.0f%% of the time, box %s" % (group.pattern, 100 * group.share,
                                                                  group.box))
    return "\n".join(lines)
