"""
followup.py - Understanding follow-up questions (Phase 14).

The problem: after "How many paid leaves do I get?" a person types "And for new joiners?".
Search only sees those four words and finds nothing. The fix: before searching, ask the AI to
rewrite the follow-up into a complete question ("How many paid leaves do new joiners get?") using
the earlier chat. Search, permissions and the answer then work exactly as for any question.

This file contains the safety rules around that one extra AI call:

  - It runs ONLY for follow-ups: there must be earlier answered messages in the SAME conversation,
    and the question must look incomplete (short, or pointing back with a word like "it" or "those").
    A complete question never costs an extra AI call.
  - The earlier chat is untrusted text (it was typed by a person, or written by an AI that read
    documents). It sits between random markers and is neutralised, like document text.
  - The rewrite never sees documents, names, roles or permissions. It only turns words into words.
  - The result is checked before it is trusted: not empty, not too long, one line, no hidden marker,
    no secret, and no attack pattern. A rewrite that looks wrong is thrown away.
  - If anything goes wrong (AI down, too slow, bad reply, rejected rewrite) the ORIGINAL question is
    used. A follow-up that is not understood is a normal question; it never becomes an error.
  - Permissions are untouched: the rewritten question goes through the same two permission layers.
"""

import logging
import re
from dataclasses import dataclass
from typing import Optional

from config import Config
from rag import prompt_guard
from rag.llm_service import LLMError, get_llm
from rag.prompt_templates import (
    FOLLOWUP_SCHEMA, FOLLOWUP_SYSTEM_PROMPT, GUARD_MARKER, build_followup_prompt,
)

log = logging.getLogger("novamind.followup")

# Words that point back to something said earlier. If the question has one, it is probably a follow-up.
_POINTERS = {
    "it", "its", "this", "that", "these", "those", "they", "them", "their", "theirs", "he", "she", "his", "her",
    "same", "earlier", "previous", "former", "latter", "another",
}
# A question that STARTS like this continues the chat ("and for managers?", "what about remote staff?")
_OPENERS = re.compile(r"^\s*(and|also|but|so|then|what about|how about|what if|why|how come|is that|does that|can i also)\b", re.I)
SHORT_QUESTION_WORDS = 6          # fewer words than this and a question is probably incomplete on its own

MAX_TURN_QUESTION_CHARS = 300
MAX_TURN_ANSWER_CHARS = 600


@dataclass
class FollowupResult:
    """What happened. status: skipped | rewritten | unchanged | failed | rejected"""
    status: str
    question: Optional[str] = None          # the standalone question, only when status == "rewritten"
    reason: Optional[str] = None
    model: Optional[str] = None
    latency_ms: int = 0

    def to_dict(self):
        return {"status": self.status, "standalone_question": self.question, "reason": self.reason}


def needs_rewrite(question):
    """True if the question looks like it depends on the earlier chat. Cheap: no AI involved."""
    words = re.findall(r"[a-z0-9']+", question.lower())
    if len(words) < SHORT_QUESTION_WORDS:
        return True
    if _OPENERS.match(question):
        return True
    return any(word in _POINTERS for word in words)


def build_turns(messages):
    """
    From a conversation's messages (oldest first, each with .sender, .content, .status) make the list of
    (question, answer) pairs the rewrite may read. Only pairs whose answer was a real answer are used:
    blocked questions, "not found" replies and failures say nothing useful (and a blocked question may
    be an attack). The newest pairs win; long texts are cut.
    """
    pairs = []
    for earlier, later in zip(messages, messages[1:]):
        if earlier.sender == "user" and later.sender == "assistant" and later.status == "answered":
            pairs.append((earlier.content[:MAX_TURN_QUESTION_CHARS], later.content[:MAX_TURN_ANSWER_CHARS]))
    return pairs[-max(1, Config.FOLLOWUP_HISTORY_PAIRS):]


_FORGED_MARKER = re.compile(r"\[\[|\]\]")           # the brackets our prompt markers are made of


def clean_rewrite(text):
    """
    Check the AI's rewrite. Returns (clean_question, None) or (None, reason).
    The rewrite is untrusted: it came from a model that read untrusted text.
    """
    if not isinstance(text, str):
        return None, "not_text"
    cleaned = " ".join(text.replace("\x00", "").split()).strip(" \"'`")
    if not cleaned:
        return None, "empty"
    if len(cleaned) > Config.FOLLOWUP_MAX_CHARS:
        return None, "too_long"
    if GUARD_MARKER in cleaned or _FORGED_MARKER.search(cleaned):
        return None, "marker"
    if prompt_guard.scan(cleaned):
        return None, "attack_pattern"
    _, flags = prompt_guard.check_answer(cleaned)
    if flags:
        return None, "secret"
    return cleaned, None


def rewrite_question(question, turns, llm=None):
    """Ask the AI for the standalone version of 'question'. Never raises: every problem is a status."""
    if not turns:
        return FollowupResult("skipped", reason="no_history")
    try:
        reply = (llm or get_llm()).generate_json(
            FOLLOWUP_SYSTEM_PROMPT, build_followup_prompt(question, turns), FOLLOWUP_SCHEMA,
            total_timeout=Config.FOLLOWUP_TIMEOUT_SECONDS, max_retries=1, max_output_tokens=256)
    except LLMError as error:
        log.warning("Follow-up rewrite failed (%s): using the original question", error.kind)
        return FollowupResult("failed", reason=error.kind)

    data = reply.data
    rewritten, problem = clean_rewrite(data.get("question") if isinstance(data, dict) else None)
    if problem:
        return FollowupResult("rejected", reason=problem, model=reply.model, latency_ms=reply.latency_ms)
    if rewritten.casefold() == question.casefold():
        return FollowupResult("unchanged", model=reply.model, latency_ms=reply.latency_ms)
    return FollowupResult("rewritten", question=rewritten, model=reply.model, latency_ms=reply.latency_ms)
