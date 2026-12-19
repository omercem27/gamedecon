"""The rules agent: a model looks at the recording and writes the rules file.

The split of work is what keeps the numbers trustworthy: **the model never produces a
number**. It only writes the rules (which text means which screen, where the counters are).
The deterministic pipeline does all the reading and counting, and every number stays
traceable to a frame. The loop:

1. Discovery (no model): what texts appear where and when, which numbers change and how,
   a draft rules file, and one picture per screen candidate (`discover.py`).
2. The model gets the discovery, the draft, the pictures and the rules format, and answers
   with a complete rules file.
3. The rules are checked (`parse_rules`: every problem in plain words) and tried on the
   whole recording in memory (`assess`: attempts, coin changes, coverage, unmatched texts).
4. The model gets that feedback and improves the rules; the best version so far is kept.
   This repeats until nothing the rules could fix is left, or the rounds run out.

The result is a rules file plus `agent/log.md`. The owner then runs `analyze` and checks the
few places the coverage report lists. Blocker icons are cut by the owner (`gamedecon frame
--board-cell`): the model is told not to declare blockers.

Models: Claude through the Anthropic API (`--model claude`, needs `pip install anthropic`
and an API sign-in), or a free local model through Ollama (`--model ollama:<name>`). A
third way needs no model setup at all: Claude Code follows the same procedure with the
skill in `.claude/skills/gamedecon-rules/`.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from .assess import Assessment, assess, assessment_report
from .data import load_scan
from .discover import discover, discovery_report, draft_rules, example_frames
from .rules import RulesError, parse_rules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE_RULES = os.path.join(ROOT, "examples", "rules.example.json")
AGENT_FOLDER = "agent"
DEFAULT_ROUNDS = 4
MAX_IMAGES = 16                      # pictures sent with the first message
CLAUDE_MODEL = "claude-opus-5-5"
CLAUDE_MAX_TOKENS = 16000
CLAUDE_EFFORT = "high"
OLLAMA_HOST = "http://localhost:11434"
OLLAMA_TIMEOUT_S = 600
JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.S)

Say = Callable[[str], None]


class AgentError(Exception):
    """The agent cannot go on. The message says what went wrong and what to do."""


# --- Messages -----------------------------------------------------------------------------

@dataclass
class Message:
    """One message of the conversation: text, and pictures (paths) for the first one."""
    role: str                          # "user" or "assistant"
    text: str
    images: List[str] = field(default_factory=list)


class Model:
    """A model that answers a conversation with text."""
    name = "model"

    def respond(self, system: str, messages: Sequence[Message]) -> str:
        raise NotImplementedError


def _image_base64(path: str) -> str:
    with open(path, "rb") as handle:
        return base64.standard_b64encode(handle.read()).decode("ascii")


def _media_type(path: str) -> str:
    return "image/png" if path.lower().endswith(".png") else "image/jpeg"


class ClaudeModel(Model):
    """Claude through the Anthropic API (paid; `pip install anthropic`, then sign in)."""

    def __init__(self, model: str = CLAUDE_MODEL) -> None:
        try:
            import anthropic
        except ImportError:
            raise AgentError("The Claude model needs the Anthropic SDK. Install it with: "
                             "python3 -m pip install --user anthropic")
        self.anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.model = model
        self.name = model

    def respond(self, system: str, messages: Sequence[Message]) -> str:
        payload = []
        for message in messages:
            content: List[Dict[str, object]] = []
            for path in message.images:
                content.append({"type": "image", "source": {
                    "type": "base64", "media_type": _media_type(path),
                    "data": _image_base64(path)}})
            content.append({"type": "text", "text": message.text})
            payload.append({"role": message.role, "content": content})
        try:
            # On a policy decline the API re-runs the request on a fallback model.
            response = self.client.beta.messages.create(
                model=self.model, max_tokens=CLAUDE_MAX_TOKENS, system=system, messages=payload,
                output_config={"effort": CLAUDE_EFFORT},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except self.anthropic.AuthenticationError:
            raise AgentError("The Anthropic API did not accept the sign-in. Run `ant auth login` "
                             "(or set ANTHROPIC_API_KEY) and try again.")
        except self.anthropic.RateLimitError:
            raise AgentError("The Anthropic API is rate limiting this account; wait a minute "
                             "and run the same command again.")
        except self.anthropic.APIStatusError as error:
            raise AgentError("The Anthropic API answered with an error (%s): %s"
                             % (error.status_code, error.message))
        except self.anthropic.APIConnectionError:
            raise AgentError("Cannot reach the Anthropic API. Check the internet connection.")
        if response.stop_reason == "refusal":
            raise AgentError("The model declined this request.")
        return "".join(block.text for block in response.content if block.type == "text")


class OllamaModel(Model):
    """A free local model through Ollama (https://ollama.com), for example a Qwen-VL model.

    Runs on the Mac, costs nothing, needs no account; it is slower and less reliable than
    Claude at this task, which the assess loop and the coverage report make visible.
    """

    def __init__(self, model: str, host: str = OLLAMA_HOST) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.name = "ollama:" + model

    def respond(self, system: str, messages: Sequence[Message]) -> str:
        payload = [{"role": "system", "content": system}]
        for message in messages:
            entry: Dict[str, object] = {"role": message.role, "content": message.text}
            if message.images:
                entry["images"] = [_image_base64(path) for path in message.images]
            payload.append(entry)
        body = json.dumps({"model": self.model, "messages": payload, "stream": False}).encode()
        request = urllib.request.Request(self.host + "/api/chat", data=body,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=OLLAMA_TIMEOUT_S) as answer:
                data = json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            raise AgentError("Ollama answered with an error (%s). Is the model %r pulled? Run: "
                             "ollama pull %s" % (error.code, self.model, self.model))
        except (urllib.error.URLError, OSError):
            raise AgentError("Cannot reach Ollama at %s. Install it from https://ollama.com and "
                             "start it, then run: ollama pull %s" % (self.host, self.model))
        return str(data.get("message", {}).get("content", ""))


def make_model(spec: str) -> Model:
    """`claude`, `claude:<model id>` or `ollama:<model name>`."""
    kind, _, name = spec.partition(":")
    if kind == "claude":
        return ClaudeModel(name or CLAUDE_MODEL)
    if kind == "ollama" and name:
        return OllamaModel(name)
    raise AgentError("Unknown model %r. Use claude, claude:<model id> or ollama:<model name> "
                     "(for example ollama:qwen2.5vl:7b)." % spec)


# --- Prompts ------------------------------------------------------------------------------

SYSTEM_PROMPT = """You write the rules file for GameDecon, a tool that turns screen recordings of \
mobile games into a level-by-level deconstruction. GameDecon reads the text on every frame with \
OCR; your rules tell it which texts mean which screen, where the level number and counters are, \
and which boosters exist. GameDecon then does all the counting itself: you never report numbers, \
only rules.

What matters:
- Correctness over coverage. A wrong rule silently produces wrong numbers; a missing rule only \
leaves time unmatched, which the coverage report shows. Only use texts that appear in the \
discovery or the pictures, exactly as read.
- Roles carry the meaning: win_screens, fail_screens, menu_screens, shop_screens, ad_screens, \
overlay_screens (popups during a level), continue_screens (paid continue offers), play_screens. \
Every result banner must be in win_screens or fail_screens.
- Screen rules are checked top to bottom, first match wins. Give every screen rule a "box" \
(x1, y1, x2, y2 as fractions of the screen, origin top-left) with about 0.03 margin around its \
text. Patterns are case-insensitive regular expressions; anchor whole-text patterns with ^ and $.
- Counters: kind "currency" for coins or gems (their changes become the economy), "timer" with \
"format": "m:ss" for a level timer. Boosters: name, type (Gameplay or Pre-Level), count_box and \
count_pattern "x?\\\\s*({number})" when a count is shown, overlay_text and overlay_box when an \
activation text is shown, price when the economy shows a drop of a fixed amount when it is used.
- Difficulty labels must be "Hard" or "Very Hard" (default "Normal").
- Do not declare "blockers": their icons are cut by the owner afterwards. You may declare \
"board" with a box that contains the whole board and nothing else.
- Keep the rules general: they must work for the whole game, not only this recording.

Answer with the complete rules file as one JSON object in a ```json code block, then at most \
five short lines on what you changed and what remains uncertain.

The format, as a complete example for another game:
"""


def _example_rules() -> str:
    with open(EXAMPLE_RULES, encoding="utf-8") as handle:
        example = json.load(handle)
    example.pop("blockers", None)
    return json.dumps(example, indent=1)


def first_message(report: str, draft: Dict[str, object], pictures: Sequence[str]) -> str:
    captions = "\n".join("Picture %d: %s" % (number, os.path.basename(path))
                         for number, path in enumerate(pictures, 1))
    return ("Discovery of the recording (from the OCR text, no model involved):\n\n%s\n\n"
            "A draft rules file written from it (screen roles guessed from generic words only):\n"
            "```json\n%s\n```\n\nThe pictures are example frames, named <video>_<milliseconds>:\n"
            "%s\n\nWrite the best rules file you can." % (report, json.dumps(draft, indent=1),
                                                         captions))


def feedback_message(problem: str, report: str) -> str:
    if problem:
        return ("These rules cannot be used:\n%s\n\nFix them and answer with the complete "
                "rules file again." % problem)
    return ("GameDecon analysed the whole recording with these rules:\n\n%s\n\nImprove the rules "
            "where this shows a problem they can fix (unmatched texts, results without play, "
            "unreadable counters, wrong labels). If nothing is left to fix, answer with the same "
            "rules." % report)


def extract_rules(text: str) -> Dict[str, object]:
    """The JSON object of the model's answer."""
    match = JSON_BLOCK.search(text)
    candidate = match.group(1) if match else text[text.find("{"):text.rfind("}") + 1]
    try:
        data = json.loads(candidate)
    except ValueError as error:
        raise RulesError(["the answer did not contain a valid JSON object (%s)" % error])
    if not isinstance(data, dict):
        raise RulesError(["the answer's JSON is not an object"])
    return data


# --- The loop -----------------------------------------------------------------------------

@dataclass
class Round:
    number: int
    rules: Optional[Dict[str, object]]
    problem: str = ""
    score: Optional[float] = None
    rule_problems: Optional[int] = None


@dataclass
class AgentResult:
    rules: Dict[str, object]
    rules_path: str
    score: float
    rounds: List[Round]
    draft_score: float


def _write_json(path: str, data: object) -> None:
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
        handle.write("\n")
    os.replace(path + ".tmp", path)


def _try(rules: Dict[str, object], scan_path: str, base_dir: str) -> "tuple":
    """Check and assess rules; returns (assessment or None, problem text)."""
    try:
        parsed = parse_rules(rules, base_dir=base_dir)
    except RulesError as error:
        return None, str(error)
    return assess(load_scan(scan_path), parsed), ""


def run_agent(out_dir: str, model: Model, rounds: int = DEFAULT_ROUNDS, game: str = "",
              rules_out: str = "", say: Say = print) -> AgentResult:
    """Write a rules file for the recording read into `out_dir` (see the module docstring)."""
    ocr = os.path.join(out_dir, "ocr.jsonl")
    if not os.path.exists(ocr):
        raise AgentError("There is no read text in %s. First run: python3 -m gamedecon run "
                         "VIDEO --out %s" % (out_dir, out_dir))
    folder = os.path.join(out_dir, AGENT_FOLDER)
    os.makedirs(folder, exist_ok=True)
    scan = load_scan(ocr)
    found = discover(scan)
    draft = draft_rules(found, game)
    report = discovery_report(found)
    pictures = example_frames(scan, found, os.path.join(folder, "frames"))[:MAX_IMAGES]
    draft_result, _ = _try(draft, ocr, ROOT)
    draft_score = draft_result.score if draft_result else float("inf")
    say("Discovery: %d screen candidates, %d changing numbers; the draft scores %g."
        % (len(found.screens), len(found.numbers), draft_score))
    system = SYSTEM_PROMPT + _example_rules()
    conversation = [Message("user", first_message(report, draft, pictures), pictures)]
    best_rules, best_score = draft, draft_score
    history: List[Round] = []
    for number in range(1, rounds + 1):
        say("Round %d: asking %s ..." % (number, model.name))
        answer = model.respond(system, conversation)
        conversation.append(Message("assistant", answer))
        try:
            rules = extract_rules(answer)
            result, problem = _try(rules, ocr, ROOT)
        except RulesError as error:
            rules, result, problem = None, None, str(error)
        entry = Round(number, rules, problem)
        if result is not None:
            entry.score, entry.rule_problems = result.score, result.rule_problems
            say("  score %g, %d problems the rules could fix" % (result.score,
                                                                 result.rule_problems))
            # On a tie the model's rules win over the draft: they name things.
            if result.score <= best_score:
                best_rules, best_score = rules, result.score  # type: ignore[assignment]
        else:
            say("  the rules were not valid; asking for a fix")
        history.append(entry)
        if result is not None and result.rule_problems == 0:
            break
        conversation.append(Message("user", feedback_message(
            problem, assessment_report(result) if result else "")))
    target = rules_out or os.path.join(folder, "rules.json")
    _write_json(target, best_rules)
    _write_log(os.path.join(folder, "log.md"), model.name, draft_score, history, best_score,
               target)
    say("Best rules (score %g, the draft scored %g) written to %s" % (best_score, draft_score,
                                                                       target))
    return AgentResult(best_rules, target, best_score, history, draft_score)


def _write_log(path: str, model: str, draft_score: float, history: Sequence[Round],
               best: float, target: str) -> None:
    lines = ["# Rules agent", "", "Model: %s" % model, "Draft score: %g" % draft_score, "",
             "| Round | Valid | Score | Problems the rules could fix |", "|---:|---|---:|---:|"]
    for entry in history:
        lines.append("| %d | %s | %s | %s |" % (
            entry.number, "no" if entry.problem else "yes",
            "-" if entry.score is None else "%g" % entry.score,
            "-" if entry.rule_problems is None else entry.rule_problems))
    lines += ["", "Best score: %g, saved to %s" % (best, target), "",
              "Next: run `python3 -m gamedecon analyze --out <folder> --rules %s`, read the "
              "coverage report and check two or three contact sheets. Cut blocker icons with "
              "`python3 -m gamedecon frame ... --board-cell ROW,COL` and add them to the rules."
              % target]
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    os.replace(path + ".tmp", path)
