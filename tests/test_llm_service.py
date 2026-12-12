"""
test_llm_service.py - Tests for the Gemini client: requests, retries, the backup model,
error handling, and keeping the API key out of everything.

No test here contacts Google: the network is replaced by a script (see the 'net' fixture).
"""

import json
import logging

import pytest
import requests

from config import Config
from rag import llm_service
from rag.llm_service import GeminiProvider, LLMError, _create_provider, get_llm, set_llm
from rag.prompt_templates import RESPONSE_SCHEMA

KEY = "TEST-KEY-1234567890-abcdef"
GOOD_TEXT = '{"can_answer": true, "answer": "24 days", "sources": [1]}'


def reply(text=GOOD_TEXT, finish="STOP", **extra):
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}, **extra}


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body

    @property
    def ok(self):
        return self.status_code < 400

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


def http(status, message="problem"):
    return FakeResponse(status, {"error": {"message": message}})


@pytest.fixture
def net(monkeypatch):
    """
    A scripted network. Put responses (or exceptions) in net.script, in order; the LAST one repeats.
    net.calls records every request, net.sleeps every pause (no real waiting happens).
    """
    class Net:
        script, calls, sleeps = [], [], []

    n = Net()
    n.script, n.calls, n.sleeps = [], [], []

    def fake_post(url, headers=None, json=None, timeout=None):
        n.calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        item = n.script.pop(0) if len(n.script) > 1 else n.script[0]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(llm_service.requests, "post", fake_post)
    monkeypatch.setattr(llm_service, "_sleep", n.sleeps.append)
    monkeypatch.setattr(Config, "LLM_MAX_RETRIES", 2)
    return n


def provider(**kw):
    return GeminiProvider(api_key=KEY, model="primary", fallback_model="backup", **kw)


def run(p=None):
    return (p or provider()).generate_json("SYSTEM TEXT", "USER TEXT", RESPONSE_SCHEMA)


def models_called(net):
    return [c["url"].split("/models/")[1].split(":")[0] for c in net.calls]


# ================================================================= the request ==

def test_a_good_reply_is_parsed(net):
    net.script = [FakeResponse(200, reply())]
    result = run()
    assert result.data == {"can_answer": True, "answer": "24 days", "sources": [1]}
    assert (result.model, result.attempts) == ("primary", 1)
    assert result.usage["promptTokenCount"] == 10 and result.latency_ms >= 0


def test_the_request_is_built_safely(net):
    net.script = [FakeResponse(200, reply())]
    run()
    call = net.calls[0]
    assert call["url"].endswith("/models/primary:generateContent")
    assert KEY not in call["url"]                                   # never in the web address
    assert call["headers"] == {"x-goog-api-key": KEY}              # only in a header
    body = call["json"]
    assert body["systemInstruction"]["parts"][0]["text"] == "SYSTEM TEXT"     # rules in their own channel
    assert body["contents"][0]["parts"][0]["text"] == "USER TEXT"
    config = body["generationConfig"]
    assert config["responseMimeType"] == "application/json" and config["responseSchema"] == RESPONSE_SCHEMA
    assert config["maxOutputTokens"] == Config.LLM_MAX_OUTPUT_TOKENS
    assert config["temperature"] == Config.LLM_TEMPERATURE
    for dangerous in ("tools", "toolConfig", "safetySettings", "cachedContent"):   # the AI can only write text
        assert dangerous not in body
    assert call["timeout"] == (5, Config.LLM_TIMEOUT_SECONDS)


def test_thinking_parts_are_ignored(net):
    body = {"candidates": [{"content": {"parts": [{"text": "let me think...", "thought": True},
                                                  {"text": GOOD_TEXT}]}, "finishReason": "STOP"}]}
    net.script = [FakeResponse(200, body)]
    assert run().data["answer"] == "24 days"


# =========================================================== busy -> retry -> backup ==

def test_a_busy_service_is_retried_with_growing_pauses(net):
    net.script = [http(503), http(503), FakeResponse(200, reply())]
    result = run()
    assert result.attempts == 3 and models_called(net) == ["primary"] * 3
    assert len(net.sleeps) == 2 and 1.0 <= net.sleeps[0] < 1.5 and 2.0 <= net.sleeps[1] < 2.5


def test_after_the_retries_the_backup_model_is_used(net):
    net.script = [http(503)] * 3 + [FakeResponse(200, reply())]
    result = run()
    assert result.model == "backup"
    assert models_called(net) == ["primary", "primary", "primary", "backup"]


def test_rate_limit_is_retried_then_the_backup_is_tried(net):
    net.script = [http(429)] * 3 + [FakeResponse(200, reply())]
    assert run().model == "backup" and len(net.calls) == 4


