"""Numbers on screen over time: coins, timers, moves, booster counts.

For every frame and every counter of the rules, `read_counters` keeps one reading: the raw
text, the number in it, and a status that says why there is no number when there is none
(not on this screen, unreadable, cut off at the edge of a region, too unsure). Then the
series is cleaned, on times and never on line counts:

* A spike is a value held for at most `spike_max_ms` (default two sampling steps, at most
  one second) that leaves the range of its neighbours by more than twice the step between
  them (100, 10, 100; or 2753, 3758, 2760 while a balance counts up), or that lies far
  outside both neighbours ("4520" between 171 and 432): OCR noise. Only spikes are removed; there is no median filter, because a median moves a
  real change one line early and the evidence frame would then show the old value.
* For currencies, a count-up or count-down animation (changes in one direction less than
  `settle_ms` apart) becomes one change; the readings in between are marked "animating".
  Timers and moves are never collapsed: a timer ticking down is not an animation.

`changes` turns a cleaned series into the list of value changes, which economy.py labels.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

from .classify import texts_in_box
from .model import CounterReading, Frame, Text
from .numbers import fold_cyrillic_lookalikes
from .rules import CounterRule, Rules

# A counter is expected on a screen when it was read on at least this share of the lines of
# that screen (unless the rules list its screens). Below that, the screen does not show it.
VISIBLE_SHARE = 0.5

# Statuses whose reading holds a usable number.
VALUE_STATUSES = ("ok", "repaired")
# Statuses of a number that cleaning found not to be the balance at that moment.
REJECTED_STATUSES = ("spike_removed", "stale", "out_of_order")


@dataclass
class Change:
    """One change of a counter's value, after cleaning."""
    counter: str
    first: CounterReading                 # first reading that shows the change
    settled: CounterReading               # first reading that shows the final value
    previous: CounterReading              # last reading that showed `before`
    before: float
    after: float
    resolution: float                     # coarsest rounding of the two values shown


# --- Reading one frame --------------------------------------------------------------------

def _sorted_texts(texts: Sequence[Text]) -> List[Text]:
    """Texts in reading order: top to bottom, then left to right."""
    return sorted(texts, key=lambda text: (round(text.y, 2), text.x))


def read_one(frame: Frame, rule: CounterRule, min_conf: float) -> CounterReading:
    """The reading of one counter on one frame, before cleaning."""
    reading = CounterReading(counter=rule.name, frame=frame.ref())
    if frame.error:
        reading.status = "missing"
        return reading
    box = rule.box_on(frame.screen)
    inside = _sorted_texts(texts_in_box(frame.texts, box))
    if not inside and rule.zoom:         # only an empty box: a reading is never replaced
        inside = _sorted_texts(texts_in_box(frame.enlarged.get(rule.name, []), box))
    if not inside:
        reading.status = "missing"
        return reading
    confident = [text for text in inside if text.conf >= min_conf]
    status = "low_confidence" if not confident else "unparsed"
    # With "zoom", a lone "O" stands for the "0" that a pattern with {number} asks for.
    zero = (rule.zoom and rule.pattern is not None and _is_lone_zero(inside, confident, rule)
            and rule.pattern.regex.search("0") is not None)
    if confident and rule.pattern is not None and not zero and not any(
            rule.pattern.regex.search(fold_cyrillic_lookalikes(text.s)) for text in confident):
        # Nothing in the box matches the counter's pattern at all: something else passes
        # through the box (a sign in the game world), the counter is not shown here.
        reading.status = "missing"
        return reading
    reading.raw_text = " | ".join(text.s for text in inside)
    for text in confident:
        parsed = rule.parse(text.s)
        if parsed.value is None:
            continue
        if text.clipped:
            status = "clipped"
            continue
        reading.raw_text = text.s
        reading.raw_value = parsed.value
        reading.value = parsed.value
        reading.resolution = parsed.resolution
        reading.status = parsed.status
        return reading
    if box is not None and _is_lone_zero(inside, confident, rule):
        text = confident[0]
        reading.raw_text = text.s
        reading.raw_value = reading.value = 0
        reading.resolution = 1
        reading.status = "repaired"
        return reading
    reading.status = status
    return reading


# Letters that text recognition returns for a "0" standing on its own.
_LONE_ZERO_LETTERS = ("O", "o", "D", "Q")


def _is_lone_zero(inside: Sequence[Text], confident: Sequence[Text], rule: CounterRule) -> bool:
    """True when the counter's box holds nothing but one letter that looks like a "0".

    Vision reads a "0" with nothing next to it as the letter "O", and a number needs at least
    one digit (see numbers.py). Only a counter's own box, with exactly that one text in it,
    is read as 0, and the reading is marked "repaired"."""
    if rule.kind == "timer" or len(inside) != 1 or len(confident) != 1:
        return False
    return confident[0].s.strip() in _LONE_ZERO_LETTERS and not confident[0].clipped


