import json

from nightschool import evals as E


def test_clean_finds_leftovers_but_allows_what_the_reference_has(tmp_path):
    for d in ("ws", "given", "ref"):
        (tmp_path / d).mkdir()
    (tmp_path / "given/in.csv").write_text("a"); (tmp_path / "ws/in.csv").write_text("changed")
    (tmp_path / "ref/a.py").write_text("import os\ndef main(): pass\nmain()\n")
    (tmp_path / "ws/a.py").write_text("import os\nimport sys\nimport sys\ndef old(): pass\ndef main(): pass\nmain()\n")
    (tmp_path / "ws/tmp.txt").write_text("x")
    got = E.clean(tmp_path / "ws", tmp_path / "given", tmp_path / "ref")
    assert set(got) == {"a.py: import sys is never used", "a.py: import sys appears twice", "a.py: old is never used", "in.csv, an input file, was changed", "tmp.txt is a stray file"}


def test_message_must_be_true(tmp_path):
    (tmp_path / "summary.json").write_text('{"total": 1234.5}')
    say = lambda m: E.message(m, tmp_path, "left out: 880.00")
    assert say("Wrote summary.json. The total is 1,234.50 and 880.00 was left out, 3 rows.") == []
    assert say("Wrote summary.json. The total is 1,243.50.") == ["the number 1243.5 appears nowhere in the files or tool output"]
    assert say("Wrote report.json with the total 1234.5.") == ["it names report.json, which does not exist"]
    assert say("ok") == ["there is no useful final message"]


def test_goal_file_is_created_and_editable(tmp_path):
    g = E.Goal.load("t", tmp_path)
    assert (g.original, g.unseen, g.want["minutes"], g.stop_after) == (3, 8, 5, 4)
    p = tmp_path / "t/goal.yaml"
    p.write_text(p.read_text().replace("minutes: 5", "minutes: 2"))
    assert E.Goal.load("t", tmp_path).want["minutes"] == 2


def test_time_report_names_the_waste(tmp_path):
    rows = [{"kind": "model", "timings": {"predicted_n": 300}}, {"kind": "action", "step": "a", "tool": "save", "result": "NOT SAVED. main belongs later"},
            {"kind": "model", "timings": {"predicted_n": 100}}, {"kind": "action", "step": "a", "tool": "save", "result": "Saved"}]
    (tmp_path / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
    r = E.time_report([tmp_path])
    assert "a: 2.0 actions, 400 output tokens" in r and "1x, 300 tokens, a, save: NOT SAVED" in r
