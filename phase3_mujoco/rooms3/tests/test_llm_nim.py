"""The NIM hook with a mocked HTTP layer: request shape, usage and latency, retries, rate limit, redaction, the key file
and the broker protocol. No network: every test injects an opener, and socket.socket is patched to fail if reached."""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from rooms3 import llm_nim
from rooms3.llm_nim import LLMConfigError, LLMError, NimClient

SECRET = "SENTINEL-KEY-NOT-A-REAL-KEY-0123456789"
REPLY = "r1: move(red, door[1,2])"


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self._body, self.status, self.headers = json.dumps(body).encode(), status, headers or {}

    def read(self):
        return self._body


def raw_reply(raw):
    """A 200 reply whose body is these bytes, not JSON."""
    reply = FakeResponse({})
    reply._body = raw
    return reply


def ok(text=REPLY, usage=None):
    body = {"choices": [{"message": {"role": "assistant", "content": text}}]}
    if usage is not None:
        body["usage"] = usage
    return FakeResponse(body)


def http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError("https://example.invalid", code, "x", headers or {}, io.BytesIO(body))


class FakeOpener:
    """Plays a script: each entry is a FakeResponse to return, or an exception to raise."""

    def __init__(self, *script):
        self.script, self.requests, self.timeouts = list(script), [], []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeClock:
    """A clock that moves only when sleep is called (or when a test advances it)."""

    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def request_bodies(opener):
    return b"".join(request.data for request in opener.requests).decode("utf-8")


class Offline(unittest.TestCase):
    def setUp(self):
        guard = patch.object(socket, "socket", side_effect=AssertionError("network use in a test"))
        guard.start()
        self.addCleanup(guard.stop)

    def client(self, *script, **kwargs):
        clock = FakeClock()
        opener = FakeOpener(*script)
        options = dict(model="vendor/model-x", key=SECRET, opener=opener, clock=clock, sleep=clock.sleep, rpm=6000)
        options.update(kwargs)
        return NimClient(**options), opener, clock


class Success(Offline):
    def test_reply_text_request_shape_and_usage_latency_are_recorded(self):
        usage = {"prompt_tokens": 120, "completion_tokens": 9, "total_tokens": 129}
        client, opener, _ = self.client(ok(usage=usage))
        self.assertEqual(client("PROMPT"), REPLY)
        request = opener.requests[0]
        self.assertEqual((request.get_method(), request.full_url), ("POST", llm_nim.URL))
        self.assertEqual(request.get_header("Authorization"), "Bearer " + SECRET)
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "vendor/model-x")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "PROMPT"}])
        self.assertEqual((payload["temperature"], payload["stream"]), (0, False))
        self.assertEqual(opener.timeouts, [llm_nim.DEFAULT_TIMEOUT_S])
        self.assertEqual(client.last_call, {"model": "vendor/model-x", "attempts": 1, "latency_s": 0.0,
                                            "usage": usage})

    def test_the_key_is_sent_in_the_header_and_appears_in_no_record(self):
        client, opener, _ = self.client(ok())
        client("PROMPT")
        self.assertNotIn(SECRET, json.dumps(client.last_call))
        self.assertNotIn(SECRET, request_bodies(opener))

    def test_a_reply_without_usage_has_no_usage_record(self):
        client, _, _ = self.client(ok())
        client("PROMPT")
        self.assertIsNone(client.last_call["usage"])

    def test_a_malformed_reply_is_an_error_without_the_body(self):
        client, _, _ = self.client(FakeResponse({"choices": []}))
        with self.assertRaisesRegex(LLMError, "no message content") as caught:
            client("PROMPT")
        self.assertNotIn(SECRET, str(caught.exception))

    def test_a_reply_without_content_names_the_finish_reason_and_never_the_key_or_prompt(self):
        cases = [
            (FakeResponse({"choices": [{"message": {"content": None}, "finish_reason": "length"}]}), "length"),
            (FakeResponse({"choices": [{"message": {"content": 5}, "finish_reason": "stop"}]}), "stop"),
            (FakeResponse({"choices": [{"message": "text", "finish_reason": "content_filter"}]}), "content_filter"),
            (FakeResponse({"choices": [{"message": {"content": None}}]}), "unknown"),
            (FakeResponse({"choices": [{"message": {"content": None}, "finish_reason": {"nested": 1}}]}), "unknown"),
            (FakeResponse({"choices": [{"message": {"content": None}, "finish_reason": SECRET}]}), "unknown"),
            (FakeResponse({"choices": [{"message": {"content": None}, "finish_reason": "x" * 33}]}), "unknown"),
            (FakeResponse({"choices": []}), "unknown"),
            (FakeResponse({"choices": ["text"]}), "unknown"),
            (FakeResponse({"choices": "text"}), "unknown"),
            (FakeResponse(None), "unknown"),
            (FakeResponse("a string"), "unknown"),
            (raw_reply(b"<html>502 Bad Gateway</html>"), "unknown"),
            (raw_reply(b"\x80\x81"), "unknown"),
        ]
        for index, (reply, reason) in enumerate(cases):
            with self.subTest(case=index):
                client, _, _ = self.client(reply)
                with self.assertRaises(LLMError) as caught:
                    client("PROMPT-SENTINEL")
                message = str(caught.exception)
                self.assertEqual(message, "NIM chat completion failed: the reply has no message content "
                                          f"(finish_reason={reason})")
                self.assertNotIn(SECRET, message)
                self.assertNotIn("PROMPT-SENTINEL", message)


