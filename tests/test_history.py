import json

from nightschool import history as H


def test_profile_keeps_general_rules_and_never_overreaches(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "DATA", tmp_path)
    texts = ["make a thumbnail for the video", "no dont put the title in it", "no use @assets/a.jpg instead", "no dont invent this"]
    monkeypatch.setattr(H, "load", lambda: [{"text": t, "session": "s", "time": 1.7e12} for t in texts])
    replies = {texts[1]: ("everything", "No title in thumbnails", "dont put the title in it"),
               texts[2]: ("thumbnails", "Use @assets/a.jpg", "use @assets/a.jpg instead"),
               texts[3]: ("thumbnails", "Never invent", "words the user never wrote")}

    class S:
        def chat(self, m, *a, **k):
            t = m[1]["content"].split("MESSAGE\n")[1]
            return {"text": json.dumps(dict(zip(("applies_to", "preference", "quote"), replies[t]), lasting=True))}
    p = H.build_profile(S(), say=lambda m: None)["prefs"]
    assert [x["preference"] for x in p] == ["No title in thumbnails"] and "make a thumbnail" in p[0]["applies_to"]
