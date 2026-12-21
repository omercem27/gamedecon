"""The economy: every change of a currency, what it most likely was, and the totals.

Labels come from the screen roles of the rules (never from screen names), so the same code
works for any game: a rise on a win screen is a level reward, a drop in the shop a purchase,
a drop on a continue offer a continue, a drop that matches a booster's price a booster. The
rules are listed, in order, in docs/DESIGN_RULES.md ("Economy events"); the first
one that matches wins.
"""
import statistics
from typing import Dict, List, Optional, Sequence

from .counters import Change, counter_changes
from .model import (Attempt, BoosterUse, CounterEvent, CounterReading, CurrencyTotals, Frame,
                    ScreenRun, Timeline, VideoInfo)
from .rules import Rules

# How many sampling steps a counter may be out of view before a change is less certain: a
# change seen right after a short absence is still exactly placed.
HIDDEN_STEPS_ALLOWED = 2
MS_PER_MINUTE = 60000.0


def _frame_key(video: str, ms: int) -> str:
    return "%s@%d" % (video, ms)


class _Context:
    """Lookups the labelling rules need: screens of frames, runs, attempts and videos."""

    def __init__(self, frames: Sequence[Frame], timeline: Timeline, videos: Sequence[VideoInfo],
                 rules: Rules) -> None:
        self.frames = {_frame_key(frame.video, frame.ms): frame for frame in frames}
        self.runs = timeline.runs
        self.attempts = timeline.attempts
        self.videos = {video.name: video for video in videos}
        self.rules = rules

    def screen_of(self, reading: CounterReading) -> str:
        return self.frames[_frame_key(reading.frame.video, reading.frame.ms)].screen

    def role_of(self, reading: CounterReading) -> str:
        return self.rules.role_of(self.screen_of(reading))

    def line_ms(self, reading: CounterReading) -> int:
        return self.frames[_frame_key(reading.frame.video, reading.frame.ms)].duration_ms

    def runs_between(self, first: CounterReading, second: CounterReading) -> List[ScreenRun]:
        """Runs that lie strictly between two moments."""
        return [run for run in self.runs
                if run.start.session_ms > first.frame.session_ms
                and run.end.session_ms < second.frame.session_ms]

    def attempt_at(self, session_ms: int) -> Optional[Attempt]:
        """The attempt whose window (window_start to the end of its result) holds a moment."""
        for attempt in self.attempts:
            start = (attempt.window_start or attempt.start).session_ms
            last = attempt.result_end or attempt.end
            if start <= session_ms <= last.session_ms:
                return attempt
        return None

    def contiguous(self, first: CounterReading, second: CounterReading) -> bool:
        """False when a change spans a file boundary with a long or unknown pause."""
        if first.frame.video == second.frame.video:
            return True
        gap = self.videos[second.frame.video].gap_before_ms
        return gap is not None and gap <= self.rules.max_gap_ms


# --- Labels -------------------------------------------------------------------------------

def _booster_for_price(change: Change, uses: Sequence[BoosterUse], context: _Context,
                       role: str) -> str:
    """The booster whose price this drop is, or "" (rule 2 of the economy rules)."""
    priced = [booster for booster in context.rules.boosters
              if booster.price is not None and booster.price.counter == change.counter
              and abs(booster.price.amount - (change.before - change.after)) < 1e-9]
    if len(priced) != 1:
        return ""
    name = priced[0].name
    near = [use for use in uses if use.name == name
            and abs(use.frame.session_ms - change.first.frame.session_ms) <= context.rules.settle_ms]
    if near or role in ("play", "overlay"):
        return name
    return ""


def _after_continue(change: Change, context: _Context) -> bool:
    """True when a drop shows on a continue screen or within settle_ms after one, or when the
    balance was last seen on a continue offer and no shop came in between (the balance often
    shows only on the offer, and next only after the level)."""
    if context.role_of(change.first) == "continue":
        return True
    if context.role_of(change.previous) == "continue" and not any(
            run.role == "shop" for run in context.runs_between(change.previous, change.first)):
        return True
    moment = change.first.frame.session_ms
    for run in context.runs:
        if run.role == "continue" and 0 <= moment - run.end.session_ms <= context.rules.settle_ms:
            return True
    return False


# A rise this soon after a win screen, with no play in between, is that level's reward: many
# games add it on the next menu, after the win screen has gone.
REWARD_AFTER_WIN_MS = 10000


def _attempt_of_win(run: Optional[ScreenRun], context: _Context) -> Optional[Attempt]:
    """The won attempt a win run belongs to: the last win at or before it (a game may show
    several win screens in a row: a banner, a bonus, a reward summary)."""
    if run is None:
        return None
    found = None
    for attempt in context.attempts:
        if attempt.result == "win" and attempt.result_frame is not None and \
                attempt.result_frame.session_ms <= run.end.session_ms:
            found = attempt
    return found


