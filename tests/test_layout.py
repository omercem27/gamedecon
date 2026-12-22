"""Board layout: grid, colours, blockers, progress (brief item 4). Needs numpy and Pillow."""
import inspect
import os
import shutil
import tempfile
import unittest
from unittest import mock

try:
    import numpy  # noqa: F401
    import PIL  # noqa: F401
    HAVE_IMAGING = True
except ImportError:
    HAVE_IMAGING = False

from gamedecon.model import FrameRef
from gamedecon.rules import BoardRule
from helpers import make_rules

if HAVE_IMAGING:
    from PIL import ImageDraw
    import board_factory as factory
    from gamedecon.layout import analyse_board, cleared_cells, same_layout, write_schematic

# Measured on 200 boards with this fixed seed (5x5 to 8x9, 3-5 colours, empties and blockers,
# JPEG quality 50-80, light blur): 200 of 200 exact. The floor leaves room for a different
# Pillow or numpy version without hiding a real regression.
ACCURACY_FLOOR = 0.97
RANDOM_BOARDS = 200


@unittest.skipUnless(HAVE_IMAGING, "numpy and Pillow are not installed")
class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-layout-")

    def tearDown(self):
        shutil.rmtree(self.folder)

    def analyse(self, cells, name="board.png", start=None, **degrade):
        path = os.path.join(self.folder, name)
        factory.board_image(cells, **degrade).save(path)
        return analyse_board(path, BoardRule(box=(0, 0, 1, 1)), factory.icons(),
                             FrameRef("v1", 0, 0, "v1_00000000.jpg"), start=start)

    def test_a_clean_board_is_read_exactly(self):
        cells = factory.random_cells(7, 6, seed=1, colours=4, empty=3, ice=2, chain=1)
        layout = self.analyse(cells)
        colours, blockers, empty = factory.counts(cells)
        self.assertEqual((layout.rows, layout.cols), (7, 6))
        self.assertEqual(layout.cells, cells)
        self.assertEqual(layout.color_counts, colours)
        self.assertEqual(layout.blocker_counts, blockers)
        self.assertEqual(layout.empty_cells, empty)
        self.assertEqual(layout.confidence, "high")

    def test_cleared_cells_are_measured_on_the_start_grid(self):
        cells = factory.random_cells(6, 6, seed=2, empty=2)
        start = self.analyse(cells, "start.png")
        cleared = [row[:] for row in cells]
        for row in range(1, 5):
            for col in range(0, 6):
                if cleared[row][col] in factory.COLOURS:
                    cleared[row][col] = "empty"
        expected = sum(1 for row, line in enumerate(cells) for col, label in enumerate(line)
                       if label != cleared[row][col])
        end = self.analyse(cleared, "end.png", start=start)
        self.assertEqual(cleared_cells(start, end), expected)
        self.assertFalse(same_layout(start, end))

    def test_a_picture_without_a_board_is_flagged(self):
        layout = self.analyse([["empty"] * 4 for _ in range(4)])
        self.assertEqual(layout.confidence, "low")
        self.assertTrue(layout.problems)

    def test_the_schematic_is_written(self):
        layout = self.analyse(factory.random_cells(5, 5, seed=3, ice=1))
        path = write_schematic(layout, os.path.join(self.folder, "schematic.png"), factory.icons())
        self.assertTrue(os.path.getsize(path) > 0)

    def test_accuracy_on_degraded_boards(self):
        import random
        generator = random.Random(20261213)
        exact = 0
        for number in range(RANDOM_BOARDS):
            rows, cols = generator.randint(5, 9), generator.randint(5, 8)
            cells = factory.random_cells(rows, cols, seed=number, colours=generator.randint(3, 5),
                                         empty=generator.randint(0, 4), ice=generator.randint(0, 2),
                                         chain=generator.randint(0, 2))
            layout = self.analyse(cells, jpeg_quality=generator.randint(50, 80),
                                  blur=generator.choice((0.0, 0.5)))
            if layout.cells == cells:
                exact += 1
            else:
                self.assertNotEqual(layout.confidence, "high",
                                    "board %d was read wrongly without a flag" % number)
        self.assertGreaterEqual(exact / float(RANDOM_BOARDS), ACCURACY_FLOOR)


R, Y, G, B = "red", "yellow", "green", "blue"
# 5 columns x 7 rows of blocks that touch each other, as sliding-block games draw them.
FRAMED_CELLS = [[R, Y, R, G, G], [Y, R, G, R, Y], [G, G, Y, Y, R], [B, Y, B, R, G],
                [R, B, R, B, Y], [Y, R, G, Y, B], [B, G, Y, R, R]]


