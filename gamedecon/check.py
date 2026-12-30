"""gamedecon check: what in answers.json is contradictory, unlikely or not looked at.

The agent decides, this command doubts. It compares the answers with each other
(check_sums.py), with the text that was read from every frame (check_levels.py, check_values.py,
check_edges.py and here), and with the pictures the agent really looked at. What cannot be true
in any game is "Wrong"; everything else is a question about one place, with the command that
shows it. A question costs a look at a picture, so each kind asks only where the recording gives
a reason.
Nothing here knows a game: where the level number, a balance or the texts of the game stand is
learned from the answers themselves (signs.py).
"""
import json
import os
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from .answers import AdAnswer, Answers, BreakAnswer, LevelAnswer, load_answers
from .check_edges import check_edges, level_hud
from .check_levels import check_levels
from .check_sums import check_sums
from .check_values import check_values, shortened_currencies
from .data import load_scan
from .findings import (LOOK, WRONG, Book, Finding, all_places_lines, checksum, finding_lines,
                       look_edges_command, quoted_out, seconds)
from .model import ScanData
from .signs import BRIDGE_MS, GameSigns, Mark, Part, Screen, is_ad_word, play_parts

LOOKED_NAME = "looked.jsonl"
BOARDS_NAME = "boards_checked.json"
CHECK_NAME = "check.json"

UNSEEN_MS = 10000            # a longer stretch without one whole picture is a blind spot
EDGE_PICTURE_MS = 1500       # a start or end needs a picture this close

GAME_IN_AD_MS = 1500         # the game between two parts of an ad: they are two ads
GAME_AT_EDGE_MS = 3000       # the game at an ad's edge, longer than a fade
AD_EDGE_MS = 3000            # the game gone for this long before the ad is said to start
COVERED_MS = 5000            # everything that always stands there is gone during a level ...
COVERED_PART = 0.05          # ... which in a long level must be this much of its play ...
COVERED_SHARE = 0.95         # ... but if it is gone for most of the level, it is no such sign
AD_BEYOND_MS = 2000          # an ad's own texts outside its answered time
AD_IN_BREAK_MS = 4000        # an ad's texts, and none of the game's, in a break
STRANGE_MS = 10000           # ... or nothing at all of the game's, known from anywhere else
AWAY_FROM_GAME = ("other_app", "shop", "loading")   # breaks that show nothing of the game
LAST_MOVE_MS = 4000          # less play than this after an ad: was there a move at all?
KNOWN_SHARE = 0.9            # known texts stand on this share of a level, or it has none


def check(out_dir: str, answers_path: str) -> int:
    """Print every contradiction and open question; 0 when there is none."""
    scan = load_scan(os.path.join(out_dir, "ocr.jsonl"))
    answers = load_answers(answers_path, scan)
    findings = find_all(scan, answers, out_dir)
    wrong, open_ones, settled, idle = settle(findings, answers)
    write_check(os.path.join(out_dir, CHECK_NAME), wrong, open_ones, settled, idle)
    print("\n".join(report(wrong, open_ones, settled, idle, out_dir, answers_path)))
    return 1 if wrong or open_ones else 0


@dataclass
class Asked:
    """A finding as the workbook lists it (deliver.py)."""
    id: str
    text: str
    severity: str                      # "problem", "warning" or "info"
    settled_why: str
    video: str
    start_ms: int


def findings(scan: ScanData, answers: Answers, out_dir: str) -> List[Asked]:
    """Everything check has to say about the answers as they are now, settled or not."""
    wrong, open_ones, settled, _ = settle(find_all(scan, answers, out_dir), answers)
    return [Asked(one.id, one.text, severity, why, one.video, one.start_ms)
            for one, severity, why in [(one, "problem", "") for one in wrong]
            + [(one, "warning", "") for one in open_ones]
            + [(one, "info", why) for one, why in settled]]


def find_all(scan: ScanData, answers: Answers, out_dir: str) -> List[Finding]:
    """Every finding, settled or not."""
    book = Book(out_dir, scan)
    screen = Screen(scan)
    check_sums(answers, scan, book, shortened_currencies(answers, screen))
    asked = check_edges(answers, screen, book)
    asked = check_levels(answers, screen, asked, book)
    check_values(answers, screen, book)
    check_ads(answers, screen, asked, book)
    check_looked(answers, scan, load_looked(out_dir), book)
    check_boards(answers, load_boards(out_dir), book)
    return book.finish()