def test_a_retired_model_goes_straight_to_the_backup_without_retrying(net):
    net.script = [http(404, "no longer available"), FakeResponse(200, reply())]
    assert run().model == "backup"
    assert models_called(net) == ["primary", "backup"] and net.sleeps == []


def test_everything_failing_raises_a_clear_error(net):
    net.script = [http(503)]
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "unavailable" and len(net.calls) == 6     # 3 tries x 2 models


def test_no_retries_when_configured_so(net, monkeypatch):
    monkeypatch.setattr(Config, "LLM_MAX_RETRIES", 0)
    net.script = [http(503)]
    with pytest.raises(LLMError):
        run()
    assert models_called(net) == ["primary", "backup"]


def test_the_same_backup_model_is_not_tried_twice(net):
    net.script = [http(503)]
    with pytest.raises(LLMError):
        run(GeminiProvider(api_key=KEY, model="same", fallback_model="same"))
    assert set(models_called(net)) == {"same"} and len(net.calls) == 3


def test_no_backup_configured(net):
    net.script = [http(503)]
    with pytest.raises(LLMError):
        run(GeminiProvider(api_key=KEY, model="only", fallback_model=""))
    assert set(models_called(net)) == {"only"}


@pytest.mark.parametrize("failure", [requests.exceptions.Timeout("slow"),
                                     requests.exceptions.ConnectionError("offline")])
def test_timeouts_and_connection_errors_are_retried(net, failure):
    net.script = [failure, FakeResponse(200, reply())]
    assert run().attempts == 2
    net.script = [failure]
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "unavailable"


# ========================================================= errors that must stop ==

@pytest.mark.parametrize("status", [401, 403])
def test_a_wrong_key_stops_at_once(net, status):
    net.script = [http(status, "API key not valid")]
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "config" and len(net.calls) == 1 and net.sleeps == []   # no retry, no backup
    assert "GEMINI_API_KEY" in str(error.value)


def test_a_rejected_request_tries_the_backup_once(net):
    net.script = [http(400, "bad parameter")]
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "bad_request" and models_called(net) == ["primary", "backup"]


def test_the_safety_filter_stops_at_once(net):
    for body in (reply(finish="SAFETY"), {"promptFeedback": {"blockReason": "SAFETY"}}):
        net.calls.clear()
        net.script = [FakeResponse(200, body)]
        with pytest.raises(LLMError) as error:
            run()
        assert error.value.kind == "blocked" and len(net.calls) == 1


@pytest.mark.parametrize("body", [
    {}, {"candidates": []}, reply(text=""), reply(text="   "), reply(text="not json at all"),
    reply(text='["a", "list"]'), reply(finish="MAX_TOKENS"), {"candidates": [{"finishReason": "STOP"}]},
])
def test_a_broken_reply_is_retried_then_fails_cleanly(net, body):
    net.script = [FakeResponse(200, body)]
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "bad_response" and len(net.calls) == 6


def test_reply_that_is_not_json_at_all(net):
    net.script = [FakeResponse(200, None)]
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "bad_response"


def test_a_broken_reply_can_recover_on_the_next_try(net):
    net.script = [FakeResponse(200, reply(text="oops")), FakeResponse(200, reply())]
    assert run().attempts == 2


# ============================================================ one total time limit ==

def slow_network(monkeypatch, seconds_per_call):
    """A fake clock: every request takes 'seconds_per_call', every pause really advances it."""
    clock = {"now": 0.0}
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"model": url.split("/models/")[1].split(":")[0], "timeout": timeout})
        clock["now"] += seconds_per_call
        return http(503)

    monkeypatch.setattr(llm_service.requests, "post", fake_post)
    monkeypatch.setattr(llm_service, "_now", lambda: clock["now"])
    monkeypatch.setattr(llm_service, "_sleep", lambda pause: clock.__setitem__("now", clock["now"] + pause))
    monkeypatch.setattr(Config, "LLM_MAX_RETRIES", 2)
    monkeypatch.setattr(Config, "LLM_TOTAL_TIMEOUT_SECONDS", 60)
    return calls


def test_slow_failures_cannot_add_up_to_minutes(monkeypatch):
    calls = slow_network(monkeypatch, seconds_per_call=25)
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "unavailable"
    assert len(calls) == 3 and {c["model"] for c in calls} == {"primary"}   # no backup model: the time is used up


def test_each_request_may_only_use_the_time_that_is_left(monkeypatch):
    calls = slow_network(monkeypatch, seconds_per_call=25)
    with pytest.raises(LLMError):
        run()
    timeouts = [c["timeout"][1] for c in calls]
    assert timeouts[0] == Config.LLM_TIMEOUT_SECONDS and timeouts[1] == Config.LLM_TIMEOUT_SECONDS
    assert timeouts[2] < 10                                                # only ~7 seconds of the 60 were left


