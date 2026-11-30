"""The real planner hook: one NVIDIA NIM chat completion per planner call, with the standard library only.

planners.py calls a hook with the prompt text and reads back the reply text. Two ways to provide one:

- call_llm(prompt): the module hook, for a process without the hand-over audit guard.
- Broker: the hook in a child process. A physical episode runs in a process where runtime.configure has installed
  handover.run_trial.offline, which refuses every AF_INET socket for the rest of the process. So run_llm_episode starts
  Broker before that guard is installed. The child (python -m rooms3.llm_nim --serve) is the only process that reads
  the key and makes the HTTPS calls; the physics process exchanges one JSON line per prompt and reply with it.

Configuration (environment):
  ROOMS3_MODEL         the NIM model id (required)
  NIM_KEY_FILE         path of a file holding the API key (required; a Secret Manager mount in the cloud job)
  UGRP_NIM_RPM         requests per minute for this process (default 32). Every HTTP attempt counts.
  UGRP_NIM_TIMEOUT_S   per-request timeout in seconds (default 120)
  UGRP_LLM_URL         chat-completions endpoint (default: the NVIDIA NIM URL). It must start with https://

A call retries on HTTP 429 and 5xx and on network errors and timeouts, up to MAX_ATTEMPTS attempts, with exponential
backoff (2 s, 4 s, ... capped at 60 s). A Retry-After header raises the wait (to at most 120 s). Other HTTP errors fail
at once. The key is read from its file, sent only in the Authorization header, and never logged, printed or written;
every error message is redacted before it is raised.
"""
import argparse
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

URL = "https://integrate.api.nvidia.com/v1/chat/completions"
DEFAULT_RPM = 32
DEFAULT_TIMEOUT_S = 120.0
MAX_ATTEMPTS = 6
BACKOFF_BASE_S = 2.0
BACKOFF_CAP_S = 60.0
RETRY_AFTER_CAP_S = 120.0
MAX_TOKENS = 1024
ROOT = Path(__file__).resolve().parents[1]  # the phase3_mujoco folder (or /opt/ugrp in the image)


class LLMError(RuntimeError):
    """A planner call failed. The message never contains the API key."""


class LLMConfigError(LLMError):
    """The environment does not describe a usable client."""


def redact(text, secret=None):
    text = str(text)
    return text.replace(secret, "<redacted>") if secret else text


