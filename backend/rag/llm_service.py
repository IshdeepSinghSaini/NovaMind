"""
llm_service.py - Talking to the AI model, safely and reliably.

Today the provider is Google Gemini (LLM_PROVIDER=gemini). A provider is any class with one
method, generate_json(system_prompt, user_prompt, schema) -> LLMResult, so adding another
one later (for example Azure OpenAI) means writing one new class; nothing else changes.

What this file takes care of for Gemini:
- The API key is sent in a request HEADER, never in the web address, and never appears in
  an error message or a log.
- No tools, no web search, no code execution: the model only turns text into text.
- The reply must be JSON (the model is told the exact shape).
- When Google is busy (HTTP 429, 500, 503), the request is repeated with growing pauses
  (1 s, 2 s ...). If it still fails, a BACKUP model is tried (GEMINI_FALLBACK_MODEL).
- A retired model name (HTTP 404) goes straight to the backup model.
- A wrong key (401/403) stops at once with a clear message: retrying would not help.
- Safety blocks and broken replies become clear errors (LLMError) instead of crashes.
"""

import json
import logging
import random
import time
from dataclasses import dataclass, field

import requests

from config import Config

log = logging.getLogger("novamind.llm")

_sleep = time.sleep   # tests replace these two so they do not really wait
_now = time.monotonic

# Which kinds of failure are worth repeating / worth trying the backup model for
_RETRY = {"rate_limited", "unavailable", "bad_response"}
_FALLBACK = _RETRY | {"model_gone", "bad_request"}
_BLOCK_FINISH = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}


class LLMError(Exception):
    """
    The AI call failed. 'kind' says why:
      config        key missing / wrong / not allowed (stop: retrying cannot help)
      rate_limited  too many requests (free-tier limit)
      unavailable   Google is busy, offline or too slow
      bad_response  the reply was empty, cut off or not valid JSON
      blocked       the model's safety filter refused to answer
      model_gone    the model name no longer exists
      bad_request   Google refused the request format
    The message is safe to log; it never contains the key.
    """

    def __init__(self, message, kind="unavailable"):
        super().__init__(message)
        self.kind = kind


@dataclass
class LLMResult:
    text: str
    data: dict
    model: str
    latency_ms: int
    attempts: int = 1
    usage: dict = field(default_factory=dict)


class LLMProvider:
    """The interface every provider follows."""

    name = "base"

    def generate_json(self, system_prompt, user_prompt, schema, *, total_timeout=None, max_retries=None,
                      max_output_tokens=None) -> LLMResult:
        """The optional limits are for small side jobs (like rewriting a follow-up question) that must
        not be allowed to take as long as a full answer. None means "use the normal setting"."""
        raise NotImplementedError


