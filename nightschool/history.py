"""Learn from your own prompt history, on this machine only: which tasks keep coming back, and what you keep correcting."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .capture import redact
from .paths import DATA, read_json, write_json

HISTORY = Path.home() / ".claude" / "history.jsonl"
CORRECTION = re.compile(r"^(no|nope|dont|don't|not |instead|wrong|still|again|i said|i meant|use |always|never)\b"
                        r"|\b(dont|don't|never|always|instead of|not like|i (said|meant|asked)|rather than|without)\b", re.I)
STOP = set("a an and the to of in on for is it this that with as i me my you your be are was do does can if or at from by so just also all "
           "some any use make create give get then there have has want need".split())


def load() -> list[dict]:
    out = []
    for line in open(HISTORY, encoding="utf8", errors="replace"):
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = re.sub(r"<[^>]+>|\[Pasted text[^\]]*\]|\[Image[^\]]*\]", " ", o.get("display", "")).strip()
        if t and not re.match(r"!|/(?!btw)\w+", t):
            out.append({"text": t, "session": o.get("sessionId"), "project": o.get("project", ""), "time": o.get("timestamp", 0)})
    return out


def words(s: str) -> set[str]:
    s = re.sub(r"@\S+|https?://\S+|[A-Za-z]:\\\S+", " ", s.lower())
    return {w for w in re.findall(r"[a-z]{3,}", s) if w not in STOP}


def discover(prompts: list[dict], alike: float = 0.45, least: int = 3) -> list[dict]:
    """Group similar requests. Each group keeps the words most of its members share, so one odd prompt cannot drag it away."""
    groups: list[dict] = []
    for p in prompts:
        w = words(p["text"])
        if len(w) < 3:
            continue
        best, score = None, 0.0
        for g in groups:
            s = len(w & g["core"]) / len(w | g["core"])
            if s > score:
                best, score = g, s
        if best and score >= alike:
            best["items"].append(p)
            for x in w:
                best["count"][x] = best["count"].get(x, 0) + 1
            best["core"] = {x for x, n in best["count"].items() if n >= len(best["items"]) / 2}
        else:
            groups.append({"items": [p], "core": w, "count": {x: 1 for x in w}})
    return sorted((g for g in groups if len(g["items"]) >= least), key=lambda g: -len(g["items"]))


ONE_FILE = re.compile(r"@\S*[\w.]|[\w-]+\.(?:md|m4a|mp3|mp4|mov|wav|jpe?g|png|pdf|docx?|csv|json|txt|html|py|js|tsx?)\b", re.I)


def build_profile(server, say=print) -> dict:
    """The student reads each correction next to the request before it. Only verbatim evidence is kept."""
    prompts, items = load(), []
    cand = [(prompts[i - 1]["text"] if i and prompts[i - 1]["session"] == p["session"] else "", p) for i, p in enumerate(prompts)
            if len(p["text"]) < 700 and CORRECTION.search(p["text"])]
    say(f"Reading {len(cand)} corrections out of {len(prompts)} prompts")
    schema = {"type": "object", "additionalProperties": False, "required": ["lasting", "applies_to", "preference", "quote"], "properties": {
        "lasting": {"type": "boolean"}, "applies_to": {"type": "string", "maxLength": 60}, "preference": {"type": "string", "maxLength": 300},
        "quote": {"type": "string", "maxLength": 160}}}
    for before, p in cand:
        r = server.chat([{"role": "system", "content":
                          "A user corrects or instructs an assistant. Decide if it shows a lasting preference: a rule that would also apply to "
                          "other tasks of the same kind next month. One-off content edits, bug reports and questions are not lasting. "
                          "applies_to names the kind of task (or \"everything\"), preference states the rule, quote copies the exact words."},
                         {"role": "user", "content": f"EARLIER REQUEST\n{before[:500] or '(none)'}\n\nMESSAGE\n{p['text']}"}], schema, max_tokens=300)
        try:
            a = json.loads(r["text"])
        except json.JSONDecodeError:
            continue
        q = " ".join(a["quote"].lower().split())
        if ONE_FILE.search(a["preference"] + " " + a["quote"]):  # names this project's files, so it cannot be a general rule
            continue
        if a["applies_to"].strip().lower() in ("everything", "anything", "all", "all tasks", "general"):
            # One correction is no proof for every kind of task. Tie it to the work it came from.
            a["applies_to"] = "work like \"" + " ".join((before or p["text"]).split())[:90] + "\""
        if a["lasting"] and len(q) > 5 and q in " ".join(p["text"].lower().split()):
            items.append({"applies_to": redact(a["applies_to"]), "preference": redact(a["preference"]), "evidence": redact(a["quote"]),
                          "when": time.strftime("%Y-%m-%d", time.localtime(p["time"] / 1000))})
    prof = read_json(DATA / "profile.json") or {}
    prof.update(prefs=items, built=time.strftime("%Y-%m-%d"))
    write_json(DATA / "profile.json", prof)
    return prof


def prefs_text() -> str:
    prefs = (read_json(DATA / "profile.json") or {}).get("prefs", [])
    return "\n".join(f"- {p['applies_to']}: {p['preference']} (\"{p['evidence']}\")" for p in prefs)