def _positive(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise LLMConfigError(f"{name} must be a positive number") from None
    if not (math.isfinite(number) and number > 0):
        raise LLMConfigError(f"{name} must be a positive number")
    return number


def _endpoint(env):
    """The chat-completions URL: UGRP_LLM_URL when set (stripped, https only), otherwise the NVIDIA NIM URL."""
    value = (env.get("UGRP_LLM_URL") or "").strip()
    if not value:
        return URL
    if not value.startswith("https://"):
        raise LLMConfigError("UGRP_LLM_URL must start with https://")
    return value


def check_config(env=None):
    """Fail fast in the parent process: the model and key file are named, the numbers parse and the URL is https.
    The key is not read."""
    env = os.environ if env is None else env
    if not (env.get("ROOMS3_MODEL") or "").strip():
        raise LLMConfigError("ROOMS3_MODEL is not set")
    key_file = env.get("NIM_KEY_FILE")
    if not key_file:
        raise LLMConfigError("NIM_KEY_FILE is not set")
    path = Path(key_file)
    if not path.is_file() or path.stat().st_size == 0:
        raise LLMConfigError("NIM_KEY_FILE does not name a non-empty file")
    _positive(env.get("UGRP_NIM_RPM", DEFAULT_RPM), "UGRP_NIM_RPM")
    _positive(env.get("UGRP_NIM_TIMEOUT_S", DEFAULT_TIMEOUT_S), "UGRP_NIM_TIMEOUT_S")
    _endpoint(env)


def read_key(path):
    try:
        key = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise LLMConfigError(f"cannot read the key file at NIM_KEY_FILE ({type(exc).__name__})") from None
    if not key:
        raise LLMConfigError("the key file at NIM_KEY_FILE is empty")
    return key


def _retry_after(headers):
    value = headers.get("Retry-After") if headers is not None else None
    if value is None:
        return None
    try:
        return min(max(float(value), 0.0), RETRY_AFTER_CAP_S)
    except (TypeError, ValueError):
        return None  # the HTTP-date form: use the backoff instead


class Limiter:
    """At most `rpm` requests a minute: each request starts 60/rpm seconds after the previous one started."""

    def __init__(self, rpm, *, clock=time.monotonic, sleep=time.sleep):
        self.gap = 60.0 / _positive(rpm, "UGRP_NIM_RPM")
        self.clock, self.sleep, self.next_at = clock, sleep, None

    def wait(self):
        if self.next_at is not None:
            delay = self.next_at - self.clock()
            if delay > 0:
                self.sleep(delay)
        self.next_at = self.clock() + self.gap


class NimClient:
    """A chat-completion hook. Call it with a prompt; it returns the reply text and sets last_call (latency, usage)."""

    def __init__(self, *, model, key, rpm=DEFAULT_RPM, timeout_s=DEFAULT_TIMEOUT_S, max_attempts=MAX_ATTEMPTS,
                 url=URL, opener=None, clock=time.monotonic, sleep=time.sleep, max_tokens=MAX_TOKENS):
        if not (model or "").strip():
            raise LLMConfigError("ROOMS3_MODEL is not set")
        if not key:
            raise LLMConfigError("the API key is empty")
        self.model, self._key = model.strip(), key
        self.url, self.timeout_s = url, _positive(timeout_s, "UGRP_NIM_TIMEOUT_S")
        self.max_attempts, self.max_tokens = int(max_attempts), int(max_tokens)
        self.opener = opener or urllib.request.urlopen
        self.clock, self.sleep = clock, sleep
        self.limiter = Limiter(rpm, clock=clock, sleep=sleep)
        self.last_call = None

    @classmethod
    def from_env(cls, env=None, **overrides):
        env = os.environ if env is None else env
        check_config(env)
        overrides = {"url": _endpoint(env), **overrides}  # a url the caller passes wins over the environment
        return cls(model=env["ROOMS3_MODEL"], key=read_key(env["NIM_KEY_FILE"]),
                   rpm=_positive(env.get("UGRP_NIM_RPM", DEFAULT_RPM), "UGRP_NIM_RPM"),
                   timeout_s=_positive(env.get("UGRP_NIM_TIMEOUT_S", DEFAULT_TIMEOUT_S), "UGRP_NIM_TIMEOUT_S"),
                   **overrides)

    def redact(self, text):
        return redact(text, self._key)

    def __call__(self, prompt):
        started = self.clock()
        body = json.dumps({"model": self.model, "messages": [{"role": "user", "content": prompt}],
                           "temperature": 0, "max_tokens": self.max_tokens, "stream": False}).encode("utf-8")
        attempts = 0
        while True:
            attempts += 1
            self.limiter.wait()
            try:
                status, raw, headers = self._post(body)
            except urllib.error.HTTPError as exc:
                raw, retry_after = _read_quietly(exc), _retry_after(exc.headers)
                if exc.code in RETRYABLE_STATUS and attempts < self.max_attempts:
                    self._backoff(attempts, retry_after)
                    continue
                raise LLMError(self._failure(f"HTTP {exc.code}", raw)) from None
            except OSError as exc:  # URLError, timeouts and connection errors
                if attempts < self.max_attempts:
                    self._backoff(attempts, None)
                    continue
                raise LLMError(self._failure(f"no response after {attempts} attempts ({type(exc).__name__})")) from None
            text, usage = self._parse(raw)
            self.last_call = {"model": self.model, "attempts": attempts,
                              "latency_s": round(self.clock() - started, 3), "usage": usage}
            return text

    def _post(self, body):
        request = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Authorization": "Bearer " + self._key, "Content-Type": "application/json",
            "Accept": "application/json", "User-Agent": "rooms3-pilot/1"})
        response = self.opener(request, timeout=self.timeout_s)
        try:
            status = getattr(response, "status", None) or response.getcode()
            raw, headers = response.read(), response.headers
        finally:
            close = getattr(response, "close", None)
            if close:
                close()
        if not 200 <= status < 300:
            raise urllib.error.HTTPError(self.url, status, "", headers, io.BytesIO(raw))
        return status, raw, headers

    def _backoff(self, attempt, retry_after):
        delay = min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** (attempt - 1))
        if retry_after is not None:
            delay = max(delay, retry_after)
        self.sleep(delay)

    def _failure(self, what, raw=b""):
        snippet = ""
        if raw:
            snippet = " (" + self.redact(raw[:300].decode("utf-8", "replace")) + ")"
        return self.redact(f"NIM chat completion failed: {what}{snippet}")

    def _parse(self, raw):
        try:
            data = json.loads(raw)
            text = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMError("NIM chat completion failed: the reply has no message content") from None
        if not isinstance(text, str):
            raise LLMError("NIM chat completion failed: the reply has no message content")
        usage = data.get("usage") if isinstance(data, dict) else None
        if isinstance(usage, dict):
            usage = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                     if isinstance(usage.get(k), int)} or None
        else:
            usage = None
        return text, usage