# --- Ads --------------------------------------------------------------------------------------

def check_ads(answers: Answers, screen: Screen, missed: Sequence[Part], book: Book) -> None:
    """`missed` = stretches in breaks that are asked already, as levels."""
    signs = GameSigns(screen, answers)
    huds = {level.index: level_hud(level, answers, screen) for level in answers.levels}
    asked = _check_level_cover(answers, screen, huds, book)
    asked += _check_strange_play(answers, screen, signs, asked, book)
    for ad in answers.ads:
        _check_game_in_ad(ad, signs, book)
        _check_ad_start(ad, answers, screen, asked, book)
        _check_beyond_ad(ad, answers, signs, screen, book)
    for level in answers.levels:
        _check_last_move(level, answers, book)
    _check_breaks(answers, screen, signs, missed, book)


def _check_level_cover(answers: Answers, screen: Screen, huds: Dict[int, Set[Mark]],
                       book: Book) -> List[Part]:
    """Something covered the whole level for a while and is not answered. One sight of what
    always stands there ends such a stretch: pieces flying over the texts hide them only for
    moments."""
    asked = []
    for level in answers.levels:
        hud = huds[level.index]
        if not hud:
            continue
        parts = play_parts(level, answers)
        play = sum(end - start for start, end in parts)
        for part in parts:
            for start, end in screen.runs(screen.between(*part),
                                          lambda index: not screen.marks[index] & hud, 0):
                ad = next((ad for ad in answers.ads if abs(ad.start_ms - end) <= 500
                           and _is_bare(screen, start + 500, end)), None)
                at_edge = start - level.start_ms <= 500 or level.end_ms - end <= 500
                least = AD_EDGE_MS if ad or at_edge else max(COVERED_MS, COVERED_PART * play)
                if end - start < least or end - start > COVERED_SHARE * play:
                    continue
                asked.append((start, end))
                gone = "Everything that stands on screen during %s is gone for %s s" % (
                    level.name(), seconds(end - start))
                if ad:
                    book.add(LOOK, "ad-start", "%s before the ad at %s s. Did the ad start "
                             "earlier?" % (gone, seconds(ad.start.ms)), start, end)
                else:
                    book.add(LOOK, "level-covered", gone + (
                        " at its start. Was the board not visible yet?"
                        if start - level.start_ms <= 500 else
                        ". Is this an ad or a menu, or had the level ended before?"), start, end)
    return asked


def _check_strange_play(answers: Answers, screen: Screen, signs: GameSigns,
                        asked: Sequence[Part], book: Book) -> List[Part]:
    """The same for a level on which nothing stands all the time: a long stretch without any
    text known from the game, in a level that shows such texts otherwise."""
    found = []
    for level in answers.levels:
        parts = play_parts(level, answers)
        frames = screen.within(parts)
        known = sum(not signs.is_strange(index) for index in frames)
        for part in parts:
            for start, end in screen.runs(screen.between(*part),
                                          signs.is_strange, 0):
                inside = len(screen.between(start, end))
                if end - start < STRANGE_MS or known < KNOWN_SHARE * (len(frames) - inside) \
                        or any(begin < end and start < stop for begin, stop in asked):
                    continue
                found.append((start, end))
                book.add(LOOK, "level-covered", "Nothing on screen is known from the game for %s "
                         "s of %s. Is this an ad or a menu, or had the level ended before?" % (
                             seconds(end - start), level.name()), start, end)
    return found


def _is_bare(screen: Screen, start: int, end: int) -> bool:
    """True when a stretch shows no words but those of ads: a menu of the game would."""
    return not any(screen.marks[index] and not any(
        is_ad_word(text) for text in screen.frames[index].texts)
        for index in screen.between(start, end))


