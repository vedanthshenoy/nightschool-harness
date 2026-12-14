from nightschool.evals import Goal
from nightschool.gate import Card, Score, better, hopeless, leaked
from nightschool.gate import ready as _ready


def ready(a, b):
    return _ready(a, b, Goal())


def card(**k):
    return Card({a.replace("_", "#"): Score(*v) for a, v in k.items()})


def test_better_needs_strict_gain():
    old = card(a_1=(4, 4), b_1=(1, 4))
    assert better(card(a_1=(4, 4), b_1=(2, 4)), old)
    assert not better(card(a_1=(4, 4), b_1=(1, 4)), old)
    assert not better(card(a_1=(3, 4), b_1=(3, 4)), old)  # loses a full pass


def test_hopeless_stops_only_when_it_cannot_win():
    old = card(a_1=(4, 4), b_1=(4, 4), c_1=(0, 4))
    assert not hopeless(card(c_1=(4, 4)), old, 3)
    assert hopeless(card(c_1=(0, 4)), old, 3)


def test_ready_bar():
    ok, bad = Score(4, 4), Score(3, 4)
    assert ready([ok] * 3, [ok] * 8 + [bad]) and not ready([ok] * 3, [ok] * 7 + [bad] * 2)
    assert not ready([ok, ok, bad], [ok] * 9) and not ready([ok] * 3, [])


def test_leak_detection():
    sol = "\n".join(f"value_{i} = compute_something({i})" for i in range(12))
    assert leaked("header\n" + sol.replace("    ", ""), sol) and not leaked("value_1 = compute_something(1)\nother thing here", sol)


def test_no_gain_on_hardest_runs_stops():
    from nightschool.gate import no_gain
    old = card(a_1=(0, 4), b_1=(1, 4), c_1=(2, 4), d_1=(3, 4))
    assert no_gain(card(a_1=(0, 4), b_1=(1, 4), c_1=(2, 4)), old) and not no_gain(card(a_1=(1, 4), b_1=(1, 4), c_1=(2, 4)), old)
    assert not no_gain(card(a_1=(0, 4), b_1=(0, 4)), old)


def test_unfinished_work_is_not_a_success():
    right_but_unfinished = Score(4, 4, done=False)
    assert not right_but_unfinished.full and not ready([Score(4, 4)] * 3, [Score(4, 4)] * 7 + [right_but_unfinished] * 2)


def test_correct_first_then_other_evals_then_time():
    def c(full=3, faults=0, minutes=8.0):
        return Card({f"a#{i}": Score(4 if i < full else 3, 4, faults={"clean": ["x"]} if i < faults else {}, minutes=minutes) for i in range(3)})
    assert not better(c(full=2, minutes=1), c())                 # faster, but loses a correct run
    assert better(c(minutes=7), c()) and not better(c(minutes=7.5), c())  # 10% faster counts, 6% is noise
    assert better(c(minutes=20), c(faults=1)) and not better(c(faults=1, minutes=1), c())


def test_goal_names_the_biggest_gap_first():
    ok = Score(4, 4, minutes=9)
    g = Goal()
    assert [x[0] for x in g.gaps([ok, Score(4, 4, done=False, minutes=9), Score(4, 4, faults={"clean": ["x"]}, minutes=9)])] == ["correct", "clean", "minutes"]
    assert g.gaps([Score(4, 4, minutes=4)] * 3) == []
