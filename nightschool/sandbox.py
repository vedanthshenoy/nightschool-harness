"""Run untrusted commands in bubblewrap inside WSL: no network, no Windows drives.

The workspace lives on Windows. Each run sends it over as a tar on stdin, executes the command as the
unprivileged `nsbox` user, and copies regular files back. Harness code (tools.py, checks.py) is
mounted read-only at /harness, so code written by the teacher never executes on the host either.
"""
from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

DISTRO = os.environ.get("NIGHTSCHOOL_DISTRO", "Ubuntu-24.04")
USER = "nsbox"
MAX_FILE = 5_000_000
MAX_TOTAL = 30_000_000
MARK = b"\n--NIGHTSCHOOL-RESULT--\n"

# Runs inside WSL as nsbox. Reads: 4-byte header length, JSON header, tar. Writes: MARK, JSON line, tar.
_GUEST = r'''
import io, json, os, shutil, signal, subprocess, sys, tarfile, tempfile
raw = sys.stdin.buffer.read()
n = int.from_bytes(raw[:4], "big")
h = json.loads(raw[4:4+n])
d = tempfile.mkdtemp(prefix="ns-")
try:
    with tarfile.open(fileobj=io.BytesIO(raw[4+n:])) as t:
        t.extractall(d, filter="data")
    ws, hs = os.path.join(d, "ws"), os.path.join(d, "harness")
    os.makedirs(ws, exist_ok=True); os.makedirs(hs, exist_ok=True)
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
           "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
           "--dir", "/opt/bin", "--symlink", "/usr/bin/python3", "/opt/bin/python", "--bind", ws, "/ws", "--ro-bind", hs, "/harness", "--chdir", "/ws",
           "--setenv", "PATH", "/opt/bin:/usr/bin:/bin", "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8",
           "--setenv", "PYTHONDONTWRITEBYTECODE", "1", "--setenv", "PYTHONPATH", "/harness",
           "prlimit", "--as=%d" % h["mem"], "--nproc=256", "--fsize=%d" % h["fsize"],
           "bash", "-c", h["cmd"]]
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         start_new_session=True)
    timed = False
    try:
        out, _ = p.communicate(timeout=h["timeout"])
    except subprocess.TimeoutExpired:
        timed = True
        os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
    res = {"code": p.returncode, "timed_out": timed, "out": out[-200000:].decode("utf8", "replace")}
    buf = io.BytesIO()
    if h["sync"]:
        total = 0
        with tarfile.open(fileobj=buf, mode="w") as t:
            for root, dirs, files in os.walk(ws):
                dirs[:] = [x for x in dirs if x not in ("__pycache__", ".pytest_cache")]
                for f in files:
                    full = os.path.join(root, f)
                    if os.path.islink(full) or not os.path.isfile(full): continue
                    size = os.path.getsize(full); total += size
                    if size > h["fsize"] or total > h["total"]:
                        res["truncated"] = True; continue
                    t.add(full, arcname=os.path.relpath(full, ws), recursive=False)
    w = sys.stdout.buffer
    w.write(b"\n--NIGHTSCHOOL-RESULT--\n" + json.dumps(res).encode() + b"\n" + buf.getvalue()); w.flush()
finally:
    shutil.rmtree(d, ignore_errors=True)
'''


class SandboxError(RuntimeError):
    """The sandbox itself failed (not the command inside it)."""


@dataclass
class Result:
    code: int
    out: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.timed_out


def _add_tree(tar: tarfile.TarFile, src: Path, prefix: str) -> None:
    def keep(ti: tarfile.TarInfo):
        if PurePosixPath(ti.name).name in ("__pycache__", ".pytest_cache", ".git", "node_modules"):
            return None
        if not (ti.isfile() or ti.isdir()):
            return None
        ti.mode = 0o755 if ti.isdir() else 0o644
        ti.uid = ti.gid = 0
        return ti

    tar.add(src, arcname=prefix, filter=keep)


def run(ws: Path, cmd: str, *, harness: Path | None = None, timeout: int = 60, sync: bool = True,
        mem_mb: int = 1024) -> Result:
    """Run a bash command with `ws` as the working directory. File changes are synced back if `sync`."""
    ws = Path(ws)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        _add_tree(t, ws, "ws")
        if harness:
            _add_tree(t, Path(harness), "harness")
    head = json.dumps({"cmd": cmd, "timeout": timeout, "sync": sync, "mem": mem_mb * 1024 * 1024,
                       "fsize": MAX_FILE, "total": MAX_TOTAL}).encode()
    code = base64.b64encode(_GUEST.encode()).decode()
    argv = ["wsl.exe", "-d", DISTRO, "-u", USER, "--cd", "/", "--exec", "python3", "-I", "-c",
            f"import base64;exec(base64.b64decode('{code}'))"]
    try:
        p = subprocess.run(argv, input=len(head).to_bytes(4, "big") + head + buf.getvalue(),
                           capture_output=True, timeout=timeout + 90)
    except subprocess.TimeoutExpired as e:
        raise SandboxError("WSL did not answer") from e
    if MARK not in p.stdout:
        raise SandboxError((p.stdout + p.stderr).replace(b"\0", b"").decode("utf8", "replace")[-1500:])
    body = p.stdout.split(MARK, 1)[1]
    line, tar_bytes = body.split(b"\n", 1)
    res = json.loads(line)
    if sync and tar_bytes:
        _sync_back(ws, tar_bytes)
    return Result(res["code"], res["out"], res["timed_out"])


def _sync_back(ws: Path, data: bytes) -> None:
    """Mirror the sandbox workspace: write regular files, delete the ones that are gone."""
    root = ws.resolve()
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        for m in t.getmembers():
            if not m.isfile():
                continue
            dest = safe_path(root, m.name)
            seen.add(dest)
            content = t.extractfile(m).read()
            if not dest.exists() or dest.read_bytes() != content:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
    for f in list(root.rglob("*")):
        if f.is_file() and f not in seen and not {"__pycache__", ".git", "node_modules", ".pytest_cache"} & set(f.parts):
            f.unlink()


_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_path(root: Path, rel: str) -> Path:
    """Resolve a model-supplied relative path, refusing anything outside `root`."""
    rel = str(rel).replace("\\", "/").strip()
    if rel.startswith("/ws/"):
        rel = rel[4:]
    parts = PurePosixPath(rel).parts
    if not parts or rel.startswith("/") or ".." in parts or ":" in rel or \
            any(p.split(".")[0].lower() in _RESERVED for p in parts):
        raise ValueError(f"path not allowed: {rel!r} (use a path relative to the task folder)")
    root = Path(root).resolve()
    dest = (root / Path(*parts)).resolve()
    if dest != root and root not in dest.parents:
        raise ValueError(f"path not allowed: {rel!r}")
    return dest
