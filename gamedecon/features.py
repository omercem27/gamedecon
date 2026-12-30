"""Per-attempt facts and the rows of the deconstruction workbook.

Everything an attempt needs beyond its start and result is filled here, with the frame it
came from as evidence: the difficulty banner, the level timer at the start and the end, the
boosters used, the blockers on the board, tutorial popups. Then the attempts of each level
become one row of the "Level Design Deconstruction" sheet, and the blockers and boosters
become the rows of the two overview sheets.

The definitions are shared with the demo's truth file (docs/DESIGN_RULES.md,
"Per-attempt facts" and "Level rows"), so the tests can demand exact values. A fact that
could not be determined is None, never a guess: the workbook then leaves the cell empty and
the Notes column says why.
"""
from collections import OrderedDict
from typing import Dict, List, Optional, Sequence, Tuple

from .classify import texts_in_box, usable_texts
from .counters import REJECTED_STATUSES, VALUE_STATUSES, counter_changes, read_one
from .data import timecode
from .model import (Attempt, BoardRequest, BoosterUse, CounterEvent, CounterReading,
                    CoverageItem, FeatureFacts, Frame, FrameRef, LevelRow, MetricColumn,
                    OverviewRow, Popup, ScreenRun, Timeline)
from .rules import BOOSTER_COUNTER_PREFIX, BlockerRule, BoosterRule, Rules
from .shown import quoted_screen_texts
from .timeline import next_level_opened

LAST_MOVES_ON_RESULT = 3         # the result screen may show at most this many moves fewer
TIMER_START_WINDOW_MS = 2000     # timer_start: the highest reading in the first 2 s of play
LAYOUT_SETTLE_TRIES = 6          # start layout: first play line whose board holds still
POPUP_DRAFT_PREFIX = "Draft from the in-game popup: "


# --- Frames of an attempt -----------------------------------------------------------------

def _window(attempt: Attempt) -> Tuple[int, int]:
    """Session ms from the attempt's window start to the end of its result (or its play)."""
    start = (attempt.window_start or attempt.start).session_ms
    last = attempt.result_end or attempt.end
    return start, last.session_ms


def window_frames(frames: Sequence[Frame], attempt: Attempt) -> List[Frame]:
    """Every line inside an attempt's window."""
    start, end = _window(attempt)
    return [frame for frame in frames if start <= frame.session_ms <= end]


def play_frames(frames: Sequence[Frame], attempt: Attempt, rules: Rules) -> List[Frame]:
    """The play lines of an attempt (overlays and other screens left out)."""
    return [frame for frame in frames
            if attempt.start.session_ms <= frame.session_ms <= attempt.end.session_ms
            and rules.role_of(frame.screen) == "play"]


def _reading_by_frame(series: Sequence[CounterReading]) -> Dict[str, CounterReading]:
    return {reading.frame.video + "/" + reading.frame.file: reading for reading in series}


def _key(frame: Frame) -> str:
    return frame.video + "/" + frame.file


# --- Difficulty, timer, counters ----------------------------------------------------------

def find_difficulty(frames: Sequence[Frame], rules: Rules) -> Tuple[str, Optional[FrameRef]]:
    """The difficulty shown in the window: the label whose text matches in the difficulty box,
    trying the longest texts first (so "VERY HARD" is not taken for "HARD")."""
    rule = rules.difficulty
    if not rule.labels:
        return rule.default, None
    labelled = []
    for name, patterns in rule.labels.items():
        for pattern in patterns:
            labelled.append((len(pattern.source), name, pattern))
    labelled.sort(key=lambda item: -item[0])
    for frame in frames:
        inside = texts_in_box(usable_texts(frame, rules), rule.box)
        for _, name, pattern in labelled:
            if pattern.found_in(inside):
                return name, frame.ref()
    return rule.default, None


