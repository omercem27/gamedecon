"""Signs: what the read text says about the answers, for any game, learned from the answers.

Nothing here knows a game. A *mark* is one text at one place of the screen. Marks that stand on
screen while the answers say "play" or "menu" are signs of the game; the same words found inside
an answered ad mean that the ad ended earlier. In the same way the place of the level number and
of a balance is learned: it is where the numbers of the answers are read again and again.
"""
import bisect
import functools
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from .answers import PLAY, Answers, BreakAnswer, LevelAnswer, Span, free_of, interruptions
from .model import Frame, ScanData, Text
from .numbers import (fold_cyrillic_lookalikes, parse_number, parse_timer, parse_unit_clock,
                      repair_number_tokens, text_of_value)

ASIDE, ABOVE = 6, 2          # hundredths of the screen: this near is the same place
STATUS_BAR = 0.045           # above this: the phone's clock and battery, in game and ad alike
PHONE_NUMBER = re.compile(r"\d{1,2}[:.]\d\d\b|\d\s?%")   # its clock and its battery in percent
SHORTEST_MARK = 3            # letters and digits; shorter texts are mostly icons
LONG_MARK = 8                # one text of this length is enough to recognise the game
BRIDGE_MS = 1000             # a sign that is not read for this long is still taken as there
MIN_SIGN_MS = 3000           # a text must stand this long in the game to be a sign of it
CERTAIN = 100                # a number from here on is no coincidence wherever it is read
AWAY_MS = 10000              # a text not seen for this long and seen again came back
HUD_SHARE = 0.6              # on this share of a level's play: always there during the level
AD_EDGE_TEXTS_MS = 6000      # the texts of an ad's first and last seconds
PLACE_SHARE = 0.1            # a counter's place shows this share of its answered values
HUD_LEAST = 8                # ... or on this many frames before and after an interruption,
HUD_STEADY = 0.8             # and on this share of the time without it
STEADY_MS = 500              # a counter that shows a value this long stands still
LETTERS_FOR_WORD = 2         # "LVL 3" has a word, "3" has not

# Words of buttons and labels that ads and their store pages carry in any game's recording.
AD_WORDS = frozenset((
    "install", "installnow", "download", "downloadnow", "skipad", "skipads",
    "advertisement", "sponsored", "getitongoogleplay", "googleplay", "appstore", "openappstore",
    "yukle", "hemenyukle", "indir", "reklam", "reklamigec", "instalar", "installer",
    "installieren", "herunterladen", "anzeige", "publicidad", "anuncio", "installa", "scarica",
    "pubblicita", "telecharger", "publicite", "agerating", "inapppurchases", "containsads"))
BANNER = 0.12                # ads in a strip this high at the top or bottom are banners

# Words before a level number in common interface languages. The label itself is learned,
# whatever its words are; these only serve where nothing could be learned.
LEVEL_WORDS = ("level", "lvl", "lv", "stage", "bolum", "seviye", "nivel", "niveau", "livello",
               "stufe", "poziom")
SHORT_LEVEL_WORDS = ("lvl", "lv")      # heroes, buildings and items have an "Lv. 3" as well

Part = Tuple[int, int]                 # start and end in session ms
Point = Tuple[int, int]                # hundredths of the screen from its left and top
Area = FrozenSet[Point]                # all points of a place
Mark = Tuple[str, Point]               # folded text and the place where it was first seen


@functools.lru_cache(maxsize=200000)
def fold(text: str) -> str:
    """Lower-case letters and digits only, without accents: how misread twins stay one text."""
    decomposed = unicodedata.normalize("NFKD", fold_cyrillic_lookalikes(text))
    return "".join(letter for letter in decomposed.lower() if letter.isalnum())


def _folded_forms(word: str) -> Set[str]:
    """What folding makes of a word: Cyrillic letters that look like Latin ones are replaced next
    to a number, and other ones in capitals."""
    once = {fold(form + number).rstrip("1") for form in (word, word.title(), word.upper())
            for number in ("", " 1")}
    return once | set(map(fold, once))           # some texts are folded a second time


