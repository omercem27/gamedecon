"""The workbook from answers.json.

`deliver` turns the typed answers (answers.py) into the `Analysis` that the writers know. The
agent's facts are only carried over; everything that follows from them (play times, tries, totals,
first levels, shares) is computed here, in economy.py, cycles.py and summary.py.

Two things are kept apart everywhere: what was answered, and what nobody looked at. A cell is
FALSE or 0 only when the answers say so; otherwise it stays blank and the notes say why. Time
that no answer explains is a screen of its own ("unexplained") and never dropped. Nothing that
was on screen is quoted, only what the agent wrote.
"""
import bisect
import hashlib
import os
from collections import Counter, OrderedDict
from typing import Dict, List, Optional, Sequence, Tuple

from . import __version__
from .answers import (FALLS, PLAY, AdAnswer, Answers, BoardAnswer, Clock, LevelAnswer, MoneyAnswer,
                      Span, ThingAnswer, UseAnswer, free_of, interruptions, levels_inside,
                      load_answers, play_ms, to_result)
from .check import Asked, findings
from .coverage import build_coverage
from .cycles import reset_cycles
from .data import load_scan, timecode
from .economy import balances, currency_rows
from .evidence import EvidenceMaker, check_packages, finish_outputs
from .model import (DIFFICULTIES, NOT_SURE, UNEXPLAINED, Analysis, Attempt, BoardLayout, BoosterUse,
                    CounterEvent, Coverage, CoverageItem, Frame, FrameRef, LevelRow, MetricColumn,
                    OverviewRow, ScanData, ScreenRun, Timeline, level_text)
from .reading import Say
from .sheets import file_safe
from .stretch import OCR_NAME
from .summary import build_summary

DEFAULT_CLIP_SECONDS = 60         # "short" clips: a longer attempt keeps its start and its end
RESULT = "result"                 # the screen of a result, also of the time just before it

# How the results of answers.json are called in the outputs: (result, end reason).
RESULTS = {"win": ("win", ""), "fail": ("fail", ""), "quit": ("unknown", "left_to_menu"),
           "unfinished": ("open", "recording_ended")}
BREAK_ROLES = {"menu": "menu", "shop": "shop", "popup": "overlay", RESULT: "result",
               PLAY: "play"}

# The level metric columns that any game can have: (header, source of `_metric`, numeric,
# highlight at or below). A column without a single value is left out.
METRICS = (
    ("Level Play Time (sec)", "play_seconds", True, None),
    ("Level Timer (sec)", "timer_start", True, None),
    ("Time Remaining at Completion", "timer_end", True, 30.0),
    ("Moves at Start", "moves_start", True, None),
    ("Moves Left", "moves_left", True, None),
    ("Board Size", "board_size", False, None),
    ("Color Count", "color_count", True, None),
    ("Objects", "object_count", True, None),
    ("Initial Empty Cells", "empty_cells", True, None),
    ("Missing Cells", "missing_cells", True, None),
    ("Blocker Count", "blocker_count", True, None),
    ("Attempts", "attempts", True, None),
    ("Continues", "continues", True, None),
)


# --- The session: what was on screen when ---------------------------------------------------

class _Session:
    """The sampled frames by session time."""

    def __init__(self, scan: ScanData) -> None:
        self.frames = scan.frames
        self.times = [frame.session_ms for frame in scan.frames]
        self.files = [(video.offset_ms, video.offset_ms + video.duration_ms)
                      for video in scan.videos]
        self.file_ends = {end for _, end in self.files}

    def frame_at(self, session_ms: int) -> Frame:
        return self.frames[max(0, bisect.bisect_right(self.times, session_ms) - 1)]

    def between(self, start: int, end: int) -> List[Frame]:
        return self.frames[bisect.bisect_left(self.times, start):
                           bisect.bisect_left(self.times, end)]


