"""Cycles: what a game without levels is divided into when a currency is reset.

A levelled game has attempts. A rewarded app or an idle game has none, but its balance runs
up and is taken away again (turned into cash, a prestige), and that stretch is the unit its
numbers are compared by. Every currency that is reset splits the session at its own resets.
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from .economy import NOT_EARNED_OR_SPENT
from .model import CounterEvent, CounterReading, Cycle, Frame, Timeline

# How long after a reset another currency may rise and still be what the reset was exchanged for;
# falls of the balance this close together, without a rise in between, are one reset.
EXCHANGE_MS = 5000


@dataclass
class _Split:
    """Where a new cycle of a currency starts."""
    moment: int                        # session time of the first frame of the new cycle
    first: CounterEvent                # the change that shows it ...
    last: CounterEvent                 # ... and its last step, when the balance counts down
    paid_until: int                    # up to here other currencies pay for the old cycle


def _splits(events: Sequence[CounterEvent], frames: Sequence[Frame]) -> List[_Split]:
    """Where the new cycles of a currency start, from its own events.

    A balance that is lower in the next recording file was reset in between, unseen: the new
    cycle then starts with that file."""
    splits: List[_Split] = []
    counting_down_until = -1           # a reset up to here is a step of the one before it

    def add(moment: int, event: CounterEvent) -> None:
        if splits:
            splits[-1].paid_until = min(splits[-1].paid_until, moment - 1)
        splits.append(_Split(moment, event, event, moment - 1))

    for event in events:
        moment = event.frame.session_ms
        if event.delta >= 0:
            counting_down_until = -1
        elif event.label == "between_recordings":
            add(next(frame.session_ms for frame in frames if frame.video == event.frame.video), event)
            counting_down_until = -1
        elif event.label == "reset":
            if moment > counting_down_until:
                add(moment, event)
            splits[-1].last = event
            splits[-1].paid_until = counting_down_until = moment + EXCHANGE_MS
    return splits


def _cycle(name: str, number: int, frames: Sequence[Frame], readings: Sequence[CounterReading],
           opening: Optional[_Split], closing: Optional[_Split], ads: Sequence[int],
           events: Sequence[CounterEvent], currencies: Sequence[str], roles: Dict[str, str]) -> Cycle:
    first, last = frames[0], frames[-1]
    opened = opening.last if opening is not None else None
    closed = closing.first if closing is not None else None

    def inside(session_ms: int) -> bool:
        return first.session_ms <= session_ms <= last.session_ms

    def earned_here(event: CounterEvent) -> bool:
        moment = event.frame.session_ms
        if event.counter == name:
            return inside(moment)
        # What the balance was exchanged for shows with the reset or right after it: it belongs
        # to the cycle that the reset closes.
        return ((opening is None or moment > opening.paid_until)
                and (closing is None or moment <= closing.paid_until))

    seconds: Dict[str, float] = {}
    for frame in frames:
        role = roles.get(frame.screen, "other")
        seconds[role] = seconds.get(role, 0.0) + frame.duration_ms / 1000.0
    values = [reading.value for reading in readings if inside(reading.frame.session_ms)]
    start = opened.after if opened is not None else values[0] if values else None
    end = closed.before if closed is not None else values[-1] if values else None
    # A cycle was recorded from its beginning when the reset before it was, or when its
    # balance is still 0; it was recorded to its end when the reset after it was.
    cut_start = (opened is None or opened.label != "reset") and start != 0
    cut_end = closed is None or closed.label != "reset"
    return Cycle(
        counter=name, number=number, start=first.ref(), end=last.ref(),
        recorded_seconds=round(sum(seconds.values()), 1),
        play_seconds=round(seconds.get("play", 0.0), 1),
        ad_seconds=round(seconds.get("ad", 0.0), 1),
        ads_watched=sum(1 for moment in ads if inside(moment)),
        start_balance=start, end_balance=end,
        earned={currency: round(sum(
            event.delta for event in events
            if event.counter == currency and event.delta > 0
            and event.label not in NOT_EARNED_OR_SPENT and earned_here(event)), 9)
            for currency in currencies},
        ended_by=closed.label if closed is not None else "recording_ended",
        cut_by_recording="both" if cut_start and cut_end else "start" if cut_start
        else "end" if cut_end else "")


def reset_cycles(frames: Sequence[Frame], timeline: Timeline,
                 readings: Dict[str, List[CounterReading]], events: Sequence[CounterEvent],
                 ads: Sequence[int]) -> Optional[List[Cycle]]:
    """The cycles of every currency that was reset, or None when the game has levels or nothing
    was reset. `readings` has every currency; `ads`: when the ads started (session ms)."""
    resettable = [name for name in readings
                  if any(event.counter == name and event.label == "reset" for event in events)]
    if timeline.attempts or not resettable:
        return None
    roles = {run.screen: run.role for run in timeline.runs}
    cycles = []
    for name in resettable:
        opening: Optional[_Split] = None
        begin = number = 0
        mine = [event for event in events if event.counter == name]
        for closing in [*_splits(mine, frames), None]:
            end = len(frames) if closing is None else next(
                index for index, frame in enumerate(frames)
                if frame.session_ms >= closing.moment)
            if end > begin:
                number += 1
                cycles.append(_cycle(name, number, frames[begin:end], readings[name],
                                     opening, closing, ads, events, list(readings), roles))
            opening, begin = closing, end
    return cycles
