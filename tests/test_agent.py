"""Discovery, assess and the rules agent, with a scripted model and local stand-in servers
(no network, no model, no cost)."""
import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest

from helpers import RULES_CONFIG, load_script, write_ocr

from gamedecon.agent import (AgentError, Message, Model, OllamaModel, extract_rules, make_model,
                            run_agent)
from gamedecon.assess import assess
from gamedecon.discover import discover, discovery_report, draft_rules
from gamedecon.rules import parse_rules

try:
    import anthropic  # noqa: F401
    HAVE_ANTHROPIC = True
except ImportError:
    HAVE_ANTHROPIC = False


def session():
    """Two levels with a coin reward, a fail and a retry, a shop visit."""
    coins = 1000
    steps = [(2, ["PLAY", "Coins %d" % coins])]
    for level, results in ((1, ["LEVEL COMPLETE!"]), (2, ["LEVEL FAILED", "LEVEL COMPLETE!"])):
        for result in results:
            steps += [(1, ["Level %d" % level, "Coins %d" % coins, "1:%02d" % s])
                      for s in (30, 29, 28, 27)]
            steps += [(1, [result, "Coins %d" % coins])]
            if result == "LEVEL COMPLETE!":
                coins += 50
            steps += [(1, [result, "Coins %d" % coins]), (2, ["PLAY", "Coins %d" % coins])]
    steps += [(3, ["SHOP", "Coins %d" % coins]), (2, ["SHOP", "Coins %d" % (coins - 500)]),
              (2, ["PLAY", "Coins %d" % (coins - 500)])]
    return steps


class DiscoverTest(unittest.TestCase):
    def setUp(self):
        self.scan = load_script(session())
        self.found = discover(self.scan)

    def test_numbers_are_classified_by_behaviour(self):
        kinds = {field.pattern: field.kind for field in self.found.numbers}
        self.assertEqual(kinds["Coins #"], "currency")
        self.assertEqual(kinds["Level #"], "level")
        self.assertEqual(kinds["#:#"], "timer")

    def test_screens_and_roles_from_generic_words(self):
        hints = {candidate.texts[0]: candidate.role_hint for candidate in self.found.screens}
        self.assertEqual(hints["LEVEL COMPLETE!"], "win")
        self.assertEqual(hints["LEVEL FAILED"], "fail")
        self.assertEqual(hints["SHOP"], "shop")
        self.assertEqual(hints["PLAY"], "menu")

    def test_the_draft_is_valid_and_finds_every_attempt(self):
        rules = parse_rules(draft_rules(self.found, "Test"))
        result = assess(self.scan, rules)
        self.assertEqual([row[1:4] for row in result.attempts],
                         [(1, 1, "win"), (2, 1, "fail"), (2, 2, "win")])
        self.assertEqual([(row[2], row[6]) for row in result.events],
                         [(50.0, "level_reward"), (50.0, "level_reward"), (-500.0, "purchase")])