def _check_game_in_ad(ad: AdAnswer, signs: GameSigns, book: Book) -> None:
    """The game is visible inside an ad: it ended earlier, or it is two ads."""
    for start, end in signs.in_ad(ad):
        at_start = start - ad.start_ms <= 500
        at_end = ad.end_ms - end <= 500
        if end - start < (GAME_AT_EDGE_MS if at_start or at_end else GAME_IN_AD_MS):
            continue
        if at_start and at_end:
            question = "Is this an ad at all?"
        elif at_end:
            question = "Did the ad end at %s s?" % seconds(book.place(start)[1])
        elif at_start:
            question = "Did the ad start only at %s s?" % seconds(book.place(end)[1])
        else:
            question = "If the game or a menu shows here, these are two ads."
        book.add(LOOK, "ad-shows-game", "Texts that otherwise stand on screen outside ads "
                 "are there for %s s during the ad %s-%s s. %s" % (
                     seconds(end - start), seconds(ad.start.ms), seconds(ad.end.ms), question),
                 start, end)


def _check_ad_start(ad: AdAnswer, answers: Answers, screen: Screen, asked: Sequence[Part],
                    book: Book) -> None:
    """The game was gone some time before the ad: a stretch without any text belongs to it."""
    first = max([0] + [other.end_ms for other in answers.ads if other.end_ms <= ad.start_ms])
    start = ad.start_ms
    for index in reversed(screen.between(first, ad.start_ms)):
        if not _is_bare(screen, screen.times[index], screen.times[index] + 1):
            break
        start = screen.times[index]
    if ad.start_ms - start >= AD_EDGE_MS and not any(
            begin < ad.start_ms and start < end for begin, end in asked):
        book.add(LOOK, "ad-start", "Nothing of the game is on screen for %s s before the ad at %s "
                 "s. Did the ad start earlier?" % (seconds(ad.start_ms - start),
                                                   seconds(ad.start.ms)), start, ad.start_ms)


def _check_beyond_ad(ad: AdAnswer, answers: Answers, signs: GameSigns, screen: Screen,
                     book: Book) -> None:
    """The ad's own texts stand on screen before its answered start or after its end."""
    others = [other for other in answers.ads if other is not ad]
    before = max([0] + [other.end_ms for other in others if other.end_ms <= ad.start_ms])
    after = min([screen.times[-1] + 1] + [other.start_ms for other in others
                                          if other.start_ms >= ad.end_ms])
    early = signs.beyond(ad, False, before)
    joined = before and ad.start_ms - early < before + BRIDGE_MS   # asked as "ads-joined"
    if early >= AD_BEYOND_MS and not joined:
        book.add(LOOK, "ad-start", "Texts of the ad at %s s are on screen %s s before it. Did it "
                 "start earlier?" % (seconds(ad.start.ms), seconds(early)), ad.start_ms - early,
                 ad.start_ms)
    late = signs.beyond(ad, True, after)
    goes_on = any(other.resumed for other in others if other.start_ms == after)
    if goes_on:
        return
    if after < screen.times[-1] and ad.end_ms + late > after - BRIDGE_MS and late:
        book.add(LOOK, "ads-joined", "Texts of the ad that ended at %s s are on screen until the "
                 "next ad. When nothing of the game shows between them, they are one ad." %
                 seconds(ad.end.ms), ad.end_ms, after)
    elif late >= AD_BEYOND_MS:
        book.add(LOOK, "ad-end", "Texts of the ad that ended at %s s are on screen for %s s more. "
                 "Did it end later?" % (seconds(ad.end.ms), seconds(late)), ad.end_ms,
                 ad.end_ms + late)


def _check_last_move(level: LevelAnswer, answers: Answers, book: Book) -> None:
    """A level that ends right after an ad most likely ended before it."""
    inside = [ad for ad in answers.ads if ad.start_ms > level.start_ms
              and ad.start_ms < level.end_ms and ad.end_ms <= level.end_ms + 1000]
    if not inside:
        return
    after = max(ad.end_ms for ad in inside)
    if sum(end - max(start, after) for start, end in play_parts(level, answers)
           if end > after) >= LAST_MOVE_MS:
        return
    ad = min((one for one in inside if _is_last_block(one, inside, level, answers)),
             key=lambda one: one.start_ms)
    book.add(LOOK, "end-after-ad", "%s ends at %s s, right after an ad (%s-%s s). Was the last "
             "piece placed before the ad? Then the level ended at the latest at %s s." % (
                 level.name(), seconds(level.end.ms), seconds(ad.start.ms), seconds(ad.end.ms),
                 seconds(ad.start.ms)), max(level.start_ms, ad.start_ms - 6000), ad.start_ms,
             says=(level.end.ms / 1000.0,))