def find_timer(attempt: Attempt, plays: Sequence[Frame], series: Sequence[CounterReading]
               ) -> None:
    """timer_start: highest reading in the first 2 s of play; timer_end: the last reading on a
    play line of the attempt (never one from a result screen)."""
    readings = _reading_by_frame(series)
    good = []
    for frame in plays:
        reading = readings.get(_key(frame))
        if reading is not None and reading.status in VALUE_STATUSES:
            good.append(reading)
    if not good:
        return
    early = [reading for reading in good
             if reading.frame.session_ms - attempt.start.session_ms < TIMER_START_WINDOW_MS]
    if early:
        first = max(early, key=lambda reading: reading.value)
        attempt.timer_start = first.value
        attempt.evidence["timer_start"] = first.frame
    attempt.timer_end = good[-1].value
    attempt.evidence["timer_end"] = good[-1].frame


def find_counters(attempt: Attempt, window: Sequence[Frame],
                  readings: Dict[str, List[CounterReading]], rules: Rules,
                  plays: Sequence[Frame] = ()) -> None:
    """Every counter but the timer and the currencies (see `fill_balances`) at the start and at
    the end of the attempt: the first value on a play frame, and the value on the result screen,
    where the last move usually shows first; without a result reading, the last value on a play
    frame."""
    for rule in rules.counters:
        if rule.kind in ("timer", "currency") or rule.name not in readings:
            continue
        by_frame = _reading_by_frame(readings[rule.name])

        def usable(frames: Sequence[Frame]) -> List[CounterReading]:
            return [by_frame[_key(frame)] for frame in frames
                    if _key(frame) in by_frame and by_frame[_key(frame)].value is not None
                    and by_frame[_key(frame)].status in VALUE_STATUSES]

        values = usable(plays)
        if values and rule.kind == "moves" and attempt.result_frame is not None:
            # The last move often shows only on the result screen, where the counter may be
            # declared or learned as not shown. Read it there directly, and take it only if it
            # is the last value or a few moves below it (other numbers share the box on result
            # screens).
            last = values[-1].value
            for frame in window:
                if frame.session_ms < attempt.result_frame.session_ms:
                    continue
                direct = read_one(frame, rule, rules.min_conf)
                if direct.value is not None and direct.status in VALUE_STATUSES:
                    if 0 <= last - direct.value <= LAST_MOVES_ON_RESULT:
                        values.append(direct)
                    break
        _set_start_and_end(attempt, rule.name, values)


def _set_start_and_end(attempt: Attempt, name: str, values: Sequence[CounterReading]) -> None:
    if values:
        attempt.counters_start[name] = values[0].raw_value
        attempt.counters_end[name] = values[-1].raw_value
        attempt.evidence["counter_start:" + name] = values[0].frame
        attempt.evidence["counter_end:" + name] = values[-1].frame


def fill_balances(attempts: Sequence[Attempt], readings: Dict[str, List[CounterReading]],
                  rules: Rules) -> None:
    """The first and last balance of every attempt's window, once the currencies are cleaned
    (`counter_changes`). Where a reading was rejected (an old or late balance, a misread), the
    balance is the one read before it."""
    for rule in rules.counters:
        if rule.kind != "currency":
            continue
        known: Optional[CounterReading] = None
        balances = []                  # (session time, the reading that holds the balance then)
        for reading in readings.get(rule.name, []):
            if reading.status in VALUE_STATUSES or reading.status == "animating":
                known = reading
            elif reading.status not in REJECTED_STATUSES:
                continue
            if known is not None:
                balances.append((reading.frame.session_ms, known))
        for attempt in attempts:
            start, end = _window(attempt)
            _set_start_and_end(attempt, rule.name,
                               [known for moment, known in balances if start <= moment <= end])


# --- Boosters -----------------------------------------------------------------------------

def booster_uses_from_counts(readings: Dict[str, List[CounterReading]], frames: Sequence[Frame],
                             rules: Rules) -> List[BoosterUse]:
    """A booster was used where its remaining count drops."""
    counts = {booster.counter_name(): booster.name for booster in rules.boosters
              if booster.count_rule() is not None}
    series = {name: readings[name] for name in counts if name in readings}
    uses = []
    for counter, changes in counter_changes(series, frames, rules).items():
        for change in changes:
            if change.after < change.before:
                uses.append(BoosterUse(name=counts[counter], frame=change.first.frame,
                                       evidence="count_drop",
                                       detail="count went from %g to %g" % (change.before,
                                                                             change.after)))
    return uses


