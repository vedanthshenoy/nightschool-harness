"""Claude Code as the teacher. Every call is headless, has no tools, and returns structured JSON.

Roles are separate calls with separate knowledge: the examiner sees the reference solution and writes hidden tests;
the builder and repairer never see those tests, the reference, or the held-out variants.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .capture import TEACHER_FLAG

S = {"type": "string"}
FILES = {"type": "array", "items": {"type": "object", "properties": {"path": S, "content": S}, "required": ["path", "content"]}}


def obj(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props)}


SLOTS = {"type": "array", "items": {"type": "object", "required": ["name", "question", "risk"], "properties": {
    "name": {**S, "description": "snake_case"}, "question": S, "default": S, "guess": S, "risk": {"enum": ["low", "high"]}}}}
CASE = obj(id={**S, "description": "short kebab-case name"}, prompt=S, files=FILES, reference=FILES, test=S,
           stated_slots={"type": "array", "items": S})


WRONG = obj(name=S, edits={"type": "array", "items": {"type": "object", "required": ["path"], "properties": {
    "path": S, "old": S, "new": S, "delete": {"type": "boolean"}}}})


class UsageLimit(RuntimeError):
    pass


class TeacherError(RuntimeError):
    pass


class TeacherOff(RuntimeError):
    """Raised if anything calls Claude while the harness is being confirmed offline."""


def claude_exe() -> str:
    npm = Path(os.environ.get("APPDATA", "")) / "npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
    exe = str(npm) if npm.exists() else shutil.which("claude")
    if not exe:
        raise TeacherError("Claude Code is not installed")
    return exe


_LIMIT = re.compile(r"(usage|session|weekly|rate|5-hour|opus|sonnet)[\w\s-]{0,20}limit|limit (reached|will reset)|out of (extra )?usage|\b429\b", re.I)

FORMAT = '''HARNESS FORMAT
The student is a ~4B local model. Each step is a fresh conversation containing: the system prompt (tool list + card.md), the
user's request, the decided details, the notes of earlier steps, a file listing, and the step goal. It replies with one JSON
action at a time and sees the result (cut to ~3500 characters). It has a 12k-token context, so steps and files must be small.

steps.yaml
  tools:                      # optional custom tools, implemented in tools.py
    tool_name: {desc: "one line", args: {path: string, n: integer}}     # types: string integer number boolean
  steps:
    - id: look                # an `auto` step calls a custom tool that takes no arguments, without the model;
      auto: tool_name         # its returned text becomes a note that every later step sees
    - id: write
      goal: |                 # short, concrete, imperative
      tools: [read_file, write_file, run]   # `finish` is always available
      max_turns: 10           # actions allowed
      check: check_fn         # optional function in checks.py, run when the student calls finish
      retries: 3              # failed checks tolerated
      auto_finish: true       # optional: run the check after every action that can change files and end the step as soon as it
                              # passes, without waiting for `finish`. Saves calls and stops the student from wandering on. The
                              # last action's result becomes the note. Not for the final step, whose summary the user reads.
      tries: 2                # if the step still fails: clean files, empty conversation, new random seed, start the step again
Built-in tools: list_files(), read_file(path,start), write_file(path,content), replace_text(path,old,new), run(cmd), finish(summary)

tools.py    plain functions named like the tool; return a short string. cwd is the task folder.
checks.py   def check_fn(brief) -> list[str]. brief maps detail name -> text: the default, or
            "X (stated in the request, so it wins; for everything else here: <default>)", so the first match in it is the valid one. Return [] if fine, otherwise specific,
            actionable problems the student can fix. Checks may run the student's script on small inputs they create in a
            temp directory, which is the best way to catch logic errors.
            A check runs on a throwaway copy of the folder: every file it writes or changes is discarded. Only files written by
            the student's actions or by tools in tools.py are delivered, so output files must come from one of those.
Both run on Linux, Python 3.12, standard library only, no network.

WHAT THIS STUDENT IS LIKE (measured)
- It writes a function of up to ~25 lines correctly most of the time. In a 100-line script it nearly always leaves 1-3 bugs.
- It fixes a bug only if the message names the exact line and the exact change. It cannot trace values: shown a KeyError or a
  "keys must be str" caused by a wrongly named loop variable, it re-submits the same code. Longer reasoning does not help, and
  neither does a fresh look at the same code (2 of 16 fixed).
- After saving a correct function it often does not stop: it goes on to write later parts (up to 4 wasted calls per step).
  auto_finish ends the step the moment the check passes.
- Starting over from clean files is cheap (about a minute) and often better than debugging.
- It copies a described data shape or signature faithfully, and follows short numbered instructions well.
So design steps that prevent bugs: one small function per step, with its exact signature, the exact shape of what it returns and one
tiny input -> output example, and a check that calls that function alone on small inputs and reports "called f(x): got A, expected B".
Prefer max_turns 5-8 with tries 3 over one long step. Assemble the pieces at the end, also with a check.

RULES
- It must work for every task of this kind: other domains, file names, column names and bad-data patterns. Never hardcode
  anything that belongs to one example.
- The student writes the deliverable. Tools inspect, test and explain; they must not generate the finished deliverable.
- Keep it lean. Put exact, mechanical work in code and judgment in the student's hands.'''


class Teacher:
    def __init__(self, log_dir: Path, model: str | None = None):
        self.dir, self.model, self.offline = Path(log_dir), model, False
        self.dir.mkdir(parents=True, exist_ok=True)
        self.calls = len(list(self.dir.glob("*.json")))
        self.out_tokens = sum((json.loads(p.read_text("utf8")).get("usage") or {}).get("output_tokens", 0) for p in self.dir.glob("*.json"))

    def call(self, role: str, prompt: str, schema: dict, timeout: int = 1500) -> dict:
        if self.offline:
            raise TeacherOff(f"{role} was called while Claude is switched off")
        argv = [claude_exe(), "-p", "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
                "--no-session-persistence", "--output-format", "json", "--json-schema", json.dumps(schema)]
        if self.model:
            argv += ["--model", self.model]
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDECODE")}
        env[TEACHER_FLAG] = "1"
        err = ""
        for attempt in range(3):
            with tempfile.TemporaryDirectory() as cwd:
                t = time.time()
                try:
                    p = subprocess.run(argv, input=prompt.encode("utf8"), capture_output=True, env=env, cwd=cwd, timeout=timeout)
                except subprocess.TimeoutExpired:
                    err = f"no answer in {timeout} s"
                    continue
            try:
                r = json.loads(p.stdout)
                r = r[-1] if isinstance(r, list) else r
            except (json.JSONDecodeError, IndexError):
                r = {"is_error": True, "result": (p.stdout + p.stderr).decode("utf8", "replace")[-1500:]}
            out = r.get("structured_output")
            self.calls += 1
            self.out_tokens += (r.get("usage") or {}).get("output_tokens", 0)
            (self.dir / f"{self.calls:03d}-{role}.json").write_text(json.dumps(
                {"role": role, "seconds": round(time.time() - t), "usage": r.get("usage"), "prompt": prompt,
                 "output": out, "error": None if out else r.get("result")}, indent=1, ensure_ascii=False), "utf8")
            if out and not r.get("is_error"):
                return out
            err = str(r.get("result"))
            if _LIMIT.search(err):
                raise UsageLimit(err[:300])
            time.sleep(10 * (attempt + 1))
        raise TeacherError(f"{role}: {err[:500]}")

    # ------------------------------------------------------------ roles

    def elephant(self, transcript: str, files_before: str, prefs: str = "") -> dict:
        return self.call("elephant", f'''You are the elephant: you hold the full memory of a finished Claude Code session and must write it down
for a goldfish, a small model that will redo this kind of task with no memory of the session.

Write:
- task: a short kebab-case name for this KIND of task.
- card: markdown, under 450 words. The goal; the steps that mattered; the conventions the result follows (file names, how it is
  invoked, output structure, sorting, rounding, how bad input is treated), stated precisely enough that two people would produce
  compatible results; and what "done" means. Describe the kind of task, so it still applies when the domain, file names and
  columns change, and say how names carry over to a new domain. Do not paste code from the session.
- slots: 3-7 details that requests of this kind often leave out. `default` is what Claude chose or the user accepted. Leave
  default empty only if no sensible default exists. risk is high only if a wrong guess would destroy something or give a
  substantially different result.

WHAT THIS USER USUALLY WANTS (from earlier corrections; use only what fits this kind of task, as slot defaults)
{prefs or "nothing recorded yet"}

FILES BEFORE THE SESSION
{files_before}

SESSION
{transcript}''', obj(task=S, card=S, slots=SLOTS))

    def revise_card(self, card: str, slots: list, reading: dict, transcript: str) -> dict:
        return self.call("revise-card", f'''A goldfish (a small model with no memory of the session) read only the task card below and a new request,
and said what it would do. Wherever it misunderstood, guessed, or asked something the card should answer, fix the card. Ignore
questions that do not matter. Keep it under 450 words, general across domains, and free of pasted code. Return the full card and slots.

CARD
{card}

SLOTS
{json.dumps(slots, indent=1)}

WHAT THE GOLDFISH SAID
{json.dumps(reading, indent=1, ensure_ascii=False)}

THE ORIGINAL SESSION (for facts)
{transcript[:40000]}''', obj(changes=S, card=S, slots=SLOTS))

    def tests_for_original(self, card: str, prompt: str, files: str, result: str, problem: str = "") -> dict:
        return self.call("examiner-original", f'''{_EXAM}
Write the hidden test for this ORIGINAL task. It must pass on the result shown and fail if nothing was done.

TASK CARD
{card}

REQUEST
{prompt}

STARTING FILES
{files}

ACCEPTED RESULT
{result}
{_again(problem)}''', obj(test=S))

    def variants(self, card: str, slots: list, prompt: str, files: str, n: int, taken: list[str], problem: str = "") -> list[dict]:
        return self.call("examiner-variants", f'''{_EXAM}
Write {n} new task(s) of the same kind as the original. Each has:
- a different domain with different file and column names, a similar size (under 80 rows or lines), and its own mix of messy input.
- a prompt in this user's voice: short, informal, missing details. At least one prompt should state one detail that overrides
  a default (for example an output name), in passing.
- `stated_slots`: names of the slots the prompt itself answers.
- `reference`: the complete correct result files (such as the script), following the card's conventions and the prompt.
- `test`: the hidden test.
Difficulty should match the original: no trick questions, nothing the card and prompt leave truly undecidable.
Do not reuse these topics: {", ".join(taken) or "none"}.

TASK CARD
{card}

SLOTS
{json.dumps(slots, indent=1)}

ORIGINAL REQUEST
{prompt}

ORIGINAL FILES
{files}
{_again(problem)}''', obj(cases={"type": "array", "items": CASE}))["cases"]

    def build(self, card: str, slots: list, prompt: str, files: str, problem: str = "") -> dict:
        return self.call("builder", f'''Build the first harness that lets a small local model do this kind of task alone. Return steps.yaml, and
tools.py and checks.py if they help. card.md and defaults.yaml already exist, do not return them.

{FORMAT}

card.md
{card}

DETAILS THE STUDENT DECIDES BEFORE STEP 1 (passed to checks as `brief`)
{json.dumps(slots, indent=1)}

EXAMPLE REQUEST
{prompt}

EXAMPLE FILES
{files}
{_again(problem)}''', obj(rationale=S, files=FILES))

    def repair(self, harness: str, gap: str, evidence: str, history: str, stuck: bool, problem: str = "") -> dict:
        push = ('''Three changes in a row did not help, so the current approach is not working. Change strategy: split the failing step
into smaller ones, add a tool that does the exact work the student keeps getting wrong, or turn a step into code.''' if stuck else
                "Make ONE focused change that fixes the root cause of that gap. Do not bundle unrelated edits.")
        return self.call("repair", f'''A small local model works with the harness below. A loop improves the harness until it meets a goal.

THE BIGGEST GAP TO THE GOAL NOW
{gap}

Read the evidence, find the root cause, and improve the harness. {push}

Return the full new content of every file you change (card.md, steps.yaml, tools.py, checks.py, defaults.yaml) and nothing else.
- The change is kept only if it gets closer to the goal. Correct results count first: a change that loses one correct run is
  rejected, whatever else it improves. Never weaken a check.
- It must help tasks of this kind in general, not just these examples.
- target_step: the id of the last step whose behaviour your change is meant to improve. It is replayed first, as a quick test.

{FORMAT}

CURRENT HARNESS
{harness}

CHANGES TRIED SO FAR
{history or "none"}

EVIDENCE (raw)
{evidence}
{_again(problem)}''', obj(diagnosis=S, change=S, target_step=S, files=FILES))

    def audit(self, card: str, cases: str, problem: str = "") -> list[dict]:
        return self.call("audit", f'''You check the checkers. Below are tasks with their request, accepted result and hidden test. For each task return:
- kinds: for EVERY test function its name and kind. "words" if it checks a detail the request itself states (a name, an order,
  what to do with bad rows), otherwise "result".
- wrong: 4 plausible WRONG results, the kind of mistake a small model makes and a user would be annoyed by: for example a line
  number off by one, an output file that was never written, one kind of bad row silently counted, a stated detail ignored.
  Each is the accepted result with 1-3 small edits: path, and either old/new (old occurs exactly once in that file) or delete: true.
  The edit must break something the request or the card decides. Do not list harmless differences.
A good hidden test fails on every one of them.

TASK CARD
{card}

{cases}
{_again(problem)}''', obj(cases={"type": "array", "items": obj(id=S, kinds={"type": "array", "items": obj(test=S, kind={"enum": ["words", "result"]})},
                                                               wrong={"type": "array", "items": WRONG})}))["cases"]

    def strengthen(self, card: str, case: str, missed: str, problem: str = "") -> dict:
        return self.call("strengthen", f'''{_EXAM}
The hidden test below lets wrong results pass. Return the complete test file with the gaps closed. Keep every existing test that is
right and keep their names. If one of the wrong results is actually acceptable under the request and the card, list its name in
`acceptable` instead of testing for it. kinds gives the kind of every test function: "words" if it checks a detail the request states,
otherwise "result".

TASK CARD
{card}

{case}

WRONG RESULTS THAT PASS
{missed}
{_again(problem)}''', obj(test=S, acceptable={"type": "array", "items": S}, kinds={"type": "array", "items": obj(test=S, kind={"enum": ["words", "result"]})}))

    def rule(self, sentence: str, card: str, cases: str, problem: str = "") -> dict:
        return self.call("rule", f'''{_EXAM}
The user has a personal rule for this kind of task. Turn it into ONE test file with 1-3 test functions that works for EVERY task of
this kind, whatever its file and column names. Besides the finished folder (the current directory) the test can read
/harness/given (the untouched input files) and /harness/reference (an accepted result for the same task, to learn names from).
The accepted results follow the rule unless you say otherwise in `conflict`.
Also return `wrong`: 2 results that break the rule, as small edits of the accepted result of the first task (old occurs exactly once).

THE RULE
{sentence}

TASK CARD
{card}

{cases}
{_again(problem)}''', obj(name={**S, "description": "short snake_case name"}, test=S, conflict=S, wrong={"type": "array", "items": WRONG}))


_EXAM = '''You are the examiner. You write hidden tests that decide whether a small model completed a task. The people building its
tooling will never see your tests.
Test format: one Python file, run with pytest on Linux, Python 3.12, standard library and pytest only, no network. The current
directory is a copy of the finished task folder. Use 4-8 independent test functions.
- Test behaviour, not wording: check only what the request and the task card decide. Be tolerant where they leave freedom.
- At least one test must replace the input with a different one of the same format (in tmp_path or in place) and rerun the
  deliverable, so a hardcoded answer fails.
- Use a tolerance for floats and give assertion messages that say what was expected and what was found.'''


def _again(problem: str) -> str:
    return f"\nYOUR PREVIOUS ANSWER WAS REJECTED. Fix this and return everything again:\n{problem[:4000]}" if problem else ""
