"""What "done well" means for one task, and how close a harness is to it.

evals/<task>/goal.yaml    the goal. Yours to edit.
evals/<task>/rules/*.py   your own rules, written as plain sentences and turned into tests (`nightschool eval add`)

Hidden tests say whether the result is right. The evals here need no model and no Claude: they look at what the user would receive.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .paths import ROOT, read_json

EVALS = ROOT / "evals"
JUNK = {"__pycache__", ".pytest_cache", ".git", ".claude"}
WANTS = {"words": "every detail you stated was used", "questions": "no needless question", "message": "the final message is true",
         "clean": "no leftover code, stray files or edited inputs"}
TEMPLATE = """# The goal for `{task}`. Edit the numbers freely: the next night works towards them.
must:                  # without these a harness is not ready. A run counts only if the student finished it by itself.
  original: 3          # correct runs out of 3 on your original task
  unseen: 8            # correct runs out of 9 on tasks the harness builder never saw
want:                  # what the loop improves next, best first. Number = runs that may still get it wrong
  words: 0             # {words}
  questions: 0         # {questions}
  message: 0           # {message}
  clean: 0             # {clean}
  minutes: 5           # median minutes per run
stop_after: 4          # changes in a row that bring nothing
"""


@dataclass
class Goal:
    original: int = 3
    unseen: int = 8
    want: dict = field(default_factory=lambda: {**{k: 0 for k in WANTS}, "minutes": 5})
    stop_after: int = 4

    @classmethod
    def load(cls, task: str, root: Path | None = None) -> "Goal":
        p = (root or EVALS) / task / "goal.yaml"
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(TEMPLATE.format(task=task, **WANTS), "utf8")
        d = yaml.safe_load(p.read_text("utf8")) or {}
        unknown = set(d.get("want") or {}) - set(WANTS) - {"minutes"}
        if unknown:
            raise ValueError(f"{p}: unknown goal {sorted(unknown)}. Known: {', '.join([*WANTS, 'minutes'])}")
        m = d.get("must") or {}
        return cls(int(m.get("original", 3)), int(m.get("unseen", 8)), dict(d.get("want") or {}), int(d.get("stop_after", 4)))

    def gaps(self, runs: list) -> list[tuple[str, str]]:
        """What still misses the goal, most important first: (name, plain sentence). `runs` are gate.Score objects."""
        n, out = len(runs), []
        bad = sum(not s.full for s in runs)
        if bad:
            out.append(("correct", f"{bad} of {n} runs did not deliver a fully correct result"))
        for k, allowed in self.want.items():
            if k == "minutes":
                mid = statistics.median(s.minutes for s in runs) if runs else 0
                if mid > allowed:
                    out.append((k, f"the median run takes {mid:.1f} minutes, the goal is {allowed}"))
            elif (bad := sum(k in s.faults for s in runs)) > allowed:
                out.append((k, f"{bad} of {n} runs miss: {WANTS[k]}"))
        return out


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf8")).hexdigest()[:16]


# ---- evals on a finished folder

def _files(root: Path) -> dict[str, Path]:
    return {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file() and not JUNK & set(p.relative_to(root).parts)} if root.exists() else {}


def _leftovers(src: str) -> list[str]:
    """Code in a Python file that nothing uses."""
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"does not parse: {e.msg}, line {e.lineno}"]
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    used |= {n.value.id for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    out, seen = [], set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if n.name in seen:
                out.append(f"{n.name} is defined twice")
            elif n.name not in used:
                out.append(f"{n.name} is never used")
            seen.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)) and getattr(n, "module", "") != "__future__":
            for a in n.names:
                name = (a.asname or a.name).split(".")[0]
                if name not in used and name != "*":
                    out.append(f"import {name} is never used")
                if ("import", name) in seen:
                    out.append(f"import {name} appears twice")
                seen.add(("import", name))
    return out


def clean(ws: Path, given: Path, reference: Path) -> list[str]:
    have, had, ref, out = _files(ws), _files(given), _files(reference), []
    for rel, p in have.items():
        if rel not in had and rel not in ref:
            out.append(f"{rel} is a stray file")
        elif rel in had and rel not in ref and p.read_bytes() != had[rel].read_bytes():
            out.append(f"{rel}, an input file, was changed")
        elif rel in had and rel in ref and ref[rel].read_bytes() == had[rel].read_bytes() and p.read_bytes() != had[rel].read_bytes():
            out.append(f"{rel}, an input file, was changed")
        if rel.endswith(".py") and rel not in had:
            fine = set(_leftovers(ref[rel].read_text("utf8", "replace"))) if rel in ref else set()  # allowed if the accepted result has it too
            out += [f"{rel}: {x}" for x in _leftovers(p.read_text("utf8", "replace")) if x not in fine]
    out += [f"{rel}, an input file, was deleted" for rel in had if rel not in have and (rel in ref or not ref)]
    return out


_NUM = re.compile(r"(?<![\w.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.])-?\d+(?:\.\d+)?(?![\w])")


def _numbers(text: str) -> set[float]:
    return {round(abs(float(x.replace(",", ""))), 6) for x in _NUM.findall(text)}


def message(text: str, ws: Path, observed: str) -> list[str]:
    """Every number and file the message names must exist in the delivered files or in something a tool really printed."""
    if len(text.strip()) < 20:
        return ["there is no useful final message"]
    files = _files(ws)
    known = _numbers(observed + "\n" + "\n".join(p.read_text("utf8", "replace") for p in files.values() if p.stat().st_size < 2_000_000))
    # Small whole numbers are counts and list positions. They are right or wrong in ways this cannot judge.
    out = [f"the number {x:g} appears nowhere in the files or tool output" for x in sorted(_numbers(text)) if (x >= 100 or x != int(x)) and x not in known]
    names = {p.name for p in files.values()}
    for f in sorted(set(re.findall(r"(?<![\w\[/.])[\w-]+\.(?:py|json|csv|txt|md|html|js|sh)\b", text))):
        if f not in names and f not in observed and not re.match(r"(input|output|other|data|your|new|file)", f, re.I):
            out.append(f"it names {f}, which does not exist")
    return out


def faults(run: Path, case: Path, score: dict) -> dict[str, list[str]]:
    """Everything wrong with one finished attempt apart from the hidden tests. Computed from disk, so old runs can be judged too."""
    out, info, meta = {}, score["info"], read_json(case / "meta.json") or {}
    asked, seen = [], []
    for line in open(run / "trace.jsonl", encoding="utf8"):
        if '"kind": "brief"' in line:
            asked = [k for k, v in json.loads(line)["brief"].items() if v["source"] == "ask"]
        elif '"kind": "action"' in line or '"kind": "auto"' in line:
            o = json.loads(line)
            if o.get("tool") != "finish":
                seen.append(str(o["result"]))
    failed = set(re.findall(r"^(?:FAILED|ERROR) \S+::(\w+)", score["detail"], re.M))
    if bad := sorted(t for t in failed if (meta.get("kinds") or {}).get(t) == "words"):
        out["words"] = [f"{t} failed" for t in bad]
    if asked:
        out["questions"] = [f"asked about {k}" for k in asked]
    if info.get("completed"):  # an unfinished run is already counted as a failure
        if bad := message(info.get("message", ""), run / "ws", "\n".join(seen)):
            out["message"] = bad
        if bad := clean(run / "ws", case / "files", case / "reference"):
            out["clean"] = bad
    return out


# ---- where the time goes

def time_report(runs: list[Path], top: int = 12) -> str:
    """Output tokens per step and the replies that were wasted, over several runs. 80% of the time is spent writing tokens."""
    per, calls, waste, cost = {}, {}, {}, {}
    for r in runs:
        n = 0
        for o in map(json.loads, open(r / "trace.jsonl", encoding="utf8")):
            if o["kind"] == "model":
                n = o["timings"].get("predicted_n", 0)
                continue
            if o["kind"] == "brief":
                continue
            if o["kind"] == "action":
                s = o["step"]
                per[s], calls[s] = per.get(s, 0) + n, calls.get(s, 0) + 1
                res = " ".join(o["result"].split())
                if re.match(r"NOT|Not|You just|Error|FAILED|TIMED|.{0,60}crashed", res) or "it crashed" in res[:200]:
                    k = (s, o["tool"], re.sub(r"'[^']*'|\"[^\"]*\"|\d+", "#", res)[:200])
                    waste[k], cost[k] = waste.get(k, 0) + 1, cost.get(k, 0) + n
            elif o["kind"] == "restart":
                k = (o["step"], "restart", "the step ran out of actions or its check kept failing")
                waste[k] = waste.get(k, 0) + 1
    m = max(1, len(runs))
    out = [f"Average per run, over {m} runs (the student writes about 34 tokens per second):"]
    out += [f"- {s}: {calls[s] / m:.1f} actions, {per[s] / m:.0f} output tokens" for s in per]
    out.append("\nWasted replies, all runs together (times, output tokens, step, tool, what came back):")
    out += [f"- {waste[k]}x, {cost.get(k, 0)} tokens, {k[0]}, {k[1]}: {k[2]}" for k in sorted(waste, key=lambda k: -cost.get(k, 0))[:top]]
    return "\n".join(out)