def test_with_time_to_spare_the_backup_model_is_still_used(monkeypatch):
    calls = slow_network(monkeypatch, seconds_per_call=1)
    with pytest.raises(LLMError):
        run()
    assert [c["model"] for c in calls] == ["primary"] * 3 + ["backup"] * 3


def test_no_time_budget_means_no_request(net, monkeypatch):
    monkeypatch.setattr(Config, "LLM_TOTAL_TIMEOUT_SECONDS", 0)
    net.script = [FakeResponse(200, reply())]
    with pytest.raises(LLMError) as error:
        run()
    assert error.value.kind == "unavailable" and net.calls == []


# ================================================================ the secret key ==

@pytest.mark.parametrize("key", ["", "   ", "your-gemini-key-here"])
def test_missing_or_placeholder_key_never_calls_the_network(net, key):
    net.script = [FakeResponse(200, reply())]
    with pytest.raises(LLMError) as error:
        run(GeminiProvider(api_key=key, model="primary", fallback_model="backup"))
    assert error.value.kind == "config" and net.calls == []


def test_the_key_never_appears_in_errors_or_logs(net, caplog):
    caplog.set_level(logging.DEBUG)
    net.script = [http(400, f"The key {KEY} is invalid")]      # even if Google echoed it back
    with pytest.raises(LLMError) as error:
        run()
    assert KEY not in str(error.value) and KEY not in caplog.text and KEY not in repr(error.value)

    net.script = [http(503), requests.exceptions.ConnectionError(f"failed for {KEY}")]
    with pytest.raises(LLMError) as error:
        run()
    assert KEY not in str(error.value) and KEY not in caplog.text


# ============================================================== choosing the provider ==

def test_unknown_provider_is_refused():
    with pytest.raises(LLMError) as error:
        _create_provider("some-other-ai")
    assert error.value.kind == "config" and "gemini" in str(error.value)


def test_gemini_is_the_default_provider_and_can_be_swapped():
    set_llm(None)                                  # forget the "blocked" stand-in
    assert isinstance(get_llm(), GeminiProvider)
    marker = object()
    set_llm(marker)
    assert get_llm() is marker


def test_the_provider_reads_its_settings_from_the_config(monkeypatch):
    monkeypatch.setattr(Config, "GEMINI_API_KEY", " abc ")
    monkeypatch.setattr(Config, "GEMINI_MODEL", "m-main")
    monkeypatch.setattr(Config, "GEMINI_FALLBACK_MODEL", "m-backup")
    p = GeminiProvider()
    assert (p.api_key, p.model, p.fallback_model) == ("abc", "m-main", "m-backup")
    assert json.loads(json.dumps(RESPONSE_SCHEMA))["required"] == ["can_answer", "answer", "sources"]


# ====================================================== per-call limits (follow-up rewrite) ==

def test_a_small_job_can_ask_for_fewer_output_tokens(net):
    net.script = [FakeResponse(200, reply())]
    provider().generate_json("S", "U", RESPONSE_SCHEMA, max_output_tokens=256)
    assert net.calls[0]["json"]["generationConfig"]["maxOutputTokens"] == 256


def test_without_the_limits_nothing_changes(net):
    net.script = [FakeResponse(200, reply())]
    provider().generate_json("S", "U", RESPONSE_SCHEMA, total_timeout=None, max_retries=None, max_output_tokens=None)
    assert net.calls[0]["json"]["generationConfig"]["maxOutputTokens"] == Config.LLM_MAX_OUTPUT_TOKENS


def test_a_small_job_can_use_fewer_retries(net):
    net.script = [http(503)]
    with pytest.raises(LLMError):
        provider().generate_json("S", "U", RESPONSE_SCHEMA, max_retries=0)
    assert models_called(net) == ["primary", "backup"] and net.sleeps == []            # one try each, no waiting
    net.calls.clear()
    with pytest.raises(LLMError):
        provider().generate_json("S", "U", RESPONSE_SCHEMA, max_retries=1)
    assert models_called(net) == ["primary", "primary", "backup", "backup"]


def test_a_small_job_gets_its_own_shorter_total_time(monkeypatch):
    calls = slow_network(monkeypatch, seconds_per_call=4)
    with pytest.raises(LLMError):
        provider().generate_json("S", "U", RESPONSE_SCHEMA, total_timeout=10, max_retries=2)
    assert len(calls) == 3                                                         # 3 x 4 s plus pauses: the 10 s are gone
    assert all(c["timeout"][1] <= 10 for c in calls)                              # no request may wait past the small budget


def test_a_zero_time_budget_never_calls_the_network(net):
    net.script = [FakeResponse(200, reply())]
    with pytest.raises(LLMError):
        provider().generate_json("S", "U", RESPONSE_SCHEMA, total_timeout=0)
    assert net.calls == []
