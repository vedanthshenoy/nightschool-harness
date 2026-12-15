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
            meta["state"] = "done" if st.get("goal") in ("met", "stopped") and st["status"] == "promoted" else "skipped" if "not replayable" in st["why"] else "queued"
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
    for k, what in (("baseline", "Prompt only, no harness"), ("baseline_card", "Prompt and task card, no harness")):
        if b := st.get(k):
            L.append(f"- {what}: {b['full']}/{b['of']} tasks fully correct ({b['share']:.0%} of hidden tests)")
    for c in st.get("confirmations", []):
        L.append(f"- {c['version']} with Claude off: original {c['original']}, unseen {c['unseen']}" + (f", median {c['minutes']} min" if "minutes" in c else ""))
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
        for h in st["history"]:
            def short(x): return f"{x['correct']}/{x['runs']} correct, {x['minutes']} min" if isinstance(x, dict) else f"{x[0]} correct"
            L.append(f"- {h['version']} {'kept' if h['kept'] else 'rejected'}" + (f", for {h['gap']}" if h.get("gap") else "") + f" (from {short(h['was'])}"
                     + (f" to {short(h['score'])}" if h.get("score") else ", stopped by the quick test") + f"): {' '.join(h['change'].split())[:300]}")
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
    print(r["message"] + "\n")
    print(f"Done locally in {time.time() - t:.0f} s: " + (", ".join(p.relative_to(d / 'ws').as_posix() for p in changed) or "no files changed"))
    if (d / "backup").exists():
        print(f"Previous versions of edited files: {d / 'backup'}")
    return 0


def cmd_discover(a) -> int:
    from . import history
    ps = history.load()
    gs = history.discover(ps)
    known = {p.parent.name for p in HARNESSES.glob("*/active.json")}
    print(f"{len(ps)} prompts read. Requests that keep coming back:\n")
    for g in gs[:15]:
        sessions = {p["session"] for p in g["items"]}
        logs = [q for s in sessions for q in (Path.home() / ".claude" / "projects").glob(f"*/{s}.jsonl")]
        out = sum(bool(capture.parse(q)["outward"]) for q in logs)
        note = "  [most used a browser or sent something online: not replayable as they are]" if logs and out > len(logs) / 2 else ""
        print(f"{len(g['items']):3}x in {len(sessions)} sessions{note}\n     {' '.join(g['items'][-1]['text'].split())[:150]}")
    print(f"\nReady harnesses: {', '.join(sorted(known)) or 'none yet'}")
    return 0


def cmd_profile(a) -> int:
    from . import history
    from .server import Server
    with Server() as srv:
        prof = history.build_profile(srv)
    print(f"{len(prof['prefs'])} lasting preferences, saved in {intent.PROFILE}. Delete any line you disagree with.\n" + history.prefs_text())
    return 0


def _night_for(task: str):
    """A Night object for a task that already has cases, to judge or extend its evals. No model is started."""
    from .night import Night
    from .teacher import Teacher
    d = next((d for d, s in queued() if s.get("task") == task), None)
    if not d or not (DATA / "tasks" / task / "state.json").exists():
        raise SystemExit(f"No task called `{task}`. Known: {', '.join(p.parent.name for p in (DATA / 'tasks').glob('*/state.json')) or 'none'}")
    n = Night(d, Teacher(DATA / "teacher" / d.name[:8]), None, deadline=time.time() + 1e9)
    n.st = read_json(n.dir / "state.json")
    return n


