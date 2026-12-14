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

    def review(self, h, results, hist, problem=""):
        self._c(); self.reviews = getattr(self, "reviews", 0) + 1
        self.seen_results = results
        q = self.polish.pop(0) if getattr(self, "polish", None) else None
        return {"good": q is None, "problems": ["p"], "change": "c", "files": [] if q is None else [steps(q)]}

    def build(self, *a): self._c(); return {"rationale": "r", "files": [steps(self.q.pop(0))]}

    def repair(self, h, e, hist, stuck, problem=""):
        self._c(); self.stuck.append(stuck)
        if self.limit is not None and len(self.stuck) > self.limit:
            raise UsageLimit("You've hit your usage limit")
        return {"diagnosis": "d", "change": f"c{len(self.stuck)}", "files": [steps(self.q.pop(0))]}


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
        return {"completed": True}


class FakeServer:
    def chat(self, *a, **k): return {"text": json.dumps({"plan": [], "result": "", "questions": []})}


@pytest.fixture
def go(tmp_path, monkeypatch):
    monkeypatch.setattr(N, "DATA", tmp_path / "data"); monkeypatch.setattr(N, "HARNESSES", tmp_path / "h")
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


def test_polish_never_trades_correctness(go):
    t = FakeTeacher([3]); t.polish = [2, 3]  # the first fix breaks one confirmation seed, the second is fine
    n, st = go(t)
    assert [(p["version"], p["kept"], p["good"]) for p in st["polish"]] == [("v002", False, False), ("v003", True, False), ("v003", False, True)]
    assert json.loads((n.out / "active.json").read_text())["version"] == "v003" and st["status"] == "promoted"


def test_unfinished_runs_block_promotion(go, monkeypatch):
    real = FakeStudent.run
    monkeypatch.setattr(FakeStudent, "run", lambda self, *a: {**real(self, *a), "completed": self.seed != 12 or self.h.root.name != "v001",
                                                              "failed_step": "do"})
    n, st = go(FakeTeacher([3, 3]))
    assert [c["unseen"] for c in st["confirmations"]] == ["6/9", "9/9"] and st["status"] == "promoted" and st["best"] == "v002"


def test_review_sees_the_attempt_that_was_lost(go, monkeypatch):
    real = FakeStudent.run
    monkeypatch.setattr(FakeStudent, "run", lambda self, *a: {**real(self, *a), "failed_step": "do",
                                                              "completed": not (self.seed == 12 and (self.ws / "in.txt").read_text() == "word5")})
    t = FakeTeacher([3])
    n, st = go(t)
    assert st["confirmations"][0]["unseen"] == "8/9" and st["status"] == "promoted" and "STILL LOSES" in t.seen_results and "#12" in t.seen_results
    assert "v3" in st["train"] + st["unseen"] and len(st["unseen"]) == 3 and len(st["train"]) == 4