RETRYABLE_STATUS = frozenset({429}) | frozenset(range(500, 600))


def _read_quietly(exc):
    try:
        return exc.read() or b""
    except Exception:
        return b""


_CLIENT = None


def call_llm(prompt):
    """The planners' hook for a process without the audit guard: prompt in, reply text out. See the module docstring."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = NimClient.from_env()
    reply = _CLIENT(prompt)
    call_llm.last_call = _CLIENT.last_call
    return reply


class Broker:
    """The planner hook in a child process: prompts go down its stdin, replies come back on its stdout (JSON lines)."""

    def __init__(self, process):
        self.process, self.last_call, self._next = process, None, 0

    @classmethod
    def start(cls, cwd=ROOT):
        """Start the child and wait for its ready line. Call this before runtime.configure installs the audit guard."""
        process = subprocess.Popen([sys.executable, "-B", "-m", "rooms3.llm_nim", "--serve"], cwd=str(cwd),
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
                                   bufsize=1)
        broker = cls(process)
        ready = process.stdout.readline()
        if not ready:
            code = process.wait()
            _close_pipes(process)
            raise LLMError(f"planner broker failed to start (exit code {code})")
        try:
            is_ready = json.loads(ready).get("ready") is True
        except (ValueError, AttributeError):
            is_ready = False
        if not is_ready:
            broker.close()
            raise LLMError("planner broker sent an unexpected first line")
        return broker

    def __call__(self, prompt):
        self._next += 1
        try:
            self.process.stdin.write(json.dumps({"id": self._next, "prompt": prompt}) + "\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
        except (BrokenPipeError, ValueError) as exc:  # not TimeoutError: the episode's wall budget raises that one
            raise LLMError(f"planner broker is not running ({type(exc).__name__})") from None
        if not line:
            raise LLMError(f"planner broker ended without a reply (exit code {self.process.poll()})")
        try:
            reply = json.loads(line)
        except ValueError:
            raise LLMError("planner broker sent a malformed reply") from None
        if "error" in reply:
            raise LLMError(reply["error"])
        self.last_call = reply.get("meta")
        return reply["text"]

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        _close_pipes(self.process)


def _close_pipes(process):
    for pipe in (process.stdin, process.stdout):
        try:
            if pipe is not None:
                pipe.close()
        except OSError:
            pass


def serve(stdin, stdout, client):
    """Answer one JSON prompt per line until stdin closes. Failures come back as redacted text, never as a traceback."""
    for line in stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        try:
            reply = {"id": request.get("id"), "text": client(request["prompt"]), "meta": client.last_call}
        except LLMError as exc:
            reply = {"id": request.get("id"), "error": client.redact(str(exc))}
        except Exception as exc:  # the message may hold request data; keep only the type
            reply = {"id": request.get("id"), "error": f"{type(exc).__name__} in the planner broker"}
        stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        stdout.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description="NIM planner hook. --serve answers prompts on stdin and stdout.")
    parser.add_argument("--serve", action="store_true", required=True)
    parser.parse_args(argv)
    try:
        client = NimClient.from_env()
    except LLMError as exc:
        sys.stderr.write(f"planner broker: {exc}\n")
        return 2
    sys.stdout.write(json.dumps({"ready": True}) + "\n")
    sys.stdout.flush()
    serve(sys.stdin, sys.stdout, client)
    return 0


if __name__ == "__main__":
    sys.exit(main())
