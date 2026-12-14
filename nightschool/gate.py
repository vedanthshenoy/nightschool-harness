"""Decides what counts: hidden tests, whether a harness change is kept, and when a harness is ready."""
from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import sandbox

PROMOTE_ORIGINAL = 3       # of 3 seeds on the original task
PROMOTE_UNSEEN = 8 / 9     # share of unseen attempts


@dataclass
class Score:
    """One attempt: how many hidden tests passed, and whether the student finished. Unfinished work is never handed to the
    user, so it does not count as a success even when its files happen to be right."""
    passed: int
    total: int
    detail: str = ""
    done: bool = True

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

    def key(self, keys=None) -> tuple[int, float]:
        r = [s for k, s in self.runs.items() if keys is None or k in keys]
        return sum(s.full for s in r), round(sum(s.share for s in r), 3)

    def all_full(self) -> bool:
        return bool(self.runs) and all(s.full for s in self.runs.values())


def run_tests(ws: Path, test: str) -> Score:
    """Score a finished folder. Works on a copy, so tests cannot change the attempt."""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "test_hidden.py").write_text(test, "utf8", newline="\n")
        r = sandbox.run(ws, "python3 -m pytest -q -p no:cacheprovider --tb=short --rootdir=/harness /harness/test_hidden.py",
                        harness=Path(d), timeout=120, sync=False)
    n = {k: int(v) for v, k in re.findall(r"(\d+) (passed|failed|error)", r.out)}
    total = sum(n.values())
    return Score(n.get("passed", 0), total, r.out[-6000:] + ("\n(timed out)" if r.timed_out else ""))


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


def better(new: Card, old: Card) -> bool:
    """Strictly better on the runs both have: more full passes, or equally many and a higher share of tests."""
    common = set(new.runs) & set(old.runs)
    return bool(common) and new.key(common) > old.key(common)


def hopeless(new: Card, old: Card, total: int) -> bool:
    """True once the runs left cannot make `new` beat `old` any more. Saves hours of GPU time."""
    left = total - len(new.runs)
    full, share = new.key()
    return (full + left, round(share + left, 3)) <= old.key()


def no_gain(new: Card, old: Card, after: int = 3) -> bool:
    """The hardest attempts run first. No gain on the first few of them means the change did not address the problem."""
    return len(new.runs) >= after and new.key() <= old.key(new.runs)


def ready(original: list[Score], unseen: list[Score]) -> bool:
    return (len(original) >= PROMOTE_ORIGINAL and all(s.full for s in original) and bool(unseen)
            and sum(s.full for s in unseen) >= PROMOTE_UNSEEN * len(unseen) - 1e-9)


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
