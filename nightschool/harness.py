"""A harness: everything around the model for one kind of task.

  card.md        goal, conventions, what done means (shown to the student)
  steps.yaml     tools: {name: {desc, args}}   steps: [{id, goal, tools, max_turns, check} | {id, auto}]
  tools.py       functions behind the custom tools, run in the sandbox
  checks.py      check functions: fn(brief) -> list of problems, run in the sandbox
  defaults.yaml  slots: what to assume when the prompt does not say
"""
from __future__ import annotations

import ast
import json
import re
import shlex
from pathlib import Path

import yaml

BUILTIN = {
    "list_files": ("List the files in the task folder.", {}),
    "read_file": ("Read a text file, 120 lines at a time, from line `start` (1 = top).", {"path": "string", "start": "integer"}),
    "write_file": ("Create or overwrite a file with the full content.", {"path": "string", "content": "string"}),
    "replace_text": ("Replace one exact piece of text in a file.", {"path": "string", "old": "string", "new": "string"}),
    "run": ("Run a shell command in the task folder (Linux, python3).", {"cmd": "string"}),
    "finish": ("This step is done. Summarise in 1-3 sentences what the next step needs to know.", {"summary": "string"}),
}
FILES = ("card.md", "steps.yaml", "tools.py", "checks.py", "defaults.yaml")


class HarnessError(ValueError):
    pass


class Harness:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.card = self._read("card.md")
        spec = self._yaml("steps.yaml")
        if not isinstance(spec, dict) or not isinstance(spec.get("steps"), list) or not spec["steps"]:
            raise HarnessError("steps.yaml needs a non-empty `steps` list")
        self.steps = spec["steps"]
        self.custom = spec.get("tools") or {}
        self.slots = (self._yaml("defaults.yaml") or {}).get("slots") or {}
        self._validate()

    def _read(self, name: str) -> str:
        p = self.root / name
        return p.read_text("utf8") if p.exists() else ""

    def _yaml(self, name: str):
        try:
            return yaml.safe_load(self._read(name) or "{}")
        except yaml.YAMLError as e:
            raise HarnessError(f"{name} is not valid YAML: {e}") from e

    def _functions(self, name: str) -> set[str]:
        try:
            return {n.name for n in ast.parse(self._read(name)).body if isinstance(n, ast.FunctionDef)}
        except SyntaxError as e:
            raise HarnessError(f"{name} has a syntax error: {e}") from e

    def _validate(self) -> None:
        fns, checks = self._functions("tools.py"), self._functions("checks.py")
        for name, t in self.custom.items():
            if name in BUILTIN or not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", str(name)):
                raise HarnessError(f"bad or reserved tool name: {name}")
            if name not in fns:
                raise HarnessError(f"tool `{name}` has no function in tools.py")
            bad = [v for v in ((t or {}).get("args") or {}).values() if v not in ("string", "integer", "number", "boolean")]
            if bad:
                raise HarnessError(f"tool `{name}` has unsupported arg types: {bad}")
        ids = set()
        for s in self.steps:
            if not isinstance(s, dict) or not s.get("id") or s["id"] in ids:
                raise HarnessError("every step needs a unique id")
            ids.add(s["id"])
            if s.get("auto"):
                if s["auto"] not in self.custom:
                    raise HarnessError(f"step {s['id']}: auto tool `{s['auto']}` is not declared under tools")
                continue
            if not s.get("goal"):
                raise HarnessError(f"step {s['id']} has no goal")
            for t in s.get("tools") or []:
                if t not in BUILTIN and t not in self.custom:
                    raise HarnessError(f"step {s['id']}: unknown tool `{t}`")
            if s.get("check") and s["check"] not in checks:
                raise HarnessError(f"step {s['id']}: check `{s['check']}` is not in checks.py")
        for k, v in self.slots.items():
            if not isinstance(v, dict) or not v.get("question"):
                raise HarnessError(f"slot `{k}` needs at least a `question`")

    def tool_info(self, name: str) -> tuple[str, dict]:
        if name in BUILTIN:
            return BUILTIN[name]
        t = self.custom[name] or {}
        return t.get("desc", ""), t.get("args") or {}

    def step_tools(self, step: dict) -> list[str]:
        names = [t for t in (step.get("tools") or [t for t in BUILTIN if t != "finish"]) if t != "finish"]
        return names + ["finish"]

    def action_schema(self, step: dict) -> dict:
        """One branch per tool, so the student can only produce a well-formed call."""
        branches = []
        for name in self.step_tools(step):
            args = {k: {"type": t} for k, t in self.tool_info(name)[1].items()}
            branches.append({"type": "object", "additionalProperties": False, "required": ["thought", "tool", "args"],
                             "properties": {"thought": {"type": "string", "maxLength": 300}, "tool": {"const": name},
                                            "args": {"type": "object", "properties": args, "required": list(args),
                                                     "additionalProperties": False}}})
        return {"anyOf": branches}

    def system_prompt(self) -> str:
        """Identical for every step and every run of this harness, so the server can reuse its prompt cache."""
        names = [*BUILTIN, *self.custom]
        tools = "\n".join(f"- {n}({', '.join(self.tool_info(n)[1])}): {self.tool_info(n)[0]}" for n in names)
        s = ("You complete one step of a task in a folder. Reply with exactly one JSON action: "
             '{"thought", "tool", "args"}. After each action you see its result. Look before you write, and test '
             "what you write. Never invent results. Call finish only when the step's goal is met.\n\n"
             f"TOOLS (each step allows some of these)\n{tools}")
        return s + (f"\n\nTASK CARD\n{self.card.strip()}" if self.card.strip() else "")

    def text(self) -> str:
        return "\n\n".join(f"=== {n} ===\n{self._read(n)}" for n in FILES if (self.root / n).exists())


def call_cmd(module: str, fn: str, args: dict) -> str:
    """Shell command that calls a harness function inside the sandbox and prints its result."""
    code = (f"import json,sys,{module} as m\nr=m.{fn}(**json.loads(sys.argv[1]))\n"
            "print('\\n@@'+json.dumps(r) if not isinstance(r,str) else r)")
    return f"python3 -c {shlex.quote(code)} {shlex.quote(json.dumps(args))}"


BARE_STEPS = """steps:
  - id: do
    goal: Complete the user's request in this folder. Check your result before you finish.
    max_turns: 24
    tries: 1
"""


def write_bare(root: Path) -> Path:
    """The no-harness baseline: just the prompt and generic tools."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "steps.yaml").write_text(BARE_STEPS, "utf8")
    return root
