"""The goldfish: runs a harness step by step, starting from a fresh context at every step."""
from __future__ import annotations

import base64
import difflib
import json
import re
import time
from pathlib import Path

from . import intent, sandbox
from .harness import Harness, call_cmd
from .paths import write_json

OBS_CHARS = 3500
NOTE_CHARS = 1500
READ_ONLY = {"list_files", "read_file"}
SKIP = {"__pycache__", ".git", "node_modules", ".pytest_cache", ".claude"}


def clip(s: str, n: int = OBS_CHARS) -> str:
    return s if len(s) <= n else f"{s[:n * 2 // 3]}\n... [{len(s) - n} characters cut] ...\n{s[-n // 3:]}"


def listing(ws: Path, limit: int = 60) -> str:
    fs = sorted(p for p in ws.rglob("*") if p.is_file() and not SKIP & set(p.relative_to(ws).parts))
    lines = [f"{p.relative_to(ws).as_posix()} ({p.stat().st_size} bytes)" for p in fs[:limit]]
    return "\n".join(lines + ([f"... and {len(fs) - limit} more"] if len(fs) > limit else [])) or "(empty folder)"


def peek(ws: Path) -> str:
    """Listing plus the first lines of small text files: enough to settle most open questions."""
    out = [listing(ws)]
    for p in sorted(ws.iterdir()):
        if p.is_file() and p.suffix.lower() in (".csv", ".tsv", ".txt", ".md", ".json") and p.stat().st_size < 2_000_000:
            head = p.read_text("utf8", "replace").splitlines()[:4]
            out.append(f"--- {p.name}\n" + "\n".join(x[:200] for x in head))
    return clip("\n".join(out), 3000)


def _closest(text: str, old: str) -> str:
    """Show the real lines nearest to what the student tried to replace."""
    lines, want = text.splitlines(), old.strip().splitlines()
    if not want or not lines:
        return ""
    n = min(len(want), 12)
    best = max(range(len(lines)), key=lambda i: difflib.SequenceMatcher(None, "\n".join(lines[i:i + n]), "\n".join(want[:n])).quick_ratio())
    return f" The closest text, from line {best + 1}, is:\n" + "\n".join(lines[best:best + n])