# The same words in other scripts.
LEVEL_WORDS += tuple(sorted(set().union(*map(_folded_forms, (
    "уровень", "рівень", "レベル", "ステージ", "레벨", "스테이지", "المستوى", "ด่าน")))))


@functools.lru_cache(maxsize=200000)
def shows_value(text: str, value: float) -> bool:
    """True when a text reads as this value, as a number, a rounded number or a clock."""
    return bool(text_of_value(text, value))


@functools.lru_cache(maxsize=200000)
def number_of(text: str) -> Optional[float]:
    return parse_number(text).value if any(letter.isdigit() for letter in text) else None


@functools.lru_cache(maxsize=200000)
def balance_of(text: str) -> Optional[float]:
    """The number of a balance: as `number_of`, and also "$0.35"."""
    value = number_of(text)
    found = re.search(r"\d[\d.,]*\d", text) if value is None else None
    return parse_number(found.group(), decimals=True).value if found else value


@functools.lru_cache(maxsize=200000)
def clock_of(text: str) -> Optional[float]:
    """The seconds of a clock: "1:49", "1m 49s", or a bare number."""
    for parse in (parse_timer, parse_unit_clock):
        value = parse(text).value
        if value is not None:
            return value
    return number_of(text)


@functools.lru_cache(maxsize=200000)
def numbers_with_words(text: str) -> Tuple[Tuple[str, int], ...]:
    """The whole numbers of a text, each with the text around it: "LEVEL 3 / 10" gives
    ("0level#/#", 3) and ("1level#/#", 10)."""
    repaired = repair_number_tokens(fold_cyrillic_lookalikes(text))
    found = re.findall(r"\d+", repaired)
    if not found or len(found) > 3 or any(len(digits) > 6 for digits in found):
        return ()
    words = re.sub(r"\s+", "", re.sub(r"\d+", "#", repaired)).lower()
    words = re.sub(r"[^\w#/:]", "", words)
    return tuple(("%d%s" % (number, words), int(digits)) for number, digits in enumerate(found))


def point_of(text: Text) -> Point:
    """The centre of a text in hundredths of the screen."""
    return round((text.x + text.w / 2) * 100), round((text.y + text.h / 2) * 100)


def is_near(first: Point, second: Point) -> bool:
    """The same line of the screen, and as far to the side as a longer number moves the
    centre."""
    return abs(first[0] - second[0]) <= ASIDE and abs(first[1] - second[1]) <= ABOVE


def points_near(point: Point) -> List[Point]:
    return [(x, y) for x in range(point[0] - ASIDE, point[0] + ASIDE + 1)
            for y in range(point[1] - ABOVE, point[1] + ABOVE + 1)]


def has_word(mark: Mark) -> bool:
    return sum(letter.isalpha() for letter in mark[0]) >= SHORTEST_MARK


def level_named(text: str, with_short: bool = True) -> Optional[int]:
    """The number of a text that says nothing but "Level 12" in some common language; without
    the short forms ("Lv. 12") on request."""
    found = numbers_with_words(text)
    if len(found) != 1:
        return None
    word = fold(found[0][0][1:].replace("#", ""))
    is_named = word in LEVEL_WORDS and (with_short or word not in SHORT_LEVEL_WORDS)
    return found[0][1] if is_named else None


@functools.lru_cache(maxsize=200000)
def words_around(text: str) -> str:
    """A text without its digits, folded: "New balance: 1,250" and "New balance: 900" are the
    same message."""
    return fold(re.sub(r"\d", "", repair_number_tokens(fold_cyrillic_lookalikes(text))))


def is_phone_text(text: Text) -> bool:
    """A text of the phone's status bar: its clock, its battery, or something else short. A game
    without that bar can have a counter up there."""
    return text.y < STATUS_BAR / 2 and (PHONE_NUMBER.search(text.s) is not None
                                        or (number_of(text.s) or 0) <= CERTAIN)


def is_ad_word(text: Text) -> bool:
    """An ad's button or label that is not part of a banner."""
    middle = text.y + text.h / 2
    return BANNER < middle < 1 - BANNER and fold(text.s) in AD_WORDS