class GeminiProvider(LLMProvider):
    name = "gemini"
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, api_key=None, model=None, fallback_model=None):
        self.api_key = (Config.GEMINI_API_KEY if api_key is None else api_key).strip()
        self.model = model or Config.GEMINI_MODEL
        self.fallback_model = Config.GEMINI_FALLBACK_MODEL if fallback_model is None else fallback_model

    # ---------------------------------------------------------------- public --

    def generate_json(self, system_prompt, user_prompt, schema, *, total_timeout=None, max_retries=None,
                      max_output_tokens=None) -> LLMResult:
        if not self.api_key or self.api_key == "your-gemini-key-here":
            raise LLMError("The AI service is not configured: GEMINI_API_KEY is missing in the .env file.", "config")

        models = [self.model] + ([self.fallback_model] if self.fallback_model and self.fallback_model != self.model else [])
        # One overall time limit for ALL tries and BOTH models: the user never waits minutes
        deadline = _now() + (Config.LLM_TOTAL_TIMEOUT_SECONDS if total_timeout is None else total_timeout)
        limits = {"max_retries": max_retries, "max_output_tokens": max_output_tokens}
        last_error = None
        for model in models:
            if last_error is not None and _now() >= deadline:
                break                                # no time left for the backup model
            try:
                return self._call_with_retries(model, system_prompt, user_prompt, schema, deadline, **limits)
            except LLMError as error:
                last_error = error
                if error.kind not in _FALLBACK:      # 'config' and 'blocked' end here
                    raise
                log.warning("Gemini model %s failed (%s); %s", model, error.kind,
                            "trying the backup model" if model != models[-1] else "no more models")
        raise last_error

    # --------------------------------------------------------------- internal --

    def _call_with_retries(self, model, system_prompt, user_prompt, schema, deadline, max_retries=None, max_output_tokens=None):
        attempts = 1 + max(0, Config.LLM_MAX_RETRIES if max_retries is None else max_retries)
        for attempt in range(1, attempts + 1):
            try:
                result = self._call_once(model, system_prompt, user_prompt, schema, deadline, max_output_tokens)
                result.attempts = attempt
                return result
            except LLMError as error:
                if error.kind not in _RETRY or attempt == attempts:
                    raise
                pause = min(8.0, 1.0 * 2 ** (attempt - 1)) + random.uniform(0, 0.25)
                if _now() + pause >= deadline:       # not enough time left for another try
                    raise
                log.warning("Gemini %s attempt %d failed (%s); retrying in %.1fs", model, attempt, error.kind, pause)
                _sleep(pause)

    def _call_once(self, model, system_prompt, user_prompt, schema, deadline, max_output_tokens=None):
        remaining = deadline - _now()
        if remaining <= 0:
            raise LLMError("The AI service took too long to answer.", "unavailable")
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": Config.LLM_TEMPERATURE,
                "maxOutputTokens": Config.LLM_MAX_OUTPUT_TOKENS if max_output_tokens is None else max_output_tokens,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            },
        }
        started = time.perf_counter()
        try:
            response = requests.post(
                f"{self.BASE_URL}/models/{model}:generateContent",
                headers={"x-goog-api-key": self.api_key},   # in a header, never in the URL
                json=body,
                timeout=(5, max(1, min(Config.LLM_TIMEOUT_SECONDS, remaining))),   # never wait past the deadline
            )
        except requests.exceptions.Timeout:
            raise LLMError("The AI service took too long to answer.", "unavailable") from None
        except requests.exceptions.RequestException as error:
            raise LLMError(f"Could not reach the AI service ({type(error).__name__}).", "unavailable") from None
        latency_ms = int((time.perf_counter() - started) * 1000)

        if not response.ok:
            raise self._http_error(response)
        text, usage = self._read_reply(response)
        try:
            data = json.loads(text)
        except ValueError:
            raise LLMError("The AI service returned a reply that is not valid JSON.", "bad_response") from None
        if not isinstance(data, dict):
            raise LLMError("The AI service returned an unexpected reply shape.", "bad_response")
        return LLMResult(text=text, data=data, model=model, latency_ms=latency_ms, usage=usage)

    def _http_error(self, response):
        status = response.status_code
        try:
            detail = (response.json().get("error", {}).get("message") or "")[:200]
        except ValueError:
            detail = ""
        detail = detail.replace(self.api_key, "[key]") if self.api_key else detail
        if status in (401, 403):
            return LLMError(f"The AI service refused the API key (HTTP {status}). Check GEMINI_API_KEY.", "config")
        if status == 404:
            return LLMError(f"The AI model was not found or is retired (HTTP 404). {detail}", "model_gone")
        if status == 429:
            return LLMError("The AI service rate limit was reached (HTTP 429).", "rate_limited")
        if status >= 500:
            return LLMError(f"The AI service is busy or down (HTTP {status}).", "unavailable")
        return LLMError(f"The AI service rejected the request (HTTP {status}). {detail}", "bad_request")

    @staticmethod
    def _read_reply(response):
        try:
            data = response.json()
        except ValueError:
            raise LLMError("The AI service returned a reply that is not JSON.", "bad_response") from None
        if (data.get("promptFeedback") or {}).get("blockReason"):
            raise LLMError("The AI safety filter refused this request.", "blocked")
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMError("The AI service returned no answer.", "bad_response")
        candidate = candidates[0]
        finish = candidate.get("finishReason")
        if finish in _BLOCK_FINISH:
            raise LLMError("The AI safety filter refused to answer.", "blocked")
        if finish == "MAX_TOKENS":
            raise LLMError("The AI answer was cut off (too long).", "bad_response")
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if not text.strip():
            raise LLMError("The AI service returned an empty answer.", "bad_response")
        return text, data.get("usageMetadata") or {}


# ------------------------------------------------------------ shared instance --

_provider = None


def _create_provider(name):
    if name == "gemini":
        return GeminiProvider()
    raise LLMError(f"Unknown LLM_PROVIDER '{name}'. Supported providers: gemini.", "config")


def get_llm():
    """The provider used by the app (tests replace it with a fake one)."""
    global _provider
    if _provider is None:
        _provider = _create_provider(Config.LLM_PROVIDER)
    return _provider


def set_llm(provider):
    """Replace the shared provider (used by tests). Pass None to reset."""
    global _provider
    _provider = provider