@unittest.skipUnless(HAVE_IMAGING, "numpy and Pillow are not installed")
class FramedBoardTest(unittest.TestCase):
    """Boards inside a thick frame, with coloured gates in the frame."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def analyse(self, image, rule=None, start=None, icons=None):
        path = os.path.join(self.folder, "board.png")
        image.save(path)
        return analyse_board(path, rule or BoardRule(box=(0, 0, 1, 1)), icons or {},
                             FrameRef("v1", 0, 0, "v1_00000000.jpg"), start=start)

    def framed_rule(self, **changes):
        """One rules file for every board size, as a rules author writes it."""
        board = {"box": [0.0, 0.0, 1.0, 1.0], "frame_color": "#6e5aaa", "frame_cells": 0.6,
                 "empty_color": "#222646"}
        board.update(changes)
        return make_rules(board=board).board

    def test_a_frame_as_thick_as_a_cell_is_not_read_as_cells(self):
        gates = ((-1, 1, R), (-1, 2, R), (3, 5, Y))
        image = factory.framed_image(FRAMED_CELLS, 40, 40, (320, 400), gates, edge=2)
        layout = self.analyse(image)
        if (layout.cols, layout.rows) != (5, 7):
            self.assertEqual(layout.confidence, "low", "%dx%d" % (layout.cols, layout.rows))
            self.assertIn("may be a frame", " ".join(layout.problems))

    def test_a_board_whose_outer_row_is_one_colour_keeps_it(self):
        cells = factory.random_cells(6, 6, seed=5, empty=0)
        cells[0] = ["purple"] * 6
        for row in cells:
            row[0] = "purple"
        layout = self.analyse(factory.board_image(cells))
        self.assertEqual((layout.cells, layout.confidence, layout.problems), (cells, "high", []))

    def test_a_ring_of_cells_is_no_frame_when_the_rules_settle_it(self):
        cells = factory.random_cells(7, 7, seed=5, colours=4, empty=0)
        for row in cells:
            row[0] = row[-1] = "purple"
        cells[0] = cells[-1] = ["purple"] * 7
        picture = factory.board_image(cells)
        colours = {name: "#%02x%02x%02x" % rgb for name, rgb in factory.COLOURS.items()}
        for options in ({"rows": 7, "cols": 7}, {"colors": colours}):
            layout = self.analyse(picture, BoardRule(box=(0, 0, 1, 1), **options))
            self.assertEqual((layout.cells, layout.confidence, layout.problems),
                             (cells, "high", []))
        others = {name: value for name, value in colours.items() if name != "purple"}
        for options in ({}, {"rows": 7}, {"colors": others}):
            self.assertEqual(self.analyse(picture, BoardRule(box=(0, 0, 1, 1), **options)).confidence,
                             "low")
        said = " ".join(self.analyse(picture).problems)
        self.assertIn("may be a frame", said)
        self.assertIn("give the board's rows and cols, or its colors", said)

    def test_the_author_is_not_told_to_enlarge_the_box_for_a_frame(self):
        # The box fits the widest board; on this narrower one the frame shows at both sides.
        cells = factory.random_cells(6, 5, seed=5, empty=0)
        image = factory.board_image(cells)
        image.paste(factory.FRAME, (0, 0, 20, image.height))
        image.paste(factory.FRAME, (image.width - 20, 0, image.width, image.height))
        layout = self.analyse(image)
        said = " ".join(layout.problems)
        self.assertEqual(layout.confidence, "low")
        self.assertIn("runs on in one colour", said)
        self.assertNotIn("make the board box in the rules larger", said)

    def test_a_cut_off_row_of_cells_still_asks_for_a_larger_box(self):
        cells = factory.random_cells(6, 5, seed=5, empty=0)
        cells[0] = ["red"] * 5
        image = factory.board_image(cells)
        cut = factory.MARGIN + factory.PITCH - 20
        layout = self.analyse(image.crop((0, cut, image.width, image.height)))
        said = " ".join(layout.problems)
        self.assertIn("make the board box in the rules larger", said)
        self.assertNotIn("runs on in one colour", said)

    def test_one_rules_file_reads_framed_boards_of_two_sizes(self):
        # The cells are smaller on the larger board, as when a game fits it to the screen.
        rule = self.framed_rule()
        small = [row[:4] for row in FRAMED_CELLS[:6]]
        small[2][1] = small[2][2] = small[5][0] = "empty"
        large = [row + [row[0]] for row in FRAMED_CELLS] + [[G, Y, B, G, Y, B]]
        for cells, pitch in ((small, 50), (large, 42)):
            gates = ((-1, 0, B), (2, len(cells[0]), R), (len(cells), 1, G))
            layout = self.analyse(factory.framed_image(cells, pitch, int(0.6 * pitch), (360, 460),
                                                       gates), rule)
            self.assertEqual((layout.cells, layout.confidence), (cells, "high"), layout.problems)

    def test_blocks_of_two_by_two_cells_do_not_hide_the_cell_size(self):
        cells = [[label for label in row for _ in (0, 1)]
                 for row in ([R, Y, B], [G, R, Y], [B, G, R], [Y, B, G]) for _ in (0, 1)]
        layout = self.analyse(factory.framed_image(cells, 42, 25, (360, 460)), self.framed_rule())
        self.assertEqual((layout.cells, layout.confidence), (cells, "high"), layout.problems)
        self.assertEqual(layout.object_count, 12)

    def test_the_open_corner_of_an_l_shaped_board_is_not_empty_cells(self):
        cells = [list(row) for row in FRAMED_CELLS]
        for row in cells[3:]:
            row[0] = row[1] = row[2] = ""
        cells[1][1] = "empty"
        layout = self.analyse(factory.framed_image(cells, 44, 26, (360, 460)), self.framed_rule())
        self.assertEqual(layout.confidence, "high", layout.problems)
        self.assertEqual([[("" if label == "(outside)" else label) for label in row]
                          for row in layout.cells], cells)
        self.assertEqual((layout.cols, layout.rows, layout.empty_cells), (5, 7, 1))
        write_schematic(layout, os.path.join(self.folder, "schematic.png"), {})

    def test_the_hole_of_a_ring_shaped_board_is_not_taken_for_empty_cells(self):
        cells = [[FRAMED_CELLS[row % 7][col % 5] for col in range(5)] for row in range(5)]
        for row in (1, 2, 3):
            cells[row][1:4] = ["", "", ""]
        layout = self.analyse(factory.framed_image(cells, 44, 26, (360, 460)), self.framed_rule())
        self.assertEqual(layout.confidence, "low")
        self.assertIn("holds no block", " ".join(layout.problems))

    def test_blocks_of_the_frames_colour_make_the_board_uncertain(self):
        with mock.patch.dict(factory.COLOURS, violet=(112, 92, 168)):
            for spots in (((3, 2), (3, 3)), ((0, 2),), ((0, 0),)):
                cells = [list(row) for row in FRAMED_CELLS]
                for row, col in spots:
                    cells[row][col] = "violet"
                layout = self.analyse(factory.framed_image(cells, 44, 26, (360, 460)),
                                      self.framed_rule())
                self.assertEqual(layout.confidence, "low")
                self.assertIn("%d cell(s) inside the board have the frame's colour" % len(spots),
                              " ".join(layout.problems))

    def test_a_row_behind_gates_that_hide_the_frame_is_not_lost_silently(self):
        # Gates along the whole top, and round corners: the frame seems to begin a row lower.
        cells = factory.random_cells(8, 6, seed=3, empty=0)
        gates = tuple((-1, col, "red" if col < 3 else "blue") for col in range(6))
        image = factory.framed_image(cells, 32, 32, (320, 384), gates, radius=96)
        draw = ImageDraw.Draw(image)             # the light and the dark rim of the frame
        draw.rounded_rectangle([32, 32, 287, 351], 96, outline=(170, 150, 230), width=5)
        draw.rectangle([59, 59, 260, 324], outline=(70, 55, 120), width=5)
        layout = self.analyse(image, self.framed_rule(frame_cells=0.75))
        self.assertEqual(layout.confidence, "low")
        self.assertIn("outside the top edge", " ".join(layout.problems))

    def test_a_framed_board_that_cannot_be_read_is_not_guessed(self):
        rule = self.framed_rule()
        image = factory.framed_image(FRAMED_CELLS, 44, 26, (360, 460))
        cut = self.analyse(image.crop((0, 0, 270, 460)), rule)       # slides in from the side
        self.assertEqual(cut.confidence, "low")
        self.assertIn("reaches the edge", " ".join(cut.problems))
        none = self.analyse(factory.board_image(FRAMED_CELLS), rule)
        self.assertEqual((none.rows, none.confidence), (0, "low"))
        plain = self.analyse(factory.framed_image([[R] * 5] * 5, 44, 26, (360, 460)), rule)
        self.assertEqual(plain.confidence, "low")                    # nothing shows the cells

    def test_the_end_of_a_framed_attempt_is_read_on_the_start_grid(self):
        rule = self.framed_rule()
        start = self.analyse(factory.framed_image(FRAMED_CELLS, 44, 26, (360, 460)), rule)
        left = [["empty"] * 5 for _ in range(6)] + [FRAMED_CELLS[6]]
        end = self.analyse(factory.framed_image(left, 44, 26, (360, 460)), rule, start=start)
        self.assertEqual((end.cells, cleared_cells(start, end)), (left, 30))
        # Another screen already covers the board: nothing is counted.
        gone = self.analyse(factory.board_image(FRAMED_CELLS).resize((360, 460)), rule, start=start)
        self.assertIsNone(cleared_cells(start, gone))


class SettledLayoutTest(unittest.TestCase):
    """Which of the first frames of an attempt gives the start board."""

    def settle(self, boards, confidence="low", still=False):
        from gamedecon.layout import same_layout as same
        from gamedecon.model import BoardLayout
        from gamedecon.pipeline import _Analyzer
        layouts = []
        for number, cells in enumerate(boards):
            layout = BoardLayout(frame=FrameRef("v1", number, number, "v1_%08d.jpg" % number),
                                 rows=1, cols=len(cells), cells=[cells], color_counts={},
                                 blocker_counts={}, object_count=0, empty_cells=0)
            if confidence == "low":
                layout.flag("the gaps are faint", "low")
            layouts.append(layout)
        if "still" not in inspect.signature(_Analyzer.settled_layout).parameters:
            return layouts, _Analyzer.settled_layout(layouts, same)
        return layouts, _Analyzer.settled_layout(layouts, same, lambda first, second: still)

    def test_a_still_board_read_with_low_confidence_is_not_called_moving(self):
        layouts, chosen = self.settle([["red", "blue"]] * 6)
        self.assertIs(chosen, layouts[-1])
        self.assertEqual(chosen.problems, ["the gaps are faint"])

    def test_a_board_that_changes_on_every_frame_is_called_moving(self):
        boards = [["red", "blue"], ["blue", "red"]] * 3
        for confidence in ("low", "high"):
            layouts, chosen = self.settle(boards, confidence)
            self.assertIs(chosen, layouts[-1])
            self.assertIn("did not hold still", chosen.problems[-1])

    def test_a_still_board_read_in_two_ways_is_not_called_moving(self):
        boards = [["red", "blue"], ["red", "red"]] * 3
        layouts, chosen = self.settle(boards, "high", still=True)
        self.assertIs(chosen, layouts[-1])
        self.assertIn("read in two ways", chosen.problems[-1])
        self.assertNotEqual(chosen.confidence, "high")

    @unittest.skipUnless(HAVE_IMAGING, "numpy and Pillow are not installed")
    def test_still_pictures_differ_only_by_codec_noise(self):
        from gamedecon.layout import same_picture
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        cells = factory.random_cells(9, 8, seed=2)
        moved = [list(row) for row in cells]
        moved[4][4] = "red" if cells[4][4] != "red" else "blue"
        paths = [os.path.join(folder, "%d.png" % number) for number in range(3)]
        for path, board, quality in zip(paths, (cells, cells, moved), (92, 90, 92)):
            factory.board_image(board, jpeg_quality=quality, blur=1.0).save(path)
        self.assertTrue(same_picture(paths[0], paths[1]))
        self.assertFalse(same_picture(paths[0], paths[2]))

    def test_the_first_of_two_equal_sure_boards_is_still_taken(self):
        layouts, chosen = self.settle([["red", "red"], ["red", "blue"], ["red", "blue"]], "high")
        self.assertIs(chosen, layouts[1])
        self.assertEqual(chosen.problems, [])


if __name__ == "__main__":
    unittest.main()


class UnsureBoardTest(unittest.TestCase):
    def test_an_unsure_board_gives_no_numbers(self):
        # B04: a board read without confidence ("1x1, 1 colour" for an 8x11 board) must leave
        # the board columns empty, not fill them with wrong numbers.
        from gamedecon.features import metric_value
        from gamedecon.model import Attempt, BoardLayout
        ref = FrameRef(video="v1", ms=0, session_ms=0, file="v1_00000000.jpg")
        attempt = Attempt(index=1, level=1, level_source="label", try_number=1, start=ref,
                          end=ref, play_ms=1000, total_ms=1000, segments=1, result="win")
        attempt.layout = BoardLayout(frame=ref, rows=1, cols=1, cells=[["red"]],
                                     color_counts={"red": 1}, blocker_counts={},
                                     object_count=1, empty_cells=0)
        self.assertEqual(metric_value("board_size", attempt, [attempt]), "1x1")
        attempt.layout.flag("the grid could not be found", "low")
        for source in ("board_size", "color_count", "empty_cells", "blocker_count"):
            self.assertIsNone(metric_value(source, attempt, [attempt]), source)
