"""The whole loop with a scripted teacher and student. Hidden tests run in the real sandbox."""
import json
import time

import pytest

from nightschool import night as N
from nightschool.teacher import TeacherOff, UsageLimit

TEST = "def test_a():\n    assert open('out.txt').read().strip() == open('in.txt').read().strip().upper()\n"


def steps(quality):
    return {"path": "steps.yaml", "content": f"steps:\n  - id: do\n    goal: quality {quality}\n"}


class FakeTeacher:
    def __init__(self, qualities, limit_after=None):
        self.q, self.offline, self.calls, self.out_tokens, self.limit, self.n, self.stuck = list(qualities), False, 0, 0, limit_after, 0, []

    def _c(self):
        if self.offline:
            raise TeacherOff("x")
        self.calls += 1

    def elephant(self, *a, **k): self._c(); return {"task": "Upper Case", "card": "Uppercase in.txt to out.txt", "slots": []}
    def revise_card(self, card, *a): self._c(); return {"changes": "none", "card": card, "slots": []}
    def tests_for_original(self, *a): self._c(); return {"test": TEST}

    def variants(self, card, slots, prompt, files, n, taken, problem=""):
        self._c(); out = []
        for _ in range(n):
            self.n += 1
            out.append({"id": f"v{self.n}", "prompt": "do it", "files": [{"path": "in.txt", "content": f"word{self.n}"}],
                        "reference": [{"path": "out.txt", "content": f"WORD{self.n}"}], "test": TEST, "stated_slots": []})
        return out

    def audit(self, card, cases, problem=""):
        self._c(); ids = [l.split()[2] for l in cases.splitlines() if l.startswith("##### TASK")]
        wrong = [{"name": f"w{i}", "edits": [{"path": "out.txt", "delete": True}]} for i in range(3)]
        return [{"id": i, "kinds": [{"test": "test_a", "kind": "result"}], "wrong": wrong + [getattr(self, "extra_wrong", wrong[0])]} for i in ids]

    def strengthen(self, card, case, missed, problem=""):
        self._c(); self.strengthened = getattr(self, "strengthened", 0) + 1
        return {"test": TEST + "\ndef test_b():\n    assert not __import__('os').path.exists('in.txt.bak')\n    assert open('out.txt').read().isupper() and 'x' not in open('in.txt').read()\n",
                "acceptable": [], "kinds": [{"test": "test_a", "kind": "result"}, {"test": "test_b", "kind": "words"}]}

    def build(self, *a): self._c(); return {"rationale": "r", "files": [steps(self.q.pop(0))]}

    def repair(self, h, gap, e, hist, stuck, problem=""):
        self._c(); self.stuck.append(stuck); self.gaps = getattr(self, "gaps", []) + [gap]
        if self.limit is not None and len(self.stuck) > self.limit:
            raise UsageLimit("You've hit your usage limit")
        return {"diagnosis": "d", "change": f"c{len(self.stuck)}", "target_step": "do", "files": [steps(self.q.pop(0))]}


class FakeStudent:
    """Quality 0 fails everything, 1 does only the original, 2 does all training tasks but not seed 12, 3 does everything."""
    def __init__(self, server, h, ws, trace, *, seed, deadline):
        self.h, self.ws, self.seed = h, ws, seed
        trace.write_text(json.dumps({"kind": "start", "prompt": "p", "assumptions": ""}) + "\n")

    def make_brief(self, *a): return {}

    def run(self, prompt, brief):
        q = int(self.h.steps[0]["goal"].split()[-1]) if "quality" in self.h.steps[0]["goal"] else 0
        src = (self.ws / "in.txt").read_text()
        if q == 3 or (q == 2 and self.seed != 12) or (q == 1 and src == "hello"):
            (self.ws / "out.txt").write_text(src.upper())
        if q == 4 or q == 5:  # correct; 4 leaves a stray file behind
            (self.ws / "out.txt").write_text(src.upper())
        if q == 4:
            (self.ws / "notes.tmp").write_text("x")
        return {"completed": True, "message": "out.txt now has the text in capital letters."}


class FakeServer:
    def chat(self, *a, **k): return {"text": json.dumps({"plan": [], "result": "", "questions": []})}


@pytest.fixture
def go(tmp_path, monkeypatch):
    monkeypatch.setattr(N, "DATA", tmp_path / "data"); monkeypatch.setattr(N, "HARNESSES", tmp_path / "h"); monkeypatch.setattr(N, "EVALS", tmp_path / "evals")
    s = tmp_path / "s"
    for d, f, c in (("before", "in.txt", "hello"), ("after", "in.txt", "hello"), ("after", "out.txt", "HELLO")):
        (s / d).mkdir(parents=True, exist_ok=True); (s / d / f).write_text(c)
    tr = s / "transcript.jsonl"
    def run(teacher, seconds=600, tool="Write"):
        tr.write_text("\n".join(json.dumps(x) for x in (
            {"type": "user", "uuid": "1", "message": {"content": "uppercase it"}},
            {"type": "assistant", "uuid": "2", "message": {"content": [{"type": "tool_use", "name": tool, "input": {}}]}})))
        (s / "session.json").write_text(json.dumps({"id": "s", "cwd": "x", "started": 1, "state": "queued", "transcript": str(tr)}))
        n = N.Night(s, teacher, FakeServer(), deadline=time.time() + seconds, say=lambda m: None, student=FakeStudent)
        return n, n.run()
    return run


