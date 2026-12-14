"""Claude Code hooks: remember how a folder looked before a task, then queue the finished session for the night.

Hooks must never get in the user's way: they always exit 0 and print nothing.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from .paths import DATA, read_json, write_json

QUEUE = DATA / "queue"
TEACHER_FLAG = "NIGHTSCHOOL_TEACHER"
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".claude", ".pytest_cache", "dist", "build", ".next"}
SECRET_FILES = re.compile(r"(^\.env|credential|secret|\.pem$|\.key$|id_rsa|id_ed25519|_netrc$|\.netrc$)", re.I)
MAX_FILE, MAX_TOTAL, MAX_FILES = 2_000_000, 40_000_000, 2000

_SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|hf_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
               r"|AIza[\w\-]{30,}|xox[abprs]-[\w\-]{10,}|eyJ[\w\-]{10,}\.[\w\-]{10,}\.[\w\-]{10,})"),
    re.compile(r"(?i)\b(bearer\s+)[\w\-.=]{16,}"),
    re.compile(r"(?i)\b((?:api[_-]?key|secret|token|passw(?:or)?d)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]{6,}"),
]
OUTWARD_TOOL = re.compile(r"^(mcp__|WebFetch$|SendMessage|RemoteTrigger|Cron)")
OUTWARD_CMD = re.compile(r"\bgit\s+push\b|\bgh\s+(pr|issue|release|api)\b|\b(vercel|netlify|firebase|heroku|gcloud|aws|kubectl|npm publish|twine)\b"
                         r"|\bcurl\b[^\n|]*(-X\s*(POST|PUT|DELETE|PATCH)|--data|-d\s|-F\s)|\bssh\b|\bscp\b", re.I)


def redact(s: str) -> str:
    for p in _SECRETS:
        s = p.sub(lambda m: (m.group(1) if p.groups and p is not _SECRETS[1] else "") + "[REDACTED]", s)
    return s


def snapshot(src: Path, dest: Path) -> dict:
    """Copy small files; note the ones left out, so a task that needs them is not replayed blindly."""
    skipped, total, n = [], 0, 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            p = Path(root, f)
            rel = p.relative_to(src).as_posix()
            try:
                size = p.stat().st_size
                if p.is_symlink() or SECRET_FILES.search(f) or size > MAX_FILE or total + size > MAX_TOTAL or n >= MAX_FILES:
                    if len(skipped) < 200:
                        skipped.append(rel)
                    continue
                (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dest / rel)
                total, n = total + size, n + 1
            except OSError:
                skipped.append(rel)
    return {"files": n, "bytes": total, "skipped": skipped}


def hook() -> int:
    if os.environ.get(TEACHER_FLAG):
        return 0
    try:
        ev = json.loads(sys.stdin.buffer.read().decode("utf8"))
        sid = re.sub(r"[^\w\-]", "", ev["session_id"])
        cwd, d = Path(ev["cwd"]), QUEUE / sid
        if ev["hook_event_name"] == "UserPromptSubmit" and not (d / "session.json").exists():
            if cwd.resolve() in (Path.home().resolve(), Path(cwd.anchor).resolve()):
                return 0  # a home folder or drive root is not a task folder
            info = snapshot(cwd, d / "before")
            write_json(d / "session.json", {"id": sid, "cwd": str(cwd), "started": time.time(), "state": "open",
                                            "before": info, "transcript": ev.get("transcript_path")})
        elif ev["hook_event_name"] == "SessionEnd" and (d / "session.json").exists():
            s = read_json(d / "session.json")
            shutil.rmtree(d / "after", ignore_errors=True)
            s["after"] = snapshot(Path(s["cwd"]), d / "after")
            s["transcript"] = ev.get("transcript_path") or s["transcript"]
            s.update(state="queued", ended=time.time())
            write_json(d / "session.json", s)
    except Exception as e:  # noqa: BLE001
        try:
            DATA.mkdir(exist_ok=True)
            with open(DATA / "hook-errors.log", "a", encoding="utf8") as f:
                f.write(f"{time.ctime()} {type(e).__name__}: {e}\n")
        except OSError:
            pass
    return 0


# ---------------------------------------------------------------- transcripts

def parse(path: Path) -> dict:
    """A transcript as prompts, assistant text, tool calls and results. Skips subagent and injected records."""
    events, seen = [], set()
    for line in open(path, encoding="utf8", errors="replace"):
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        if o.get("type") not in ("user", "assistant") or o.get("isMeta") or o.get("isSidechain") or o.get("uuid") in seen:
            continue
        seen.add(o.get("uuid"))
        c = (o.get("message") or {}).get("content")
        for b in [{"type": "text", "text": c}] if isinstance(c, str) else (c or []):
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text" and b.get("text", "").strip():
                text = b["text"].strip()
                if o["type"] == "user" and re.match(r"<(command-|local-command|system-reminder|task-notification)", text):
                    continue
                events.append({"kind": "prompt" if o["type"] == "user" else "say", "text": text})
            elif t == "tool_use":
                events.append({"kind": "tool", "name": b.get("name", ""), "input": b.get("input") or {}})
            elif t == "tool_result":
                r = b.get("content")
                text = r if isinstance(r, str) else "\n".join(x.get("text", "") for x in r or [] if isinstance(x, dict))
                events.append({"kind": "result", "text": text, "error": bool(b.get("is_error"))})
    prompts = [e["text"] for e in events if e["kind"] == "prompt"]
    return {"events": events, "prompts": prompts, "outward": outward(events)}


def outward(events: list[dict]) -> list[str]:
    """Actions that reach the outside world. A session with any of these is never replayed."""
    out = []
    for e in events:
        if e["kind"] != "tool":
            continue
        if OUTWARD_TOOL.search(e["name"]):
            out.append(e["name"])
        elif e["name"] in ("Bash", "PowerShell") and OUTWARD_CMD.search(str(e["input"].get("command", ""))):
            out.append(str(e["input"]["command"])[:120])
    return sorted(set(out))


def render(tr: dict, limit: int = 120_000) -> str:
    """Readable transcript for the teacher: full prompts and code, shortened results."""
    out = []
    for e in tr["events"]:
        if e["kind"] == "prompt":
            out.append(f"## USER\n{e['text']}")
        elif e["kind"] == "say":
            out.append(f"## CLAUDE\n{e['text']}")
        elif e["kind"] == "tool":
            out.append(f"## TOOL {e['name']}\n" + "\n".join(f"{k}: {str(v)[:8000]}" for k, v in e["input"].items()))
        else:
            t = e["text"]
            out.append("## RESULT" + (" (error)" if e["error"] else "") + "\n" + (t if len(t) < 2500 else t[:1700] + "\n...\n" + t[-700:]))
    s = redact("\n\n".join(out))
    return s if len(s) <= limit else s[:limit * 2 // 3] + "\n\n[... middle of the session cut ...]\n\n" + s[-limit // 3:]


def hook_settings(python: str) -> dict:
    cmd = f'"{Path(python).as_posix()}" -m nightschool.capture'
    one = [{"hooks": [{"type": "command", "command": cmd, "timeout": 30}]}]
    return {"hooks": {"UserPromptSubmit": one, "SessionEnd": one}}


if __name__ == "__main__":
    sys.exit(hook())
