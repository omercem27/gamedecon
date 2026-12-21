"""The rules file: loading, defaults, regions and validation (brief item 5)."""
import json
import os
import tempfile
import unittest

from helpers import RULES_CONFIG, ROOT, make_rules

from gamedecon.rules import RulesError, load_rules, merge_boxes, parse_rules


def problems_of(config):
    try:
        parse_rules(config, base_dir=ROOT)
    except RulesError as error:
        return error.problems
    return []


class RulesTest(unittest.TestCase):
    def test_the_classic_rules_file_still_loads_without_warnings(self):
        rules = load_rules(os.path.join(ROOT, "tests", "fixtures", "classic", "rules.json"))
        self.assertEqual(rules.warnings, [])
        self.assertEqual([rule.name for rule in rules.screens],
                         ["complete", "failed", "shop", "home"])
        self.assertEqual(rules.min_play_ms_at(250), 625)   # 3 frames, in time

    def test_the_example_rules_file_loads(self):
        rules = load_rules(os.path.join(ROOT, "examples", "rules.example.json"))
        self.assertEqual(rules.game, "Demo Blocks")
        self.assertEqual(rules.role_of("complete"), "win")
        self.assertEqual(rules.role_of("tutorial"), "overlay")
        self.assertEqual(rules.rules_without_box(), [])

    def test_roles(self):
        rules = make_rules()
        self.assertEqual(rules.role_of("home"), "menu")
        self.assertEqual(rules.role_of("play"), "play")
        self.assertEqual(rules.role_of("nothing"), "other")

    def test_every_problem_is_reported_together(self):
        config = dict(RULES_CONFIG)
        config["screnes"] = []
        config["screens"] = list(RULES_CONFIG["screens"]) + [
            {"name": "x", "text": ["(unclosed"], "box": [0.5, 0.0, 0.2, 1.2]}]
        problems = problems_of(config)
        # the unknown key, the pattern, a box outside the frame, a box without width
        self.assertEqual(len(problems), 4, problems)
        joined = " ".join(problems)
        self.assertIn("screens", joined)                 # did you mean
        self.assertIn("(unclosed", joined)
        self.assertIn("box", joined)

    def test_a_screen_in_two_role_lists_is_an_error(self):
        config = dict(RULES_CONFIG, menu_screens=["home", "complete"])
        self.assertTrue(problems_of(config))

    def test_unknown_metric_source_is_an_error(self):
        config = dict(RULES_CONFIG, level_metrics=[{"header": "X", "source": "nonsense"}])
        self.assertEqual(len(problems_of(config)), 1)

    def test_the_game_s_own_difficulty_words_are_allowed(self):
        # A game that shows EASY and MEDIUM.
        rules = make_rules(difficulty={"box": [0.0, 0.15, 1.0, 0.2], "default": "Easy",
                                       "labels": {"Medium": ["^MEDIUM$"], "Hard": ["^HARD$"]}})
        self.assertEqual(rules.difficulty.names(), ["Easy", "Medium", "Hard"])
        empty = make_rules(difficulty={"default": "", "labels": {"Hard": ["^HARD$"]}})
        self.assertEqual((empty.difficulty.default, empty.difficulty.names()), ("", ["Hard"]))
        # A comma would break the workbook's drop-down list.
        self.assertEqual(len(problems_of(dict(RULES_CONFIG,
                                              difficulty={"labels": {"A,B": ["X"]}}))), 1)

    def test_underscore_keys_are_comments(self):
        config = dict(RULES_CONFIG, _comment="anything", _notes={"a": 1})
        self.assertEqual(problems_of(config), [])

    def test_a_missing_icon_file_is_an_error(self):
        config = dict(RULES_CONFIG, blockers=[{"name": "Ice", "icon": "icons/none.png"}])
        self.assertIn("none.png", " ".join(problems_of(config)))

    def test_regions_are_merged_and_padded(self):
        self.assertEqual(merge_boxes([(0.0, 0.0, 0.2, 0.2), (0.1, 0.1, 0.3, 0.3),
                                      (0.6, 0.6, 0.7, 0.7)]),
                         [(0.0, 0.0, 0.3, 0.3), (0.6, 0.6, 0.7, 0.7)])
        rules = make_rules()
        boxes = [box for _, box in rules.region_boxes()]
        for first in boxes:
            for second in boxes:
                if first is not second:
                    self.assertFalse(first[0] <= second[2] and second[0] <= first[2]
                                     and first[1] <= second[3] and second[1] <= first[3])

    def test_a_file_that_is_not_json_says_so(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        handle.write("{ not json")
        handle.close()
        try:
            with self.assertRaises(RulesError) as caught:
                load_rules(handle.name)
            self.assertIn("JSON", str(caught.exception))
        finally:
            os.remove(handle.name)


if __name__ == "__main__":
    unittest.main()


class RulesDocsTest(unittest.TestCase):
    def test_every_top_level_key_is_documented(self):
        # B09: RULES.md is the reference the skill points to "for every key".
        from gamedecon.rules import _TOP_KEYS
        with open(os.path.join(ROOT, "docs", "RULES.md"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertEqual([key for key in _TOP_KEYS if "`%s`" % key not in text], [])

    def test_two_screen_rules_with_one_name_are_noted(self):
        screens = RULES_CONFIG["screens"] + [
            {"name": "shop", "text": ["^STORE$"], "box": [0.0, 0.3, 1.0, 0.7]}]
        self.assertIn('share the name "shop"', " ".join(make_rules(screens=screens).warnings))
