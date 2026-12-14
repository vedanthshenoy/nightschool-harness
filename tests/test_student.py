import json

from nightschool.harness import Harness, write_bare
from nightschool.student import Student


class Server:
    ctx = 12288

    def __init__(self, *acts): self.acts, self.temps = list(acts), []

    def chat(self, messages, schema=None, *, temperature=None, **k):
        self.temps.append(temperature)
        tool, args = self.acts.pop(0)
        return {"text": json.dumps({"thought": "", "tool": tool, "args": args}), "finish": "stop", "usage": {}, "timings": {}, "seconds": 0}


def test_unchanged_rewrite_is_called_out_and_shaken_up(tmp_path):
    w = ("write_file", {"path": "a.py", "content": "x = 1\n"})
    s = Server(w, w, ("replace_text", {"path": "a.py", "old": "x = 2", "new": "x = 3"}), ("write_file", {"path": "../evil", "content": ""}),
               ("finish", {"summary": "ok"}))
    ws = tmp_path / "ws"; ws.mkdir()
    r = Student(s, Harness(write_bare(tmp_path / "h")), ws, tmp_path / "t.jsonl").run("go", {})
    obs = [o["result"] for o in map(json.loads, open(tmp_path / "t.jsonl", encoding="utf8")) if o["kind"] == "action"]
    assert "NOTHING CHANGED" in obs[1] and s.temps == [None, None, 0.8, None, None]
    assert "x = 1" in obs[2] and "not allowed" in obs[3] and not (tmp_path / "evil").exists()
    assert r["completed"] and r["message"] == "ok"


def test_failed_step_restarts_from_clean_files(tmp_path):
    h = tmp_path / "h"; h.mkdir()
    (h / "steps.yaml").write_text("steps:\n  - {id: a, goal: g, max_turns: 2, tries: 2}\n")
    s = Server(("write_file", {"path": "bad.py", "content": "1"}), ("write_file", {"path": "in.txt", "content": "ruined"}), ("finish", {"summary": "ok"}))
    ws = tmp_path / "ws"; ws.mkdir(); (ws / "in.txt").write_text("input")
    r = Student(s, Harness(h), ws, tmp_path / "t.jsonl").run("go", {})
    assert r["completed"] and s.temps == [None, None, 0.7]
    assert [p.name for p in ws.iterdir()] == ["in.txt"] and (ws / "in.txt").read_text() == "input"


def test_running_out_of_actions_is_fine_if_the_check_passes(tmp_path):
    h = tmp_path / "h"; h.mkdir()
    (h / "steps.yaml").write_text("steps:\n  - {id: a, goal: g, max_turns: 1, tries: 1, check: right}\n")
    (h / "checks.py").write_text("def right(brief):\n    return [] if open('a.txt').read() == 'good' else ['wrong']\n")
    for content, done in (("good", True), ("bad", False)):
        s = Server(("write_file", {"path": "a.txt", "content": content}))
        s.acts.append(("finish", {}))
        ws = tmp_path / content; ws.mkdir()
        r = Student(s, Harness(h), ws, tmp_path / "t.jsonl").run("go", {})
        assert r["completed"] is done and len(s.acts) == (0 if done else 1)


def test_auto_finish_ends_the_step_when_the_check_passes(tmp_path):
    h = tmp_path / "h"; h.mkdir()
    (h / "steps.yaml").write_text("steps:\n  - {id: a, goal: g, check: right, auto_finish: true}\n  - {id: b, goal: g}\n")
    (h / "checks.py").write_text("def right(brief):\n    return [] if open('a.txt').read() == 'good' else ['wrong']\n")
    s = Server(("write_file", {"path": "a.txt", "content": "bad"}), ("write_file", {"path": "a.txt", "content": "good"}), ("finish", {"summary": "b done"}))
    ws = tmp_path / "ws"; ws.mkdir()
    r = Student(s, Harness(h), ws, tmp_path / "t.jsonl").run("go", {})
    assert r["completed"] and r["message"] == "b done" and r["calls"] == 3


def test_one_step_can_be_replayed_from_a_save_point(tmp_path):
    h = tmp_path / "h"; h.mkdir()
    (h / "steps.yaml").write_text("steps:\n  - {id: a, goal: g}\n  - {id: b, goal: g}\n")
    done = ("finish", {"summary": "a made a.txt"})
    ws = tmp_path / "ws"; ws.mkdir(); (ws / "in.txt").write_text("in")
    Student(Server(("write_file", {"path": "a.txt", "content": "A"}), done, done), Harness(h), ws, tmp_path / "t.jsonl").run("go", {})
    point = json.loads((tmp_path / "points/b.json").read_text())
    ws2 = tmp_path / "ws2"; ws2.mkdir(); (ws2 / "in.txt").write_text("in")
    st = Student(Server(("finish", {"summary": "only b"})), Harness(h), ws2, tmp_path / "r/t.jsonl")
    r = st.run("go", {}, first="b", last="b", notes=st.resume(point))
    assert r["completed"] and r["calls"] == 1 and (ws2 / "a.txt").read_text() == "A" and point["notes"] == ["[a] a made a.txt"]