class Screen:
    """The read text of the whole session, searchable by time."""

    def __init__(self, scan: ScanData) -> None:
        self.frames = scan.frames
        self.times = [frame.session_ms for frame in scan.frames]
        self._places: Dict[str, List[Point]] = defaultdict(list)
        self._word_marks: List[FrozenSet[Mark]] = []
        self.marks = [frozenset(mark for mark in map(self.mark_of, frame.texts) if mark)
                      for frame in scan.frames]  # type: List[FrozenSet[Mark]]
        # The strip at the bottom: banner ads, but also the tabs of a hub.
        self.strips = [frozenset(mark for mark in (self.mark_of(text, True)
                                                   for text in frame.texts) if mark)
                       for frame in scan.frames]  # type: List[FrozenSet[Mark]]

    def mark_of(self, text: Text, in_strip: bool = False) -> Optional[Mark]:
        """The mark of a text, or None for what says nothing about the game: the phone's status
        bar, the strip of banner ads at the bottom, and icons read as a letter or two."""
        folded, point = fold(text.s), point_of(text)
        if len(folded) < SHORTEST_MARK or point[1] <= STATUS_BAR * 100 \
                or in_strip != (point[1] >= 100 - BANNER * 100):
            return None
        known = self._places[folded]
        for place in known:
            if is_near(place, point):
                return folded, place
        known.append(point)
        return folded, point

    def word_marks(self) -> List[FrozenSet[Mark]]:
        """The marks of every frame without their digits: "Level 3" and "Level 4" are one."""
        if self._word_marks:
            return self._word_marks
        places: Dict[str, List[Point]] = defaultdict(list)
        known: Dict[Mark, Optional[Mark]] = {}

        def worded(mark: Mark) -> Optional[Mark]:
            words = re.sub(r"\d+", "", mark[0])
            if sum(letter.isalpha() for letter in words) < SHORTEST_MARK:
                return None
            for place in places[words]:
                if is_near(place, mark[1]):
                    return words, place
            places[words].append(mark[1])
            return words, mark[1]

        for marks in self.marks:
            for mark in marks:
                if mark not in known:
                    known[mark] = worded(mark)
            self._word_marks.append(frozenset(
                one for one in map(known.get, marks) if one))
        return self._word_marks

    def between(self, start: int, end: int) -> range:
        """The numbers of the frames sampled from `start` up to (not including) `end`."""
        return range(bisect.bisect_left(self.times, start), bisect.bisect_left(self.times, end))

    def end_of(self, video: str) -> int:
        """The session time at which a recording file ends."""
        return max(at + frame.duration_ms for at, frame in zip(self.times, self.frames)
                   if frame.video == video)

    def within(self, parts: Sequence[Part]) -> List[int]:
        return [number for start, end in parts for number in self.between(start, end)]

    def runs(self, numbers: Sequence[int], holds: Callable[[int], bool],
             bridge_ms: int = BRIDGE_MS) -> List[Part]:
        """Stretches of the given frames on which something holds, short interruptions joined."""
        found: List[Part] = []
        for number in numbers:
            if not holds(number):
                continue
            start = self.times[number]
            end = start + self.frames[number].duration_ms
            if found and start - found[-1][1] <= bridge_ms:
                found[-1] = (found[-1][0], end)
            else:
                found.append((start, end))
        return found


