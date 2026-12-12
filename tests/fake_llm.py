"""
fake_llm.py - A stand-in for Gemini used in tests.

It records exactly what it is sent (so tests can check that forbidden text never reaches the AI)
and returns whatever the test tells it to.
"""

import json

from rag.llm_service import LLMResult

DEFAULT_REPLY = {"can_answer": True, "answer": "Employees get 24 days of paid annual leave.", "sources": [1]}


class FakeLLM:
    def __init__(self, reply=None, error=None):
        self.reply = DEFAULT_REPLY if reply is None else reply   # a dict, or a function (system, user) -> dict
        self.error = error                                         # an exception to raise instead
        self.calls = []                                            # list of (system_prompt, user_prompt)
        self.options = []                                          # the extra limits of each call

    @property
    def prompts(self):
        return [user for _system, user in self.calls]

    def generate_json(self, system_prompt, user_prompt, schema, **options):
        self.calls.append((system_prompt, user_prompt))
        self.options.append(options)                               # e.g. total_timeout for the follow-up rewrite
        if self.error is not None:
            raise self.error
        data = self.reply(system_prompt, user_prompt) if callable(self.reply) else self.reply
        return LLMResult(text=json.dumps(data), data=data, model="fake-model", latency_ms=1)