def _is_last_block(ad: AdAnswer, ads: Sequence[AdAnswer], level: LevelAnswer,
                   answers: Answers) -> bool:
    """True for an ad after which nothing was played but moments between further ads."""
    return sum(end - max(start, ad.end_ms) for start, end in play_parts(level, answers)
               if end > ad.end_ms) < LAST_MOVE_MS * len(ads)


def _check_breaks(answers: Answers, screen: Screen, signs: GameSigns, missed: Sequence[Part],
                  book: Book) -> None:
    """An ad that is answered as a menu or popup: its buttons without anything of the game, or
    a long stretch on which nothing is known from the rest of the game."""
    def looks_like_ad(index: int) -> bool:
        return not signs.signs_on(index) and any(map(is_ad_word, screen.frames[index].texts))

    # The phone, before the game was opened: no ad can run yet.
    opened = next((at for index, at in enumerate(screen.times) if signs.signs_on(index)),
                  screen.times[-1])
    pauses = [pause for pause in answers.breaks if pause.end_ms > opened]
    for pause in pauses:
        if pause.what in AWAY_FROM_GAME:
            continue
        frames = screen.between(pause.start_ms, pause.end_ms)
        ads = [part for part in screen.runs(frames, looks_like_ad)
               if part[1] - part[0] >= AD_IN_BREAK_MS]
        for start, end in ads:
            book.add(LOOK, "ad-in-break", 'Texts of an ad or a store page are on screen for %s s '
                     'in the break "%s", and none of the game. Is this an ad (or another app)?' % (
                         seconds(end - start), pause.what), start, end,
                     together="Texts of ads or store pages are on screen in breaks that are "
                              "neither other_app nor shop, and none of the game. Are these ads "
                              "(or another app)?")
        for start, end in screen.runs(frames, signs.is_strange):
            # The first screens of a recording are shown once in every game.
            if end - start < STRANGE_MS or book.place(start)[1] < 1000 \
                    or any(begin < end and start < stop for begin, stop in ads + list(missed)):
                continue
            book.add(LOOK, "strange-break", 'For %s s of the break "%s" nothing on screen is known '
                     "from the rest of the game. Is this an ad (or another app)?" % (
                         seconds(end - start), pause.what), start, end,
                     together="Nothing on screen is known from the rest of the game in these "
                              "breaks. Are these ads (or another app)?")
    _check_stores([pause for pause in pauses if pause.what in AWAY_FROM_GAME], len(answers.ads),
                  screen, signs, looks_like_ad, book)


def _check_stores(pauses: Sequence[BreakAnswer], ads: int, screen: Screen, signs: GameSigns,
                  looks_like_ad: Callable[[int], bool], book: Book) -> None:
    """A store page that an ad opened belongs to the ad, one that the player opened does not. The
    text cannot tell which it was, so all of them are asked once. When the recording has fewer
    ads than visits to other apps, those that show nothing of the game for a moment count too."""
    unknown = {pause.index: [part for part in screen.runs(
        screen.between(pause.start_ms, pause.end_ms), signs.is_strange)
        if part[1] - part[0] >= AD_IN_BREAK_MS] for pause in pauses}
    visits = [pause.index for pause in pauses if pause.what == "other_app" and unknown[pause.index]]
    few_ads = len(visits) > ads
    places = []
    for pause in pauses:
        stores = screen.runs(screen.between(pause.start_ms, pause.end_ms), looks_like_ad)
        found = [part for part in stores if part[1] - part[0] >= AD_IN_BREAK_MS] + [
            part for part in unknown[pause.index] if few_ads and pause.index in visits
            or part[1] - part[0] >= STRANGE_MS]
        if found:
            places.append((pause, min(start for start, _ in found), max(
                end for _, end in found)))
    if places:
        book.add(LOOK, "ad-as-other-app", "%s show%s a store page or nothing of the game. Did the "
                 "player open %s, or an ad? What an ad opened belongs to the ad." % (
                     "%d breaks that are answered as other_app, shop or loading" % len(places)
                     if len(places) > 1 else 'The break "%s" at %s s' % (
                         places[0][0].what, seconds(places[0][0].start.ms)),
                     "" if len(places) > 1 else "s", "them" if len(places) > 1 else "it"),
                 places[0][1], places[-1][2],
                 says=("%d breaks" % len(places), checksum(
                     ["%d" % start for _, start, _ in places])),
                 parts=[(start, end) for _, start, end in places], is_joint=True)


