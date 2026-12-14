from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
import time
from pathlib import Path

from . import capture, intent, power
from .paths import DATA, HARNESSES, read_json, write_json


def _deadline(hhmm: str) -> float:
    h, m = map(int, hhmm.split(":"))
    now = dt.datetime.now()
    d = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return (d if d > now else d + dt.timedelta(days=1)).timestamp()


def queued() -> list[tuple[Path, dict]]:
    out = [(p.parent, read_json(p)) for p in capture.QUEUE.glob("*/session.json")]
    return sorted(out, key=lambda x: x[1]["started"])


def cmd_hooks(a) -> int:
    """Add the capture hooks to one project folder, keeping whatever settings are already there."""
    p = Path(a.folder).resolve() / ".claude" / "settings.local.json"
    s = read_json(p) or {}
    hooks = s.setdefault("hooks", {})
    for ev, entries in capture.hook_settings(sys.executable)["hooks"].items():
        if "nightschool.capture" not in json.dumps(hooks.get(ev, [])):
            hooks.setdefault(ev, []).extend(entries)
    write_json(p, s)
    print(f"Capturing Claude Code sessions started in {p.parent.parent}")
    return 0


def cmd_queue(a) -> int:
    for d, s in queued():
        tr = Path(s["transcript"])
        prompt = (capture.parse(tr)["prompts"] or ["(no prompt)"])[0] if tr.exists() else "(transcript missing)"
        print(f"{s['state']:9} {s['id'][:8]}  {s.get('task') or '-':24} {prompt[:90]}")
    return 0


def cmd_night(a) -> int:
    from .night import Night
    from .server import Server
    from .teacher import Teacher
    problems = power.preflight()
    if problems and not a.force:
        print("\n".join(problems) + "\nRun again with --force to start anyway.")
        return 1
    todo = [(d, s) for d, s in queued() if (s["id"].startswith(a.session) or s.get("task") == a.session if a.session else s["state"] == "queued")]
    if not todo:
        print("Nothing queued.")
        return 0
    end = _deadline(a.until)
    with power.Awake(), Server() as srv:
        for d, s in todo:
            t = Teacher(DATA / "teacher" / s["id"][:8], a.model)
            n = Night(d, t, srv, deadline=end, say=lambda m: print(m, flush=True))
            st = n.run()
            meta = read_json(d / "session.json")
            meta["state"] = "done" if st["status"] == "promoted" else "skipped" if "not replayable" in st["why"] else "queued"
            write_json(d / "session.json", meta)
            if n.task:
                write_json(n.dir / "usage.json", {"claude_calls": t.calls, "claude_output_tokens": t.out_tokens})
                print("\n" + report(n.task))
            if st["status"] == "deadline":
                break
    return 0


def report(task: str) -> str:
    d = DATA / "tasks" / task
    st, use = read_json(d / "state.json"), read_json(d / "usage.json") or {}
    L = [f"# {task}: {st['status']}", st.get("why", ""), ""]
    b = st.get("baseline")
    if b:
        L.append(f"- Without a harness: {b['full']}/{b['of']} tasks fully correct ({b['share']:.0%} of hidden tests)")
    for c in st.get("confirmations", []):
        L.append(f"- {c['version']} with Claude off: original {c['original']}, unseen {c['unseen']}")
    if st.get("local_only"):
        L.append(f"- Extra local runs after the usage limit: {st['local_only']}")
    L.append(f"- Claude calls: {use.get('claude_calls', '?')}, output tokens: {use.get('claude_output_tokens', '?')}")
    mins = [read_json(p) for p in (d / "runs").glob("*/*/score.json")]
    if mins:
        L.append(f"- Student attempts: {len(mins)}, {sum(m['minutes'] for m in mins) / len(mins):.1f} min each on average")
        briefs = [m for m in mins if m["brief"]]
        if briefs:
            L.append(f"- Details stated in the prompt but missed: {sum(len(m['missed_slots']) for m in briefs)} across {len(briefs)} runs")
    if st.get("history"):
        L.append("\n## Harness changes")
        L += [f"- {h['version']} {'kept' if h['kept'] else 'rejected'} ({h['was'][0]} -> {h['score'][0]} correct): {h['change'][:300]}" for h in st["history"]]
    text = "\n".join(L)
    (d / "report.md").write_text(text, "utf8")
    return text