# --- Visibility ---------------------------------------------------------------------------

def visible_screens(rule: CounterRule, frames: Sequence[Frame],
                    readings: Sequence[CounterReading]) -> List[str]:
    """The screens on which a counter is expected (declared, or learned from the data; a frame
    that may be a misread, `restored`, teaches nothing)."""
    if rule.screens is not None:
        return list(rule.screens)
    lines: Counter = Counter()
    read: Counter = Counter()
    for frame, reading in zip(frames, readings):
        if frame.restored:
            continue
        lines[frame.screen] += 1
        if reading.status in VALUE_STATUSES:
            read[frame.screen] += 1
    return [screen for screen in lines if read[screen] >= VISIBLE_SHARE * lines[screen]]


def mark_hidden(frames: Sequence[Frame], readings: Sequence[CounterReading],
                screens: Sequence[str]) -> None:
    """Readings on screens that do not show the counter become "hidden" and hold no value,
    and so do readings on frames taken as an ad (an ad shows its own numbers)."""
    for frame, reading in zip(frames, readings):
        if frame.screen not in screens or frame.assumed == "ad":
            reading.status = "hidden"
            reading.value = None


# --- Cleaning -----------------------------------------------------------------------------

@dataclass
class _Hold:
    """Consecutive readings with the same value."""
    readings: List[CounterReading]
    duration_ms: int

    @property
    def value(self) -> float:
        return self.readings[0].raw_value  # type: ignore[return-value]


def _holds(readings: Sequence[CounterReading], durations: Dict[str, int]) -> List[_Hold]:
    """Group the readings that hold a value into holds of the same value."""
    holds: List[_Hold] = []
    for reading in readings:
        if reading.status not in VALUE_STATUSES:
            continue
        duration = durations.get(reading.frame.file + reading.frame.video, 0)
        if holds and holds[-1].value == reading.raw_value:
            holds[-1].readings.append(reading)
            holds[-1].duration_ms += duration
        else:
            holds.append(_Hold([reading], duration))
    return holds


# A short value this many times above both neighbours, or below both by this factor, is a
# misread ("4520" between 171 and 432), not a balance.
OUTLIER_FACTOR = 5
SPIKE_MAX_STEPS = 2           # default spike length: two sampling steps ...
SPIKE_MAX_DEFAULT_MS = 1000   # ... but never more than a second (at least one step)


def default_spike_max_ms(step_ms: int) -> int:
    return max(step_ms, min(SPIKE_MAX_STEPS * step_ms, SPIKE_MAX_DEFAULT_MS))


def _far_outside(value: float, before: float, after: float) -> bool:
    high, low = max(before, after), min(before, after)
    return value > OUTLIER_FACTOR * high or (low > 0 and value * OUTLIER_FACTOR < low)


def _jumps_out(value: float, before: float, after: float) -> bool:
    """True for a value that leaves the range of its neighbours by more than twice the step
    between them: the same value on both sides (100, 10, 100), or one digit misread while a
    balance counts up (2753, 3758, 2760). A real quick change stays near its neighbours."""
    low, high = min(before, after), max(before, after)
    distance = low - value if value < low else value - high if value > high else 0
    return distance > 2 * (high - low)


def remove_spikes(holds: List[_Hold], spike_max_ms: int) -> List[_Hold]:
    """Drop holds that are short, lone deviations: OCR noise, not a real change."""
    kept: List[_Hold] = []
    for number, hold in enumerate(holds):
        before = kept[-1] if kept else None
        after = holds[number + 1] if number + 1 < len(holds) else None
        is_spike = (before is not None and after is not None
                    and hold.duration_ms <= spike_max_ms
                    and (_jumps_out(hold.value, before.value, after.value)
                         or _far_outside(hold.value, before.value, after.value)))
        if is_spike:
            for reading in hold.readings:
                reading.status = "spike_removed"
                reading.value = before.value
            before.readings += hold.readings
            continue
        if before is not None and before.value == hold.value:
            before.readings += hold.readings
            before.duration_ms += hold.duration_ms
        else:
            kept.append(hold)
    return kept


def _held_until_next_ms(hold: _Hold, following: _Hold) -> int:
    """From the first reading of a value to the first reading of the next one."""
    return following.readings[0].frame.session_ms - hold.readings[0].frame.session_ms


# A page that shows a balance may first show the balance of its last visit for a moment.
STALE_GAP_MS = 1000      # the counter was not seen for at least this long before ...
STALE_MAX_MS = 1500      # ... and the old value shows for at most this long ("stale_ms")