def booster_uses_from_overlays(frames: Sequence[Frame], rules: Rules) -> List[BoosterUse]:
    """A booster was used where its activation text appears during play (one use per stretch
    of lines). Only play screens count: a tutorial popup that introduces the booster shows
    its name too, without it being used."""
    uses = []
    for booster in rules.boosters:
        if not booster.overlay_text:
            continue
        showing = False
        for frame in frames:
            if rules.role_of(frame.screen) != "play":
                showing = False
                continue
            inside = texts_in_box(usable_texts(frame, rules), booster.overlay_box)
            seen = any(pattern.found_in(inside) for pattern in booster.overlay_text)
            if seen and not showing:
                uses.append(BoosterUse(name=booster.name, frame=frame.ref(), evidence="overlay",
                                       detail="its activation text was shown"))
            showing = seen
    return uses


def _merge_uses(uses: Sequence[BoosterUse], settle_ms: int) -> List[BoosterUse]:
    """One use per booster per moment: evidence of the same use within settle_ms is merged."""
    merged: List[BoosterUse] = []
    for use in sorted(uses, key=lambda item: item.frame.session_ms):
        same = [kept for kept in merged if kept.name == use.name
                and abs(kept.frame.session_ms - use.frame.session_ms) <= settle_ms]
        if same:
            if use.evidence not in same[0].evidence:
                same[0].evidence += "+" + use.evidence
            continue
        merged.append(BoosterUse(use.name, use.frame, use.evidence, use.detail))
    return merged


def unreadable_boosters(plays: Sequence[Frame], readings: Dict[str, List[CounterReading]],
                        rules: Rules) -> List[str]:
    """The boosters with a count on screen whose count was never read during the attempt:
    a use of them could have gone unseen."""
    unreadable = []
    for booster in rules.boosters:
        if booster.count_rule() is None:
            continue
        by_frame = _reading_by_frame(readings.get(booster.counter_name(), []))
        if not any(by_frame.get(_key(frame)) is not None
                   and by_frame[_key(frame)].status in VALUE_STATUSES for frame in plays):
            unreadable.append(booster.name)
    return unreadable


# --- Popups -------------------------------------------------------------------------------

def _popup_texts(frame: Frame, rules: Rules) -> List[str]:
    """The texts of one line inside the tutorial box, from top to bottom."""
    inside = texts_in_box(usable_texts(frame, rules), rules.tutorial.box)
    inside.sort(key=lambda text: (round(text.y, 2), text.x))
    return [text.s.strip() for text in inside]


def popup_text(frames: Sequence[Frame], rules: Rules) -> Tuple[str, Frame]:
    """The text of one popup: the line of the run with the most text inside the tutorial box,
    its texts from top to bottom joined by spaces."""
    best_text, best_frame = "", frames[0]
    for frame in frames:
        joined = " ".join(_popup_texts(frame, rules))
        if len(joined) > len(best_text):
            best_text, best_frame = joined, frame
    return best_text, best_frame


def _named_in(text: str, names: Sequence[str]) -> List[str]:
    lowered = " %s " % text.lower()
    return [name for name in names if " %s " % name.lower() in lowered
            or " %s " % name.lower() in lowered.replace("!", " ").replace(".", " ")]