def cmd_report(a) -> int:
    tasks = [a.task] if a.task else [p.parent.name for p in (DATA / "tasks").glob("*/state.json")]
    print("\n\n".join(report(t) for t in tasks) or "No nights yet.")
    return 0


def pick_task(prompt: str, server) -> str | None:
    """Which promoted harness fits this prompt? The student chooses from the cards' first lines."""
    ready = [p.parent.name for p in HARNESSES.glob("*/active.json")]
    if not ready:
        return None
    heads = {t: " ".join((HARNESSES / t / read_json(HARNESSES / t / "active.json")["version"] / "card.md").read_text("utf8").split()[:80]) for t in ready}
    r = server.chat([{"role": "system", "content": "Pick the kind of task this request belongs to, or \"none\"."},
                     {"role": "user", "content": f"REQUEST\n{prompt}\n\nKINDS\n" + "\n".join(f"- {t}: {h}" for t, h in heads.items())}],
                    {"type": "object", "properties": {"task": {"enum": [*ready, "none"]}}, "required": ["task"]}, max_tokens=60)
    t = json.loads(r["text"])["task"]
    return None if t == "none" else t


def cmd_run(a) -> int:
    from .harness import Harness
    from .server import Server
    from .student import SKIP, Student, listing
    src = Path(a.folder).resolve()
    with Server() as srv:
        task = a.task or pick_task(a.prompt, srv)
        if not task:
            print("No harness is ready for this kind of task yet. Do it once with Claude Code and let a night run learn it.")
            return 2
        active = read_json(HARNESSES / task / "active.json")
        if not active:
            print(f"The harness for `{task}` has not been promoted yet.")
            return 2
        h = Harness(HARNESSES / task / active["version"])
        d = DATA / "local" / time.strftime("%Y%m%d-%H%M%S")
        info = capture.snapshot(src, d / "ws")
        if info["skipped"]:
            print(f"Left out (too large, or looks like a secret): {', '.join(info['skipped'][:8])}")
        before = {p.relative_to(d / "ws"): p.read_bytes() for p in (d / "ws").rglob("*") if p.is_file()}
        st = Student(srv, h, d / "ws", d / "trace.jsonl", seed=int(time.time()) % 997)
        t = time.time()
        brief = st.make_brief(a.prompt, task)
        qs = intent.questions(brief)
        brief = intent.answer(brief, {k: input(f"{q} ") for k, q in qs} if qs and sys.stdin.isatty() else {})
        print(f"[{task} {active['version']}] {intent.assumptions(brief)}", flush=True)
        r = st.run(a.prompt, brief)
    changed = [p for p in (d / "ws").rglob("*") if p.is_file() and not SKIP & set(p.parts) and before.get(p.relative_to(d / "ws")) != p.read_bytes()]
    if not r["completed"]:
        print(f"The student could not finish ({r['reason']}). Nothing in your folder was changed. Its work is in {d / 'ws'}")
        return 1
    for p in changed:
        rel = p.relative_to(d / "ws")
        dest = src / rel
        if rel in before:  # it edited one of your files: keep the old one
            (d / "backup" / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, d / "backup" / rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    print(f"Done locally in {time.time() - t:.0f} s: " + (", ".join(p.relative_to(d / 'ws').as_posix() for p in changed) or "no files changed"))
    if (d / "backup").exists():
        print(f"Previous versions of edited files: {d / 'backup'}")
    return 0


def main(argv=None) -> int:
    for f in (sys.stdout, sys.stderr):
        f.reconfigure(encoding="utf8", errors="replace")
    ap = argparse.ArgumentParser(prog="nightschool", description=__import__("nightschool").__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("hooks", help="capture Claude Code sessions started in a folder"); p.add_argument("folder"); p.set_defaults(f=cmd_hooks)
    p = sub.add_parser("queue", help="list captured sessions"); p.set_defaults(f=cmd_queue)
    p = sub.add_parser("night", help="learn the queued tasks")
    p.add_argument("--session", "--task", help="one session id or task name"); p.add_argument("--until", default="07:00")
    p.add_argument("--model", help="Claude model for the teacher"); p.add_argument("--force", action="store_true"); p.set_defaults(f=cmd_night)
    p = sub.add_parser("report", help="what the nights achieved"); p.add_argument("task", nargs="?"); p.set_defaults(f=cmd_report)
    p = sub.add_parser("run", help="do a task locally with a learned harness")
    p.add_argument("prompt"); p.add_argument("--folder", default="."); p.add_argument("--task"); p.set_defaults(f=cmd_run)
    a = ap.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