class GameSigns:
    """Which marks belong to the game (its levels, menus and popups) and not to ads.

    A sign comes back after being away, or stands for most of the play: a notification of the
    phone does neither, and shows over an ad as well. Texts that mostly stand together
    with the buttons of a store page are the store's, also when it is answered as a menu.
    """

    def __init__(self, screen: Screen, answers: Answers) -> None:
        self.screen = screen
        stood: Dict[Mark, int] = defaultdict(int)
        in_store: Dict[Mark, int] = defaultdict(int)
        times: Dict[Mark, int] = defaultdict(int)
        last: Dict[Mark, int] = {}
        for number in screen.within(sorted(game_parts(answers))):
            frame = screen.frames[number]
            store = any(is_ad_word(text) for text in frame.texts)
            for mark in screen.marks[number]:
                stood[mark] += frame.duration_ms
                in_store[mark] += frame.duration_ms if store else 0
                times[mark] += frame.session_ms - last.get(mark, -AWAY_MS) >= AWAY_MS
                last[mark] = frame.session_ms
        in_ads: Dict[Mark, int] = defaultdict(int)
        ads_with: Dict[Mark, Set[int]] = defaultdict(set)
        for index, ad in enumerate(answers.ads):
            for number in screen.between(ad.start_ms, ad.end_ms):
                for mark in screen.marks[number]:
                    in_ads[mark] += screen.frames[number].duration_ms
                    ads_with[mark].add(index)
        game_ms = sum(end - start for start, end in game_parts(answers))
        ad_ms = sum(ad.length_ms for ad in answers.ads)
        standing: Set[Mark] = set()
        for level in answers.levels:
            if level.length_ms >= AWAY_MS:
                standing |= hud_of(screen, play_parts(level, answers))
        for pause in answers.breaks:       # a game without levels may be played only once
            if pause.what == PLAY and pause.length_ms >= AWAY_MS:
                standing |= hud_of(screen, free_of(pause, answers.ads))
        self.signs = set(
            mark for mark, ms in stood.items() if ms >= MIN_SIGN_MS and in_store[mark] * 2 <= ms
            and (times[mark] > 1 or mark in standing)
            and not (len(ads_with[mark]) > 1 and (       # as usual in ads as outside
                in_ads[mark] * 2 > ms or in_ads[mark] * 2 * game_ms > ms * ad_ms)))

        # What comes back in the bottom strip, and never stands there in an ad, are the game's
        # own tabs, or a banner that only the game shows.
        back: Set[Mark] = set()
        for number in screen.within(sorted(game_parts(answers))):
            for mark in screen.strips[number]:
                if screen.times[number] - last.get(mark, screen.times[number]) >= AWAY_MS:
                    back.add(mark)
                last[mark] = screen.times[number]
        self.strip_signs = back - set(mark for ad in answers.ads
                                      for number in screen.between(ad.start_ms, ad.end_ms)
                                      for mark in screen.strips[number])

    def signs_on(self, number: int) -> List[str]:
        return [mark[0] for mark in self.screen.marks[number] if mark in self.signs]

    def is_strange(self, number: int) -> bool:
        """True when a frame has words, and none of them is known from the game. A frame without
        words says nothing."""
        words = any(has_word(mark) for mark in self.screen.marks[number])
        return words and not self.signs_on(number) \
            and not self.screen.strips[number] & self.strip_signs

    def shows_game(self, number: int) -> bool:
        """True when a frame surely shows the game: two of its texts, or a long one."""
        texts = self.signs_on(number)
        return len(texts) > 1 or any(len(text) >= LONG_MARK for text in texts)

    def in_ad(self, ad: Span) -> List[Part]:
        """Where the game shows inside an ad. While texts of the ad itself or a store's buttons
        stand there too, the game's are only a notification over it, or the ad covers them."""
        numbers = self.screen.between(ad.start_ms, ad.end_ms)
        stood: Dict[Mark, int] = defaultdict(int)
        for number in numbers:
            if not self.shows_game(number):
                for mark in self.screen.marks[number]:
                    stood[mark] += self.screen.frames[number].duration_ms
        own = set(mark for mark, ms in stood.items() if ms >= BRIDGE_MS) - self.signs
        return self.screen.runs(numbers, lambda number: self.shows_game(number)
                                and not self.screen.marks[number] & own
                                and not any(map(is_ad_word, self.screen.frames[number].texts)))

    def beyond(self, ad: Span, after: bool, limit: int) -> int:
        """How long (ms) texts of an ad stand on screen before its answered start or after its
        end, up to `limit` (session ms), without the game."""
        inside = self.screen.between(ad.start_ms, ad.end_ms)
        near = [number for number in inside if (ad.end_ms - self.screen.times[number]
                if after else self.screen.times[number] - ad.start_ms) <= AD_EDGE_TEXTS_MS]
        own = set().union(*(self.screen.marks[number] for number in near)) - self.signs
        numbers = self.screen.between(ad.end_ms, limit) if after \
            else reversed(self.screen.between(limit, ad.start_ms))
        reached = 0
        for number in numbers:
            frame = self.screen.frames[number]
            away = frame.session_ms + frame.duration_ms - ad.end_ms if after \
                else ad.start_ms - frame.session_ms
            if self.shows_game(number) or away - reached > 2 * BRIDGE_MS:
                break
            if self.screen.marks[number] & own:
                reached = away
        return reached


