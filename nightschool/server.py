"""Start llama-server from the model profile and talk to it.

The profile is the only contract with nightschool-engine, which picks the model and tunes the settings (`nsengine tune --profile`).
It is read from $NIGHTSCHOOL_PROFILE, or engine/profile.json. Relative paths in it are taken from engine/."""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from .paths import DATA, ENGINE, read_json


class GpuBusy(RuntimeError):
    pass


class ServerDown(RuntimeError):
    """The engine failed, not the student. Such an attempt must never be scored."""


def profile_path() -> Path:
    return Path(os.environ.get("NIGHTSCHOOL_PROFILE", ENGINE / "profile.json"))


def lock_path() -> Path:
    """Shared with nightschool-engine, so a benchmark never runs while a night is using the GPU."""
    return Path(os.environ.get("NIGHTSCHOOL_GPU_LOCK", Path.home() / ".nightschool-gpu.lock"))


class GpuLock:
    """One GPU user at a time: the night loop or the engine benchmarks. Freed by the OS if the process dies."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or lock_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(self.path, "a+")

    def __enter__(self):
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            self.f.close()
            raise GpuBusy("another nightschool run or engine benchmark is using the GPU") from e
        return self

    def __exit__(self, *a):
        if os.name == "nt":
            import msvcrt
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        self.f.close()


def _resolve(v: str) -> Path:
    p = Path(v)
    return p if p.is_absolute() else ENGINE / p


class Server:
    def __init__(self, profile: dict | None = None):
        self.p = profile or read_json(profile_path())
        if not self.p:
            raise FileNotFoundError(f"no model profile at {profile_path()}: make one with nightschool-engine (`nsengine tune <model> --profile ...`)")
        self.url = f"http://127.0.0.1:{self.p['port']}"
        self.ctx = self.p["ctx"]
        self.proc = None
        self.lock = GpuLock()

    def __enter__(self):
        self.lock.__enter__()
        try:
            self._start()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _start(self):
        model = _resolve(self.p["model"])
        if not model.exists():
            raise FileNotFoundError(f"student model missing: {model}")
        log = DATA / "server.log"
        DATA.mkdir(parents=True, exist_ok=True)  # a fresh clone has no data/ yet
        self.logf = open(log, "wb")
        cmd = [str(_resolve(self.p["server"])), "-m", str(model), "-c", str(self.ctx), "--host", "127.0.0.1",
               "--port", str(self.p["port"]), *self.p["args"]]
        self.proc = subprocess.Popen(cmd, stdout=self.logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     env={**os.environ, **self.p.get("env", {})},
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        end = time.time() + 240
        while time.time() < end:
            if self.proc.poll() is not None:
                raise RuntimeError("llama-server exited:\n" + log.read_text("utf8", "replace")[-2500:])
            try:
                if json.load(urllib.request.urlopen(self.url + "/health", timeout=3)).get("status") == "ok":
                    return
            except (urllib.error.URLError, OSError, ValueError):
                pass
            time.sleep(0.5)
        raise RuntimeError("llama-server did not become ready in 240 s")

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if getattr(self, "logf", None):
            self.logf.close()

    def __exit__(self, *a):
        self._stop()
        self.lock.__exit__()

    def restart(self):
        self._stop()
        time.sleep(5)
        self._start()

    def chat(self, messages: list[dict], schema: dict | None = None, *, seed: int = 0, max_tokens: int = 1024,
             timeout: int = 600, temperature: float | None = None) -> dict:
        body = {"messages": messages, "max_tokens": max_tokens, "seed": seed, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False}, **self.p.get("sampling", {})}
        if temperature is not None:
            body["temperature"] = temperature
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "r", "schema": schema}}
        for tries in range(3):
            req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            t = time.time()
            try:
                r = json.load(urllib.request.urlopen(req, timeout=timeout))
                break
            except urllib.error.HTTPError as e:
                err = f"llama-server {e.code}: {e.read().decode('utf8', 'replace')[:800]}"
                if e.code < 500:  # our request was bad, for example too long: that counts against the attempt
                    raise RuntimeError(err) from e
            except OSError as e:
                err = f"llama-server did not answer: {e}"
            if tries < 2:
                try:
                    self.restart()
                except (RuntimeError, OSError) as e:
                    err += f"; restart failed: {str(e)[-300:]}"
        else:
            raise ServerDown(err)
        c = r["choices"][0]
        return {"text": c["message"].get("content") or "", "finish": c["finish_reason"], "seconds": time.time() - t,
                "usage": r.get("usage", {}), "timings": r.get("timings", {})}
