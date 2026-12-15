"""One night: task card -> goldfish check -> hidden tests -> harness -> attempt / repair until the student can do it alone."""
from __future__ import annotations

import json
import re
import shutil
import statistics
import time
from pathlib import Path

from . import capture, evals, gate, intent
from .gate import Card, Score
from .evals import EVALS
from .harness import Harness, HarnessError, write_bare
from .history import prefs_text
from .paths import DATA, HARNESSES, read_json, write_json, write_tree
from .sandbox import SandboxError
from .server import ServerDown
from .student import Student, clip, peek
from .teacher import TeacherError, UsageLimit

TRAIN_SEEDS = (1, 2)
CONFIRM_SEEDS = (11, 12, 13)
TEXT = {".py", ".js", ".ts", ".json", ".csv", ".tsv", ".txt", ".md", ".html", ".css", ".yaml", ".yml", ".toml", ".sql", ".sh", ".log", ".ini"}


class Deadline(RuntimeError):
    pass


def show_files(root: Path, per_file: int = 6000, total: int = 40000) -> str:
    out = []
    for p in sorted(x for x in Path(root).rglob("*") if x.is_file()):
        rel = p.relative_to(root).as_posix()
        out.append(f"--- {rel}\n" + (clip(p.read_text("utf8", "replace"), per_file) if p.suffix.lower() in TEXT
                                     else f"(binary, {p.stat().st_size} bytes)"))
    return capture.redact(clip("\n".join(out), total))


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:50] or "task"