def _climb_end(holds: Sequence[_Hold], number: int, target: float, settle_ms: int) -> int:
    """The hold a count-up that starts at `number` reaches: `target` or its last step."""
    while (number + 1 < len(holds) and holds[number].value < target
           and holds[number + 1].value > holds[number].value
           and _held_until_next_ms(holds[number], holds[number + 1]) < settle_ms):
        number += 1
    return number


# Says whether a balance may fall between two readings for a reason of its own (a reset, or a
# pause between two recording files): (counter, last reading before, first reading after).
FallAllowed = Callable[[str, CounterReading, CounterReading], bool]


def _may_fall(counter: str, before: _Hold, hold: _Hold, may_fall: Optional[FallAllowed]) -> bool:
    return may_fall is not None and may_fall(counter, before.readings[-1], hold.readings[0])


def remove_stale(holds: List[_Hold], max_ms: int = STALE_MAX_MS,
                 settle_ms: Optional[int] = None, counter: str = "",
                 may_fall: Optional[FallAllowed] = None) -> List[_Hold]:
    """Drop an old balance shown for a moment when a screen opens.

    Narrow on purpose, so no real spend is lost: the value must come right after the counter
    was hidden, last at most `max_ms`, dip below the balances on both sides while the
    balance goes on rising (a reset or a spend never does that), and be exactly a balance read
    earlier in the session (not the one just before). A fall that `may_fall` allows is never
    an old balance, however short: after a reset the balance is 0 again, as it was at the start.

    With `settle_ms` (rules that set "stale_ms" themselves) the page may also count up from the
    old balance, and may end at the balance from before instead of above it."""
    kept: List[_Hold] = []
    seen: set = set()
    skip_to = 0                        # the steps of a count-up from an old balance go with it
    for number, hold in enumerate(holds):
        if number < skip_to:
            continue
        before = kept[-1] if kept else None
        last = number + 1
        if before is not None and settle_ms is not None and last < len(holds):
            last = _climb_end(holds, last, before.value, settle_ms)
        after = holds[last] if last < len(holds) else None
        stale = (before is not None and after is not None
                 and hold.readings[0].frame.session_ms - before.readings[-1].frame.session_ms
                 >= STALE_GAP_MS
                 and hold.duration_ms <= max_ms
                 and (hold.value < before.value < after.value
                      or settle_ms is not None and hold.value < before.value == after.value)
                 and hold.value in seen
                 and not _may_fall(counter, before, hold, may_fall))
        if stale:
            for old in holds[number:last]:
                for reading in old.readings:
                    reading.status = "stale"
                    reading.value = before.value
                before.readings += old.readings
            skip_to = last
            continue
        if kept:
            seen.add(kept[-1].value)
        if before is not None and before.value == hold.value:
            before.readings += hold.readings
            before.duration_ms += hold.duration_ms
        else:
            kept.append(hold)
    return kept


def _is_misread_high(counter: str, high: _Hold, following: Sequence[_Hold], settle_ms: int,
                     may_fall: Optional[FallAllowed]) -> bool:
    """True when the lower values after a high one show that the high one was misread: the
    balance goes on rising below it (at least two values that stay for `settle_ms`) and shows
    there for longer than the high value did. A balance that later goes on from the high value,
    not from the lower ones, confirms it."""
    shown_ms = 0
    tops: List[float] = []             # the rising values below the high one
    for number, low in enumerate(following):
        if _may_fall(counter, high, low, may_fall):
            break
        if low.value >= high.value:
            if tops and low.value - high.value < high.value - tops[-1]:
                return False
            break
        stays_ms = (_held_until_next_ms(low, following[number + 1])
                    if number + 1 < len(following) else low.duration_ms)
        if stays_ms < settle_ms:                     # a step of a count-up
            continue
        shown_ms += low.duration_ms
        if not tops or low.value > tops[-1]:
            tops.append(low.value)
    return len(tops) > 1 and shown_ms > high.duration_ms