def find_popups(frames: Sequence[Frame], runs: Sequence[ScreenRun], attempts: Sequence[Attempt],
                rules: Rules) -> Tuple[List[Popup], List[CoverageItem]]:
    """Every tutorial popup, assigned to the blocker or booster its text names."""
    popups: List[Popup] = []
    items: List[CoverageItem] = []
    if not rules.tutorial.screens:
        return popups, items
    by_video: Dict[str, List[Frame]] = {}
    for frame in frames:
        by_video.setdefault(frame.video, []).append(frame)
    blockers = [blocker.name for blocker in rules.blockers]
    boosters = [booster.name for booster in rules.boosters]
    for run in runs:
        if run.screen not in rules.tutorial.screens:
            continue
        lines = [frame for frame in by_video[run.start.video]
                 if run.start.ms <= frame.ms <= run.end.ms]
        text, frame = popup_text(lines, rules)
        level = _level_at(attempts, run.start.session_ms)
        named_blockers = _named_in(text, blockers)
        named_boosters = _named_in(text, boosters)
        if len(named_blockers) + len(named_boosters) == 1:
            kind = "blocker" if named_blockers else "booster"
            name = (named_blockers + named_boosters)[0]
        else:
            kind, name = "", ""
            items.append(CoverageItem(
                kind="popup_unassigned", severity="info",
                detail="A tutorial popup at %s names no single blocker or booster of the rules: "
                       "%s." % (timecode(run.start.ms),
                                 quoted_screen_texts(_popup_texts(frame, rules))),
                frame=frame.ref()))
        popups.append(Popup(kind=kind, name=name, text=text, frame=frame.ref(), level=level))
    return popups, items


def _level_at(attempts: Sequence[Attempt], session_ms: int) -> Optional[int]:
    for attempt in attempts:
        start, end = _window(attempt)
        if start <= session_ms <= end:
            return attempt.level
    return None


# --- Filling the attempts -----------------------------------------------------------------

def fill_attempts(timeline: Timeline, frames: Sequence[Frame],
                  readings: Dict[str, List[CounterReading]], rules: Rules) -> FeatureFacts:
    """Read the text-based facts of every attempt (difficulty, timer, balances, boosters)
    and the session's popups."""
    timer = next((rule.name for rule in rules.counters if rule.kind == "timer"), "")
    uses = _merge_uses(booster_uses_from_counts(readings, frames, rules)
                       + booster_uses_from_overlays(frames, rules), rules.settle_ms)
    for attempt in timeline.attempts:
        window = window_frames(frames, attempt)
        plays = play_frames(frames, attempt, rules)
        attempt.difficulty, banner = find_difficulty(window, rules)
        if banner is not None:
            attempt.evidence["difficulty"] = banner
        if timer:
            find_timer(attempt, plays, readings.get(timer, []))
        find_counters(attempt, window, readings, rules, plays)
        start, end = _window(attempt)
        attempt.boosters_used = [use for use in uses if start <= use.frame.session_ms <= end]
        attempt.boosters_unreadable = unreadable_boosters(plays, readings, rules)
        attempt.boosters_known = not attempt.boosters_unreadable
    popups, items = find_popups(frames, timeline.runs, timeline.attempts, rules)
    first_level, icon_frames, unread = _booster_sightings(timeline.attempts, frames, readings,
                                                          popups, rules)
    items += [_first_level_doubt(name, first_level[name], frame)
              for name, frame in unread.items()]
    return FeatureFacts(popups=popups, booster_uses=uses, items=items,
                        booster_first_level=first_level, booster_icon_frames=icon_frames,
                        booster_unread_before=unread)


def _booster_sightings(attempts: Sequence[Attempt], frames: Sequence[Frame],
                       readings: Dict[str, List[CounterReading]], popups: Sequence[Popup],
                       rules: Rules) -> Tuple[Dict[str, Optional[int]], Dict[str, FrameRef],
                                              Dict[str, FrameRef]]:
    """First level where each booster's count is readable or its popup appears, and the first
    frame its icon can be cut from.

    Third: the boosters whose first level is only the latest it can be, each with the first
    play frame of an earlier level on which its count was expected but not read. The booster
    may have been there unread, or not yet available; the text alone cannot tell. A popup in
    the first level settles it."""
    first_level: Dict[str, Optional[int]] = {booster.name: None for booster in rules.boosters}
    icon_frames: Dict[str, FrameRef] = {}
    unread: Dict[str, List[Tuple[Optional[int], FrameRef]]] = {}
    unread_before: Dict[str, FrameRef] = {}
    for attempt in attempts:
        by_level_seen = [popup.name for popup in popups
                         if popup.kind == "booster" and popup.level == attempt.level]
        plays = play_frames(frames, attempt, rules)
        for booster in rules.boosters:
            by_frame = _reading_by_frame(readings.get(booster.counter_name(), []))
            shown = [by_frame[_key(frame)] for frame in plays if _key(frame) in by_frame
                     and by_frame[_key(frame)].status != "hidden"]
            seen = [reading.frame for reading in shown if reading.status in VALUE_STATUSES]
            if (seen or booster.name in by_level_seen) and first_level[booster.name] is None:
                first_level[booster.name] = attempt.level
                earlier = [frame for level, frame in unread.get(booster.name, [])
                           if level != attempt.level]
                if earlier and attempt.level is not None and booster.name not in by_level_seen:
                    unread_before[booster.name] = earlier[0]
            if shown:
                unread.setdefault(booster.name, []).append((attempt.level, shown[0].frame))
            if seen and booster.name not in icon_frames:
                icon_frames[booster.name] = seen[0]
    return first_level, icon_frames, unread_before