def cmd_eval(a) -> int:
    """`eval <task>` shows every version against the goal. `eval add <task> "<rule>"` adds your own rule."""
    from . import evals
    if a.words[0] == "add":
        if len(a.words) != 3:
            raise SystemExit('Use: nightschool eval add <task> "never round the totals"')
        return add_rule(_night_for(a.words[1]), a.words[2])
    n = _night_for(a.words[0])
    if a.audit:
        n.audit_evals()
    goal = evals.Goal.load(n.task)
    active = (read_json(n.out / "active.json") or {}).get("version")
    print(f"{n.task}\n{'version':10}{'runs':>5}{'correct':>9}{'finished':>10}{'words':>7}{'questions':>11}{'message':>9}{'clean':>7}{'median min':>12}")
    for d in sorted(x for root in sorted(n.dir.glob("runs*")) for x in root.iterdir()):
        n.runs_root = d.parent
        r = list(n.seen(d).runs.values())
        if r:
            ok = lambda k: sum(k not in s.faults for s in r)
            mid = sorted(s.minutes for s in r)[len(r) // 2]
            where = "" if d.parent.name == "runs" else "@" + d.parent.name[5:]
            print(f"{d.name + where + ('*' if d.name == active and not where else ''):14}{len(r):>1}{sum(s.full for s in r):>9}{sum(s.done for s in r):>10}{ok('words'):>7}"
                  f"{ok('questions'):>11}{ok('message'):>9}{ok('clean'):>7}{mid:>12.1f}")
            if d.name == active:
                todo = goal.gaps(r)
    print("\n* in use. message and clean are judged on finished runs only.")
    if active:
        print("Goal: " + ("met" if not todo else "open: " + "; ".join(g[1] for g in todo)) + f"  ({evals.EVALS / n.task / 'goal.yaml'})")
    return 0


def add_rule(n, sentence: str) -> int:
    """A sentence becomes a test. It counts only if every accepted result follows it and broken ones do not."""
    from . import gate
    from .night import slug
    cases, problem = n.st["train"] + n.st["unseen"], ""
    for _ in range(3):
        r = n.t.rule(sentence, n.st["card"], "\n\n".join(n.case_text(c) for c in cases[:3]), problem)
        if r["conflict"].strip():
            print(f"Claude says the accepted results do not follow this rule: {r['conflict']}")
        bad = [c for c in cases if not gate.run_tests(n.case(c) / "reference", r["test"], n.case(c)).full]
        missed, broken = gate.survivors(n.case(cases[0]), r["test"], r["wrong"])
        if not bad and not missed and len(broken) < len(r["wrong"]):
            p = n.evals / n.task / "rules" / f"{slug(r['name'])}.py"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"# {sentence}\n{r['test']}", "utf8", newline="\n")
            print(f"Added {p}. It now counts as a must for every run of {n.task}.")
            return 0
        problem = (f"The accepted results of {bad} fail it. " if bad else "") + (f"These violations pass: {[w['name'] for w in missed]}. " if missed else "") + "; ".join(broken)
    print(f"Could not turn this into a reliable test: {problem}")
    return 1


TASK_NAME = "Nightschool"


def cmd_install(a) -> int:
    """Capture every project and schedule the nightly run. `--undo` removes both."""
    import subprocess
    p = Path.home() / ".claude" / "settings.json"
    s = read_json(p) or {}
    hooks = s.setdefault("hooks", {})
    for ev in ("UserPromptSubmit", "SessionEnd"):
        hooks[ev] = [e for e in hooks.get(ev, []) if "nightschool.capture" not in json.dumps(e)]
        if not a.undo:
            hooks[ev] += capture.hook_settings(sys.executable)["hooks"][ev]
        if not hooks[ev]:
            del hooks[ev]
    if not hooks:
        del s["hooks"]
    if p.exists():
        shutil.copy2(p, DATA / f"settings.backup-{time.strftime('%Y%m%d-%H%M%S')}.json")
    write_json(p, s)
    if a.undo:
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True)
        print("Removed the hooks and the nightly run. Your harnesses and data are untouched.")
        return 0
    bat = DATA / "night.bat"
    bat.write_text(f'@echo off\r\ncd /d "{DATA.parent}"\r\n"{sys.executable}" -m nightschool.cli night --until {a.until} >> "{DATA / "night-console.log"}" 2>&1\r\n', "utf8")
    r = subprocess.run(["schtasks", "/Create", "/F", "/SC", "DAILY", "/ST", a.at, "/TN", TASK_NAME, "/TR", f'"{bat}"'], capture_output=True, text=True)
    if r.returncode:
        print(f"Hooks are on, but scheduling failed: {r.stderr.strip()}")
        return 1
    print(f"On. Sessions in every project are captured, and the night runs from {a.at} to {a.until} while you are logged in.\nUndo with: nightschool install --undo")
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
    p = sub.add_parser("eval", help="every version against the goal; `eval add <task> \"<rule>\"` adds your own rule")
    p.add_argument("words", nargs="+", metavar="task"); p.add_argument("--audit", action="store_true", help="check the hidden tests with planted mistakes first"); p.set_defaults(f=cmd_eval)
    p = sub.add_parser("run", help="do a task locally with a learned harness")
    p.add_argument("prompt"); p.add_argument("--folder", default="."); p.add_argument("--task"); p.set_defaults(f=cmd_run)
    p = sub.add_parser("discover", help="find tasks you keep asking for"); p.set_defaults(f=cmd_discover)
    p = sub.add_parser("profile", help="learn your lasting preferences from past corrections, locally"); p.set_defaults(f=cmd_profile)
    p = sub.add_parser("install", help="capture every project and run every night")
    p.add_argument("--at", default="01:00"); p.add_argument("--until", default="07:00"); p.add_argument("--undo", action="store_true"); p.set_defaults(f=cmd_install)
    a = ap.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