def screen_runs(answers: Answers, session: _Session, several: bool) -> List[ScreenRun]:
    """The whole session as a gapless list of runs: ads, breaks, play, and what is unexplained.

    What lies between the end of a level and its result screen (the last pieces fall, the logo
    flies in) needs no answer of its own: it belongs to the result. An ad or a break inside a
    level interrupts its play, as in `play_ms`, and so does a level of another game. Every moment
    belongs to one run only, so the runs add up to the session even when two answers overlap."""
    entries: List[Tuple[Span, str, str, object]] = []
    entries += [(ad, "ad: " + ad.kind, "ad", None) for ad in answers.ads]
    entries += [(pause, "%s: %s" % (pause.what, pause.game) if pause.game else pause.what,
                 BREAK_ROLES.get(pause.what, "other"), None) for pause in answers.breaks]
    around = [level for level in answers.levels if levels_inside(level, answers)]
    for levels in ([level for level in answers.levels if level not in around],
                   sorted(around, key=lambda level: level.length_ms)):
        entries += [(level, "play: " + level.game if several else "play", "play",
                     _shown_level(level)) for level in levels]
        entries += [(Span(level.end, to_result(level).end), RESULT, "result", None)
                    for level in levels]
    entries += [(Span(FrameRef("", 0, start, ""), FrameRef("", 0, end, "")), UNEXPLAINED, "other",
                 None) for start, end in session.files]
    parts = []
    taken: List[Span] = []
    for span, screen, role, level in entries:
        parts += [(start, end, screen, role, level) for start, end in free_of(span, taken)]
        taken.append(span)
    parts.sort(key=lambda part: part[0])
    return [_run(session, *part) for part in _joined(_to_the_last_moment(parts, session), session)]


def _joined(parts: Sequence[Tuple[int, int, str, str, object]], session: _Session
            ) -> List[Tuple[int, int, str, str, object]]:
    """The time before a result screen and the screen itself are one visit, not two."""
    kept: List[Tuple[int, int, str, str, object]] = []
    for part in parts:
        if kept and part[2] == kept[-1][2] == RESULT and part[0] not in session.file_ends:
            kept[-1] = (kept[-1][0],) + part[1:]
        else:
            kept.append(part)
    return kept


def _to_the_last_moment(parts: Sequence[Tuple[int, int, str, str, object]], session: _Session
                        ) -> List[Tuple[int, int, str, str, object]]:
    """An answer that ends with its recording file ends on the last sampled frame, a moment
    before the file does: that moment belongs to the answer, it is not unexplained."""
    kept: List[Tuple[int, int, str, str, object]] = []
    for part in parts:
        start, end, screen = part[:3]
        if kept and screen == UNEXPLAINED and end in session.file_ends \
                and start == session.frame_at(end - 1).session_ms:
            kept[-1] = (kept[-1][0], end) + kept[-1][2:]
        else:
            kept.append(part)
    return kept


def _run(session: _Session, start: int, end: int, screen: str, role: str, level: object
         ) -> ScreenRun:
    """One run; its frames are marked with the screen."""
    inside = session.between(start, end)
    for frame in inside:
        frame.screen, frame.level = screen, level  # type: ignore[assignment]
    last = session.frame_at(end)
    if last.ms == 0:                   # the end of a recording file is not the start of the next
        last = session.frame_at(end - 1)
    return ScreenRun(screen=screen, role=role, start=session.frame_at(start).ref(),
                     end=last.ref(), duration_ms=end - start, frames=len(inside),
                     level=level)  # type: ignore[arg-type]


# --- Tries ----------------------------------------------------------------------------------

def _shown_level(level: LevelAnswer) -> object:
    """The number, or what the game shows when it is not a number."""
    return level.level if level.level is not None else level.label or None


def attempts_of(answers: Answers, several: bool) -> List[Attempt]:
    """One attempt per answered level; tries are counted per game and level."""
    tries: Dict[Tuple[str, object], int] = Counter()
    attempts = []
    for number, level in enumerate(answers.levels, 1):
        key = (level.game, _shown_level(level))
        tries[key] += 1
        attempts.append(_attempt(level, number, tries[key], answers, several))
    return attempts


