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


SLOT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["words", "answered", "value"], "properties": {
    "words": {"type": "string", "maxLength": 160}, "answered": {"type": "boolean"}, "value": {"type": "string", "maxLength": 200}}}


def slot_messages(slot: dict, prompt: str, files: str) -> list[dict]:
    """One question at a time: asked about many details at once, a small model drifts into "unknown" for all of them.
    The question comes last, so everything before it is cached between slots."""
    return [{"role": "system", "content":
             "You read a short, informal request and answer ONE question about what the user explicitly asked for.\n"
             "- words: copy the exact words of the request that bear on the question, or \"\" if there are none.\n"
             "- answered: true only if those words settle the question with something specific. Naming a file to create settles its name. "
             "A vague wish such as \"handle it\" or \"save it\" settles nothing.\n"
             "- value: the specific answer if answered, otherwise \"\"."},
            {"role": "user", "content": f"REQUEST\n{prompt}\n\nFOLDER (for context)\n{files}\n\nQUESTION\n{slot['question']}\n"
                                        f"The usual answer is: {slot.get('default') or 'none'}\nDoes the request say something specific about this?"}]


def slot_answer(a: dict) -> dict:
    return {"source": "prompt" if a.get("answered") else "unknown", "quote": a.get("words", ""), "value": a.get("value", "")}


_VAGUE = set("the and that with this from for into them some are but handle it save make give file files row rows line lines script".split())


def _specific(value: str, quote: str) -> bool:
    """The answer must be built from the user's own words, not from the usual answer or the model's imagination."""
    v = {w.strip(".") for w in re.findall(r"[\w.\-]{2,}", _norm(value))} - _VAGUE
    q = {w.strip(".") for w in re.findall(r"[\w.\-]{2,}", _norm(quote))}
    return bool(v) and len(v & q) >= max(1, len(v) / 2)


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
        if src in texts and val and len(quote) >= 2 and quote in texts[src] and _specific(val, quote):
            rest = prof[k]["value"] if k in prof else s.get("default")
            out[k] = {"value": f"{val} (stated in the request, so it wins; for everything else here: {rest})" if rest else val,
                      "source": src, "quote": a["quote"]}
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
