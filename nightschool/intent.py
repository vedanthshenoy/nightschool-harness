"""Understand first, ask last.

The student fills the harness's slots from the prompt. Its answers are then checked by code: a value only counts as
"from the prompt" or "from the files" if the words it quotes are really there. Everything else falls through to the
user's profile, then the harness default, and only then to a question.
"""
from __future__ import annotations

import re

from .paths import DATA, read_json

PROFILE = DATA / "profile.json"


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def brief_schema(slots: dict) -> dict:
    one = {"type": "object", "additionalProperties": False, "required": ["source", "quote", "value"],
           "properties": {"source": {"enum": ["prompt", "files", "unknown"]},
                          "quote": {"type": "string", "maxLength": 160}, "value": {"type": "string", "maxLength": 200}}}
    return {"type": "object", "properties": {k: one for k in slots}, "required": list(slots), "additionalProperties": False}


def brief_messages(slots: dict, prompt: str, files: str) -> list[dict]:
    qs = "\n".join(f"- {k}: {v['question']}" for k, v in slots.items())
    return [{"role": "system", "content":
             "You read a short, informal request and fill in what it says. For each item: if the request answers it, "
             'source is "prompt" and quote copies the exact words. If the folder listing answers it, source is "files" '
             'and quote copies the exact text. Otherwise source is "unknown" with empty quote and value. Do not guess.'},
            {"role": "user", "content": f"REQUEST\n{prompt}\n\nFOLDER\n{files}\n\nITEMS\n{qs}"}]


def profile_defaults(slots: dict, task: str, profile: dict | None = None) -> dict:
    """Profile entries that name a slot, for this task or for all tasks."""
    prof = profile if profile is not None else (read_json(PROFILE) or {})
    out = {}
    for it in prof.get("items", []):
        if it.get("slot") in slots and it.get("task", "*") in ("*", task):
            out[it["slot"]] = it
    return out


def resolve(slots: dict, filled: dict, prompt: str, files: str, prof: dict | None = None) -> dict:
    """slot -> {value, source, quote}. Sources: prompt, files, profile, default, ask, guess."""
    prof = prof or {}
    texts = {"prompt": _norm(prompt), "files": _norm(files)}
    out = {}
    for k, s in slots.items():
        a = filled.get(k) or {}
        src, quote, val = a.get("source"), _norm(a.get("quote", "")), str(a.get("value", "")).strip()
        if src in texts and val and len(quote) >= 2 and quote in texts[src]:
            out[k] = {"value": val, "source": src, "quote": a["quote"]}
        elif k in prof:
            out[k] = {"value": prof[k]["value"], "source": "profile", "quote": prof[k].get("evidence", "")}
        elif s.get("default") not in (None, ""):
            out[k] = {"value": s["default"], "source": "default"}
        elif s.get("risk") == "high":
            out[k] = {"value": s.get("guess", ""), "source": "ask", "question": s["question"]}
        else:
            out[k] = {"value": s.get("guess", "use your best judgment"), "source": "guess"}
    return out


def questions(brief: dict) -> list[tuple[str, str]]:
    return [(k, v["question"]) for k, v in brief.items() if v["source"] == "ask"]


def answer(brief: dict, answers: dict) -> dict:
    """Overnight there are no answers: an open question becomes a logged guess, never a wait."""
    out = {}
    for k, v in brief.items():
        if v["source"] == "ask":
            given = (answers.get(k) or "").strip()
            v = {"value": given, "source": "user"} if given else \
                {"value": v["value"] or "use your best judgment", "source": "guess"}
        out[k] = v
    return out


def assumptions(brief: dict) -> str:
    a = [f"{k.replace('_', ' ')} = {v['value']}" for k, v in brief.items() if v["source"] in ("profile", "default", "guess")]
    return "Assuming: " + "; ".join(a) if a else "Nothing assumed: the request covered everything."


def render(brief: dict) -> str:
    return "\n".join(f"- {k}: {v['value']} (from {v['source']})" for k, v in brief.items())
