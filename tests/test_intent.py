from nightschool import intent

SLOTS = {"output_file": {"question": "Where should the result go?", "default": "summary.json"},
         "currency": {"question": "Which currency?", "risk": "high"},
         "style": {"question": "Any style?"}}


def test_quote_must_be_real():
    filled = {"output_file": {"source": "prompt", "quote": "call it out.json", "value": "out.json"}}
    assert intent.resolve(SLOTS, filled, "please call it  OUT.json", "")["output_file"]["value"].startswith("out.json (stated in the request")
    r = intent.resolve(SLOTS, filled, "make a summary", "")["output_file"]
    assert r == {"value": "summary.json", "source": "default"}


def test_order_prompt_profile_default_ask():
    prof = {"output_file": {"value": "report.json", "evidence": "always report.json"}}
    r = intent.resolve(SLOTS, {}, "x", "", prof)
    assert [r[k]["source"] for k in SLOTS] == ["profile", "ask", "guess"]
    assert intent.questions(r) == [("currency", "Which currency?")]


def test_overnight_never_waits():
    r = intent.answer(intent.resolve(SLOTS, {}, "x", ""), {})
    assert r["currency"]["source"] == "guess" and not intent.questions(r)
    assert "currency" in intent.assumptions(r)


def test_discover_groups_repeats():
    from nightschool.history import discover
    reel = "use the @{0}.md and create a flat motion graphics explainer with kinetic typography, use @{0}.m4a as voiceover"
    ps = [{"text": reel.format(i), "session": i} for i in range(5)] + [{"text": t, "session": 9} for t in
          ("fix the login page redirect bug please", "what is the best laptop cooling pad", "apply for jobs in berlin today")]
    g = discover(ps)
    assert len(g) == 1 and len(g[0]["items"]) == 5


def test_vague_words_do_not_replace_a_default():
    slots = {"bad_rows": {"question": "?", "default": "skip and report"}, "name": {"question": "?", "default": "summary.json"}}
    p = "some rows are bad so handle it, save it as json"
    f = {"bad_rows": {"source": "prompt", "quote": "some rows are bad so handle it", "value": "skip"},
         "name": {"source": "prompt", "quote": "save it as json", "value": "summary.json"}}
    assert {v["source"] for v in intent.resolve(slots, f, p, "").values()} == {"default"}
