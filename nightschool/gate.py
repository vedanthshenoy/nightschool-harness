"""Decides what counts: hidden tests, whether a harness change is kept, and when a harness is ready."""
from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import sandbox


@dataclass
class Score:
    """One attempt: how many hidden tests passed, and whether the student finished. Unfinished work is never handed to the
    user, so it does not count as a success even when its files happen to be right. `faults` are the other evals it failed."""
    passed: int
    total: int
    detail: str = ""
    done: bool = True
    faults: dict = field(default_factory=dict)
    minutes: float = 0.0

    @property
    def full(self) -> bool:
        return self.done and self.total > 0 and self.passed == self.total

    @property
    def share(self) -> float:
        return self.passed / self.total if self.total else 0.0


@dataclass
class Card:
    """Scores of one harness version, keyed by 'case#seed'."""
    runs: dict = field(default_factory=dict)

    def of(self, keys=None) -> list[Score]:
        return [s for k, s in self.runs.items() if keys is None or k in keys]

    def key(self, keys=None) -> tuple[int, float]:
        r = self.of(keys)
        return sum(s.full for s in r), round(sum(s.share for s in r), 3)

    def faults(self, keys=None) -> int:
        return sum(len(s.faults) for s in self.of(keys))

    def minutes(self, keys=None) -> float:
        return sum(s.minutes for s in self.of(keys))

    def all_full(self) -> bool:
        return bool(self.runs) and all(s.full for s in self.runs.values())


def run_tests(ws: Path, test: str, case: Path | None = None) -> Score:
    """Score a finished folder. Works on a copy, so tests cannot change the attempt.
    With `case`, the test can also read /harness/given (the untouched inputs) and /harness/reference (the accepted result)."""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "test_hidden.py").write_text(test, "utf8", newline="\n")
        if case:
            shutil.copytree(case / "files", Path(d) / "given")
            shutil.copytree(case / "reference", Path(d) / "reference")
        r = sandbox.run(ws, "python3 -m pytest -q -p no:cacheprovider --tb=short --rootdir=/harness /harness/test_hidden.py",
                        harness=Path(d), timeout=120, sync=False)
    n = {k: int(v) for v, k in re.findall(r"(\d+) (passed|failed|error)", r.out)}
    total = sum(n.values())
    return Score(n.get("passed", 0), total, r.out[-6000:] + ("\n(timed out)" if r.timed_out else ""))


def apply_wrong(ws: Path, wrong: dict) -> str:
    """Turn a correct folder into a plausible wrong one. Returns the problem if the edit does not fit."""
    for e in wrong["edits"]:
        p = sandbox.safe_path(ws, e["path"])
        if not p.exists():
            return f"{e['path']} does not exist"
        if e.get("delete"):
            p.unlink()
            continue
        t = p.read_text("utf8")
        if not e.get("old") or t.count(e["old"]) != 1:
            return f"the text to replace in {e['path']} occurs {t.count(e.get('old') or '') if e.get('old') else 0} times, not once"
        p.write_text(t.replace(e["old"], e.get("new", "")), "utf8", newline="\n")
    return ""


def survivors(case: Path, test: str, wrongs: list[dict]) -> tuple[list[dict], list[str]]:
    """A test is only worth something if wrong work fails it. Returns (wrong solutions it lets through, edits that did not apply)."""
    missed, broken = [], []
    for w in wrongs:
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d) / "ws"
            shutil.copytree(case / "files", ws)
            shutil.copytree(case / "reference", ws, dirs_exist_ok=True)
            try:
                problem = apply_wrong(ws, w)
            except (ValueError, OSError) as e:
                problem = str(e)
            if problem:
                broken.append(f"{w['name']}: {problem}")
            elif run_tests(ws, test, case).full:
                missed.append(w)
    return missed, broken


def check_case(files: Path, reference: Path, test: str) -> str:
    """A hidden test only counts if the reference passes it and the untouched folder does not. Returns the problem, if any."""
    with tempfile.TemporaryDirectory() as d:
        ws = Path(d) / "ws"
        shutil.copytree(files, ws)
        empty = run_tests(ws, test)
        if empty.full:
            return "The test passes even when nothing was done."
        shutil.copytree(reference, ws, dirs_exist_ok=True)
        ref = run_tests(ws, test)
        if not ref.full:
            return f"The reference solution fails its own test ({ref.passed}/{ref.total} passed):\n{ref.detail[-3000:]}"
    return ""


FASTER = 0.9  # runs vary, so less than 10% is noise


def better(new: Card, old: Card) -> bool:
    """Closer to the goal, on the runs both have. Correct results first, then the other evals, then time. A harness that loses a
    correct run is never better, however fast it is."""
    common = set(new.runs) & set(old.runs)
    if not common:
        return False
    a, b = new.key(common), old.key(common)
    if a != b:
        return a > b
    if new.faults(common) != old.faults(common):
        return new.faults(common) < old.faults(common)
    return new.minutes(common) < FASTER * old.minutes(common)


def hopeless(new: Card, old: Card, total: int) -> bool:
    """True once the runs left cannot make `new` beat `old` any more. Saves hours of GPU time."""
    left = total - len(new.runs)
    full, share = new.key()
    best = (full + left, round(share + left, 3))
    if best == old.key():  # at most as correct: only progress if correctness was not the problem
        return not old.all_full() or new.faults() > old.faults()
    return best < old.key()


def no_gain(new: Card, old: Card, after: int = 3) -> bool:
    """The hardest attempts run first. No gain on the first few of them means the change did not address the problem."""
    return len(new.runs) >= after and not better(new, old)


def ready(original: list[Score], unseen: list[Score], goal) -> bool:
    return (len(original) >= 3 and sum(s.full for s in original) >= goal.original and bool(unseen)
            and sum(s.full for s in unseen) >= goal.unseen / 9 * len(unseen) - 1e-9)


def leaked(harness_text: str, reference: str, run: int = 6) -> str:
    """Find `run` consecutive meaningful lines of the reference solution inside a harness."""
    def lines(s):
        return [x for x in (re.sub(r"\s+", "", y) for y in s.splitlines()) if len(x) > 8 and not x.startswith(("import", "from", "#"))]
    ref, have = lines(reference), "\n".join(lines(harness_text))
    for i in range(len(ref) - run + 1):
        chunk = "\n".join(ref[i:i + run])
        if chunk in have:
            return chunk[:300]
    return ""