# --- What was looked at -----------------------------------------------------------------------

def load_looked(out_dir: str) -> Optional[Dict[str, List[Tuple[int, bool]]]]:
    """Per recording the moments that were looked at, and whether as a whole frame. None when
    nothing was looked at with `gamedecon look`."""
    path = os.path.join(out_dir, LOOKED_NAME)
    if not os.path.exists(path):
        return None
    looked: Dict[str, List[Tuple[int, bool]]] = defaultdict(list)
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            try:
                call = json.loads(line)
                looked[call["video"]] += [(int(ms), not call.get("box")) for ms in call["at_ms"]]
            except (ValueError, KeyError, TypeError):
                continue             # a line cut off by a stopped command
    return looked


def check_looked(answers: Answers, scan: ScanData,
                 looked: Optional[Dict[str, List[Tuple[int, bool]]]], book: Book) -> None:
    out = quoted_out(book.out_dir)
    if looked is None:
        book.add(LOOK, "nothing-looked-at", "No picture was looked at with gamedecon look, so it "
                 "is not known which parts of the recording were seen.", 0,
                 command="gamedecon look --out %s --unseen" % out)
        return
    for video in scan.videos:
        whole = sorted(ms for ms, is_whole in looked.get(video.name, []) if is_whole)
        points = [video.start_ms] + [ms for ms in whole
                                     if video.start_ms <= ms <= video.end_ms] + [video.end_ms]
        for before, after in zip(points, points[1:]):
            if after - before > UNSEEN_MS:
                book.add(LOOK, "not-looked", "No whole picture was looked at for %s s."
                         % seconds(after - before), video.offset_ms + before,
                         video.offset_ms + after,
                         together="No whole picture was looked at here.",
                         command="gamedecon look --out %s --video %s --unseen" % (
                             out, video.name))
    # A cut-out does not show the screen, so it does not count as having seen an edge.
    for kind, spans in (("level", answers.levels), ("ad", answers.ads)):
        for span in spans:
            for edge, at in (("start", span.start), ("end", span.end)):
                if not any(is_whole and abs(ms - at.ms) <= EDGE_PICTURE_MS
                           for ms, is_whole in looked.get(at.video, [])):
                    book.add(LOOK, "edge-not-looked", "The %s of %s has no picture within 1.5 s."
                             % (edge, span.name() if isinstance(span, LevelAnswer) else
                                "this ad"), at.session_ms, about="%s %s" % (kind, edge),
                             moments=(at.session_ms,), command=look_edges_command(book.out_dir),
                             together="Starts and ends of levels and ads without a whole picture "
                                      "within 1.5 s.")


# --- Boards -----------------------------------------------------------------------------------