class Night:
    def __init__(self, session: Path, teacher, server, *, deadline: float, say=print, student=Student, name: str | None = None):
        self.session, self.t, self.server, self.deadline, self._say, self.Student = Path(session), teacher, server, deadline, say, student
        self.meta = read_json(self.session / "session.json")
        self.task = name or self.meta.get("task")
        self.log_lines: list[str] = []

    # ---- bookkeeping

    def say(self, msg: str) -> None:
        msg = " ".join(msg.split()) if "\n" in msg else msg
        self._say(f"[{time.strftime('%H:%M:%S')}] {msg}")
        if self.task:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / "night.log", "a", encoding="utf8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

    @property
    def dir(self) -> Path:
        return DATA / "tasks" / self.task

    @property
    def out(self) -> Path:
        return HARNESSES / self.task

    @property
    def runs(self) -> Path:
        """Runs of different model profiles are never compared with each other: a faster model is not a better harness."""
        if getattr(self, "runs_root", None):
            return self.runs_root
        name = (getattr(self.server, "p", None) or {}).get("name", "")
        return self.dir / ("runs" if name in ("", "baseline-q4km") else f"runs-{name}")

    @property
    def evals(self) -> Path:
        return EVALS

    def save(self) -> None:
        write_json(self.dir / "state.json", self.st)

    def case(self, cid: str) -> Path:
        return self.dir / "cases" / cid

    def tick(self) -> None:
        if time.time() > self.deadline:
            raise Deadline("morning deadline reached")

    # ---- the night

    def run(self) -> dict:
        try:
            self.prepare()
            self.baseline()
            self.climb()
        except UsageLimit as e:
            self.finish("usage limit", f"Claude's usage limit was reached: {e}")
            self.local_work()
        except Deadline as e:
            a = read_json(self.out / "active.json") if self.task else None
            if a:  # usable already, only the work on the rest of the goal was cut short
                self.finish("promoted", f"{a['version']} is ready: original {a['original']}, unseen {a['unseen']}. The deadline stopped further improvement")
            else:
                self.finish("deadline", str(e))
        except (TeacherError, SandboxError, ServerDown, OSError) as e:
            self.finish("error", f"{type(e).__name__}: {e}")
        return self.st

    def finish(self, status: str, why: str) -> None:
        self.st = getattr(self, "st", {})
        self.st.update(status=status, why=why, ended=time.time())
        if self.task:
            self.save()
        self.say(f"{status}: {why}")

    def prepare(self) -> None:
        tr = capture.parse(Path(self.meta["transcript"]) if Path(self.meta["transcript"]).exists() else self.session / "transcript.jsonl")
        if tr["outward"]:
            self.st = {}
            raise TeacherError("not replayable, it acts on the outside world: " + ", ".join(tr["outward"][:5]))
        text = capture.render(tr)
        self.st = (read_json(self.dir / "state.json") if self.task else None) or {}
        if not self.st.get("card"):
            e = self.t.elephant(text, show_files(self.session / "before"), prefs_text())
            self.task = slug(self.task or e["task"])
            self.meta["task"] = self.task
            write_json(self.session / "session.json", self.meta)
            prompt = "\n\nThen: ".join(tr["prompts"])
            self.st = {"task": self.task, "prompt": prompt, "card": e["card"], "slots": self.slots(e["slots"]), "train": ["original"],
                       "runs": [["original", x] for x in TRAIN_SEEDS],
                       "unseen": [], "history": [], "versions": [], "best": None, "started": time.time(), "status": "running"}
            self.say(f"Elephant wrote the card for `{self.task}` ({len(e['card'].split())} words, {len(e['slots'])} open details)")
            self.save()
        self.st["status"] = "running"
        self.st["called_before"] = self.t.calls
        if not self.st.get("goldfish"):
            reading = self.goldfish_reading()
            self.say(f"Goldfish read the card and had {len(reading['questions'])} questions")
            e = self.t.revise_card(self.st["card"], self.st["slots"], reading, text)
            self.st.update(card=e["card"], slots=self.slots(e["slots"]), goldfish={"reading": reading, "changes": e["changes"]})
            self.say(f"Card revised: {e['changes'][:200]}")
            self.save()
        if not (self.case("original") / "test.py").exists():
            self.make_original()
        if len(self.st["train"]) < 3:
            self.add_cases(3 - len(self.st["train"]), "train")
        if len(self.st["unseen"]) < 3:
            self.add_cases(3 - len(self.st["unseen"]), "unseen")
        self.audit_evals()
        self.goal = evals.Goal.load(self.task, self.evals)

    @staticmethod
    def slots(items: list[dict]) -> dict:
        return {slug(s["name"]).replace("-", "_"): {k: s[k] for k in ("question", "default", "guess", "risk") if s.get(k)} for s in items}

    def goldfish_reading(self) -> dict:
        schema = {"type": "object", "additionalProperties": False, "required": ["plan", "result", "questions"], "properties": {
            "plan": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 250}},
            "result": {"type": "string", "maxLength": 600}, "questions": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 200}}}}
        r = self.server.chat([
            {"role": "system", "content": "You have never seen this task. Read the card, then say what you would do. `result` describes the exact "
             "file names and structure you would produce. `questions` lists only what you cannot tell from the card, the request or the files."},
            {"role": "user", "content": f"CARD\n{self.st['card']}\n\nREQUEST\n{self.st['prompt']}\n\nFOLDER\n{peek(self.session / 'before')}"}],
            schema, max_tokens=1500)
        try:
            return json.loads(r["text"])
        except json.JSONDecodeError:
            return {"plan": [r["text"][:1500]], "result": "", "questions": []}

    def make_original(self) -> None:
        c, before, after = self.case("original"), self.session / "before", self.session / "after"
        problem = ""
        for _ in range(4):
            self.tick()
            test = self.t.tests_for_original(self.st["card"], self.st["prompt"], show_files(before), show_files(after), problem)["test"]
            problem = gate.check_case(before, after, test)
            if not problem:
                shutil.copytree(before, c / "files", dirs_exist_ok=True)
                shutil.copytree(after, c / "reference", dirs_exist_ok=True)
                write_json(c / "meta.json", {"prompt": self.st["prompt"], "stated_slots": []})
                (c / "test.py").write_text(test, "utf8", newline="\n")
                self.say("Hidden test for the original task is valid (Claude's result passes, an untouched folder fails)")
                return
            self.say(f"Hidden test rejected: {problem.splitlines()[0]}")
        raise TeacherError("could not write a valid hidden test for the original task")

    def add_cases(self, n: int, group: str) -> None:
        if n < 1:
            return
        added, problem = 0, ""
        for _ in range(5):
            self.tick()
            taken = [p.name for p in (self.dir / "cases").iterdir()]
            for v in self.t.variants(self.st["card"], self._slot_list(), self.st["prompt"], show_files(self.case("original") / "files"),
                                     n - added, taken, problem):
                cid, problem = slug(v["id"]), ""
                c = self.case(cid)
                if c.exists() or added >= n:
                    continue
                try:
                    write_tree(c / "files", v["files"])
                    write_tree(c / "reference", v["reference"])
                    problem = gate.check_case(c / "files", c / "reference", v["test"])
                except (ValueError, OSError) as e:
                    problem = str(e)
                if problem:
                    self.say(f"Variant `{cid}` rejected: {problem.splitlines()[0]}")
                    shutil.rmtree(c, ignore_errors=True)
                    problem = f"Case {cid}: {problem}"
                    continue
                write_json(c / "meta.json", {"prompt": v["prompt"], "stated_slots": v["stated_slots"]})
                (c / "test.py").write_text(v["test"], "utf8", newline="\n")
                self.st[group].append(cid)
                if group == "train":
                    self.st["runs"] += [[cid, x] for x in TRAIN_SEEDS]
                added += 1
                self.save()
                self.say(f"New {group} variant `{cid}`" + (f": \"{v['prompt'][:110]}\"" if group == "train" else ""))
            if added >= n:
                self.audit_evals()
                return
        raise TeacherError(f"could not create enough valid {group} variants")

    def case_text(self, cid: str) -> str:
        c = self.case(cid)
        return (f"##### TASK {cid}\nREQUEST\n{read_json(c / 'meta.json')['prompt']}\n\nSTARTING FILES\n{show_files(c / 'files', 5000)}\n\n"
                f"ACCEPTED RESULT\n{show_files(c / 'reference', 9000)}\n\nHIDDEN TEST\n{(c / 'test.py').read_text('utf8')}")

    def audit_evals(self) -> None:
        """Before anything is built: do the hidden tests really notice wrong work? Claude invents plausible wrong results, the sandbox
        checks that each one fails, and a test that lets one through is rewritten."""
        todo = [c for c in self.st["train"] + self.st["unseen"] if not read_json(self.case(c) / "meta.json").get("audit")]
        problem = ""
        for _ in range(3):
            if not todo:
                return
            self.tick()
            batch = todo[:4]
            got = {slug(x["id"]): x for x in self.t.audit(self.st["card"], "\n\n".join(map(self.case_text, batch)), problem)}
            complaints = []
            for cid in batch:
                a = got.get(cid)
                test = (self.case(cid) / "test.py").read_text("utf8")
                missed, broken = gate.survivors(self.case(cid), test, a["wrong"]) if a else ([], ["no answer for this task"])
                usable = len(a["wrong"]) - len(broken) if a else 0
                if usable < 3:
                    complaints.append(f"Task {cid}: needs 4 usable wrong results. " + "; ".join(broken))
                    continue
                self.harden(cid, a, missed, usable)
                todo.remove(cid)
            problem = "\n".join(complaints)
        self.say(f"Could not check the hidden tests of: {', '.join(todo)}. They are used as they are")

    def harden(self, cid: str, a: dict, missed: list[dict], usable: int) -> None:
        c = self.case(cid)
        test, kinds, fine, problem, first = (c / "test.py").read_text("utf8"), a["kinds"], [], "", len(missed)
        for _ in range(3):
            if not missed:
                break
            self.tick()
            f = self.t.strengthen(self.st["card"], self.case_text(cid).replace((c / "test.py").read_text("utf8"), test), json.dumps(missed, indent=1, ensure_ascii=False), problem)
            fine += f["acceptable"]
            problem = gate.check_case(c / "files", c / "reference", f["test"])
            if not problem:
                test, kinds = f["test"], f["kinds"]
                missed = [w for w in gate.survivors(c, test, a["wrong"])[0] if w["name"] not in fine]
                problem = "These wrong results still pass: " + ", ".join(w["name"] for w in missed) if missed else ""
        (c / "test.py").write_text(test, "utf8", newline="\n")
        write_json(c / "wrong.json", a["wrong"])
        meta = read_json(c / "meta.json")
        meta.update(kinds={k["test"]: k["kind"] for k in kinds}, audit={"wrong": usable, "missed_at_first": first, "missed": [w["name"] for w in missed], "acceptable": fine})
        write_json(c / "meta.json", meta)
        self.say(f"Evals of `{cid}`: {usable - first} of {usable} planted mistakes caught at first" + (f", {usable - len(missed) - len(fine)} after rewriting the test"
                 + (f", {len(fine)} judged acceptable" if fine else "") if first else ""))

    def _slot_list(self) -> list[dict]:
        return [{"name": k, **v} for k, v in self.st["slots"].items()]

    # ---- attempts

    def attempt(self, harness: Path, label: str, cid: str, seed: int) -> Score:
        """One student run on one case, from a clean copy, then judged. Finished attempts are not repeated."""
        self.tick()
        c, d = self.case(cid), self.runs / label / f"{cid}-s{seed}"
        if (d / "score.json").exists():
            return self.judge(d, cid)
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(c / "files", d / "ws")
        meta, t = read_json(c / "meta.json"), time.time()
        h = Harness(harness)
        st = self.Student(self.server, h, d / "ws", d / "trace.jsonl", seed=seed, deadline=self.deadline)
        try:
            brief = intent.answer(st.make_brief(meta["prompt"], self.task), {})
            info = st.run(meta["prompt"], brief)
        except (SandboxError, ServerDown):
            raise
        except RuntimeError as e:
            brief, info = {}, {"completed": False, "reason": f"{type(e).__name__}: {e}"[:400]}
        self.tick()
        from_prompt = {k for k, v in brief.items() if v["source"] == "prompt"}
        stated = set(meta["stated_slots"]) & set(brief)
        write_json(d / "score.json", {"passed": 0, "total": 0, "detail": "", "info": info, "brief": brief,
                                      "missed_slots": sorted(stated - from_prompt), "minutes": round((time.time() - t) / 60, 2)})
        s = self.judge(d, cid)
        self.say(f"  {label} on {cid} (seed {seed}): {s.passed}/{s.total} hidden tests, {s.minutes:.1f} min"
                 + ("" if s.done else f", stopped at {info.get('failed_step', '?')}") + (f", misses: {', '.join(s.faults)}" if s.faults else ""))
        return s

    def rules(self) -> list[Path]:
        return sorted((self.evals / self.task / "rules").glob("*.py"))

    def judge(self, d: Path, cid: str) -> Score:
        """Score a finished folder. Runs the tests again only if they or your rules changed, so old versions stay comparable."""
        c, o = self.case(cid), read_json(d / "score.json")
        tests = [(c / "test.py").read_text("utf8")] + [p.read_text("utf8") for p in self.rules()]
        version = evals.sha("\0".join(tests))
        if o.get("test") != version:
            rs = [gate.run_tests(d / "ws", t, c) for t in tests]
            o.update(passed=sum(r.passed for r in rs), total=sum(r.total for r in rs), detail="\n".join(r.detail for r in rs), test=version)
            write_json(d / "score.json", o)
        return Score(o["passed"], o["total"], o["detail"], bool(o["info"]["completed"]), evals.faults(d, c, o), o["minutes"])

    def score(self, harness: Path, label: str, beat: Card | None = None) -> Card:
        keys = sorted((tuple(k) for k in self.st["runs"]), key=lambda k: k[1])
        if beat:  # hardest first, so a useless change is dropped early
            was = {tuple(k.split("#")): (v.full, v.share, -len(v.faults), -v.minutes) for k, v in beat.runs.items()}
            keys.sort(key=lambda k: was.get((k[0], str(k[1])), (False, 0, 0, 0)))
        card = Card()
        for c, s in keys:
            card.runs[f"{c}#{s}"] = self.attempt(harness, label, c, s)
            if beat and len(card.runs) < len(keys) and (gate.hopeless(card, beat, len(keys)) or gate.no_gain(card, beat)):
                self.say(f"  {label} is not closer to the goal than the current harness, stopping early")
                break
        return card

    def baseline(self) -> None:
        """Two reference points. With only the prompt the student cannot know your file names and layout, so it mostly measures those.
        With the card it knows them, and what is left is what the harness itself has to fix."""
        cases = self.st.setdefault("baseline_cases", self.st["train"] + self.st["unseen"])
        for key, label, what in (("baseline", "baseline", "your prompt only"), ("baseline_card", "baseline-card", "your prompt and the task card")):
            if key in self.st:
                continue
            self.say(f"Baseline: the student with {what}")
            bare = write_bare(self.dir / label)
            if key == "baseline_card":
                (bare / "card.md").write_text(self.st["card"], "utf8")
            runs = [self.attempt(bare, label, c, 1) for c in cases]
            self.st[key] = {"full": sum(s.full for s in runs), "of": len(runs), "share": round(sum(s.share for s in runs) / len(runs), 3)}
            self.save()
            self.say(f"Baseline with {what}: {self.st[key]['full']}/{len(runs)} tasks fully correct, {self.st[key]['share']:.0%} of hidden tests")

    # ---- learning

    def install(self, base: Path | None, files: list[dict]) -> tuple[Path | None, str]:
        """Write a candidate version. Returns (path, "") or (None, problem)."""
        v = self.out / f"v{len(self.st['versions']) + 1:03d}"
        shutil.rmtree(v, ignore_errors=True)
        if base:
            shutil.copytree(base, v)
        else:
            import yaml
            write_tree(v, [{"path": "card.md", "content": self.st["card"]},
                           {"path": "defaults.yaml", "content": yaml.safe_dump({"slots": self.st["slots"]}, sort_keys=False, allow_unicode=True)}])
        try:
            extra = [f["path"] for f in files if f["path"] not in ("card.md", "steps.yaml", "tools.py", "checks.py", "defaults.yaml")]
            if extra:
                raise HarnessError(f"unexpected files: {extra}")
            write_tree(v, files)
            text = Harness(v).text()
            for c in self.st["train"] + self.st["unseen"]:
                for r in (self.case(c) / "reference").rglob("*"):
                    if r.is_file() and r.suffix in TEXT and not (self.case(c) / "files" / r.relative_to(self.case(c) / "reference")).exists():
                        hit = gate.leaked(text, r.read_text("utf8", "replace"))
                        if hit:
                            raise HarnessError("the harness contains a finished solution. Let the student write it. Found:\n" + hit)
        except (HarnessError, ValueError) as e:
            shutil.rmtree(v, ignore_errors=True)
            return None, str(e)
        return v, ""

    def propose(self, ask, base: Path | None) -> tuple[Path, dict]:
        problem = ""
        for _ in range(4):
            self.tick()
            r = ask(problem)
            v, problem = self.install(base, r["files"])
            if v:
                self.st["versions"].append(v.name)
                self.save()
                return v, r
            self.say(f"Harness rejected before running: {problem.splitlines()[0]}")
        raise TeacherError(f"no valid harness after 4 tries: {problem[:300]}")

    def climb(self) -> None:
        """Towards the goal, one change at a time: measure everything, take the biggest gap, change one thing, keep it only if closer."""
        if self.st["best"]:
            best = self.out / self.st["best"]
        else:
            best, r = self.propose(lambda p: self.t.build(self.st["card"], self._slot_list(), self.st["prompt"],
                                                          show_files(self.case("original") / "files"), p), None)
            self.say(f"Harness {best.name} built: {r['rationale'][:220]}")
            self.st["best"] = best.name
            self.save()
        card, idle = self.score(best, best.name), 0
        while True:
            active = read_json(self.out / "active.json")
            confirmed = bool(active) and active["version"] == best.name
            if confirmed and self.absorb_lost(best):
                card = self.score(best, best.name)
            gaps = self.goal.gaps(card.of())
            self.say(f"{best.name}: {card.key()[0]}/{len(card.runs)} training runs fully correct. "
                     + ("Goal met on them" if not gaps else "To do: " + "; ".join(g[1] for g in gaps)))
            give_up = idle >= self.goal.stop_after * (1 if active else 2)
            if card.all_full() and not confirmed and (not active or not gaps or give_up or self.short_of_time(card)):
                if not self.confirm(best):
                    card, idle = self.score(best, best.name), 0  # now includes every run that failed the confirmation
                continue
            if not gaps or give_up:
                return self.wrap_up(gaps)
            rejected = 0
            for h in reversed(self.st["history"]):
                if h["kept"]:
                    break
                rejected += 1
            hist = "\n".join(f"- {h['version']} ({'kept' if h['kept'] else 'rejected'}): {h['change']}"
                             + (f"\n  Why it failed: {h['failed']}" if h.get("failed") else "") for h in self.st["history"][-12:])
            gap = "\n".join([gaps[0][1]] + ["(also open, for later: " + "; ".join(g[1] for g in gaps[1:]) + ")"] * (len(gaps) > 1))
            evidence, text = self.evidence_for(gaps[0][0], best, card), Harness(best).text()
            new, r = self.propose(lambda p: self.t.repair(text, gap, evidence, hist, rejected % 4 == 3, p), best)
            self.say(f"Change {new.name} ({gaps[0][0]}): {r['change'][:220]}")
            entry = {"version": new.name, "from": best.name, "gap": gaps[0][0], "kept": False, "diagnosis": r["diagnosis"], "change": r["change"],
                     "was": self.summary(card), "failed": self.quick_test(best, new, r.get("target_step", ""), card)}
            if not entry["failed"]:
                nc = self.score(new, new.name, beat=card)
                entry["kept"] = len(nc.runs) == len(card.runs) and gate.better(nc, card)
                entry["score"] = self.summary(nc)
                entry["failed"] = "" if entry["kept"] else self.why_failed(new, nc, card)
            self.st["history"].append(entry)
            self.say(f"{new.name} {'kept' if entry['kept'] else 'rejected'}")
            idle = 0 if entry["kept"] else idle + 1
            if entry["kept"]:
                best, card = new, nc
                self.st["best"] = best.name
            self.save()

    @staticmethod
    def summary(card: Card) -> dict:
        return {"correct": card.key()[0], "runs": len(card.runs), "other_misses": card.faults(), "minutes": round(card.minutes() / max(1, len(card.runs)), 1)}

    def wrap_up(self, gaps: list) -> None:
        a = read_json(self.out / "active.json")
        self.st["goal"] = "stopped" if gaps else "met"
        if not a:
            return self.finish("stuck", "no change helped any more. Not reached: " + "; ".join(g[1] for g in gaps))
        self.finish("promoted", f"{a['version']} is ready: original {a['original']}, unseen {a['unseen']}, no Claude calls. "
                    + ("Goal met" if not gaps else "Goal not fully reached: " + "; ".join(g[1] for g in gaps)))

    def short_of_time(self, card: Card) -> bool:
        """Leave room for the 12 confirmation runs, so a night never ends with an unconfirmed improvement."""
        return self.deadline - time.time() < 60 * 12 * 1.3 * card.minutes() / max(1, len(card.runs))

    def absorb_lost(self, h: Path) -> bool:
        """The bar allows a lost unseen run. Claude is about to look at it, so its task stops being unseen and is replaced."""
        new = False
        for k, s in self.seen(h).runs.items():
            cid, seed = k.rsplit("#", 1)
            if s.full or [cid, int(seed)] in self.st["runs"]:
                continue
            new = True
            self.st["runs"].append([cid, int(seed)])
            if cid in self.st["unseen"]:
                self.st["unseen"].remove(cid)
                self.st["train"].append(cid)
        self.save()
        self.add_cases(3 - len(self.st["unseen"]), "unseen")
        return new

    def quick_test(self, old: Path, new: Path, target: str, card: Card, tries: int = 4) -> str:
        """Before hours of full runs: replay only the changed step, from folders saved by the old harness. Near the end of the harness
        the replay goes through to the finish and the hidden tests decide. Returns the problem, or "" if the change may go on."""
        a, b = Harness(old).steps, Harness(new).steps
        ids = [s["id"] for s in b]
        same = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)) - 1)
        start = min(same, ids.index(target)) if target in ids else same
        to_end = sum(not s.get("auto") for s in b[start:]) <= 3
        stop = None if to_end else ids[max(start, ids.index(target) if target in ids else start)]
        order = sorted(card.runs, key=lambda k: (card.runs[k].full, -card.runs[k].minutes))
        saved = [(k, p) for k in order if (p := self.runs / old.name / k.replace("#", "-s") / "points" / f"{a[start]['id']}.json").exists()][:tries]
        if len(saved) < 2:
            return ""
        bad, t, was = [], time.time(), 0
        for i, (k, p) in enumerate(saved):
            ends = [o for o in map(json.loads, open(p.parent.parent / "trace.jsonl", encoding="utf8")) if o["kind"] == "step_end"]
            was += card.runs[k].full if to_end else any(o["ok"] for o in ends if o["step"] == (stop or ids[start]))
            self.tick()
            cid = k.rsplit("#", 1)[0]
            d = self.dir / "quick" / new.name / f"{i}-{cid}"
            shutil.rmtree(d, ignore_errors=True)
            shutil.copytree(self.case(cid) / "files", d / "ws")
            st = self.Student(self.server, Harness(new), d / "ws", d / "trace.jsonl", seed=41 + i, deadline=self.deadline)
            try:
                info = st.run(read_json(self.case(cid) / "meta.json")["prompt"], read_json(p.parent.parent / "score.json")["brief"],
                              first=ids[start], last=stop, notes=st.resume(read_json(p)))
            except (SandboxError, ServerDown):
                raise
            except RuntimeError as e:
                info = {"completed": False, "reason": str(e)[:300]}
            if not info["completed"]:
                bad.append(f"{cid}: stopped at {info.get('failed_step')}: {info.get('reason')}")
            elif to_end and not (s := gate.run_tests(d / "ws", (self.case(cid) / "test.py").read_text("utf8"), self.case(cid))).full:
                bad.append(f"{cid}: {s.passed}/{s.total} tests. " + self.errors(s))
        what = f"steps {ids[start]} to the end" if to_end else f"step {ids[start]}" + (f" to {stop}" if stop != ids[start] else "")
        good = len(saved) - len(bad)
        self.say(f"  quick test of {what}: {good}/{len(saved)} good in {(time.time() - t) / 60:.1f} min, the current harness had {was}/{len(saved)} from the same points")
        # The hardest points are replayed, so judge against what the current harness did from exactly there, not against a fixed bar.
        return f"quick test of {what}: {good} of {len(saved)} good, the current harness had {was}.\n  " + "\n  ".join(bad) if good < was else ""

    @staticmethod
    def errors(s: Score) -> str:
        return " | ".join(dict.fromkeys(x[1:].strip() for x in s.detail.splitlines() if re.match(r"E\s+\w*(Error|Exception)", x)))[:400]

    def why_failed(self, h: Path, card: Card, old: Card) -> str:
        """A good idea can fail for a small reason. One line per failed attempt lets the next repair build on it."""
        out = []
        for k, s in card.runs.items():
            if s.full:
                continue
            info = (read_json(self.runs / h.name / f"{k.replace('#', '-s')}" / "score.json") or {}).get("info", {})
            out.append(f"{k}: {s.passed}/{s.total} tests, " + ("finished" if s.done else f"stopped at {info.get('failed_step')}: {info.get('reason')}")
                       + f", {info.get('calls', '?')} actions. " + self.errors(s))
        out += [f"{k}: {n}: {'; '.join(x)[:200]}" for k, s in card.runs.items() for n, x in s.faults.items()]
        if not out:
            both = set(card.runs) & set(old.runs)
            out = [f"every run was correct, but it was not at least 10% faster: {card.minutes(both):.1f} instead of {old.minutes(both):.1f} minutes "
                   f"for the same {len(both)} runs"]
        return "\n  ".join(out[:5])

    def seen(self, h: Path) -> Card:
        """Every finished attempt of a harness version, from disk."""
        c = Card()
        for f in sorted((self.runs / h.name).glob("*/score.json")):
            cid, seed = f.parent.name.rsplit("-s", 1)
            c.runs[f"{cid}#{seed}"] = self.judge(f.parent, cid)
        return c

    def evidence_for(self, gap: str, h: Path, card: Card) -> str:
        """Raw material for the one gap the next change is about."""
        if gap == "correct":
            return self.evidence(h, card)
        where = {k: self.runs / h.name / k.replace("#", "-s") for k in card.runs}
        if gap == "minutes":
            slow = max(card.runs, key=lambda k: card.runs[k].minutes)
            return (evals.time_report(list(where.values())) + f"\n\nTHE SLOWEST RUN ({card.runs[slow].minutes:.1f} minutes, {slow})\n"
                    + trace_text(where[slow] / "trace.jsonl", 18000))
        hit = [k for k in card.runs if gap in card.runs[k].faults][:3]
        return "\n\n".join(f"PROBLEMS\n- " + "\n- ".join(card.runs[k].faults[gap]) + "\n" + self.result_text(h, *k.split("#")) for k in hit)

    def result_text(self, h: Path, cid: str, seed: int) -> str:
        d = self.runs / h.name / f"{cid}-s{seed}"
        ends = [o for o in map(json.loads, open(d / "trace.jsonl", encoding="utf8")) if o["kind"] == "step_end"]
        given = {p.relative_to(self.case(cid) / "files") for p in (self.case(cid) / "files").rglob("*")}
        new = [p for p in sorted((d / "ws").rglob("*")) if p.is_file() and p.relative_to(d / "ws") not in given]
        return (f"##### {cid} seed {seed}\nREQUEST: {read_json(self.case(cid) / 'meta.json')['prompt']}\n"
                f"FINAL MESSAGE: {ends[-1]['summary'] if ends else '(none)'}\n"
                + "\n".join(f"--- {p.relative_to(d / 'ws').as_posix()}\n{clip(p.read_text('utf8', 'replace'), 9000)}" for p in new))

    def evidence(self, harness: Path, card: Card, limit: int = 3) -> str:
        out = []
        for k, s in sorted(card.runs.items(), key=lambda x: x[1].share):
            if s.full or len(out) >= limit:
                continue
            cid, seed = k.split("#")
            d = self.runs / harness.name / f"{cid}-s{seed}"
            out.append(f"##### ATTEMPT {k}: {s.passed}/{s.total} tests passed{'' if s.done else ', but the student never finished, so the user got nothing'}\n{trace_text(d / 'trace.jsonl')}\n"
                       f"TEST FAILURES\n{s.detail[-3500:]}\nFINAL FILES\n{show_files(d / 'ws', 3500, 12000)}")
        return "\n\n".join(out)

    def confirm(self, h: Path) -> bool:
        """Unseen variants, Claude switched off. A failed variant becomes training material and is replaced."""
        self.say(f"{h.name} passes all training attempts. Confirming on unseen variants with Claude switched off")
        self.t.offline = True
        try:
            orig = [self.attempt(h, h.name, "original", s) for s in CONFIRM_SEEDS]
            unseen = {c: [self.attempt(h, h.name, c, s) for s in CONFIRM_SEEDS] for c in self.st["unseen"]}
        finally:
            self.t.offline = False
        flat = [s for v in unseen.values() for s in v]
        res = {"version": h.name, "original": f"{sum(s.full for s in orig)}/{len(orig)}", "unseen": f"{sum(s.full for s in flat)}/{len(flat)}",
               "other_misses": sum(len(s.faults) for s in orig + flat), "minutes": round(statistics.median(s.minutes for s in orig + flat), 1)}
        self.st.setdefault("confirmations", []).append(res)
        if gate.ready(orig, flat, self.goal):
            write_json(self.out / "active.json", {"version": h.name, "promoted": time.strftime("%Y-%m-%d %H:%M"), **res})
            self.say(f"{h.name} is promoted: original {res['original']}, unseen {res['unseen']}, median {res['minutes']} min, no Claude calls")
            self.save()
            return True
        self.say(f"Not ready: original {res['original']}, unseen {res['unseen']}")
        for c, v in {"original": orig, **unseen}.items():
            self.st["runs"] += [[c, seed] for seed, s in zip(CONFIRM_SEEDS, v) if not s.full]
        failed = [c for c, v in unseen.items() if not all(s.full for s in v)]
        for c in failed:
            self.st["unseen"].remove(c)
            self.st["train"].append(c)
        self.save()
        if failed:
            self.add_cases(len(failed), "unseen")
        return False

    def local_work(self) -> None:
        """Claude is out of reach: spend the rest of the night measuring the best harness on more seeds."""
        if not self.st.get("best"):
            return
        h, n, full = self.out / self.st["best"], 0, 0
        try:
            for seed in range(21, 24):
                for c in self.st["train"]:
                    s = self.attempt(h, h.name, c, seed)
                    n, full = n + 1, full + s.full
        except (Deadline, SandboxError) as e:
            self.say(str(e))
        self.st["local_only"] = f"{full}/{n}"
        self.save()


def trace_text(p: Path, limit: int = 26000) -> str:
    out = []
    for line in open(p, encoding="utf8"):
        o = json.loads(line)
        k = o["kind"]
        if k == "start":
            out.append(f"REQUEST: {o['prompt']}\n{o['assumptions']}")
        elif k == "brief":
            out.append("DECIDED DETAILS\n" + intent.render(o["brief"]))
        elif k == "auto":
            out.append(f"[{o['step']}] auto -> {clip(o['result'], 1500)}")
        elif k == "action":
            args = "\n".join(f"{a}: {clip(str(v), 5000)}" for a, v in o["args"].items())
            out.append(f"[{o['step']}] THOUGHT {o['thought']}\nACTION {o['tool']}\n{args}\nRESULT\n{clip(o['result'], 1800)}")
        elif k == "restart":
            out.append(f"[{o['step']}] ===== STEP RESTARTED from clean files, try {o['attempt']} =====")
        elif k == "step_end":
            out.append(f"[{o['step']}] {'done' if o['ok'] else 'FAILED'}: {o['summary']}")
        elif k == "model" and o["finish"] == "length":
            out.append("(the reply above hit the length limit)")
    return clip("\n\n".join(out), limit)