def game_parts(answers: Answers) -> List[Part]:
    """The time that is answered as play or as a break, without the ads in it. Other apps
    belong to it: a player who is back in the launcher has left the ad as well."""
    own: List[Span] = list(answers.levels)
    parts = [part for level in answers.levels for part in free_of(level, [
        other for other in interruptions(level, answers) if not isinstance(other, BreakAnswer)])]
    return parts + [part for pause in answers.breaks
                    for part in free_of(pause, own + list(answers.ads))]


def play_parts(level: LevelAnswer, answers: Answers) -> List[Part]:
    """The time a level was really played."""
    return free_of(level, interruptions(level, answers))


def hud_of(screen: Screen, parts: Sequence[Part]) -> Set[Mark]:
    """The marks that always stand on screen during a level's play: for most of it, or steadily
    before and after one long interruption (which is what check looks for)."""
    numbers = screen.within(parts)
    seen_at: Dict[Mark, List[int]] = defaultdict(list)
    for order, number in enumerate(numbers):
        for mark in screen.marks[number]:
            seen_at[mark].append(order)
    return set(mark for mark, orders in seen_at.items()
               if len(orders) >= HUD_SHARE * len(numbers) or _is_steady(orders, len(numbers)))


def _is_steady(orders: Sequence[int], count: int) -> bool:
    """True for a mark that is read nearly always, but for its one longest absence."""
    gaps = [after - before - 1 for before, after in zip(orders, orders[1:])]
    if not gaps:
        return False
    longest = max(gaps)
    before = gaps.index(longest) + 1
    return min(before, len(orders) - before) >= HUD_LEAST \
        and len(orders) >= HUD_STEADY * (count - longest)


# --- Where the level number stands ----------------------------------------------------------

Place = Tuple[str, int, int]           # words around the number, and its point


@dataclass
class LevelLabel:
    """The places of one game at which its level number is read."""
    places: Set[Place] = field(default_factory=set)
    shift: int = 0                     # the label reads this much more than all answers

    def read(self, frame: Frame) -> Optional[int]:
        """The level number on a frame, or None when it is not there or was not read."""
        for text in frame.texts:
            for words, value in numbers_with_words(text.s):
                if any(place[0] == words and is_near(place[1:], point_of(text))
                       for place in self.places):
                    return value
        return None