def load_boards(out_dir: str) -> Dict[str, Dict[str, object]]:
    try:
        with open(os.path.join(out_dir, BOARDS_NAME), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def check_boards(answers: Answers, drawn: Dict[str, Dict[str, object]], book: Book) -> None:
    """Every counted board must have been drawn over its picture as it is answered now."""
    command = "gamedecon boards --out %s" % quoted_out(book.out_dir)
    never = []
    for level in answers.levels:
        board = level.board
        if board is None:
            continue
        name = "the board of %s" % level.name()
        if board.cols is None or board.rows is None:
            continue                 # pieces without a grid: nothing can be drawn
        if board.box is None:
            book.add(LOOK, "board-without-box", '%s has no "box", so its grid cannot be drawn '
                     "over the picture to check the count." % (name[0].upper() + name[1:]),
                     board.at.session_ms, moments=(board.at.session_ms,),
                     together='Boards without a "box": their grids cannot be drawn to check the '
                              "count.")
            continue
        seen = drawn.get("%s@%d" % (board.at.video, board.at.ms))
        if seen is None:
            never.append(board)
        elif not _is_same_grid(seen, board.cols, board.rows, board.box):
            book.add(LOOK, "board-changed", "%s is answered as %d x %d now, but another grid was "
                     "drawn (%s x %s)." % (name[0].upper() + name[1:], board.cols, board.rows,
                                           seen.get("cols"), seen.get("rows")),
                     board.at.session_ms, says=(board.cols, board.rows), command=command,
                     together="Grids that were changed after they were drawn.")
    if never:
        book.add(LOOK, "board-not-drawn", "%s never drawn over %s." % (
            "%d counted grids were" % len(never) if len(never) > 1 else "A counted grid was",
            "their pictures: at %s" % ", ".join("%s %s s" % (board.at.video, seconds(board.at.ms))
                                                for board in never)
            if len(never) > 1 else "its picture"), never[0].at.session_ms,
                 says=("%d boards" % len(never), checksum(["%s@%d %sx%s" % (
                     board.at.video, board.at.ms, board.cols, board.rows) for board in never])),
                 command=command, is_joint=True)


def _is_same_grid(seen: Dict[str, object], cols: int, rows: int, box: Sequence[float]) -> bool:
    drawn = seen.get("box")
    return seen.get("cols") == cols and seen.get("rows") == rows and isinstance(drawn, list) \
        and len(drawn) == 4 and all(abs(a - b) < 0.0005 for a, b in zip(drawn, box))


# --- The result -------------------------------------------------------------------------------

Settlement = Tuple[List[Finding], List[Finding], List[Tuple[Finding, str]], List[str]]


def settle(findings: Sequence[Finding], answers: Answers) -> Settlement:
    """(wrong, open questions, settled questions with their reasons, idle settled ids)."""
    reasons = {settled.id: settled.why for settled in answers.settled}
    wrong = [one for one in findings if one.group == WRONG]
    settled = [(one, reasons[one.id]) for one in findings
               if one.group == LOOK and one.id in reasons]
    used = set(one.id for one, _ in settled)
    return (wrong, [one for one in findings if one.group == LOOK and one.id not in used], settled,
            [name for name in reasons if name not in used])


def write_check(path: str, wrong: Sequence[Finding], open_ones: Sequence[Finding],
                settled: Sequence[Tuple[Finding, str]], idle: Sequence[str]) -> None:
    def item(one: Finding) -> Dict[str, object]:
        return {"id": one.id, "kind": one.kind, "video": one.video,
                "start_s": one.start_ms / 1000.0, "end_s": one.end_ms / 1000.0,
                "text": one.text, "command": one.command}

    data = {"wrong": [item(one) for one in wrong], "look": [item(one) for one in open_ones],
            "settled": [dict(item(one), why=why) for one, why in settled],
            "settled_without_question": list(idle)}
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
    os.replace(temporary, path)


def report(wrong: Sequence[Finding], open_ones: Sequence[Finding],
           settled: Sequence[Tuple[Finding, str]], idle: Sequence[str], out_dir: str,
           answers_path: str) -> List[str]:
    lines = []
    if wrong:
        lines += ["Wrong (%d): this cannot be true. Correct it in %s." % (len(wrong),
                                                                          answers_path)]
        lines += finding_lines(wrong, out_dir) + [""]
    if open_ones:
        lines += ["Look again (%d): look at each place. If the answer was wrong, correct it; if "
                  'it is right, add {"id": "...", "why": "what the picture shows"} to "settled".'
                  % len(open_ones)]
        lines += finding_lines(open_ones, out_dir)
        everywhere = all_places_lines(open_ones, out_dir)
        lines += ["  All these places on shared sheets:"] + everywhere if everywhere else []
        lines.append("")
    wrong_ids = set(one.id for one in wrong)
    lines += ['Note: "settled" has %s, but that is wrong and must be corrected, not settled.' % name
              for name in idle if name in wrong_ids]
    old = [name for name in idle if name not in wrong_ids]
    if old:
        lines.append('Note: "settled" has %s, which %s not asked (any more) and can be removed.' % (
            ", ".join(old), "is" if len(old) == 1 else "are"))
    if settled:
        lines.append("Settled: %d question%s." % (len(settled), "" if len(settled) == 1 else "s"))
    if not wrong and not open_ones:
        lines.append("Nothing is contradictory and no question is open.")
    return lines
