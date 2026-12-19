"""Board layout: grid, colours, blockers, progress (brief item 4). Needs numpy and Pillow."""
import os
import shutil
import tempfile
import unittest

try:
    import numpy  # noqa: F401
    import PIL  # noqa: F401
    HAVE_IMAGING = True
except ImportError:
    HAVE_IMAGING = False

from gamedecon.model import FrameRef
from gamedecon.rules import BoardRule

if HAVE_IMAGING:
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