def _attempt(level: LevelAnswer, number: int, try_number: int, answers: Answers, several: bool
             ) -> Attempt:
    result, end_reason = RESULTS[level.result]
    result_at = level.result_at if result in ("win", "fail") else None
    last = result_at if result_at is not None and result_at.session_ms > level.end_ms \
        else level.end
    attempt = Attempt(
        index=number, level=_shown_level(level),  # type: ignore[arg-type]
        try_number=try_number, start=level.start, end=level.end,
        play_ms=play_ms(level, answers), total_ms=last.session_ms - level.start_ms,
        segments=len(free_of(level, interruptions(level, answers))), result=result,
        end_reason=end_reason, result_frame=result_at, last=last,
        continues=level.continues, difficulty=level.difficulty, timer_start=level.timer_start,
        timer_end=level.timer_left, moves_start=level.moves_start, moves_left=level.moves_left,
        game=level.game if several else "",
        label=level.label if level.level is not None and level.label != str(level.level) else "",
        reward=_reward(level, answers.money),
        shown=free_of(Span(level.start, last), list(answers.ads) + other_games(level, answers))
        or [(level.start_ms, last.session_ms)],
        boosters_known=not answers.boosters or (answers.uses_answered and level.sure))
    if level.board is not None:
        attempt.layout = _layout(level.board)
        if level.board.blockers_counted:
            attempt.blockers = sorted(attempt.layout.blocker_counts)
        if not level.board.sure or level.board.note:
            attempt.flag("the board" + (" is " + _unsure(level.board.note) if not level.board.sure
                                        else ": " + level.board.note))
    if level.result == "quit":
        attempt.flag("the player left the level before its end")
    _judge(attempt, level.sure, level.note)
    return attempt


def _unsure(note: str) -> str:
    return NOT_SURE + (": " + note if note else "")


def _judge(row: object, sure: bool, note: str) -> None:
    """A note goes with its row; an answer that is not sure has low confidence."""
    if not sure:
        row.flag(_unsure(note), unsure=True)  # type: ignore[attr-defined]
    elif note:
        row.flag(note)                 # type: ignore[attr-defined]


def _reward(level: LevelAnswer, money: Sequence[MoneyAnswer]) -> Dict[str, float]:
    """What the level paid: as answered, else what its "level_reward" entries add up to."""
    paid: Dict[str, float] = OrderedDict()
    for change in money:
        if change.level == level.index and change.why == "level_reward":
            paid[change.currency] = round(paid.get(change.currency, 0) + change.delta, 9)
    paid.update(level.reward)
    return paid


def _layout(board: BoardAnswer) -> BoardLayout:
    return BoardLayout(
        frame=board.at, rows=board.rows, cols=board.cols, colors=board.colors,
        blocker_counts={name: count for name, count in board.blockers.items() if count > 0},
        object_count=board.objects, empty_cells=board.empty, missing_cells=board.missing)


def other_games(level: LevelAnswer, answers: Answers) -> List[Span]:
    """The time in which another game was played before this level went on."""
    return [to_result(other) for other in levels_inside(level, answers)] + [
        pause for pause in answers.breaks if pause.what == PLAY]


class _Tries:
    """The attempts, found by the position of their answer in "levels"."""

    def __init__(self, answers: Answers, several: bool) -> None:
        self.attempts = attempts_of(answers, several)
        self.answer = {attempt.index: level
                       for attempt, level in zip(self.attempts, answers.levels)}
        self.stretches = {attempt.index: free_of(level, other_games(level, answers))
                          for attempt, level in zip(self.attempts, answers.levels)}
        self.by_position = {level.index: attempt
                            for attempt, level in zip(self.attempts, answers.levels)}
        self.uses: Dict[str, int] = Counter()   # booster -> how often it was used (add_uses)

    def of(self, position: Optional[int], at: FrameRef, by_time: bool) -> Optional[Attempt]:
        """The try an entry belongs to: as answered, or (`by_time`) the one played just then."""
        if position is not None:
            return self.by_position.get(position)
        return next((attempt for attempt in self.attempts if by_time and any(
            start <= at.session_ms <= end for start, end in self.stretches[attempt.index])), None)

    def of_use(self, use: UseAnswer) -> List[Attempt]:
        """The try a booster was used in; for one that lasts, every try it runs through."""
        first = self.of(use.level, use.at, by_time=True)
        begins, ends = use.at.session_ms, (use.until or use.at).session_ms
        return [attempt for attempt in self.attempts if attempt is first or any(
            min(end, ends) > max(start, begins) for start, end in self.stretches[attempt.index])]