def _first_level_doubt(name: str, level: Optional[int], frame: FrameRef) -> CoverageItem:
    return CoverageItem(
        kind="counter_unreadable", severity="info", frame=frame,
        detail="The first level of the booster \"%s\" is given as \"%s or earlier\": its count "
               "was first read in that level, but the play before it, from %s on, gave no answer. "
               "The booster may have been on screen unread, or not available yet; check the video."
               % (name, level, timecode(frame.ms)))


def add_price_uses(attempts: Sequence[Attempt], events: Sequence[CounterEvent],
                   settle_ms: int) -> None:
    """A booster paid for (an economy event labelled booster:<name>) counts as used."""
    for event in events:
        if not event.label.startswith(BOOSTER_COUNTER_PREFIX) or event.attempt_index is None:
            continue
        name = event.label[len(BOOSTER_COUNTER_PREFIX):]
        attempt = attempts[event.attempt_index - 1]
        use = BoosterUse(name=name, frame=event.frame, evidence="price_paid",
                         detail="paid %g %s" % (-event.delta, event.counter))
        attempt.boosters_used = _merge_uses(list(attempt.boosters_used) + [use], settle_ms)


# --- Boards -------------------------------------------------------------------------------

def board_requests(timeline: Timeline, frames: Sequence[Frame], rules: Rules
                   ) -> List[BoardRequest]:
    """The board crops the layout analysis needs: the first play lines of each attempt (to
    find one where the board holds still) and its last play line."""
    if rules.board is None:
        return []
    requests = []
    for attempt in timeline.attempts:
        plays = play_frames(frames, attempt, rules)
        for frame in plays[:LAYOUT_SETTLE_TRIES + 1]:
            requests.append(BoardRequest(attempt.index, "start", frame.ref(), rules.board.box))
        if plays:
            requests.append(BoardRequest(attempt.index, "end", plays[-1].ref(), rules.board.box))
    return requests


# --- Level rows ---------------------------------------------------------------------------

def _seconds(ms: int) -> float:
    return round(ms / 1000.0, 1)


def metric_value(source: str, final: Attempt, attempts: Sequence[Attempt]) -> object:
    """The value of one level metric column for a level (None = unknown or for the owner)."""
    layout = final.layout
    name = source.split(":", 1)[1] if ":" in source else ""
    simple = {
        "play_seconds": _seconds(final.play_ms), "total_seconds": _seconds(final.total_ms),
        "attempts": len(attempts), "continues": sum(attempt.continues for attempt in attempts),
        "timer_start": final.timer_start, "timer_end": final.timer_end,
        "cleared_cells": final.cleared_cells, "manual": None,
    }
    if source in simple:
        return _whole(simple[source])
    if source.startswith("counter_"):
        start = final.counters_start.get(name)
        end = final.counters_end.get(name)
        if source.startswith("counter_start"):
            return start
        if source.startswith("counter_end"):
            return end
        return None if start is None or end is None else end - start
    if layout is None or layout.rows == 0 or layout.confidence == "low":
        # A board read without confidence gives no numbers: an empty cell says "not known",
        # a number would look like a fact (B04: "1x1, 1 colour" for an 8x11 board).
        return None
    board = {
        "board_size": layout.size(), "rows": layout.rows,
        "cols": layout.cols, "color_count": layout.color_count(),
        "object_count": layout.object_count, "empty_cells": layout.empty_cells,
        "blocker_count": sum(layout.blocker_counts.values()),
        "missing_cells": layout.missing_cells,
    }
    if source in board:
        return board[source]
    if source.startswith("blocker_count:"):
        return layout.blocker_counts.get(name, 0)
    if source.startswith("cells:"):
        return layout.color_counts.get(name, 0)
    return None