def test_good_harness_is_promoted(go):
    n, st = go(FakeTeacher([3]))
    assert st["status"] == "promoted" and st["baseline"]["full"] == 0
    assert json.loads((n.out / "active.json").read_text())["version"] == "v001"


def test_bad_repairs_are_rejected_then_strategy_changes(go):
    t = FakeTeacher([1, 0, 1, 0, 3])
    n, st = go(t)
    assert [h["kept"] for h in st["history"]] == [False, False, False, True]
    assert t.stuck == [False, False, False, True] and st["best"] == "v005" and st["status"] == "promoted"


def test_failed_confirmation_feeds_training(go):
    n, st = go(FakeTeacher([2, 3]))
    assert [c["version"] for c in st["confirmations"]] == ["v001", "v002"] and st["status"] == "promoted"
    assert ["original", 12] in st["runs"] and len(st["unseen"]) == 3 and len(st["train"]) == 6


def test_usage_limit_continues_locally(go):
    n, st = go(FakeTeacher([1, 0], limit_after=1))
    assert st["status"] == "usage limit" and st["best"] == "v001" and st["local_only"] == "3/9"


def test_deadline_stops(go):
    assert go(FakeTeacher([3]), seconds=-1)[1]["status"] == "deadline"


def test_outward_sessions_are_never_replayed(go):
    t = FakeTeacher([3])
    st = go(t, tool="mcp__claude-in-chrome__computer")[1]
    assert st["status"] == "error" and "not replayable" in st["why"] and t.calls == 0


def test_engine_failure_is_not_scored(go, monkeypatch):
    from nightschool.server import ServerDown

    def boom(self, *a): raise ServerDown("out of memory")
    monkeypatch.setattr(FakeStudent, "run", boom)
    n, st = go(FakeTeacher([3]))
    assert st["status"] == "error" and not list((n.dir / "runs").rglob("score.json"))


def test_loop_goes_on_until_the_goal_is_met(go):
    t = FakeTeacher([4, 1, 5])  # v001 is correct but messy, v002 is tidy but loses correct runs, v003 is right
    n, st = go(t)
    assert [(h["version"], h["gap"], h["kept"]) for h in st["history"]] == [("v002", "clean", False), ("v003", "clean", True)]
    assert json.loads((n.out / "active.json").read_text())["version"] == "v003" and st["goal"] == "met" and "stray" not in st["why"]


def test_unreachable_goal_stops_and_keeps_what_works(go):
    n, st = go(FakeTeacher([4, 4, 4, 4, 4]))
    assert st["status"] == "promoted" and st["goal"] == "stopped" and "no leftover code" in st["why"]
    assert json.loads((n.out / "active.json").read_text())["version"] == "v001" and len(st["history"]) == 4


def test_planted_mistakes_must_be_caught(go):
    t = FakeTeacher([3]); t.extra_wrong = {"name": "touched input", "edits": [{"path": "in.txt", "old": "o", "new": "x"}, {"path": "out.txt", "old": "O", "new": "X"}]}
    n, st = go(t)
    m = json.loads((n.case("original") / "meta.json").read_text())
    assert t.strengthened == 6 and m["audit"] == {"wrong": 4, "missed_at_first": 1, "missed": [], "acceptable": []}
    assert m["kinds"]["test_b"] == "words" and "test_b" in (n.case("original") / "test.py").read_text()


def test_unfinished_runs_block_promotion(go, monkeypatch):
    real = FakeStudent.run
    monkeypatch.setattr(FakeStudent, "run", lambda self, *a: {**real(self, *a), "completed": self.seed != 12 or self.h.root.name != "v001",
                                                              "failed_step": "do"})
    n, st = go(FakeTeacher([3, 3]))
    assert [c["unseen"] for c in st["confirmations"]] == ["6/9", "9/9"] and st["status"] == "promoted" and st["best"] == "v002"


def test_lost_unseen_run_becomes_training_and_is_replaced(go, monkeypatch):
    real = FakeStudent.run
    monkeypatch.setattr(FakeStudent, "run", lambda self, *a, **k: {**real(self, *a), "failed_step": "do",
                        "completed": not (self.h.root.name == "v001" and self.seed == 12 and (self.ws / "in.txt").read_text() == "word5")})
    t = FakeTeacher([3, 3])
    n, st = go(t)
    assert [(c["version"], c["unseen"]) for c in st["confirmations"]] == [("v001", "8/9"), ("v002", "9/9")] and st["goal"] == "met"
    assert "v5" in st["train"] and len(st["unseen"]) == 3 and "1 of 7 runs" in t.gaps[0]


def test_runs_of_another_model_are_kept_apart(go, monkeypatch):
    monkeypatch.setattr(FakeServer, "p", {"name": "small-fast"}, raising=False)
    n, st = go(FakeTeacher([5]))
    assert st["status"] == "promoted" and (n.dir / "runs-small-fast" / "v001").exists() and not (n.dir / "runs" / "v001").exists()
