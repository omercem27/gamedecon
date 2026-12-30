"""Contact sheets, what was looked at, and the counted grids. No video is needed: the frames that
the grab tool would write are painted by Pillow."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import helpers

from gamedecon import look, stretch
from gamedecon.answers import Clock
from gamedecon.edges import END_COLOR, RESULT_COLOR, START_COLOR, Strip
from gamedecon.media import GrabResult, frame_file_name
from gamedecon.stretch import Stretch, chosen_stretches

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None

FRAME = (200, 400)
CELL = 40                                # the painted board: 4 x 5 cells from (20, 100)
BOARD_BOX = [0.1, 0.25, 0.9, 0.75]


def paint(path, box=None):
    """A frame with a board of 4 x 5 cells that are 40 pixels large and divided by dark lines."""
    picture = Image.new("RGB", FRAME, (90, 90, 90))
    draw = ImageDraw.Draw(picture)
    for col in range(4):
        for row in range(5):
            left, top = 20 + col * CELL, 100 + row * CELL
            draw.rectangle((left + 2, top + 2, left + CELL - 3, top + CELL - 3), fill=(200, 60, 60))
    if box:
        picture = picture.crop((int(box[0] * FRAME[0]), int(box[1] * FRAME[1]),
                                int(box[2] * FRAME[0]), int(box[3] * FRAME[1])))
    picture.save(path)


class StretchTest(unittest.TestCase):
    def setUp(self):
        self.scan = helpers.load_script([(30, ["A"])], [(20, ["B"])])

    def chosen(self, *args):
        return [(part.video, part.start_ms, part.end_ms)
                for part in chosen_stretches(self.scan, *args)]

    def test_nothing_given_is_every_recording(self):
        self.assertEqual(self.chosen(), [("v1", 0, 30000), ("v2", 0, 20000)])
        self.assertEqual(self.chosen("v2"), [("v2", 0, 20000)])

    def test_a_time_without_a_recording_counts_in_the_first(self):
        self.assertEqual(self.chosen("", "10", ""), [("v1", 10000, 30000)])
        self.assertEqual(self.chosen("", "", "0:05.5"), [("v1", 0, 5500)])
        self.assertEqual(self.chosen("v2", "10", "99"), [("v2", 10000, 20000)])

    def test_a_time_with_its_recording_is_in_seconds_too(self):
        self.assertEqual([stretch.typed_moment(text) for text in (
            "v2:11.5", "v2:11", "v2:1:11.5", "71.5", "1:11.5", "v2_00011500.jpg")], [
            ("v2", 11500), ("v2", 11000), ("v2", 71500), (None, 71500), (None, 71500),
            ("v2", 11500)])
        for wrong in ("soon", "v2:", "v2:soon"):
            with self.assertRaisesRegex(ValueError, r"Write seconds \(754.5\)"):
                stretch.typed_moment(wrong)

    def test_a_stretch_may_run_into_the_next_recording(self):
        self.assertEqual(self.chosen("", "25", "v2:3"), [("v1", 25000, 30000), ("v2", 0, 3000)])

    def test_impossible_stretches_are_explained(self):
        for args, words in ((("v3",), "no recording 'v3'"), (("", "40"), "outside v1"),
                            (("", "9", "8"), "before it starts"),
                            (("v2", "v1:5"), "a time names v1")):
            with self.assertRaisesRegex(ValueError, words):
                chosen_stretches(self.scan, *args)

    def test_seconds_have_one_or_two_decimals(self):
        self.assertEqual([stretch.seconds(ms) for ms in (0, 12500, 12250, 754000)],
                         ["0.0", "12.5", "12.25", "754.0"])

    def test_a_printed_time_names_the_same_frame_when_more_frames_were_read(self):
        """review:tools: with read --fps 8 the time 1.125 was printed as 1.12, the frame before."""
        self.assertEqual(stretch.seconds(1125), "1.125")
        clock = Clock(helpers.load_script([(3, ["A"])], step_ms=125))
        for frame in clock.frames["v1"]:
            self.assertEqual(clock.ref("v1", float(stretch.seconds(frame.ms))).ms, frame.ms)

    def test_a_stretch_may_be_a_single_moment(self):
        self.assertEqual(self.chosen("", "10", "10"), [("v1", 10000, 10000)])


class PlanTest(unittest.TestCase):
    def test_the_time_is_that_of_the_sampled_frame_shown(self):
        clock = Clock(helpers.load_script([(10, ["A"])]))
        self.assertEqual(look.sampled_times(clock, Stretch("v1", 1100, 2100), 0.5),
                         [1000, 1500, 2000])
        # The recording ends at 10 s; the frame still shown then is the one of 9.75 s.
        self.assertEqual(look.sampled_times(clock, Stretch("v1", 9000, 10000), 1), [9000, 9750])

    def test_a_minute_fits_one_sheet_second_by_second(self):
        normal, _, shape = look.tile_widths((1080, 2340), None, 0)
        per_sheet = look.fitting(normal, shape).per_sheet
        self.assertEqual(look.step_for(60000, per_sheet), 1.0)
        self.assertEqual(look.step_for(10000, per_sheet), 0.25)
        self.assertEqual(look.step_for(3600000, per_sheet), 2.0)

    def planned(self, count, size=(1080, 2340), box=None, width=0):
        return look.plan_pages([Strip(list(range(count)))], size, box, width)

    def test_sheets_stay_within_what_a_vision_model_sees(self):
        for size in ((1080, 2340), (2340, 1080), (1536, 2048), (200, 2000)):
            for count in (1, 3, 20, 61, 500):
                for box in (None, (0.0, 0.0, 1.0, 0.05), (0.8, 0.05, 0.95, 0.08)):
                    for title in ([], [("title", (1, 2, 3))]):
                        strip = Strip(list(range(count)), title)
                        tiles, pages = look.plan_pages([strip, strip], size, box, 0)
                        self.assertEqual(sum(len(piece.times) for page in pages for row in page
                                             for piece in row), 2 * count)
                        high = tiles.height + look.LABEL_STRIP + look.GAP
                        for page in pages:
                            self.assertLessEqual(len(page) * (high + bool(title) * look.TITLE_STRIP),
                                                 look.SHEET_SIDE)
                            self.assertLessEqual(max(
                                piece.left + len(piece.times) * (tiles.width + look.GAP)
                                for row in page for piece in row), look.SHEET_SIDE)

    def test_few_pictures_are_large_and_crops_are_enlarged(self):
        self.assertGreater(self.planned(3)[0].width, 500)
        self.assertGreater(self.planned(8, box=(0.8, 0.05, 0.95, 0.08))[0].width, 2 * 0.15 * 1080)
        self.assertEqual(self.planned(8, width=200)[0].width, 200)
        with self.assertRaisesRegex(ValueError, "at least"):
            self.planned(8, width=20)

    def test_no_sheet_holds_only_a_few_left_over_pictures(self):
        """exams: the 66th picture made a sheet of its own."""
        self.assertEqual(len(self.planned(66)[1]), 1)
        for count in range(60, 400):
            counts = [sum(len(piece.times) for row in page for piece in row)
                      for page in self.planned(count)[1]]
            self.assertGreaterEqual(min(counts), max(counts) / 3.0, count)

    def test_strips_stay_together_and_long_ones_go_on(self):
        strips = [Strip(list(range(count)), [("title", (1, 2, 3))]) for count in (6, 6, 6, 20)]
        tiles, pages = look.plan_pages(strips, (1080, 2340), None, 140)
        self.assertEqual([[len(piece.times) for piece in row] for row in pages[0]],
                         [[6, 6], [6], [13], [7]])
        self.assertEqual(pages[0][0][1].left - pages[0][0][0].left,
                         6 * (tiles.width + look.GAP) + look.STRIP_GAP)

    def test_a_picture_every_two_seconds_does_not_decode_everything(self):
        times = list(range(0, 60000, 2000))
        calls = look.grab_calls(times)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sorted(sum(calls, [])), times)
        for call in calls:
            self.assertGreater(min(after - before for before, after in zip(call, call[1:])), 5000)
        for step in (250, 1000, 8000):
            self.assertEqual(len(look.grab_calls(list(range(0, 60000, step)))), 1)

    def test_unseen_is_what_no_picture_came_near(self):
        parts = [Stretch("v1", 0, 60000), Stretch("v2", 0, 9000), Stretch("v3", 0, 30000)]
        seen = {"v1": [0, 10000, 20000, 45000, 55000]}
        self.assertEqual(look.unseen_stretches(parts, seen),
                         [Stretch("v1", 20000, 45000), Stretch("v3", 0, 30000)])


@unittest.skipIf(Image is None, "Pillow is not installed")
class SheetTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-look-test-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.out = os.path.join(self.folder, "out")
        os.makedirs(self.out)
        helpers.write_ocr([[(30, ["A"])], [(20, ["B"])]], os.path.join(self.out, "ocr.jsonl"))
        self.grabbed = []
        self.missing = []
        for name, new in (("grab", self.fake_grab), ("recording_path", lambda video: video.name)):
            patch = mock.patch.object(look, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def fake_grab(self, path, prefix, times, folder, box=None, width=0, nearest=False):
        self.grabbed.append((prefix, list(times)))
        result = GrabResult()
        for ms in times:
            if ms in self.missing:
                result.missing.append(ms)
                continue
            result.paths[ms] = os.path.join(folder, frame_file_name(prefix, ms))
            paint(result.paths[ms], box)
        return result

    def look(self, **options):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = look.look(self.out, **options)
        return code, said.getvalue()

    def looked(self):
        with open(os.path.join(self.out, look.LOOKED_NAME), encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    def test_every_recording_gets_its_sheet_and_is_remembered(self):
        code, said = self.look()
        self.assertEqual(code, 0)
        first, second = self.looked()
        self.assertEqual((first["video"], first["at_ms"][:2], first["at_ms"][-1]),
                         ("v1", [0, 1000], 29750))
        self.assertEqual(second["video"], "v2")
        self.assertIsNone(first["box"])
        for line in (first, second):
            self.assertIn(line["sheet"], said)
            with Image.open(os.path.join(self.out, line["sheet"])) as sheet:
                self.assertLessEqual(max(sheet.size), look.SHEET_SIDE)
        self.assertNotIn("Not looked at", said)

    def test_unseen_shows_only_the_rest(self):
        self.look(video="v1", end="12")
        self.look(video="v1", start="12", box="0,0,1,0.1")      # a crop is no look at the screen
        self.look(video="v2")
        self.grabbed = []
        code, _ = self.look(unseen=True)
        self.assertEqual(code, 0)
        self.assertEqual([video for video, _ in self.grabbed], ["v1"])
        self.assertGreater(self.grabbed[0][1][0], 12000)
        self.assertIn("Everything was looked at", self.look(unseen=True)[1])

    def test_single_moments_of_several_recordings(self):
        _, said = self.look(at="12.3, v2:5")
        self.assertEqual(self.grabbed, [("v1", [12250]), ("v2", [5000])])
        self.assertIn("look/v1_12.25s_", said)
        with self.assertRaisesRegex(ValueError, "single moments"):
            self.look(at="3", step=1.0)
        with self.assertRaisesRegex(ValueError, "no recording 'v7'"):
            self.look(at="v7:3")
        with self.assertRaisesRegex(ValueError, "names no moment"):
            self.look(at=",")

    def test_a_moment_past_the_end_is_the_last_frame(self):
        code, said = self.look(at="5,300")
        self.assertEqual((code, self.grabbed), (0, [("v1", [5000, 29750])]))
        self.assertIn("v1 is only 30.0 s long: its last frame is shown for 300.0 s", said)

    def test_from_and_to_the_same_time_show_that_moment(self):
        self.assertEqual(self.look(start="12.3", end="12.3")[0], 0)
        self.assertEqual(self.look(start="v2:3", end="v2:3")[0], 0)
        self.assertEqual(self.grabbed, [("v1", [12250]), ("v2", [3000])])

    def test_several_stretches_share_a_sheet(self):
        code, said = self.look(several="3-4/0.25, 10-14/2,20")
        self.assertEqual(code, 0)
        self.assertEqual(self.looked()[0]["at_ms"],
                         [3000, 3250, 3500, 3750, 4000, 10000, 12000, 14000, 20000])
        self.assertEqual(len(self.looked()), 1)
        self.assertIn("v1_ranges_3.0-20.0s", said)
        for text, words in (("5-3", "begin before it ends"), ("3-5/x", "no step"),
                            ("3-5/0.1", "at least 0.25"), (",", "names no stretch"),
                            ("3-4x", "not a time")):
            with self.assertRaisesRegex(ValueError, words):
                self.look(several=text)
        with self.assertRaisesRegex(ValueError, "use one of them"):
            self.look(several="3-5", at="7")

    def test_a_replaced_recording_is_not_shown_under_the_old_text(self):
        path = os.path.join(self.folder, "recording.mp4")
        with open(path, "w") as handle:
            handle.write("new and longer")
        with open(os.path.join(self.out, "run.json"), "w") as handle:
            json.dump({"videos": [{"name": "v1", "path": path, "size": 3, "mtime": 1}]}, handle)
        ocr = os.path.join(self.out, "ocr.jsonl")
        with open(ocr, encoding="utf-8") as handle:
            text = handle.read().replace("/nonexistent/v1.mp4", path)
        with open(ocr, "w", encoding="utf-8") as handle:
            handle.write(text)
        with self.assertRaisesRegex(ValueError, "not the one whose text was read as v1"):
            self.look(at="3")

    def test_long_work_is_announced(self):
        self.assertNotIn("background", self.look(video="v1")[1])
        with mock.patch.object(look, "LONG_S", 2):
            said = self.look(video="v1")[1]
        self.assertRegex(said, "takes about .* background; stopped, --unseen goes on")

    # --- edges ---

    def edges(self, which="all", **options):
        path = os.path.join(self.folder, "answers.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"levels": [
                {"level": 3, "start_s": 2.5, "end_s": 10, "result": "win", "result_s": 10},
                {"level": 4, "video": "v2", "start_s": 0, "end_s": 20, "result": "quit"}],
                "ads": [{"start_s": 11, "end_s": 25}]}, handle)
        return self.look(edges=which, answers_path=path, **options)

    def test_every_edge_is_a_labelled_strip_with_its_frame_marked(self):
        with mock.patch.object(look, "compose_page", wraps=look.compose_page) as composed, \
                mock.patch.object(look, "SHEETS_AT_ONCE", 1):
            code, said = self.edges()
        self.assertEqual(code, 0)
        self.assertIn("7 edges in 6 strips", said)
        strips = [piece.strip for call in composed.call_args_list for row in call[0][0]
                  for piece in row]
        self.assertEqual([[text for text, _ in strip.title] for strip in strips], [
            ["level 3 start 2.5"], ["level 3 end 10.0", "level 3 result 10.0"], ["ad start 11.0"],
            ["ad end 25.0"], ["level 4 start 0.0"], ["level 4 end 19.75"]])
        self.assertEqual(strips[0].times, [1500, 2000, 2250, 2500, 2750, 3500])
        self.assertEqual(strips[1].marks, {10000: [END_COLOR, RESULT_COLOR]})
        # A drafted end is mostly late: its strip reaches 4 s back.
        self.assertEqual(strips[1].times, [6000, 7500, 8500, 9000, 9500, 9750, 10000, 10250, 11000])
        self.assertEqual(strips[4].times, [0, 250, 1000])
        self.assertEqual([line["video"] for line in self.looked()], ["v1", "v2"])
        self.assertIsNone(self.looked()[0]["box"])

    def test_the_edges_of_breaks(self):
        path = os.path.join(self.folder, "answers.json")
        breaks = [{"start_s": 0, "end_s": 5, "what": "play", "game": "A"},
                  {"start_s": 5, "end_s": 8, "what": "shop"}, {"start_s": 8, "end_s": 12, "what": "menu"}]
        ads = [{"start_s": 12, "end_s": 20}]
        for levels, which, titles in (
                ([], "all", ["play (A) start 0.0", "play (A) end 5.0", "shop start 5.0",
                             "shop end 8.0", "menu start 8.0", "ad start 12.0", "ad end 20.0"]),
                ([], "breaks", ["play (A) start 0.0", "play (A) end 5.0", "shop start 5.0",
                                "shop end 8.0", "menu start 8.0"]),
                ([{"level": 1, "start_s": 21, "end_s": 28, "result": "quit"}], "all",
                 ["ad start 12.0", "ad end 20.0", "level 1 start 21.0", "level 1 end 28.0"])):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"levels": levels, "ads": ads, "breaks": breaks}, handle)
            with mock.patch.object(look, "edge_strips", wraps=look.edge_strips) as planned:
                self.look(edges=which, answers_path=path)
            self.assertEqual(["%s %s" % (edge.what, stretch.seconds(edge.at.ms))
                              for edge in planned.call_args[0][0]], titles)

    def test_stretches_and_moments_of_several_recordings_in_one_call(self):
        self.look(several="5-6/0.5,v2:3-4/0.5")
        self.look(at="7,v2:5.5")
        self.assertEqual([(line["video"], line["at_ms"]) for line in self.looked()], [
            ("v1", [5000, 5500, 6000]), ("v2", [3000, 3500, 4000]), ("v1", [7000]), ("v2", [5500])])

    def test_the_border_lies_around_the_marked_frame(self):
        strip = Strip([0, 250], [("level 3 start 0.25", START_COLOR)], {250: [START_COLOR]})
        tiles, pages = look.plan_pages([strip], FRAME, None, 200)
        pictures = {ms: Image.new("RGB", (tiles.width, tiles.height)) for ms in strip.times}
        sheet = look.compose_page(pages[0], pictures, tiles, "v1")
        top = look.GAP + look.TITLE_STRIP + look.LABEL_STRIP + 50
        second = look.GAP + tiles.width + look.GAP
        self.assertEqual(sheet.getpixel((second - 2, top)), START_COLOR)
        self.assertEqual(sheet.getpixel((second + tiles.width + 1, top)), START_COLOR)
        self.assertEqual(sheet.getpixel((second + 1, top)), (0, 0, 0))
        self.assertNotEqual(sheet.getpixel((look.GAP - 2, top)), START_COLOR)

    def test_unseen_edges_only(self):
        self.look(at="2.75,9,11,25,v2:0")
        self.look(at="v2:19", box="0,0,1,0.5")          # a crop is no look at the screen
        self.grabbed = []
        self.assertIn("1 edges in 1 strips", self.edges("unseen")[1])
        self.assertEqual([video for video, _ in self.grabbed], ["v2"])
        self.assertIn("Every edge has a whole picture", self.edges("unseen")[1])
        self.assertIn("2 edges", self.edges(video="v2")[1])
        with self.assertRaisesRegex(ValueError, "--edges unseen"):
            self.edges(unseen=True)

    def test_a_frame_that_cannot_be_shown_is_said_and_not_remembered(self):
        self.missing = [5000]
        code, said = self.look(at="5,6")
        self.assertEqual(code, 0)
        self.assertIn("no picture could be made of v1 at 5.0 s", said)
        self.assertEqual(self.looked()[0]["at_ms"], [6000])
        self.missing = [5000, 6000]
        self.assertEqual(self.look(at="5,6")[0], 1)

    def test_too_fine_a_step_is_refused(self):
        with self.assertRaisesRegex(ValueError, "at least 0.25"):
            self.look(step=0.1)

    # --- boards ---

    def boards(self, *boards):
        path = os.path.join(self.folder, "answers.json")
        levels = [{"level": number, "start_s": number, "end_s": number + 1, "result": "win",
                   "board": board} for number, board in enumerate(boards, 1)]
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"levels": levels}, handle)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = look.draw_boards(self.out, path)
        checked = os.path.join(self.out, look.BOARDS_CHECKED_NAME)
        data = {}
        if os.path.exists(checked):
            with open(checked, encoding="utf-8") as handle:
                data = json.load(handle)
        return code, said.getvalue(), data

    def test_boards_are_drawn_and_recorded_as_they_were_counted(self):
        code, said, checked = self.boards(
            {"at_s": 1.1, "cols": 4, "rows": 5, "box": BOARD_BOX},
            {"at_s": 2.0, "cols": 4, "rows": 5})
        self.assertEqual(code, 0)
        self.assertEqual(checked, {"v1@1000": {"cols": 4, "rows": 5, "box": BOARD_BOX}})
        self.assertIn('levels[1] level 2: 4 x 5, v1 2.0 s has no "box"', said)
        self.assertNotIn("not square", said)
        self.assertTrue(os.path.exists(os.path.join(self.out, "look", "boards_1.jpg")))

    def test_a_second_drawing_says_which_boards_are_new(self):
        first = {"at_s": 1, "cols": 4, "rows": 5, "box": BOARD_BOX}
        self.assertNotIn("New or changed", self.boards(first, dict(first, at_s=2))[1])
        self.assertIn("New or changed since the last drawing: levels[1].",
                      self.boards(first, dict(first, at_s=2, rows=6))[1])

    def test_cells_that_are_not_square_are_doubted(self):
        # The header of the synthetic scan has no size, so a tall phone is assumed.
        _, said, _ = self.boards({"at_s": 1, "cols": 4, "rows": 9, "box": [0.1, 0.25, 0.9, 0.75]})
        self.assertIn("not square", said)

    def test_the_lines_of_a_right_count_fall_between_the_cells(self):
        path = os.path.join(self.folder, "frame.png")
        paint(path)
        board = mock.Mock(box=tuple(BOARD_BOX), cols=4, rows=5)
        right = look.draw_board(path, board)
        board.cols = 5
        wrong = look.draw_board(path, board)

        def red(picture):
            return sum(1 for r, g, b in picture.getdata() if r > 180 and g < 90)
        self.assertGreater(red(right), red(wrong) * 1.02)

    def test_pieces_on_no_grid_have_nothing_to_draw(self):
        code, said, _ = self.boards({"at_s": 1, "colors": 3, "objects": 12})
        self.assertEqual(code, 0)
        self.assertIn("1 board(s) without cols and rows", said)

    def test_no_board_says_so(self):
        self.assertEqual(self.boards()[0], 1)

    def test_many_boards_are_spread_over_sheets(self):
        picture = Image.new("RGB", (600, 900))
        pages = look.board_pages([(str(number), picture) for number in range(8)])
        self.assertEqual([len(page) for page in pages], [6, 2])


class NoTextTest(unittest.TestCase):
    def test_a_folder_that_was_not_read_says_what_to_do(self):
        folder = tempfile.mkdtemp(prefix="gamedecon-look-test-")
        self.addCleanup(shutil.rmtree, folder)
        with self.assertRaisesRegex(ValueError, "gamedecon read VIDEO"):
            stretch.read_text_of(folder)

    def test_a_recording_that_moved_is_named(self):
        scan = helpers.load_script([(1, ["A"])])
        with self.assertRaisesRegex(ValueError, "v1 is not at /nonexistent"):
            stretch.recording_path(scan.videos[0])


if __name__ == "__main__":
    unittest.main()