def _main_values(screen: Screen, parts: Sequence[Part]) -> Dict[Place, int]:
    """For every place that shows a number during a level: the number it shows longest."""
    seen: Dict[Place, Dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for number in screen.within(parts):
        frame = screen.frames[number]
        for text in frame.texts:
            for words, value in numbers_with_words(text.s):
                seen[(words,) + point_of(text)][value] += frame.duration_ms
    return {place: max(values, key=lambda value: values[value]) for place, values in seen.items()
            if max(values.values()) >= BRIDGE_MS}


def learn_label(screen: Screen, levels: Sequence[LevelAnswer], answers: Answers) -> LevelLabel:
    """Where the level number of one game stands: the places whose number is the answered one
    in most levels. A number without words needs more levels to be believed, and is not when
    a label like "Level 7" always reads the same amount more or less: a counter of stars or wins
    often runs along with the levels."""
    seen: Dict[str, List[Tuple[Point, int, int]]] = defaultdict(list)
    for level in levels:
        if level.level is None:
            continue
        for place, value in _main_values(screen, play_parts(level, answers)).items():
            seen[place[0]].append((place[1:], level.level, value - level.level))
    label, shifted = LevelLabel(), Counter()  # type: LevelLabel, Counter[int]
    for words, found in seen.items():
        is_worded = _is_worded(words)
        for point in set(one[0] for one in found):
            by_difference: Dict[int, Set[int]] = defaultdict(set)
            for near, level_number, difference in found:
                if is_near(near, point):
                    by_difference[difference].add(level_number)
            usual = max(by_difference, key=lambda key: len(by_difference[key]))
            agreeing = len(by_difference[usual])
            others = sum(len(numbers) for numbers in by_difference.values()) - agreeing
            if agreeing < (2 if is_worded else 4) or agreeing <= others * (1 if is_worded else 2):
                continue
            if usual == 0:
                label.places.add((words,) + point)
            elif agreeing > 2 and fold(words[1:].split("#")[0]) in LEVEL_WORDS:
                shifted[usual] = max(shifted[usual], agreeing)
    numbered = len(set(level.level for level in levels if level.level is not None))
    if shifted and not any(_is_worded(place[0]) for place in label.places):
        usual, agreeing = shifted.most_common(1)[0]
        if not label.places or agreeing * 2 > numbered:
            label.places, label.shift = set(), usual
    return label


def _is_worded(words: str) -> bool:
    return sum(letter.isalpha() for letter in words) >= LETTERS_FOR_WORD


# --- Values that must be readable ------------------------------------------------------------

@dataclass
class Claim:
    """A value that the answers say was on screen at a time."""
    value: float
    at: int                            # session ms
    start: int                         # it must be readable somewhere in start..end
    end: int
    slack: int = 0                     # a clock may be read a second or two later


def find_value(screen: Screen, claim: Claim, places: Area = frozenset()) -> Set[Point]:
    """The points at which a claimed value is read near its time. A small number counts only at
    the given places, if there are any; a long one is no coincidence anywhere."""
    wanted = [claim.value] + [claim.value + sign * step for step in range(1, claim.slack + 1)
                              for sign in (1, -1)]
    found = set()
    for number in screen.between(claim.start, claim.end + 1):
        for text in screen.frames[number].texts:
            if is_phone_text(text) or places and claim.value < CERTAIN \
                    and point_of(text) not in places:
                continue
            if any(shows_value(text.s, value) for value in wanted):
                found.add(point_of(text))
    return found


def places_of(screen: Screen, claims: Sequence[Claim], share: float = PLACE_SHARE) -> Area:
    """Where a counter stands: every point near which several different claimed values are
    read, and this share of them."""
    values: Dict[Point, Set[float]] = defaultdict(set)
    for claim in claims:
        for point in find_value(screen, claim):
            for near in points_near(point):
                values[near].add(claim.value)
    needed = max(2, share * len(set(claim.value for claim in claims)))
    return frozenset(point for point, found in values.items() if len(found) >= needed)


def numbers_at(screen: Screen, places: Area, number: int,
               read: Callable[[str], Optional[float]] = number_of) -> List[float]:
    """Every number at a counter's place on one frame."""
    values = [read(text.s) for text in screen.frames[number].texts
              if point_of(text) in places and not is_phone_text(text)]
    return [value for value in values if value is not None]


@dataclass
class Reading:
    """A value that stood at a counter's place for a while."""
    value: float
    start: int                         # session ms
    end: int


def readings(screen: Screen, places: Area, frames: Sequence[int],
             read: Callable[[str], Optional[float]] = number_of) -> List[Reading]:
    """What a counter reads on the given frames, one entry per value; a value that shows on one
    frame only is a misread digit or a counter that rolls."""
    found: List[Reading] = []
    for number in frames:
        start = screen.times[number]
        end = start + screen.frames[number].duration_ms
        for value in numbers_at(screen, places, number, read)[:1]:
            if found and found[-1].value == value and start - found[-1].end <= BRIDGE_MS:
                found[-1].end = end
            else:
                found.append(Reading(value, start, end))
    return [one for one in found if one.end - one.start >= STEADY_MS]