def add_uses(tries: _Tries, answers: Answers) -> List[CoverageItem]:
    """Booster uses go to their attempt. A booster that was paid for in a level was used there."""
    items = []
    for use in answers.booster_uses:
        tries.uses[use.name] += 1
        attempts = tries.of_use(use)
        if not attempts:
            items.append(CoverageItem(
                kind="answer_incomplete", severity="warning", frame=use.at,
                detail='The use of "%s" at %s lies in no level and names none, so it is in no '
                       'level row.' % (use.name, timecode(use.at.ms))))
        for attempt in attempts:
            attempt.boosters_used.append(BoosterUse(use.name, use.at))
            if not use.sure:
                attempt.flag('the use of "%s" at %s is %s' % (use.name, timecode(use.at.ms),
                                                              NOT_SURE))
    for change in answers.money:
        attempt = tries.of(change.level, change.at, by_time=True)
        if change.why == "booster" and attempt is not None \
                and all(use.name != change.booster for use in attempt.boosters_used):
            attempt.boosters_used.append(BoosterUse(change.booster, change.at))
            tries.uses[change.booster] += 1
    return items


# --- Money ----------------------------------------------------------------------------------

def events_of(answers: Answers, tries: _Tries, session: _Session) -> List[CounterEvent]:
    """The money entries as economy events. Spending without a level belongs to the level that
    was being played; a gain does not, because a reward is often counted up one level later."""
    events = []
    for change in answers.money:
        attempt = tries.of(change.level, change.at,
                           by_time=change.why in FALLS and change.why != "reset")
        if change.why == "between_recordings":
            attempt = None
        event = CounterEvent(
            counter=change.currency, frame=change.at, delta=change.delta,
            before=change.before, after=change.after,
            screen=session.frame_at(change.at.session_ms).screen,
            level=attempt.level if attempt else None, game=attempt.game if attempt else "",
            attempt_index=attempt.index if attempt else None,
            label="booster:" + change.booster if change.why == "booster" else change.why,
            source=change.source)
        _judge(event, change.sure, change.note)
        events.append(event)
    return events


# --- Level rows and overviews -----------------------------------------------------------------

def _booster_cell(name: str, attempts: Sequence[Attempt], tries: _Tries, answers: Answers
                  ) -> Optional[bool]:
    if any(use.name == name for attempt in attempts for use in attempt.boosters_used):
        return True
    answered = answers.uses_answered and all(tries.answer[a.index].sure for a in attempts)
    return False if answered else None


def _blocker_cell(blocker: ThingAnswer, attempts: Sequence[Attempt], tries: _Tries
                  ) -> Optional[bool]:
    if any(attempt.blockers and blocker.name in attempt.blockers for attempt in attempts):
        return True
    counted = [tries.answer[attempt.index] for attempt in attempts if attempt.blockers is not None]
    if counted:
        return False if any(level.sure and level.board.sure  # type: ignore[union-attr]
                            for level in counted) else None
    # "First level" is an answer about this level too (with several games: of one of them).
    first = blocker.first_level is not None and blocker.first_level == attempts[0].level \
        and not attempts[0].game
    return True if first else None


def _blank_reasons(attempts: Sequence[Attempt], tries: _Tries, answers: Answers,
                   boosters: Dict[str, Optional[bool]], blockers: Dict[str, Optional[bool]]
                   ) -> List[str]:
    """Why cells of the level are blank, one sentence each."""
    levels = [tries.answer[attempt.index] for attempt in attempts]
    sure = all(level.sure for level in levels)
    unsure = "the answer for this level is " + NOT_SURE
    counted = [level.board for level in levels if level.board and level.board.blockers_counted]
    sentences = []
    for what, cells, reason in (
            ("Booster use", boosters, unsure if answers.uses_answered else
             'the answers have no "booster_uses"'),
            ("Blockers", blockers, "they were not counted on a board of this level" if not counted
             else unsure if not sure else "the board of this level is " + NOT_SURE)):
        unknown = [name for name, value in cells.items() if value is None]
        if unknown:
            sentences.append("%s not known (%s): %s." % (what, ", ".join(unknown), reason))
    return sentences


