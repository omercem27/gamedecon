"""`gamedecon look --edges`: the frames around every answered start, end and result.

Whether an edge is right is seen in a few frames: the marked one must be the first that shows what
docs/ANSWERS.md describes, and the one before it must not. Edges that lie close together (an ad
ends, a level begins) share a strip. The strip of a level's end reaches further back: a drafted end
is mostly the result screen, and the last move came seconds before it. The edges of breaks are
shown when they are asked for, and in a recording without levels, where they are all there is.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

from .answers import Answers, Clock
from .model import FrameRef
from .stretch import Stretch, seconds

Color = Tuple[int, int, int]
START_COLOR = (90, 225, 110)
END_COLOR = (255, 110, 80)
RESULT_COLOR = (255, 215, 60)
LEGEND = ("Coloured border: the answered start (green), end (red) or result (yellow). It is right when "
          "that frame is the first to show what docs/ANSWERS.md describes and the one before it is not.")

AROUND_MS = (-1000, -500, -250, 0, 250, 1000)   # the frames shown around an edge
AROUND_END_MS = (-4000, -2500, -1500) + AROUND_MS   # ... around the end of a level
TOGETHER_MS = 2000            # edges this near to each other share a strip
LONGEST_STRIP = 12            # pictures; a chain of edges is cut here
EDGE_SEEN_MS = 1500           # `gamedecon check` wants a picture this near to every edge


@dataclass
class Strip:
    """Pictures that belong together, in order: a title, and frames marked with a border."""
    times: List[int]
    title: List[Tuple[str, Color]] = field(default_factory=list)
    marks: Dict[int, List[Color]] = field(default_factory=dict)


@dataclass
class Edge:
    at: FrameRef
    what: str
    color: Color
    around: Sequence[int] = AROUND_MS


def chosen_edges(answers: Answers, which: str) -> List[Edge]:
    """The edges that --edges shows: with "breaks" theirs, else those of levels and ads; without
    any level all of them."""
    if which == "breaks":
        return break_edges(answers)
    edges = edges_of(answers) + ([] if answers.levels else break_edges(answers))
    return sorted(edges, key=lambda edge: edge.at.session_ms)


def break_edges(answers: Answers) -> List[Edge]:
    """Every start and end of a break that is not the edge of a level or an ad as well."""
    known = {edge.at.session_ms for edge in edges_of(answers)}
    edges = []
    for pause in answers.breaks:
        name = "%s (%s)" % (pause.what, pause.game) if pause.game else pause.what
        edges += [Edge(pause.start, name + " start", START_COLOR),
                  Edge(pause.end, name + " end", END_COLOR)]
    return sorted((edge for edge in edges if edge.at.session_ms not in known),
                  key=lambda edge: edge.at.session_ms)


def edges_of(answers: Answers) -> List[Edge]:
    """Every start and end of the levels and ads, and every result, in order of time."""
    edges = []
    for level in answers.levels:
        name = "level %s" % (level.level if level.level is not None else level.label)
        edges += [Edge(level.start, name + " start", START_COLOR),
                  Edge(level.end, name + " end", END_COLOR, AROUND_END_MS)]
        if level.result_at is not None:
            edges.append(Edge(level.result_at, name + " result", RESULT_COLOR))
    for ad in answers.ads:
        edges += [Edge(ad.start, "ad start", START_COLOR), Edge(ad.end, "ad end", END_COLOR)]
    return sorted(edges, key=lambda edge: edge.at.session_ms)


def inside(edges: Sequence[Edge], parts: Sequence[Stretch]) -> List[Edge]:
    return [edge for edge in edges if any(
        part.video == edge.at.video and part.start_ms <= edge.at.ms <= part.end_ms
        for part in parts)]


def unseen_edges(edges: Sequence[Edge], seen: Dict[str, List[int]]) -> List[Edge]:
    """The edges without a whole picture close by."""
    return [edge for edge in edges if not any(
        abs(ms - edge.at.ms) <= EDGE_SEEN_MS for ms in seen.get(edge.at.video, []))]


def _frames_around(edge: Edge, clock: Clock) -> List[int]:
    length = clock.videos[edge.at.video].duration_ms
    return [clock.ref(edge.at.video, min(max(edge.at.ms + step, 0), length) / 1000.0).ms
            for step in edge.around]


def edge_strips(edges: Sequence[Edge], clock: Clock) -> Dict[str, List[Strip]]:
    """The strips to show, by recording."""
    strips: Dict[str, List[Strip]] = {}
    before = None
    for edge in edges:
        around = _frames_around(edge, clock)
        mine = strips.setdefault(edge.at.video, [])
        near = (before is not None and before.at.video == edge.at.video
                and edge.at.ms - before.at.ms <= TOGETHER_MS
                and len(set(mine[-1].times + around)) <= LONGEST_STRIP)
        if not near:
            mine.append(Strip([]))
        strip = mine[-1]
        strip.times = sorted(set(strip.times + around))
        strip.title.append(("%s %s" % (edge.what, seconds(edge.at.ms)), edge.color))
        strip.marks.setdefault(edge.at.ms, []).append(edge.color)
        before = edge
    return strips
