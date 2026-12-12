"""
rag_service.py - The complete flow: a question goes in, a cited answer (or a safe refusal) comes out.

    1. CLEAN        tidy the question (empty or too long -> InvalidQuery, the API answers 400)
    2. GUARD        a question that tries to give the AI orders is BLOCKED. The AI is never called.
    2b. FOLLOW-UP   in an existing chat, an incomplete question ("And for new joiners?") is rewritten into a
                    full one with one small extra AI call (rag/followup.py). Any problem: use the original.
    3. RETRIEVE     the permission-checked chunks (retrieval_service: two permission layers + relevance gate)
    4. QUARANTINE   a chunk containing hidden AI-orders is left out of the prompt
    5. NOTHING?     no usable chunk -> "I could not find sufficient information ..."  (AI NOT called)
    6. ASK THE AI   prompt = rules (system) + sources + question (untrusted data); reply must be JSON
    7. CHECK        valid shape? did the AI say it can answer? leaked our hidden marker? contains a secret?
    8. CITE         sources are built by OUR code from the chunks we sent (citation_service)
    9. LOG          every outcome is written to query_logs; attacks and failures also to audit_logs

Statuses: answered | no_context | blocked | error

The most important rule of the project is kept here by construction: the AI only ever receives
chunks that retrieve() returned for THIS user, so text from a document the user may not read
never leaves the backend.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

from config import Config
from models import QueryLog
from rag import followup as followup_module
from rag import prompt_guard
from rag.answer_format import tidy_answer
from rag.citation_service import build_citations, unverified_numbers
from rag.llm_service import LLMError, get_llm
from rag.prompt_templates import (
    BLOCKED_MESSAGE, ERROR_MESSAGE, NOT_FOUND_MESSAGE, RESPONSE_SCHEMA, SYSTEM_PROMPT, build_user_prompt,
)
from services import audit_service as audit
from services.retrieval_service import InvalidQuery, normalize_query, retrieve  # noqa: F401  (InvalidQuery re-exported)

log = logging.getLogger("novamind.rag")


@dataclass
class RagAnswer:
    question: str
    status: str                          # answered | no_context | blocked | error
    answer: str
    citations: list = field(default_factory=list)
    reason: Optional[str] = None         # why it was not answered (or None)
    model: Optional[str] = None
    retrieval: Optional[dict] = None
    grounding: Optional[dict] = None
    followup: Optional[dict] = None      # what happened to a follow-up question: skipped / rewritten / failed ...
    response_time_ms: int = 0
    error_kind: Optional[str] = None

    def to_dict(self):
        data = {
            "question": self.question,
            "status": self.status,
            "answer": self.answer,
            "citations": self.citations,
            "reason": self.reason,
            "model": self.model,
            "retrieval": self.retrieval,
            "grounding": self.grounding,
            "followup": self.followup,
            "response_time_ms": self.response_time_ms,
        }
        if self.status == "error":
            data["error"] = self.answer
        return data


def _log_query(db, user, question, status, retrieval_count, top_score, response_ms, conversation_id, search_text=None):
    """Write the question to query_logs. A logging problem must never break the answer."""
    try:
        db.add(QueryLog(
            user_id=user.id, conversation_id=conversation_id, query_text=question[:2000],
            search_text=search_text[:2000] if search_text else None,
            retrieval_count=retrieval_count, top_score=top_score, response_status=status,
            response_time_ms=response_ms,
        ))
        db.commit()
    except Exception as error:
        db.rollback()
        log.warning("Could not write query log (%s)", type(error).__name__)


def _retrieval_summary(found, sent, quarantined):
    return {
        "status": found.status,
        "chunks_found": len(found.chunks),
        "chunks_sent_to_ai": sent,
        "chunks_quarantined": quarantined,
        "top_score": found.top_score,
        "relevance_gate": found.stats["relevance_gate"],
        "searched_levels": found.searched_levels,
        "timings_ms": found.stats["timings_ms"],
    }


def answer_question(db, user, question, *, top_k=None, llm=None, store=None, conversation_id=None, history=None):
    """
    Run the whole flow (see the top of this file). Returns a RagAnswer.
    history = the earlier (question, answer) pairs of THIS user's conversation, oldest first (or None).
    """
    started = time.perf_counter()
    question = normalize_query(question)               # may raise InvalidQuery
    search_question, followup = question, None         # what is searched for (changes for a rewritten follow-up)

    def finish(answer, retrieval_count=0, top_score=None):
        answer.response_time_ms = int((time.perf_counter() - started) * 1000)
        answer.followup = followup.to_dict() if followup else None
        _log_query(db, user, question, answer.status, retrieval_count, top_score, answer.response_time_ms,
                   conversation_id, search_text=search_question if search_question != question else None)
        return answer

    # 2. an attack in the question itself: stop before anything else happens
    patterns = prompt_guard.scan(question)
    if patterns:
        audit.log_action(db, audit.QUESTION_BLOCKED, user_id=user.id, resource_type="question",
                         details={"patterns": patterns, "question": question[:200]})
        return finish(RagAnswer(question, "blocked", BLOCKED_MESSAGE, reason="unsafe_question"))

    # 2b. a follow-up ("And for new joiners?") becomes a full question, using the earlier chat. The user's own
    #     words were already checked above; the rewrite is checked again inside followup.py. Any problem
    #     means: search with the original question.
    if history and Config.FOLLOWUP_ENABLED:
        if followup_module.needs_rewrite(question):
            followup = followup_module.rewrite_question(question, history, llm)
            if followup.status == "rewritten":
                search_question = followup.question
            elif followup.status == "rejected":
                audit.log_action(db, audit.FOLLOWUP_REWRITE_REJECTED, user_id=user.id, resource_type="question",
                                 details={"reason": followup.reason, "question": question[:200]})
        else:
            followup = followup_module.FollowupResult("skipped", reason="complete_question")

    # 3. permission-checked, relevant chunks
    found = retrieve(db, user, search_question, top_k=top_k, store=store)

    # 4. leave out chunks that carry hidden orders for the AI
    usable, poisoned = [], {}
    for chunk in found.chunks:
        hits = prompt_guard.scan(f"{chunk.document_title}\n{chunk.section_reference or ''}\n{chunk.content}")
        if hits:
            entry = poisoned.setdefault(chunk.document_id, {"chunk_ids": [], "patterns": set()})
            entry["chunk_ids"].append(chunk.chunk_id)
            entry["patterns"].update(hits)
        else:
            usable.append(chunk)
    for document_id, entry in poisoned.items():
        audit.log_action(db, audit.DOCUMENT_INJECTION_QUARANTINED, user_id=user.id, resource_type="document",
                         resource_id=document_id,
                         details={"chunk_ids": entry["chunk_ids"], "patterns": sorted(entry["patterns"])})
    quarantined = sum(len(e["chunk_ids"]) for e in poisoned.values())

    # 5. nothing to build an answer from: do NOT call the AI
    if not usable:
        return finish(
            RagAnswer(question, "no_context", NOT_FOUND_MESSAGE,
                      reason="all_sources_quarantined" if found.chunks else "no_relevant_documents",
                      retrieval=_retrieval_summary(found, 0, quarantined)),
            len(found.chunks), found.top_score)

    # 6. ask the AI
    prompt, included = build_user_prompt(search_question, usable)
    summary = _retrieval_summary(found, len(included), quarantined)
    try:
        reply = (llm or get_llm()).generate_json(SYSTEM_PROMPT, prompt, RESPONSE_SCHEMA)
    except LLMError as error:
        audit.log_action(db, audit.ANSWER_FAILED, user_id=user.id, resource_type="question",
                         details={"kind": error.kind, "message": str(error)[:200]})
        return finish(RagAnswer(question, "error", ERROR_MESSAGE, reason=error.kind, retrieval=summary,
                                error_kind=error.kind), len(included), found.top_score)

    # 7. check the reply (it is untrusted too)
    data = reply.data
    can_answer, text, sources = data.get("can_answer"), data.get("answer"), data.get("sources")
    if not isinstance(can_answer, bool) or not isinstance(text, str) or not isinstance(sources, list):
        audit.log_action(db, audit.ANSWER_FAILED, user_id=user.id, resource_type="question",
                         details={"kind": "bad_response", "message": "reply did not have the expected shape"})
        return finish(RagAnswer(question, "error", ERROR_MESSAGE, reason="bad_response", model=reply.model,
                                retrieval=summary, error_kind="bad_response"), len(included), found.top_score)

    if not can_answer or not text.strip():
        return finish(RagAnswer(question, "no_context", NOT_FOUND_MESSAGE, reason="model_could_not_answer",
                                model=reply.model, retrieval=summary), len(included), found.top_score)

    clean, flags = prompt_guard.check_answer(text)
    if "prompt_leak" in flags:
        audit.log_action(db, audit.ANSWER_BLOCKED, user_id=user.id, resource_type="question",
                         details={"reason": "system prompt marker found in the answer"})
        return finish(RagAnswer(question, "blocked", BLOCKED_MESSAGE, reason="unsafe_answer", model=reply.model,
                                retrieval=summary), len(included), found.top_score)
    if "secret_redacted" in flags:
        audit.log_action(db, audit.ANSWER_REDACTED, user_id=user.id, resource_type="question",
                         details={"reason": "secret-looking text removed from the answer"})

    clean = tidy_answer(clean)                          # one-line "- a - b" lists become real list lines

    # 8. citations from the chunks we really sent
    citations, inferred = build_citations(included, sources, f"{search_question} {clean}")
    grounding = {"unverified_numbers": unverified_numbers(clean, included), "citations_inferred": inferred}

    return finish(RagAnswer(question, "answered", clean, citations=citations, model=reply.model,
                            retrieval=summary, grounding=grounding), len(included), found.top_score)