def _group_by_level(attempts: Sequence[Attempt]) -> List[List[Attempt]]:
    """Attempts grouped by level in order of first appearance; unknown levels each alone."""
    groups: "OrderedDict[object, List[Attempt]]" = OrderedDict()
    for attempt in attempts:
        key = (attempt.game, attempt.level) if attempt.level is not None \
            else ("none", attempt.index)
        groups.setdefault(key, []).append(attempt)
    return list(groups.values())


def _final_attempt(attempts: Sequence[Attempt]) -> Attempt:
    """The try whose numbers stand for the level: the last one won, else the last one."""
    wins = [attempt for attempt in attempts if attempt.result == "win"]
    return wins[-1] if wins else attempts[-1]


def _metric(source: str, final: Attempt, attempts: Sequence[Attempt]) -> object:
    """The value of one level metric column for a level (None = unknown or for the owner)."""
    if source.startswith("reward:"):
        return _whole(final.reward.get(source.split(":", 1)[1]))
    values = {
        "game": final.game or None, "label": final.label or None,
        "play_seconds": round(final.play_ms / 1000.0, 1), "attempts": len(attempts),
        "continues": sum(attempt.continues for attempt in attempts),
        "timer_start": final.timer_start, "timer_end": final.timer_end,
        "moves_start": final.moves_start, "moves_left": final.moves_left}
    # A level keeps its board: when it was counted on another try, that count stands.
    counted = next((attempt for attempt in [final] + list(attempts) if attempt.layout), None)
    if counted is not None and counted.layout is not None:
        layout = counted.layout
        values.update(
            board_size=layout.size(), color_count=layout.colors, object_count=layout.object_count,
            empty_cells=layout.empty_cells, missing_cells=layout.missing_cells,
            blocker_count=None if counted.blockers is None else sum(layout.blocker_counts.values()))
    return _whole(values.get(source))