class ScriptedModel(Model):
    """Answers with prepared texts, and remembers what it was sent."""
    name = "scripted"

    def __init__(self, answers):
        self.answers = list(answers)
        self.seen = []

    def respond(self, system, messages):
        self.seen.append(list(messages))
        return self.answers.pop(0)


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gamedecon-agent-")
        write_ocr([session()], os.path.join(self.folder, "ocr.jsonl"))

    def tearDown(self):
        shutil.rmtree(self.folder)

    def test_invalid_answers_get_feedback_and_the_best_rules_are_kept(self):
        good = json.dumps(dict(RULES_CONFIG, game="Test Game"))
        model = ScriptedModel(["Here you go: {not json", '```json\n{"screens": [{"name": "x", '
                               '"text": ["(bad"]}]}\n```', "```json\n%s\n```" % good] + [good] * 3)
        result = run_agent(self.folder, model, rounds=4, say=lambda line: None)
        self.assertFalse(result.rounds[0].rules)
        self.assertTrue(result.rounds[1].problem)
        self.assertIn("(bad", result.rounds[1].problem)
        self.assertEqual(result.rules["game"], "Test Game")
        self.assertLessEqual(result.score, result.draft_score)
        self.assertIn("cannot be used", model.seen[2][-1].text)
        with open(os.path.join(self.folder, "agent", "rules.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["game"], "Test Game")
        self.assertTrue(os.path.exists(os.path.join(self.folder, "agent", "log.md")))

    def test_a_folder_without_read_text_says_what_to_do(self):
        os.remove(os.path.join(self.folder, "ocr.jsonl"))
        with self.assertRaises(AgentError) as caught:
            run_agent(self.folder, ScriptedModel([]), say=lambda line: None)
        self.assertIn("gamedecon run", str(caught.exception))

    def test_rules_are_found_in_the_answer(self):
        self.assertEqual(extract_rules('Sure.\n```json\n{"game": "A"}\n```\nDone.'), {"game": "A"})
        self.assertEqual(extract_rules('{"game": "B"}'), {"game": "B"})

    def test_unknown_models_are_refused(self):
        with self.assertRaises(AgentError):
            make_model("gpt")


class _Stub(http.server.BaseHTTPRequestHandler):
    """Answers like Ollama's /api/chat or Anthropic's /v1/messages and keeps the request."""
    requests = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Stub.requests.append((self.path, dict(self.headers), body))
        if self.path.startswith("/api/chat"):
            answer = {"message": {"role": "assistant", "content": "ollama says hi"}}
        else:
            answer = {"id": "msg_1", "type": "message", "role": "assistant",
                      "model": body["model"], "stop_reason": "end_turn", "stop_sequence": None,
                      "content": [{"type": "text", "text": "claude says hi"}],
                      "usage": {"input_tokens": 1, "output_tokens": 1}}
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        """Quiet."""


class BackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.image = os.path.join(tempfile.mkdtemp(prefix="gamedecon-img-"), "frame.png")
        with open(cls.image, "wb") as handle:
            handle.write(b"\x89PNG fake")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(os.path.dirname(cls.image))

    def setUp(self):
        _Stub.requests.clear()

    def test_ollama_request(self):
        answer = OllamaModel("qwen3-vl:8b", host=self.url).respond(
            "system text", [Message("user", "look", [self.image])])
        self.assertEqual(answer, "ollama says hi")
        path, _, body = _Stub.requests[0]
        self.assertEqual(path, "/api/chat")
        self.assertEqual(body["model"], "qwen3-vl:8b")
        self.assertEqual(body["messages"][0], {"role": "system", "content": "system text"})
        self.assertEqual(len(body["messages"][1]["images"]), 1)
        self.assertFalse(body["stream"])

    @unittest.skipUnless(HAVE_ANTHROPIC, "the anthropic package is not installed")
    def test_claude_request(self):
        saved = {key: os.environ.get(key) for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY")}
        os.environ["ANTHROPIC_BASE_URL"] = self.url
        os.environ["ANTHROPIC_API_KEY"] = "test-key"
        try:
            answer = make_model("claude").respond("system text",
                                                  [Message("user", "look", [self.image])])
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.assertEqual(answer, "claude says hi")
        path, headers, body = _Stub.requests[0]
        self.assertTrue(path.startswith("/v1/messages"))
        self.assertEqual(body["model"], "claude-opus-5-5")
        self.assertEqual(body["output_config"], {"effort": "high"})
        self.assertEqual(body["fallbacks"], "default")
        self.assertIn("server-side-fallback-2026-07-01", headers.get("anthropic-beta", ""))
        content = body["messages"][0]["content"]
        self.assertEqual([block["type"] for block in content], ["image", "text"])


if __name__ == "__main__":
    unittest.main()


class DiscoverEdgeTest(unittest.TestCase):
    """GD-04 and GD-05: discover on an action game."""

    def scan(self):
        steps = []
        for level in range(1, 6):
            # Floating in-world numbers in the middle of the screen during play ...
            steps += [(0.25, ["Level %d" % level, str(10 + 7 * tick)]) for tick in range(16)]
            # ... and the result banner in the same place afterwards.
            steps += [(2, ["Level Completed!"])]
            steps += [(1, [variant]) for variant in ("Remove Ads", "Rernove Ads", "Remove Adz")]
        scan = load_script(steps)
        from gamedecon.model import Text
        for number, frame in enumerate(scan.frames[:40]):
            # A sign beside the track that moves across the screen.
            frame.texts.append(Text(s="COMPLETED.", x=0.1 + 0.02 * number, y=0.2 + 0.01 * number,
                                    w=0.1, h=0.03, conf=1.0))
        return scan

    def test_the_result_banner_is_proposed_even_where_numbers_float_by(self):
        found = discover(self.scan())
        wins = [candidate for candidate in found.screens if candidate.role_hint == "win"]
        self.assertEqual([candidate.texts[0] for candidate in wins], ["Level Completed!"])

    def test_misread_variants_of_one_text_are_one_candidate(self):
        found = discover(self.scan())
        ads = [candidate for candidate in found.screens if "Remove Ads" in candidate.texts]
        self.assertEqual(len(ads), 1)
        self.assertFalse(any("Rernove Ads" == candidate.texts[0] for candidate in found.screens))


class DiscoverDraftTest(unittest.TestCase):
    """B09-B11: discover on a match-3 recording."""

    def scan(self):
        steps = []
        for level in range(11, 16):
            # The home screen shows the next level on its button; the level label is not shown
            # during play.
            steps += [(2, ["PLAY", "Level %d" % level])]
            steps += [(1, ["Team Score: %d" % (66000 + 37 * level)])]
            steps += [(0.5, ["Super Hard!" if level % 2 else "Hard Level!"])]
            steps += [(6, ["Moves %d" % level]), (2, ["LEVEL COMPLETE!"])]
        return load_script(steps)

    def test_a_label_with_a_colon_is_not_a_timer(self):
        found = discover(self.scan())
        self.assertEqual([field_.kind for field_ in found.numbers if "Score" in field_.pattern],
                         ["currency"])
        self.assertNotIn("play", [screen["name"] for screen in draft_rules(found)["screens"]])

    def test_a_menu_that_shows_the_level_number_is_not_limited_to_frames_without_it(self):
        draft = draft_rules(discover(self.scan()))
        home = [screen for screen in draft["screens"] if screen["name"] == "home"]
        self.assertEqual(len(home), 1)
        self.assertNotIn("only_without_level", home[0])

    def test_difficulty_banners_with_extra_words_are_found(self):
        found = discover(self.scan())
        banners = sorted(group.pattern for group in found.texts if group.kind == "difficulty")
        self.assertEqual(banners, ["Hard Level!", "Super Hard!"])


class DiscoverPrivacyTest(unittest.TestCase):
    def test_an_email_address_on_screen_never_reaches_the_draft(self):
        # B08: a store sheet shows the account address.
        steps = [(10, ["Account: someone@example.com"]), (5, ["Level 1"]),
                 (2, ["LEVEL COMPLETE!"])]
        found = discover(load_script(steps))
        draft = json.dumps(draft_rules(found)) + discovery_report(found)
        self.assertNotIn("@", draft)

    def test_misread_variants_of_one_number_field_are_one_field(self):
        # B10: "Complete in # days to Qualify" read in many spellings became many counters.
        steps = []
        for day, spelling in enumerate(("Complete in %d days to Qualify",
                                        "Complete in %d days to Qualfy",
                                        "Cornplete in %d days to Qualify") * 3):
            steps += [(3, [spelling % (day + 2)]), (1, ["PLAY"])]
        found = discover(load_script(steps))
        self.assertEqual(len([n for n in found.numbers if "days" in n.pattern]), 1)