class Retries(Offline):
    def test_429_is_retried_and_retry_after_raises_the_wait(self):
        client, _, clock = self.client(http_error(429, headers={"Retry-After": "7"}), ok())
        self.assertEqual(client("PROMPT"), REPLY)
        self.assertEqual(clock.sleeps, [7.0])
        self.assertEqual(client.last_call["attempts"], 2)

    def test_5xx_backs_off_exponentially_and_then_fails_without_the_key(self):
        script = [http_error(503, b"busy " + SECRET.encode()) for _ in range(llm_nim.MAX_ATTEMPTS)]
        client, opener, clock = self.client(*script)
        with self.assertRaises(LLMError) as caught:
            client("PROMPT")
        self.assertEqual(clock.sleeps, [2.0, 4.0, 8.0, 16.0, 32.0])
        self.assertEqual(len(opener.requests), llm_nim.MAX_ATTEMPTS)
        self.assertIn("HTTP 503", str(caught.exception))
        self.assertIn("<redacted>", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_a_client_error_is_not_retried(self):
        client, opener, clock = self.client(http_error(400, b'{"detail": "bad request"}'))
        with self.assertRaisesRegex(LLMError, "HTTP 400") as caught:
            client("PROMPT")
        self.assertEqual((len(opener.requests), clock.sleeps), (1, []))
        self.assertIn("bad request", str(caught.exception))

    def test_a_key_echoed_by_the_service_is_redacted_from_the_error(self):
        client, _, _ = self.client(http_error(401, ("invalid key " + SECRET).encode()))
        with self.assertRaises(LLMError) as caught:
            client("PROMPT")
        self.assertIn("HTTP 401", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_network_errors_and_timeouts_are_retried_then_reported(self):
        script = [urllib.error.URLError("no route")] * 2 + [TimeoutError("slow")] * 4
        client, _, clock = self.client(*script, max_attempts=4)
        with self.assertRaisesRegex(LLMError, r"no response after 4 attempts \(TimeoutError\)"):
            client("PROMPT")
        self.assertEqual(clock.sleeps, [2.0, 4.0, 8.0])

    def test_a_timeout_then_success_is_one_reply(self):
        client, _, _ = self.client(TimeoutError("slow"), ok())
        self.assertEqual(client("PROMPT"), REPLY)
        self.assertEqual(client.last_call["attempts"], 2)


class RateLimit(Offline):
    def test_requests_start_60_over_rpm_apart(self):
        client, _, clock = self.client(ok(), ok(), ok(), rpm=60)
        for _ in range(3):
            client("PROMPT")
        self.assertEqual(clock.sleeps, [1.0, 1.0])

    def test_a_request_that_comes_late_does_not_wait(self):
        client, _, clock = self.client(ok(), ok(), rpm=60)
        client("PROMPT")
        clock.now += 5.0  # the gap has already passed
        client("PROMPT")
        self.assertEqual(clock.sleeps, [])


class Configuration(Offline):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.key_file = Path(self.tmp.name) / "key"
        self.key_file.write_text(SECRET + "\n")

    def env(self, **extra):
        env = {"ROOMS3_MODEL": "vendor/model-x", "NIM_KEY_FILE": str(self.key_file)}
        env.update(extra)
        return env

    def test_from_env_reads_the_key_file_with_the_defaults(self):
        client = NimClient.from_env(self.env())
        self.assertEqual((client.model, client.limiter.gap, client.timeout_s), ("vendor/model-x", 60 / 32, 120.0))
        self.assertEqual(client._key, SECRET)

    def test_rpm_and_timeout_come_from_the_environment(self):
        client = NimClient.from_env(self.env(UGRP_NIM_RPM="16", UGRP_NIM_TIMEOUT_S="30"))
        self.assertEqual((client.limiter.gap, client.timeout_s), (60 / 16, 30.0))

    def test_the_endpoint_comes_from_the_environment_and_defaults_to_nim(self):
        url = "https://openrouter.ai/api/v1/chat/completions"
        self.assertEqual(NimClient.from_env(self.env(UGRP_LLM_URL=url)).url, url)
        self.assertEqual(NimClient.from_env(self.env()).url, llm_nim.URL)

    def test_a_non_https_endpoint_is_refused_without_the_key(self):
        message = "UGRP_LLM_URL must start with https://"
        for value in ("http://openrouter.ai/api/v1/chat/completions", "openrouter.ai/api/v1/chat/completions"):
            with self.subTest(value=value), self.assertRaisesRegex(LLMConfigError, message) as caught:
                NimClient.from_env(self.env(UGRP_LLM_URL=value))
            self.assertNotIn(SECRET, str(caught.exception))

    def test_missing_or_bad_settings_are_refused_without_the_key(self):
        cases = [
            (self.env(ROOMS3_MODEL=""), "ROOMS3_MODEL is not set"),
            (self.env(NIM_KEY_FILE=""), "NIM_KEY_FILE is not set"),
            (self.env(NIM_KEY_FILE=str(self.key_file) + ".missing"), "does not name a non-empty file"),
            (self.env(UGRP_NIM_RPM="0"), "UGRP_NIM_RPM must be a positive number"),
            (self.env(UGRP_NIM_RPM="many"), "UGRP_NIM_RPM must be a positive number"),
            (self.env(UGRP_NIM_TIMEOUT_S="-1"), "UGRP_NIM_TIMEOUT_S must be a positive number"),
        ]
        for env, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(LLMConfigError, message) as caught:
                NimClient.from_env(env)
            self.assertNotIn(SECRET, str(caught.exception))

    def test_an_empty_key_file_is_refused(self):
        self.key_file.write_text("  \n")
        with self.assertRaisesRegex(LLMConfigError, "empty") as caught:
            NimClient.from_env(self.env())
        self.assertNotIn(SECRET, str(caught.exception))

    def test_check_config_does_not_read_the_key_content(self):
        with patch.object(llm_nim, "read_key", side_effect=AssertionError("read")):
            llm_nim.check_config(self.env())

    def test_max_tokens_and_reasoning_effort_reach_the_request_body(self):
        opener, clock = FakeOpener(ok()), FakeClock()
        client = NimClient.from_env(self.env(UGRP_LLM_MAX_TOKENS="16384", UGRP_LLM_REASONING_EFFORT="low"),
                                    opener=opener, clock=clock, sleep=clock.sleep)
        self.assertEqual(client("PROMPT"), REPLY)
        self.assertEqual(json.loads(opener.requests[0].data), {
            "model": "vendor/model-x", "messages": [{"role": "user", "content": "PROMPT"}],
            "temperature": 0, "max_tokens": 16384, "stream": False, "reasoning": {"effort": "low"}})

    def test_each_reasoning_effort_is_sent_as_given_without_surrounding_space(self):
        for effort in llm_nim.REASONING_EFFORTS:
            with self.subTest(effort=effort):
                opener, clock = FakeOpener(ok()), FakeClock()
                client = NimClient.from_env(self.env(UGRP_LLM_REASONING_EFFORT=f" {effort} "),
                                            opener=opener, clock=clock, sleep=clock.sleep)
                client("PROMPT")
                self.assertEqual(json.loads(opener.requests[0].data)["reasoning"], {"effort": effort})

    def test_off_sends_reasoning_disabled_instead_of_an_effort(self):
        opener, clock = FakeOpener(ok()), FakeClock()
        client = NimClient.from_env(self.env(UGRP_LLM_MAX_TOKENS="16384", UGRP_LLM_REASONING_EFFORT=" off "),
                                    opener=opener, clock=clock, sleep=clock.sleep)
        self.assertEqual(client("PROMPT"), REPLY)
        self.assertEqual(json.loads(opener.requests[0].data), {
            "model": "vendor/model-x", "messages": [{"role": "user", "content": "PROMPT"}],
            "temperature": 0, "max_tokens": 16384, "stream": False, "reasoning": {"enabled": False}})

    def test_unset_or_blank_reasoning_effort_leaves_the_request_body_unchanged(self):
        expected = {"model": "vendor/model-x", "messages": [{"role": "user", "content": "PROMPT"}],
                    "temperature": 0, "max_tokens": 1024, "stream": False}
        for extra in ({}, {"UGRP_LLM_REASONING_EFFORT": ""}, {"UGRP_LLM_REASONING_EFFORT": "   "}):
            with self.subTest(extra=extra):
                opener, clock = FakeOpener(ok()), FakeClock()
                client = NimClient.from_env(self.env(**extra), opener=opener, clock=clock, sleep=clock.sleep)
                client("PROMPT")
                self.assertEqual(opener.requests[0].data, json.dumps(expected).encode("utf-8"))

    def test_max_tokens_defaults_to_1024_and_a_caller_override_wins(self):
        self.assertEqual(NimClient.from_env(self.env()).max_tokens, 1024)
        self.assertEqual(NimClient.from_env(self.env(UGRP_LLM_MAX_TOKENS="16384")).max_tokens, 16384)
        self.assertEqual(NimClient.from_env(self.env(UGRP_LLM_MAX_TOKENS="16384"), max_tokens=8).max_tokens, 8)
        self.assertIsNone(NimClient.from_env(self.env()).reasoning_effort)

    def test_bad_reply_settings_are_refused_without_the_key_or_the_value(self):
        effort_message = "UGRP_LLM_REASONING_EFFORT must be one of low, medium, high, off"
        tokens_message = "UGRP_LLM_MAX_TOKENS must be a positive number"
        cases = [
            (self.env(UGRP_LLM_REASONING_EFFORT="LOW"), effort_message),
            (self.env(UGRP_LLM_REASONING_EFFORT="none"), effort_message),
            (self.env(UGRP_LLM_REASONING_EFFORT="OFF"), effort_message),
            (self.env(UGRP_LLM_REASONING_EFFORT=SECRET), effort_message),
            (self.env(UGRP_LLM_MAX_TOKENS="0"), tokens_message),
            (self.env(UGRP_LLM_MAX_TOKENS="-16"), tokens_message),
            (self.env(UGRP_LLM_MAX_TOKENS="many"), tokens_message),
            (self.env(UGRP_LLM_MAX_TOKENS=""), tokens_message),
            (self.env(UGRP_LLM_MAX_TOKENS="1.5"), "UGRP_LLM_MAX_TOKENS must be a positive whole number"),
        ]
        for env, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(LLMConfigError, message) as caught:
                    llm_nim.check_config(env)
                self.assertNotIn(SECRET, str(caught.exception))
                with self.assertRaisesRegex(LLMConfigError, message) as caught:
                    NimClient.from_env(env)
                self.assertNotIn(SECRET, str(caught.exception))
        with self.assertRaisesRegex(LLMConfigError, effort_message) as caught:
            NimClient(model="vendor/model-x", key=SECRET, reasoning_effort="max")
        self.assertNotIn(SECRET, str(caught.exception))

    def test_call_llm_uses_the_environment_client_and_exposes_its_last_call(self):
        client, _, _ = self.client(ok(usage={"total_tokens": 5}))
        with patch.object(llm_nim, "_CLIENT", client):
            self.assertEqual(llm_nim.call_llm("PROMPT"), REPLY)
            self.assertEqual(llm_nim.call_llm.last_call["usage"], {"total_tokens": 5})


class Broker(Offline):
    def test_serve_answers_one_json_line_per_prompt_and_redacts_errors(self):
        client, _, _ = self.client(ok(usage={"total_tokens": 3}), http_error(400, SECRET.encode()))
        stdin = io.StringIO(json.dumps({"id": 1, "prompt": "A"}) + "\n" + json.dumps({"id": 2, "prompt": "B"}) + "\n")
        stdout = io.StringIO()
        llm_nim.serve(stdin, stdout, client)
        first, second = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual((first["id"], first["text"]), (1, REPLY))
        self.assertEqual(first["meta"]["usage"], {"total_tokens": 3})
        self.assertIn("HTTP 400", second["error"])
        self.assertNotIn(SECRET, stdout.getvalue())

    def test_the_parent_reads_the_reply_the_child_wrote(self):
        client, _, _ = self.client(ok(usage={"total_tokens": 4}))
        child_stdout = io.StringIO()
        llm_nim.serve(io.StringIO(json.dumps({"id": 1, "prompt": "A"}) + "\n"), child_stdout, client)

        class FakeProcess:
            def __init__(self):
                self.stdin, self.stdout = io.StringIO(), io.StringIO(child_stdout.getvalue())

            def poll(self):
                return None

        process = FakeProcess()
        broker = llm_nim.Broker(process)
        self.assertEqual(broker("A"), REPLY)
        self.assertEqual(broker.last_call["usage"], {"total_tokens": 4})
        self.assertEqual(json.loads(process.stdin.getvalue()), {"id": 1, "prompt": "A"})

    def test_a_child_that_exits_without_a_reply_is_an_error(self):
        class DeadProcess:
            stdin, stdout = io.StringIO(), io.StringIO("")

            def poll(self):
                return 2

        with self.assertRaisesRegex(LLMError, r"ended without a reply \(exit code 2\)"):
            llm_nim.Broker(DeadProcess())("A")

    def test_the_episode_budget_alarm_reaches_the_caller_as_itself(self):
        class AlarmedStdout:
            def readline(self):
                raise TimeoutError("5400 s llm-episode budget")

        class AlarmedProcess:
            stdin, stdout = io.StringIO(), AlarmedStdout()

            def poll(self):
                return None

        with self.assertRaisesRegex(TimeoutError, "llm-episode budget"):
            llm_nim.Broker(AlarmedProcess())("A")

    def test_the_child_refuses_to_start_without_configuration_and_says_so_on_stderr(self):
        env = {k: v for k, v in os.environ.items() if k not in ("ROOMS3_MODEL", "NIM_KEY_FILE")}
        stderr = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(stderr):
            self.assertEqual(llm_nim.main(["--serve"]), 2)
        self.assertIn("ROOMS3_MODEL is not set", stderr.getvalue())
        self.assertNotIn(SECRET, stderr.getvalue())


class BrokerProcess(Offline):
    """The real child process, started and stopped without any prompt, so no request leaves the machine."""

    def test_the_child_reports_ready_and_exits_when_its_input_closes(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "key"
            key_file.write_text(SECRET + "\n")
            with patch.dict(os.environ, {"ROOMS3_MODEL": "vendor/model-x", "NIM_KEY_FILE": str(key_file)}):
                broker = llm_nim.Broker.start()
                self.assertIsNone(broker.process.poll())
                broker.close()
            self.assertEqual(broker.process.returncode, 0)

    def test_a_child_without_configuration_does_not_start(self):
        env = {k: v for k, v in os.environ.items() if k not in ("ROOMS3_MODEL", "NIM_KEY_FILE")}
        with patch.dict(os.environ, env, clear=True), \
                self.assertRaisesRegex(LLMError, r"failed to start \(exit code 2\)"):
            llm_nim.Broker.start()


if __name__ == "__main__":
    unittest.main()
