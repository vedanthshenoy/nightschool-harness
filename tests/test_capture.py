import io
import json
import sys

import pytest

from nightschool import capture
from nightschool.paths import DATA


def test_redact():
    body = "Abc123xyz" * 4  # assembled here so no key-shaped string sits in the repo
    s = capture.redact(f"key sk-{body} and password=hunter2hunter2 and ghp_{body} Authorization: Bearer {body}")
    assert body not in s and "hunter2" not in s
    assert s.count("[REDACTED]") == 4 and "password=[REDACTED]" in s and "Bearer [REDACTED]" in s


def test_outward_is_flagged():
    ev = [{"kind": "tool", "name": "Bash", "input": {"command": c}} for c in ("ls", "git push origin x", "curl -s http://a/b", "curl -fL -o x http://a/b")]
    ev.append({"kind": "tool", "name": "mcp__claude-in-chrome__navigate", "input": {}})
    assert capture.outward(ev) == ["git push origin x", "mcp__claude-in-chrome__navigate"]


def _fire(monkeypatch, name, cwd, transcript="t.jsonl"):
    ev = {"session_id": "s1", "cwd": str(cwd), "hook_event_name": name, "transcript_path": transcript}
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": io.BytesIO(json.dumps(ev).encode())}))
    assert capture.hook() == 0


def test_hook_keeps_the_starting_files(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "QUEUE", tmp_path / "q")
    w = tmp_path / "w"; w.mkdir()
    (w / "a.txt").write_text("before"); (w / ".env").write_text("SECRET=1")
    _fire(monkeypatch, "UserPromptSubmit", w)
    (w / "a.txt").write_text("after")
    _fire(monkeypatch, "UserPromptSubmit", w)  # a second prompt must not replace the first snapshot
    _fire(monkeypatch, "SessionEnd", w)
    q = tmp_path / "q" / "s1"
    assert (q / "before/a.txt").read_text() == "before" and (q / "after/a.txt").read_text() == "after"
    assert not (q / "before/.env").exists()
    assert json.loads((q / "session.json").read_text())["state"] == "queued"


def test_teacher_sessions_are_not_captured(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "QUEUE", tmp_path / "q")
    monkeypatch.setenv(capture.TEACHER_FLAG, "1")
    assert capture.hook() == 0 and not (tmp_path / "q").exists()


def test_parser_on_real_sessions():
    files = sorted((DATA / "archive").glob("*/projects/*/*.jsonl"), key=lambda p: p.stat().st_size)[:40]
    if not files:
        pytest.skip("no archived sessions on this machine")
    parsed = [capture.parse(f) for f in files]
    assert sum(bool(p["prompts"]) for p in parsed) > len(files) * 0.6
    assert not any(x.startswith("<command-") for p in parsed for x in p["prompts"])
    assert all(len(capture.render(p, 20_000)) < 21_000 for p in parsed)