def _whole(value: object) -> object:
    """Whole numbers as int (a timer of 90 s reads "90", not "90.0")."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def group_by_level(attempts: Sequence[Attempt]) -> List[List[Attempt]]:
    """Attempts grouped by level in order of first appearance; unknown levels each alone."""
    groups: "OrderedDict[object, List[Attempt]]" = OrderedDict()
    for attempt in attempts:
        key = (attempt.game, attempt.level) if attempt.level is not None \
            else ("none", attempt.index)
        groups.setdefault(key, []).append(attempt)
    return list(groups.values())


def _booster_column(booster: BoosterRule, attempts: Sequence[Attempt]) -> Optional[bool]:
    """TRUE when used in any attempt of the level; FALSE only when a use could have been
    seen (a readable count, an activation text or a price); otherwise unknown."""
    name = booster.name
    if any(use.name == name for attempt in attempts for use in attempt.boosters_used):
        return True
    detectable = (booster.count_rule() is not None or bool(booster.overlay_text)
                  or booster.price is not None)
    if not detectable:
        return None
    if all(name not in attempt.boosters_unreadable for attempt in attempts):
        return False
    return None


def _blocker_column(blocker: BlockerRule, attempts: Sequence[Attempt],
                    popups: Sequence[Popup]) -> Optional[bool]:
    """Was the blocker in this level? Seen on a board or introduced by its popup: yes. No only
    when every board was read and the blocker has an icon to look for."""
    name, level = blocker.name, attempts[0].level
    if any(attempt.blockers and name in attempt.blockers for attempt in attempts):
        return True
    if level is not None and any(popup.kind == "blocker" and popup.name == name
                                 and popup.level == level for popup in popups):
        return True
    if not blocker.icon:
        return None
    return False if all(attempt.blockers is not None for attempt in attempts) else None


def final_attempt(attempts: Sequence[Attempt]) -> Attempt:
    """The try whose numbers stand for the level: the last one won, else the last one."""
    wins = [attempt for attempt in attempts if attempt.result == "win"]
    return wins[-1] if wins else attempts[-1]


def _unchecked(attempts: Sequence[Attempt], boosters: Dict[str, Optional[bool]],
               blockers: Dict[str, Optional[bool]]) -> List[str]:
    """Why a booster or blocker cell of the level is blank."""
    sentences = []
    unknown_boosters = [name for name, value in boosters.items() if value is None]
    if unknown_boosters:
        sentences.append("Booster use not checked (%s): the booster counts could not be read."
                         % ", ".join(unknown_boosters))
    unknown_blockers = [name for name, value in blockers.items() if value is None]
    if unknown_blockers:
        unread = any(attempt.blockers is None for attempt in attempts)
        sentences.append("Blockers not checked (%s): %s."
                         % (", ".join(unknown_blockers), "the board could not be read" if unread
                            else "the rules give no icon to look for"))
    return sentences


def full_sentence(text: str) -> str:
    """The text with a full stop, when it has no end of its own."""
    return text if text.endswith((".", "!", "?")) else text + "."


def level_notes(attempts: Sequence[Attempt], final: Attempt, doubts: Sequence[str],
                opened_next: bool = False) -> str:
    """Pre-filled Notes: the attempts in order, then every doubt in one plain sentence.
    `opened_next`: an attempt without a result was followed straight by the next level."""
    results = ", ".join("%s at %s %s" % (attempt.result, attempt.start.video,
                                         timecode(attempt.start.ms)) for attempt in attempts)
    sentences = ["Attempts: %s." % results]
    if final.result != "win" and opened_next:
        sentences.append("No result screen was seen, but the next level opened: the level may "
                         "have been completed.")
    elif final.result != "win":
        sentences.append("Not completed in this recording.")
    sentences += doubts
    for attempt in attempts:
        for problem in attempt.problems:
            sentence = "Try %d: %s" % (attempt.try_number, full_sentence(problem))
            if sentence not in sentences:
                sentences.append(sentence)
    if not final.clip:
        sentences.append("No clip was cut for this level.")
    return " ".join(sentences)


def build_rows(timeline: Timeline, facts: FeatureFacts, rules: Rules
               ) -> Tuple[List[LevelRow], List[OverviewRow], List[OverviewRow], List[MetricColumn]]:
    """The level rows and the two overview tables of the workbook."""
    levels = []
    opened = {attempt.index for attempt in next_level_opened(timeline.attempts)}
    for attempts in group_by_level(timeline.attempts):
        final = final_attempt(attempts)
        boosters = {booster.name: _booster_column(booster, attempts)
                    for booster in rules.boosters}
        blockers = {blocker.name: _blocker_column(blocker, attempts, facts.popups)
                    for blocker in rules.blockers}
        metrics = {column.header: metric_value(column.source, final, attempts)
                   for column in rules.level_metrics}
        levels.append(LevelRow(level=final.level, attempts=len(attempts), final_attempt=final,
                               difficulty=final.difficulty or rules.difficulty.default,
                               metrics=metrics, boosters=boosters, blockers=blockers,
                               notes=level_notes(attempts, final,
                                                 _unchecked(attempts, boosters, blockers),
                                                 any(a.index in opened for a in attempts)),
                               clip=final.clip))
    return (levels, blocker_overview(timeline.attempts, facts, rules),
            booster_overview(facts, rules), list(rules.level_metrics))


def _popup_for(popups: Sequence[Popup], kind: str, name: str) -> Optional[Popup]:
    return next((popup for popup in popups if popup.kind == kind and popup.name == name), None)


def _description(written: str, popup: Optional[Popup]) -> Tuple[str, str]:
    if written:
        return written, "rules"
    if popup is not None and popup.text:
        return popup.text, "tutorial_popup"
    return "", ""


def blocker_overview(attempts: Sequence[Attempt], facts: FeatureFacts, rules: Rules
                     ) -> List[OverviewRow]:
    """One row per blocker of the rules, also when it was never seen."""
    rows = []
    for blocker in rules.blockers:
        first = next((attempt for attempt in attempts
                      if attempt.blockers and blocker.name in attempt.blockers), None)
        level = first.level if first else None
        evidence = first.evidence.get("blocker:" + blocker.name) if first else None
        # The popup that introduces the blocker counts too: a board is not always readable.
        shown = next((popup for popup in facts.popups if popup.kind == "blocker"
                      and popup.name == blocker.name and popup.level is not None), None)
        if shown is not None and (first is None or level is None or (
                shown.level != level and shown.frame.session_ms < first.start.session_ms)):
            level, evidence = shown.level, shown.frame
        description, source = _description(blocker.description,
                                           _popup_for(facts.popups, "blocker", blocker.name))
        rows.append(OverviewRow(
            name=blocker.name, icon="icons/blocker_%s.png" % file_safe(blocker.name)
            if blocker.icon_path else "", first_level=level,
            kind=blocker.placement, description=description, description_source=source,
            first_frame=evidence))
    return rows


def booster_overview(facts: FeatureFacts, rules: Rules) -> List[OverviewRow]:
    """One row per booster of the rules, also when it was never seen."""
    rows = []
    for booster in rules.boosters:
        description, source = _description(booster.design_purpose,
                                           _popup_for(facts.popups, "booster", booster.name))
        frame = facts.booster_icon_frames.get(booster.name)
        rows.append(OverviewRow(
            name=booster.name, icon="icons/booster_%s.png" % file_safe(booster.name)
            if frame is not None and booster.icon_box is not None else "",
            first_level=facts.booster_first_level.get(booster.name), kind=booster.type,
            description=description, description_source=source, first_frame=frame,
            or_earlier=booster.name in facts.booster_unread_before))
    return rows


def file_safe(name: str) -> str:
    """A name as part of a file name: ASCII letters, digits and underscores only."""
    return "".join(character if character.isascii() and character.isalnum() else "_"
                   for character in name).lower()
