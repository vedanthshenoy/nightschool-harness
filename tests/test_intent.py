from nightschool import intent

SLOTS = {"output_file": {"question": "Where should the result go?", "default": "summary.json"},
         "currency": {"question": "Which currency?", "risk": "high"},
         "style": {"question": "Any style?"}}


def test_quote_must_be_real():
    filled = {"output_file": {"source": "prompt", "quote": "call it out.json", "value": "out.json"}}
    assert intent.resolve(SLOTS, filled, "please call it  OUT.json", "")["output_file"]["value"] == "out.json"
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