def _last_win(change: Change, context: _Context) -> Optional[ScreenRun]:
    """The last win run before a rise, with no play since: the level the reward is for."""
    moment = change.first.frame.session_ms
    last = None
    for run in context.runs:
        if run.end.session_ms > moment:
            break
        if run.role in ("win", "fail", "play"):
            last = run
    return last if last is not None and last.role == "win" else None


def _win_before(change: Change, context: _Context) -> Optional[ScreenRun]:
    """The win run a rise follows within REWARD_AFTER_WIN_MS, with no play since."""
    last = _last_win(change, context)
    if last is not None and change.first.frame.session_ms - last.end.session_ms <= \
            REWARD_AFTER_WIN_MS:
        return last
    return None


# A rise seen this soon after the end of an ad is that ad's reward (a short "bonus" popup may
# come between). Later, after play or menus, it may come from anything.
AD_REWARD_WINDOW_MS = 5000


def _from_ad(role: str, between: Sequence[ScreenRun], moment_ms: int) -> bool:
    """A rise is an ad reward when it shows on an ad or within AD_REWARD_WINDOW_MS after one.
    When the counter was hidden across an ad and then play or menus for longer, the rise may
    come from any of them: it is not called an ad reward."""
    if role == "ad":
        return True
    ads = [run for run in between if run.role == "ad"]
    return bool(ads) and moment_ms - ads[-1].end.session_ms <= AD_REWARD_WINDOW_MS


# Changes that are neither earned nor spent: a jump between two recording files, and a
# reset (prestige) that takes the currency away without buying anything.
NOT_EARNED_OR_SPENT = ("between_recordings", "reset")

def label_change(change: Change, uses: Sequence[BoosterUse], context: _Context) -> str:
    """The label of one change, by the first matching economy rule (docs/DESIGN_RULES.md)."""
    role = context.role_of(change.first)
    between = context.runs_between(change.previous, change.first)
    inside = context.attempt_at(change.first.frame.session_ms) is not None
    drop = change.after < change.before
    if not context.contiguous(change.previous, change.first):
        return "between_recordings"
    if drop:
        # A reset is seen on the reset screen itself, or right after it (the counter may be
        # hidden there). Reset screens further back do not count: they belong to an earlier
        # moment, not to this fall.
        resets = context.rules.resets_of(change.counter)
        if resets and (context.screen_of(change.first) in resets
                       or (between and between[-1].screen in resets)):
            return "reset"
        booster = _booster_for_price(change, uses, context, role)
        if booster:
            return "booster:" + booster
        if _after_continue(change, context):
            return "continue"
        if role == "shop":
            return "purchase"
        if inside:
            return "in_level_spend"
        return "spend"
    if _from_ad(role, between, change.first.frame.session_ms):
        return "ad_reward"
    if role == "win" or (any(run.role == "win" for run in between)
                         and context.role_of(change.previous) != "win"):
        return "level_reward"
    if _win_before(change, context) is not None:
        return "level_reward"
    return "gain"


def _judge(event: CounterEvent, change: Change, context: _Context) -> None:
    """How sure the event is: hidden time, screens in between, rounded balances."""
    first = context.frames.get(_frame_key(change.first.frame.video, change.first.frame.ms))
    if first is not None and first.assumed == "play":
        event.flag("the counter changed on a stretch that was only assumed to be play (no play "
                   "screen was recognised there)", "low")
    step = context.line_ms(change.previous)
    hidden = change.first.frame.session_ms - change.previous.frame.session_ms - step
    event.hidden_ms = max(0, hidden)
    if event.hidden_ms > HIDDEN_STEPS_ALLOWED * max(step, 1):
        roles = {run.role for run in context.runs_between(change.previous, change.first)}
        event.flag("the counter was not visible for %.1f s before this change; several changes "
                   "may be combined" % (event.hidden_ms / 1000.0),
                   "low" if len(roles) > 1 else "medium")
    between = context.runs_between(change.previous, change.first)
    if event.label in ("gain", "level_reward") and any(run.role == "ad" for run in between):
        event.flag("the counter was hidden across an ad and other screens; the change may come "
                   "from either", "medium")
    if change.resolution > 1:
        event.flag("balance shown rounded to the nearest %g" % change.resolution, "low")
    if event.label == "between_recordings":
        event.flag("the change happened between two recording files", "low")