def _whole(value: object) -> object:
    """Whole numbers as int (a timer of 90 s reads "90", not "90.0")."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _is_answer(source: str, value: object) -> bool:
    """Whether a value is worth its column. No continues at all is what the file says when it
    says nothing about them."""
    return value is not None and not (source == "continues" and value == 0)


def metric_columns(groups: Sequence[Sequence[Attempt]], answers: Answers) -> List[MetricColumn]:
    """The columns that hold a value for at least one level, and "Fun" for the owner."""
    wanted = [("Game", "game", False, None), ("Shown As", "label", False, None)] + list(METRICS) + [
        ("Reward (%s)" % currency.name, "reward:" + currency.name, True, None)
        for currency in answers.currencies]
    columns = [
        MetricColumn(header, source, numeric, highlight)
        for header, source, numeric, highlight in wanted
        if any(_is_answer(source, _metric(source, _final_attempt(group), group))
               for group in groups)]
    if groups:
        columns.append(MetricColumn("Fun (1-5)", "manual", True, number_format="0"))
    return columns


def _full_sentence(text: str) -> str:
    """The text with a full stop, when it has no end of its own."""
    return text if text.endswith((".", "!", "?")) else text + "."


def _level_notes(attempts: Sequence[Attempt], final: Attempt, doubts: Sequence[str]) -> str:
    """Pre-filled Notes: the attempts in order, then every doubt in one plain sentence."""
    results = ", ".join("%s at %s %s" % (attempt.result, attempt.start.video,
                                         timecode(attempt.start.ms)) for attempt in attempts)
    sentences = ["Attempts: %s." % results]
    if final.result != "win":
        sentences.append("Not completed in this recording.")
    sentences += doubts
    for attempt in attempts:
        for problem in attempt.problems:
            sentence = "Try %d: %s" % (attempt.try_number, _full_sentence(problem))
            if sentence not in sentences:
                sentences.append(sentence)
    if not final.clip:
        sentences.append("No clip was cut for this level.")
    return " ".join(sentences)


def level_rows(tries: _Tries, answers: Answers) -> Tuple[List[LevelRow], List[MetricColumn]]:
    groups = _group_by_level(tries.attempts)
    columns = metric_columns(groups, answers)
    rows = []
    for attempts in groups:
        final = _final_attempt(attempts)
        boosters = {booster.name: _booster_cell(booster.name, attempts, tries, answers)
                    for booster in answers.boosters}
        blockers = {blocker.name: _blocker_cell(blocker, attempts, tries)
                    for blocker in answers.blockers}
        metrics = {column.header: _metric(column.source, final, attempts) for column in columns}
        rows.append(LevelRow(
            level=final.level, final_attempt=final, difficulty=final.difficulty, metrics=metrics,
            boosters=boosters, blockers=blockers,
            notes=_level_notes(attempts, final,
                               _blank_reasons(attempts, tries, answers, boosters, blockers)),
            clip=final.clip))
    return rows, columns


def _first_level(thing: ThingAnswer, found: Optional[Attempt], seen_before: bool
                 ) -> Tuple[object, bool]:
    """(first level, "or earlier"): as answered, else the first level the answers show it in."""
    if thing.first_level is not None and thing.game:
        return level_text(thing.first_level, thing.game), thing.or_earlier
    if thing.first_level is not None or found is None:
        return thing.first_level, thing.or_earlier
    level = level_text(found.level, found.game) if found.game else found.level
    return level, thing.or_earlier or seen_before


def _sighting(name: str, booster: bool, attempt: Attempt) -> Tuple[Optional[FrameRef], str]:
    """The frame that shows a booster used, or a blocker on the counted board."""
    if booster:
        return next(use.frame for use in attempt.boosters_used if use.name == name), "First use"
    return attempt.layout.frame if attempt.layout else None, "First counted"


def _times_used(count: int) -> str:
    return "%s in this recording" % (
        "Not used" if not count else "Used once" if count == 1 else "Used %d times" % count)


def overview(things: Sequence[ThingAnswer], boosters: bool, tries: _Tries, worker: EvidenceMaker,
             uses_answered: bool = False) -> List[OverviewRow]:
    """One row per blocker or booster, with its picture cut from the place the agent named."""
    rows = []
    for number, thing in enumerate(things, 1):
        found = None
        unknown = False                # was a level before it not looked at?
        for attempt in tries.attempts:
            if thing.name in ([use.name for use in attempt.boosters_used] if boosters
                              else attempt.blockers or []):
                found = attempt
                break
            unknown = unknown or attempt.blockers is None
        # The first use of a booster says nothing about when the game first offered it.
        level, or_earlier = _first_level(thing, found, boosters or unknown)
        icon = ""
        if thing.icon is not None:
            icon = worker.cut_icon("%s_%02d_%s" % ("booster" if boosters else "blocker", number,
                                                   file_safe(thing.name)),
                                   thing.icon.at, thing.icon.box)
        seen, how = thing.first_seen, "First seen"
        if seen is None and found is not None:
            seen, how = _sighting(thing.name, boosters, found)
        sentences = [thing.design_purpose, thing.description]
        if seen is not None:
            sentences.append("%s at %s %s" % (how, seen.video, timecode(seen.ms)))
        if boosters and (uses_answered or tries.uses[thing.name]):
            sentences.append(_times_used(tries.uses[thing.name]))
        sentences.append(thing.note if thing.sure else "This row is " + _unsure(thing.note))
        rows.append(OverviewRow(
            name=thing.name, icon=icon, first_level=level,  # type: ignore[arg-type]
            or_earlier=or_earlier, kind=thing.kind,
            description=" ".join(_full_sentence(text) for text in sentences if text)))
    return rows


# --- What is open or not sure -----------------------------------------------------------------

def question_items(clock: Clock, answers: Answers, asked: Sequence[Asked]) -> List[CoverageItem]:
    """The questions of `gamedecon check`: the open ones, then those the agent settled."""
    def item(one: Asked) -> CoverageItem:
        kind = "question_settled" if one.settled_why else "question_open"
        why = " Settled: " + one.settled_why if one.settled_why else ""
        return CoverageItem(kind=kind, severity=one.severity,
                            detail="%s (%s)%s" % (one.text, one.id, why),
                            frame=clock.ref(one.video, one.start_ms / 1000.0) if one.video else None)
    listed = {one.id for one in asked}
    return [item(one) for one in asked if not one.settled_why] \
        + [item(one) for one in asked if one.settled_why] \
        + [CoverageItem(kind="question_settled", severity="info",
                        detail='Question "%s", no longer asked. Settled: %s' % (entry.id, entry.why))
           for entry in answers.settled if entry.id not in listed]


def doubt_items(answers: Answers, tries: _Tries) -> List[CoverageItem]:
    """Every answer that is not sure, and the notes that have no row of their own."""
    entries: List[Tuple[str, Optional[FrameRef], Optional[FrameRef], bool, str,
                        Optional[Attempt]]] = []
    for level in answers.levels:
        if not level.sure:
            entries.append((level.name(), level.start, level.end, False, level.note,
                            tries.by_position[level.index]))
        if level.board is not None and not level.board.sure:
            entries.append(("the board of " + level.name(), level.board.at, None, False,
                            level.board.note, tries.by_position[level.index]))
    entries += [("the %s at %s" % ("ad" if isinstance(span, AdAnswer) else span.what,
                                   timecode(span.start.ms)),
                 span.start, span.end, span.sure, span.note, None)
                for span in list(answers.ads) + list(answers.breaks)]
    for change in answers.money:
        if not change.sure:
            entries.append(("the change of %s at %s" % (change.currency, timecode(change.at.ms)),
                            change.at, None, False, change.note, None))
    entries += [('the use of "%s" at %s' % (use.name, timecode(use.at.ms)), use.at, use.until,
                 use.sure, use.note, tries.of(use.level, use.at, by_time=True))
                for use in answers.booster_uses]
    for currency in answers.currencies:
        entries.append(("the balance of " + currency.name,
                        currency.first.at if currency.first else None, None, currency.sure,
                        currency.note, None))
        entries += [("the %s balance of %s" % (which, currency.name), balance.at, None,
                     balance.sure, balance.note, None)
                    for which, balance in (("first", currency.first), ("last", currency.last))
                    if balance is not None]
    # The notes of boosters and blockers stand in their overview.
    entries += [('"%s" in the overview' % thing.name, thing.first_seen, None, False, thing.note,
                 None) for thing in list(answers.boosters) + list(answers.blockers)
                if not thing.sure]
    return [_doubt(*entry) for entry in entries if entry[4] or not entry[3]]


def _doubt(what: str, at: Optional[FrameRef], end: Optional[FrameRef], sure: bool, note: str,
           attempt: Optional[Attempt]) -> CoverageItem:
    if sure:
        kind, severity = "answer_note", "info"
        detail = "Note on %s: %s" % (what, _full_sentence(note))
    else:
        kind, severity = "answer_not_sure", "warning"
        detail = "The answer for %s is %s" % (what, _full_sentence(_unsure(note)))
    return CoverageItem(kind=kind, severity=severity, detail=detail, frame=at, end=end,
                        level=attempt.level if attempt else None,
                        attempt_index=attempt.index if attempt else None)


# --- Everything ---------------------------------------------------------------------------------

def board_pictures(worker: EvidenceMaker, attempts: Sequence[Attempt], answers: Answers) -> None:
    """A picture of every counted board, cut where the agent says the board is."""
    boards = [(attempt.layout, level.board) for attempt, level in zip(attempts, answers.levels)
              if attempt.layout is not None and level.board is not None]
    for box in OrderedDict.fromkeys(board.box for _, board in boards):
        mine = [layout for layout, board in boards if board.box == box]
        paths = worker.grab_frames([layout.frame for layout in mine], "boards", fmt="png",
                                   box=box, suffix="_board")
        for layout in mine:
            path = paths.get(layout.frame.video + "/" + layout.frame.file)
            layout.image = os.path.relpath(path, worker.out_dir) if path else ""


def difficulty_names(answers: Answers) -> List[str]:
    """The drop-down of the Difficulty column: the usual names, then those of this game. An
    Excel list cannot hold a comma or a quote; then there is no drop-down."""
    names = list(OrderedDict.fromkeys(
        list(DIFFICULTIES) + [level.difficulty for level in answers.levels if level.difficulty]))
    text = ",".join(names)
    return [] if '"' in text or text.count(",") != len(names) - 1 or len(text) > 250 else names


def analysis_id(ocr_path: str, answers_path: str) -> str:
    """A short fingerprint of what an analysis was made from (text, answers, GameDecon)."""
    digest = hashlib.sha1()
    digest.update(__version__.encode())
    with open(answers_path, "rb") as handle:
        digest.update(handle.read())
    with open(ocr_path, "rb") as handle:
        for line in handle:
            if line.startswith(b'{"done"') or line.startswith(b'{"scan"'):
                digest.update(line)
    digest.update(str(os.path.getsize(ocr_path)).encode())
    return digest.hexdigest()[:10]


def deliver(out_dir: str, answers_path: str, author: str = "", clips: str = "short",
            clip_seconds: int = DEFAULT_CLIP_SECONDS, say: Say = print) -> Analysis:
    """Write the workbook, CSV files, report, clips and evidence from an answers file."""
    ocr_path = os.path.join(out_dir, OCR_NAME)
    scan = load_scan(ocr_path)
    if not scan.frames:
        raise ValueError("%s holds no frames. Run `python3 -m gamedecon read` first." % ocr_path)
    answers = load_answers(answers_path, scan)
    say("Building the results from %s: %d levels, %d ads, %d money entries ..." % (
        answers_path, len(answers.levels), len(answers.ads), len(answers.money)))
    session = _Session(scan)
    several = len({level.game for level in answers.levels}) > 1
    worker = EvidenceMaker(out_dir, scan, say)
    questions = question_items(Clock(scan), answers, findings(scan, answers, out_dir))

    runs = screen_runs(answers, session, several)
    tries = _Tries(answers, several)
    worker.items += questions + doubt_items(answers, tries) + add_uses(tries, answers)
    timeline = Timeline(runs=runs, attempts=tries.attempts)
    readings = balances(answers)
    events = events_of(answers, tries, session)
    board_pictures(worker, tries.attempts, answers)
    blockers = overview(answers.blockers, False, tries, worker)
    boosters = overview(answers.boosters, True, tries, worker, answers.uses_answered)
    planned = worker.plan_clips(tries.attempts, clips, clip_seconds * 1000)
    levels, columns = level_rows(tries, answers)

    packages = check_packages(worker)
    author = author or answers.author
    if not author:
        worker.items.append(CoverageItem(
            kind="answer_note", severity="info",
            detail='No author is set; the workbook says "Created with GameDecon". Set "author" '
                   'in the answers or pass --author "Your Name".'))

    def cover() -> Coverage:
        return build_coverage(scan, timeline, events, worker.items)

    coverage = cover()
    # The agent decided which ads are one; one that went on after a look away is not new.
    ads = [ad for ad in answers.ads if not ad.resumed]
    summary = build_summary(
        analysis_id(ocr_path, answers_path), scan, timeline,
        currency_rows(answers, events, timeline), coverage,
        reset_cycles(scan.frames, timeline, readings, events, [ad.start_ms for ad in ads]),
        [ad.kind for ad in ads])
    analysis = Analysis(videos=scan.videos, frames=scan.frames, timeline=timeline,
                        readings=readings, events=events, levels=levels, blockers=blockers,
                        boosters=boosters, metric_columns=columns, coverage=coverage,
                        summary=summary, game=answers.game, author=author,
                        difficulties=difficulty_names(answers))
    finish_outputs(worker, analysis, planned, packages,
                   has_timer=any(level.timer_start is not None or level.timer_left is not None
                                 for level in answers.levels),
                   has_board=any(level.board for level in answers.levels), cover=cover)
    still_open = coverage.stats["questions_open"]
    if still_open:
        say("\nATTENTION: %d question%s of `gamedecon check` %s still open. The workbook was "
            "written, but it may hold wrong answers. Run `python3 -m gamedecon check --out %s`, "
            "look at the places it names, correct answers.json or settle the question there, and "
            "build again." % (still_open, "" if still_open == 1 else "s",
                              "is" if still_open == 1 else "are", out_dir))
    return analysis