class Student:
    def __init__(self, server, harness: Harness, ws: Path, trace: Path, *, seed: int = 0, deadline: float | None = None):
        self.s, self.h, self.ws, self.seed, self.deadline = server, harness, Path(ws), seed, deadline
        self.trace = Path(trace)
        self.trace.parent.mkdir(parents=True, exist_ok=True)
        self.trace.write_text("", "utf8")
        self.calls, self.hot, self.temp = 0, False, None
        self.stats = {"calls": 0, "prompt_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "seconds": 0.0}

    def log(self, kind: str, **kw) -> None:
        with open(self.trace, "a", encoding="utf8") as f:
            f.write(json.dumps({"t": round(time.time(), 2), "kind": kind, **kw}, ensure_ascii=False) + "\n")

    def ask(self, messages, schema, max_tokens) -> dict:
        r = self.s.chat(messages, schema, seed=self.seed * 1000 + self.calls, max_tokens=max_tokens,
                        temperature=0.8 if self.hot else self.temp)  # shake it out of repeating itself
        self.hot = False
        self.calls += 1
        t = r["timings"]
        self.stats["calls"] += 1
        self.stats["prompt_tokens"] += r["usage"].get("prompt_tokens", 0)
        self.stats["cached_tokens"] += t.get("cache_n", 0)
        self.stats["output_tokens"] += r["usage"].get("completion_tokens", 0)
        self.stats["seconds"] += r["seconds"]
        self.log("model", messages=messages, schema=schema, text=r["text"], finish=r["finish"], timings=t,
                 max_tokens=max_tokens)
        return r

    def make_brief(self, prompt: str, task: str) -> dict:
        if not self.h.slots:
            return {}
        files = peek(self.ws)
        filled = {}
        for k, slot in self.h.slots.items():
            r = self.ask(intent.slot_messages(slot, prompt, files), intent.SLOT_SCHEMA, 300)
            try:
                filled[k] = intent.slot_answer(json.loads(r["text"]))
            except json.JSONDecodeError:
                pass
        brief = intent.resolve(self.h.slots, filled, prompt, files, intent.profile_defaults(self.h.slots, task))
        self.log("brief", filled=filled, brief=brief)
        return brief

    def run(self, prompt: str, brief: dict, *, first: str | None = None, last: str | None = None, notes: list[str] | None = None) -> dict:
        """The whole harness, or only the steps from `first` to `last`, continuing in a folder saved by an earlier run."""
        self.log("start", prompt=prompt, assumptions=intent.assumptions(brief))
        notes, given = list(notes or []), self._files()
        summary = ""
        ids = [s["id"] for s in self.h.steps]
        for step in self.h.steps[ids.index(first) if first else 0:ids.index(last) + 1 if last else None]:
            self._save_point(step["id"], notes, given)
            if step.get("auto"):
                r = self._call(step["auto"], {})
                notes.append(f"[{step['id']}] {clip(r, 2500)}")
                self.log("auto", step=step["id"], result=r)
                continue
            start = self._files()
            for go in range(max(1, int(step.get("tries", 2)))):
                if go:  # forget the failed attempt completely: clean files, empty conversation, more variety
                    self._restore(start)
                    self.temp = 0.7
                    self.log("restart", step=step["id"], attempt=go + 1)
                ok, summary = self._step(step, prompt, brief, notes)
                self.log("step_end", step=step["id"], ok=ok, summary=summary)
                if ok or summary == "deadline reached":
                    break
            self.temp = None
            if not ok:
                return {"completed": False, "failed_step": step["id"], "reason": summary, **self.stats}
            notes.append(f"[{step['id']}] {summary[:NOTE_CHARS]}")
        return {"completed": True, "message": summary, **self.stats}

    def _save_point(self, step: str, notes: list[str], given: dict) -> None:
        """What the folder looks like before this step, as the difference from the start. Lets a changed step be tried on its own."""
        now = self._files()
        new = {p.relative_to(self.ws).as_posix(): base64.b64encode(d).decode() for p, d in now.items() if given.get(p) != d}
        if sum(map(len, new.values())) < 3_000_000:
            write_json(self.trace.parent / "points" / f"{step}.json",
                       {"notes": notes, "files": new, "gone": [p.relative_to(self.ws).as_posix() for p in given if p not in now]})

    def resume(self, point: dict) -> list[str]:
        for rel in point["gone"]:
            sandbox.safe_path(self.ws, rel).unlink(missing_ok=True)
        for rel, data in point["files"].items():
            p = sandbox.safe_path(self.ws, rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(base64.b64decode(data))
        return point["notes"]

    def _files(self) -> dict:
        return {p: p.read_bytes() for p in self.ws.rglob("*") if p.is_file() and not SKIP & set(p.relative_to(self.ws).parts)}

    def _restore(self, files: dict) -> None:
        for p in self._files().keys() - files.keys():
            p.unlink()
        for p, data in files.items():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    def _step(self, step: dict, prompt: str, brief: dict, notes: list[str]) -> tuple[bool, str]:
        tools = ", ".join(self.h.step_tools(step))
        user = f"USER REQUEST\n{prompt}\n"
        if brief:
            user += f"\nDECIDED DETAILS\n{intent.render(brief)}\n"
        if notes:
            user += "\nNOTES FROM EARLIER STEPS\n" + "\n".join(notes) + "\n"
        user += f"\nFILES NOW\n{listing(self.ws)}\n\nCURRENT STEP: {step['id']}\n{step['goal']}\nAllowed tools: {tools}"
        base = [{"role": "system", "content": self.h.system_prompt()}, {"role": "user", "content": user}]
        turns: list[dict] = []
        schema, check_fails, last = self.h.action_schema(step), 0, None
        max_turns = int(step.get("max_turns", 10))
        for n in range(max_turns):
            if self.deadline and time.time() > self.deadline:
                return False, "deadline reached"
            self._fit(base, turns)
            r = self.ask(base + turns, schema, int(step.get("max_tokens", 3000)))
            try:
                act = json.loads(r["text"])
                name, args = act["tool"], act["args"]
            except (json.JSONDecodeError, KeyError, TypeError):
                turns += [{"role": "assistant", "content": r["text"][:500] or "(empty)"},
                          {"role": "user", "content": "That reply was cut off before the JSON ended. Do less in one action."}]
                continue
            if name == "finish":
                problems = self._check(step, brief)
                if not problems:
                    return True, args.get("summary", "")
                check_fails += 1
                if check_fails > int(step.get("retries", 3)):
                    return False, "check kept failing: " + "; ".join(problems)[:800]
                obs = "Not finished. Fix these problems, then finish again:\n- " + "\n- ".join(problems)
            else:
                key = json.dumps([name, args], sort_keys=True)
                obs = self._call(name, args)
                if key == last and name != "run":
                    obs = "You just did exactly this. Do something different.\n" + obs
                last = key
                if step.get("auto_finish") and step.get("check") and name not in READ_ONLY and not self._check(step, brief):
                    self.log("action", step=step["id"], tool=name, args=args, thought=act.get("thought"), result=obs)
                    return True, clip(obs, NOTE_CHARS)
            left = max_turns - n - 1
            obs = clip(obs) + (f"\n({left} actions left in this step)" if left <= 3 else "")
            self.log("action", step=step["id"], tool=name, args=args, thought=act.get("thought"), result=obs)
            turns += [{"role": "assistant", "content": r["text"]}, {"role": "user", "content": obs}]
        if step.get("check") and not self._check(step, brief):  # the work is right, only the word "finish" is missing
            self.log("late_finish", step=step["id"])
            return True, self._summary(base + turns)
        return False, f"used all {max_turns} actions without finishing"

    def _summary(self, messages: list[dict]) -> str:
        r = self.ask(messages + [{"role": "user", "content": "The step is done and its check passes. Summarise it in 1-3 sentences, true facts only."}],
                     {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}, 400)
        try:
            return json.loads(r["text"])["summary"]
        except (json.JSONDecodeError, KeyError, TypeError):
            return "Done."

    def _fit(self, base: list[dict], turns: list[dict]) -> None:
        """Keep room for the reply. ~3 characters per token is pessimistic for code and English."""
        room = (self.s.ctx - 3200) * 3
        while len(turns) > 2 and sum(len(m["content"]) for m in base + turns) > room:
            del turns[:2]

    def _check(self, step: dict, brief: dict) -> list[str]:
        if not step.get("check"):
            return []
        plain = {k: v["value"] for k, v in brief.items()}
        r = sandbox.run(self.ws, call_cmd("checks", step["check"], {"brief": plain}), harness=self.h.root, sync=False)
        m = re.search(r"^@@(.*)$", r.out, re.M)
        try:
            return [str(x)[:600] for x in json.loads(m.group(1))] if r.ok and m else \
                [f"(the check itself crashed) {r.out[-700:]}"]
        except (json.JSONDecodeError, TypeError):
            return ["(the check returned something unreadable)"]

    def _call(self, name: str, args: dict) -> str:
        try:
            if name == "list_files":
                return listing(self.ws)
            if name == "read_file":
                lines = sandbox.safe_path(self.ws, args["path"]).read_text("utf8", "replace").splitlines()
                a = max(1, int(args["start"]))
                more = f"\n... {len(lines) - a - 119} more lines" if len(lines) > a + 119 else ""
                return "\n".join(x[:400] for x in lines[a - 1:a + 119]) + more or "(empty)"
            if name == "write_file":
                p = sandbox.safe_path(self.ws, args["path"])
                p.parent.mkdir(parents=True, exist_ok=True)
                if p.exists() and p.read_text("utf8", "replace") == args["content"]:
                    self.hot = True
                    return ("NOTHING CHANGED: the file already had exactly this content, so any problem is still there. Find the lines that "
                            "cause it and change those with replace_text.")
                p.write_text(args["content"], "utf8", newline="\n")
                return f"Wrote {args['path']} ({len(args['content'])} characters)."
            if name == "replace_text":
                p = sandbox.safe_path(self.ws, args["path"])
                t = p.read_text("utf8")
                n = t.count(args["old"]) if args["old"] else 0
                if args["old"] == args["new"]:
                    self.hot = True
                    return "NOTHING CHANGED: old and new are the same text."
                if n != 1:
                    return f"Not changed: the old text occurs {n} times, it must occur exactly once." + (_closest(t, args["old"]) if n == 0 else
                                                                                                         " Include a neighbouring line.")
                p.write_text(t.replace(args["old"], args["new"]), "utf8", newline="\n")
                return "Replaced."
            cmd = args["cmd"] if name == "run" else call_cmd("tools", name, args)
            r = sandbox.run(self.ws, cmd, harness=self.h.root)
            return ("TIMED OUT\n" if r.timed_out else "" if r.ok else f"FAILED (exit {r.code})\n") + (r.out.strip() or "(no output)")
        except (OSError, ValueError, UnicodeError) as e:
            return f"Error: {e}"