def remove_falls(counter: str, holds: List[_Hold], may_fall: Optional[FallAllowed],
                 settle_ms: int) -> List[_Hold]:
    """For a counter that can only rise: drop every value below the balance before it. Two
    messages with the balance can come in the wrong order; the later one is then the older.
    When it is the high value that was misread, that one is dropped instead."""
    kept: List[_Hold] = []
    trusted: Optional[_Hold] = None    # a high value that the lower ones did not contradict
    for number, hold in enumerate(holds):
        while (kept and kept[-1] is not trusted and hold.value < kept[-1].value
               and not _may_fall(counter, kept[-1], hold, may_fall)):
            if not _is_misread_high(counter, kept[-1], holds[number:], settle_ms, may_fall):
                trusted = kept[-1]
                break
            high = kept.pop()
            for reading in high.readings:
                if reading.status in VALUE_STATUSES:
                    reading.status = "out_of_order"
                reading.value = kept[-1].value if kept else None
        before = kept[-1] if kept else None
        if before is not None and hold.value < before.value and not _may_fall(
                counter, before, hold, may_fall):
            for reading in hold.readings:
                reading.status = "out_of_order"
                reading.value = before.value
            continue
        if before is not None and before.value == hold.value:
            before.readings += hold.readings
            before.duration_ms += hold.duration_ms
        else:
            kept.append(hold)
    return kept


def changes_from_holds(counter: str, holds: Sequence[_Hold], animation: str, settle_ms: int
                       ) -> List[Change]:
    """Turn holds into changes; for currencies, merge count-up/down animations.

    `animation` says which changes may be animations: "up" (rises only), "both" or "none". A
    fall is merged only with "both": separate purchases close together (five taps on the same
    upgrade) look like a count-down otherwise."""
    result: List[Change] = []
    number = 1
    while number < len(holds):
        start = number
        direction = holds[number].value > holds[number - 1].value
        animates = animation == "both" or (animation == "up" and direction)
        # An animation: the value keeps moving the same way and does not stay put. How long
        # a value stayed is measured on the clock, up to the next value: a value read once and
        # then hidden for 12 s did stay put, it only was not seen.
        while (animates and number + 1 < len(holds)
               and _held_until_next_ms(holds[number], holds[number + 1]) < settle_ms
               and (holds[number + 1].value > holds[number].value) == direction):
            number += 1
        before_hold = holds[start - 1]
        final = holds[number]
        for hold in holds[start:number]:
            for reading in hold.readings:
                reading.status = "animating"
                reading.value = before_hold.value
        resolution = max(before_hold.readings[-1].resolution, final.readings[0].resolution)
        result.append(Change(counter=counter, first=holds[start].readings[0],
                             settled=final.readings[0], previous=before_hold.readings[-1],
                             before=before_hold.value, after=final.value, resolution=resolution))
        number += 1
    return result


# --- The whole session --------------------------------------------------------------------

def read_counters(frames: Sequence[Frame], rules: Rules) -> Dict[str, List[CounterReading]]:
    """Read and clean every counter of the rules on every frame (frames in session order)."""
    readings: Dict[str, List[CounterReading]] = {}
    for rule in rules.counters_to_read():
        series = [read_one(frame, rule, rules.min_conf) for frame in frames]
        mark_hidden(frames, series, visible_screens(rule, frames, series))
        readings[rule.name] = series
    return readings


def counter_changes(readings: Dict[str, List[CounterReading]], frames: Sequence[Frame],
                    rules: Rules, may_fall: Optional[FallAllowed] = None
                    ) -> Dict[str, List[Change]]:
    """Clean every series (spikes, animations) and return its value changes."""
    durations = {frame.file + frame.video: frame.duration_ms for frame in frames}
    steps = [frame.duration_ms for frame in frames if frame.duration_ms > 0]
    step_ms = Counter(steps).most_common(1)[0][0] if steps else 0
    spike_max_ms = (rules.spike_max_ms if rules.spike_max_ms is not None
                    else default_spike_max_ms(step_ms))
    animations = {rule.name: rule.animation if rule.kind == "currency" else "none"
                  for rule in rules.counters_to_read()}
    currencies = {rule.name: rule for rule in rules.counters if rule.kind == "currency"}
    result: Dict[str, List[Change]] = defaultdict(list)
    for name, series in readings.items():
        holds = remove_spikes(_holds(series, durations), spike_max_ms)
        rule = currencies.get(name)
        if rule is not None and rule.stale_ms is not None:
            holds = remove_stale(holds, rule.stale_ms, rules.settle_ms, name, may_fall)
        elif animations.get(name) != "none":     # currencies only
            holds = remove_stale(holds, counter=name, may_fall=may_fall)
        if rule is not None and rule.only_rises:
            holds = remove_falls(name, holds, may_fall, rules.settle_ms)
        result[name] = changes_from_holds(name, holds, animations.get(name, "none"),
                                          rules.settle_ms)
    return dict(result)


def value_at(series: Sequence[CounterReading], session_ms: int) -> Optional[CounterReading]:
    """The last reading with a value at or before a moment, or None."""
    found = None
    for reading in series:
        if reading.frame.session_ms > session_ms:
            break
        if reading.value is not None and reading.status in VALUE_STATUSES:
            found = reading
    return found
