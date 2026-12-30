"""The documents an agent works from must match the code: a key, a command or a file that does
not exist costs the agent a detour, or a wrong answer."""
import contextlib
import io
import json
import os
import re
import shlex
import unittest

from gamedecon.answers import _KEYS, AD_KINDS, BREAK_KINDS, LEVEL_RESULTS, WHY, parse_answers
from gamedecon.cli import build_parser
from helpers import ROOT, load_script

SKILLS = os.path.join(".claude", "skills")
SKILL = os.path.join(SKILLS, "gamedecon", "SKILL.md")
RULES_SKILL = os.path.join(SKILLS, "gamedecon-rules", "SKILL.md")
ANSWERS = os.path.join("docs", "ANSWERS.md")


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        return handle.read()


def shell_lines(text):
    """The gamedecon commands of the ```bash blocks of a document, without comments."""
    for block in re.findall(r"```bash\n(.*?)```", text, re.S):
        for line in block.splitlines():
            if line.startswith("python3 -m gamedecon "):
                yield line


def front_matter(text):
    return dict(line.split(": ", 1) for line in text.split("---\n")[1].strip().splitlines())


class AnswersContract(unittest.TestCase):
    def test_the_example_is_a_valid_file(self):
        example = json.loads(re.search(r"```json\n(.*?)```", read(ANSWERS), re.S).group(1))
        found = parse_answers(example, load_script([(0, ["PLAY"]), (120, ["PLAY"])]))
        self.assertEqual(len(found.levels), 1)
        self.assertEqual(found.money[0].delta, found.levels[0].reward["coins"])

    def test_every_key_and_choice_is_described(self):
        text = read(ANSWERS)
        words = set(re.findall(r"\w+", text))
        for kind, keys in _KEYS.items():
            for key in keys:
                self.assertIn(key, words, "%s of %s" % (key, kind or "the file"))
        for choice in LEVEL_RESULTS + AD_KINDS + BREAK_KINDS + WHY:
            self.assertIn("`%s`" % choice, text)


class Instructions(unittest.TestCase):
    def test_every_command_in_the_documents_exists(self):
        for name in (SKILL, RULES_SKILL, "README.md"):
            lines = list(shell_lines(read(name)))
            self.assertTrue(lines, name)
            for line in lines:
                words = shlex.split(re.sub(r"\[(\S+) \.\.\.\]", r"\1", line), comments=True)
                with self.subTest(document=name, line=line):
                    try:
                        with contextlib.redirect_stderr(io.StringIO()) as complaint:
                            build_parser().parse_args(words[3:])
                    except SystemExit:
                        self.fail(complaint.getvalue())

    def test_every_file_named_in_the_documents_exists(self):
        for name in (SKILL, RULES_SKILL, "README.md"):
            for path in re.findall(r"\b(?:docs|examples|swift)/[\w./-]*\w", read(name)):
                self.assertTrue(os.path.exists(os.path.join(ROOT, path)), "%s: %s" % (name, path))

    def test_each_skill_has_its_name_and_the_old_one_steps_back(self):
        new, old = front_matter(read(SKILL)), front_matter(read(RULES_SKILL))
        self.assertEqual((new["name"], old["name"]), ("gamedecon", "gamedecon-rules"))
        self.assertIn("ONLY when the owner explicitly asks for the rules way",
                      old["description"])


if __name__ == "__main__":
    unittest.main()