def build_events(readings: Dict[str, List[CounterReading]], frames: Sequence[Frame],
                 timeline: Timeline, videos: Sequence[VideoInfo], booster_uses: Sequence[BoosterUse],
                 rules: Rules) -> List[CounterEvent]:
    """Every change of every currency counter, labelled and attributed to its attempt."""
    context = _Context(frames, timeline, videos, rules)
    currencies = [rule.name for rule in rules.counters if rule.kind == "currency"]
    changes = counter_changes({name: readings[name] for name in currencies if name in readings},
                              frames, rules)
    events: List[CounterEvent] = []
    for name in currencies:
        for change in changes.get(name, []):
            attempt = context.attempt_at(change.first.frame.session_ms)
            label = label_change(change, booster_uses, context)
            if label == "between_recordings":
                attempt = None
            elif attempt is None and label == "continue":
                # Paid on the offer, seen only later: it belongs to the attempt of the offer.
                attempt = context.attempt_at(change.previous.frame.session_ms)
            elif attempt is None and label == "level_reward":
                attempt = _attempt_of_win(_last_win(change, context), context)
            event = CounterEvent(
                counter=name, frame=change.first.frame, settled=change.settled.frame,
                # Rounded so that 1.15 - 1.05 is 0.1, not 0.09999999999999987.
                delta=round(change.after - change.before, 9), before=change.before,
                after=change.after,
                screen=context.screen_of(change.first), level=attempt.level if attempt else None,
                attempt_index=attempt.index if attempt else None, label=label,
                previous=change.previous.frame)
            _judge(event, change, context)
            events.append(event)
    events.sort(key=lambda event: event.frame.session_ms)
    return events


# --- Totals -------------------------------------------------------------------------------

def _first_and_last(series: Sequence[CounterReading]) -> List[Optional[float]]:
    values = [reading.value for reading in series
              if reading.value is not None and reading.status in ("ok", "repaired")]
    return [values[0], values[-1]] if values else [None, None]


def _per_minute(amount: float, play_ms: int) -> Optional[float]:
    return round(amount / (play_ms / MS_PER_MINUTE), 1) if play_ms > 0 else None


def currency_totals(events: Sequence[CounterEvent], readings: Dict[str, List[CounterReading]],
                    timeline: Timeline, rules: Rules) -> List[CurrencyTotals]:
    """The brief's economy numbers per currency: earned, spent, per level, per fail, per
    continue and per minute of play. Changes between recording files count in no total."""
    play_ms = sum(attempt.play_ms for attempt in timeline.attempts) or sum(
        run.duration_ms for run in timeline.runs if run.role == "play")
    failed = {attempt.index for attempt in timeline.attempts if attempt.result == "fail"}
    totals = []
    for rule in rules.counters:
        if rule.kind != "currency":
            continue
        mine = [event for event in events
                if event.counter == rule.name and event.label not in NOT_EARNED_OR_SPENT]
        earned_by_level: Dict[str, float] = {}
        earned_by_label: Dict[str, float] = {}
        spent_by_label: Dict[str, float] = {}
        for event in mine:
            if event.delta > 0:
                earned_by_label[event.label] = earned_by_label.get(event.label, 0) + event.delta
                if event.level is not None:
                    key = str(event.level)
                    earned_by_level[key] = earned_by_level.get(key, 0) + event.delta
            else:
                spent_by_label[event.label] = spent_by_label.get(event.label, 0) - event.delta
        earned = round(sum(earned_by_label.values()), 9)
        spent = round(sum(spent_by_label.values()), 9)
        earned_by_label = {label: round(amount, 9) for label, amount in earned_by_label.items()}
        spent_by_label = {label: round(amount, 9) for label, amount in spent_by_label.items()}
        earned_by_level = {level: round(amount, 9) for level, amount in earned_by_level.items()}
        spent_in_fails = sum(-event.delta for event in mine
                             if event.delta < 0 and event.attempt_index in failed)
        continues = [-event.delta for event in mine if event.label == "continue"]
        start, end = _first_and_last(readings.get(rule.name, []))
        others = [event for event in events if event.counter == rule.name]
        reset = round(sum(-event.delta for event in others if event.label == "reset"), 9)
        between = round(sum(event.delta for event in others
                            if event.label == "between_recordings"), 9)
        totals.append(CurrencyTotals(
            counter=rule.name, earned=earned, spent=spent, start_balance=start, end_balance=end,
            earned_by_level=earned_by_level, earned_by_label=earned_by_label,
            spent_by_label=spent_by_label,
            spend_per_fail=round(spent_in_fails / len(failed), 1) if failed else None,
            typical_continue_price=statistics.median(continues) if continues else None,
            earned_per_play_minute=_per_minute(earned, play_ms),
            spent_per_play_minute=_per_minute(spent, play_ms), reset=reset,
            between_recordings=between))
    return totals
