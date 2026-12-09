"""
retrieval_service.py - Find the best chunks for a question, safely.

This is the "R" in RAG. For one user and one question it runs this pipeline:

 1. CLEAN       Check and tidy the question (not empty, not too long).
 2. WHO         Ask the permission service which access levels this user may read.
                No levels (or inactive user) -> stop here and return nothing (fail closed).
 3. SEARCH      Meaning search in ChromaDB, with the access levels as a FILTER.
                                                         <- permission layer 1 (vector store)
 3b.KEYWORDS    (hybrid) BM25 keyword search over ONLY the chunks the user may read
                (the SQL query contains the permission rules). Both rankings are merged
                with Reciprocal Rank Fusion. The best candidates continue.
 4. RE-CHECK    Load the candidates from PostgreSQL (the source of truth) and check each
                one again: document active? processed? access level allowed? Does
                ChromaDB's label agree with PostgreSQL?     <- permission layer 2
                The text we return comes from PostgreSQL, never from ChromaDB.
 5. RELEVANCE   Decide which survivors are really relevant. ChromaDB ALWAYS returns "the
                nearest" chunks, even for a question nobody can answer; this step lets
                NovaMind say "I could not find sufficient information".
                - Normal mode: a cross-encoder (reranker) reads question + chunk together
                  and gives a relevance score. Chunks below RERANK_MIN_SCORE are dropped,
                  the rest are ordered by that score. It only ever sees chunks that passed
                  steps 2 to 4.
                - Fallback (reranker switched off or failed): drop chunks whose meaning
                  similarity is below RETRIEVAL_MIN_SCORE. (Weaker for exact codes such as
                  "NT-2001", because embeddings blur identifiers.)
 6. TOP-K       Keep the best RETRIEVAL_TOP_K chunks.

Only text that survives all steps can ever be given to the AI (Phase 9).
"""

import logging
import time
from dataclasses import asdict, dataclass
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from config import Config
from models import Document, DocumentChunk
from rag import reranker
from rag.retriever import keyword_ranking, reciprocal_rank_fusion
from rag.vector_store import get_vector_store
from services.chunking_service import embedding_text
from services.embedding_service import embed_query
from services.permission_service import (
    allowed_access_levels, can_retrieve_document, retrievable_document_filters,
)

log = logging.getLogger("novamind.retrieval")

MAX_TOP_K = 20


class InvalidQuery(ValueError):
    """The question cannot be used. The message is safe to show to the user."""


# True once the AI models are loaded in memory. The website asks /api/health for this, so it can
# tell the user "NovaMind is warming up" instead of just looking stuck after a fresh start.
_models_ready = False


def models_ready():
    return _models_ready


# ------------------------------------------------------------------ results --

@dataclass
class RetrievedChunk:
    rank: int                         # 1 = best
    chunk_id: int
    document_id: int
    doc_code: Optional[str]
    document_title: str
    department: str
    access_level: str
    version: str
    file_type: str
    page_number: Optional[int]        # PDFs only
    section_reference: Optional[str]
    content: str                      # taken from PostgreSQL
    score: float                      # meaning similarity 0..1
    keyword_score: Optional[float] = None   # BM25 (hybrid search)
    fused_score: Optional[float] = None     # meaning + keyword ranks combined
    rerank_score: Optional[float] = None    # cross-encoder relevance (raw number)

    def to_dict(self):
        data = asdict(self)
        for key in ("score", "keyword_score", "fused_score", "rerank_score"):
            if data[key] is not None:
                data[key] = round(data[key], 4)
        return data


@dataclass
class RetrievalResult:
    query: str
    chunks: list
    top_k: int
    min_score: float
    hybrid: bool
    reranked: bool
    searched_levels: list
    stats: dict

    @property
    def status(self):
        """'found' = at least one relevant chunk, 'no_context' = nothing relevant."""
        return "found" if self.chunks else "no_context"

    @property
    def top_score(self):
        return max((c.score for c in self.chunks), default=None)

    def to_dict(self, detailed=False):
        info = {
            "top_k": self.top_k,
            "hybrid": self.hybrid,
            "reranked": self.reranked,
            "relevance_gate": self.stats["relevance_gate"],
            "searched_levels": self.searched_levels,
            "candidates_checked": self.stats["candidates"],
            "below_threshold": self.stats["below_threshold"],
            "best_candidate_score": self.stats["best_candidate_score"],
            "timings_ms": self.stats["timings_ms"],
        }
        if detailed:  # extra internals, shown to admins only
            info["min_score"] = self.min_score
            info["keyword_candidates"] = self.stats["keyword_candidates"]
            info["dropped_recheck"] = self.stats["dropped_recheck"]
            info["rerank_error"] = self.stats.get("rerank_error")
        return {
            "query": self.query,
            "status": self.status,
            "results": [c.to_dict() for c in self.chunks],
            "retrieval": info,
        }


# ----------------------------------------------------------------- the query --

def normalize_query(query):
    """Tidy the question. Raises InvalidQuery if it cannot be used."""
    if not isinstance(query, str):
        raise InvalidQuery("Please type a question.")
    cleaned = " ".join(query.replace("\x00", "").split())
    if not cleaned:
        raise InvalidQuery("Please type a question.")
    if len(cleaned) > Config.MAX_QUERY_CHARS:
        raise InvalidQuery(f"The question is too long (maximum {Config.MAX_QUERY_CHARS} characters).")
    return cleaned


def warm_up_models():
    """
    Load the AI models NOW instead of during the first user's question (loading takes
    seconds, sometimes more than a minute on a cold start). Never raises: if something
    fails, the models are simply loaded on first use.
    """
    global _models_ready
    started = time.perf_counter()
    try:
        embed_query("warm up")
        if Config.RETRIEVAL_RERANK:
            reranker.get_model()
        _models_ready = True
        print(f"[startup] Search models are ready ({time.perf_counter() - started:.1f}s).", flush=True)
    except Exception as error:
        print(f"[startup] Could not pre-load the search models ({type(error).__name__}); "
              "they will load on first use.", flush=True)


def retrieve(db, user, query, *, top_k=None, min_score=None, rerank_min_score=None,
             hybrid=None, rerank=None, store=None):
    """
    Return a RetrievalResult for this user and question (see the pipeline at the top).
    The keyword arguments override the settings (used by tests and the evaluation script).
    The user always comes from the logged-in session, never from the request body.
    """
    started = time.perf_counter()
    query = normalize_query(query)
    top_k = max(1, min(int(top_k if top_k is not None else Config.RETRIEVAL_TOP_K), MAX_TOP_K))
    min_score = float(Config.RETRIEVAL_MIN_SCORE if min_score is None else min_score)
    rerank_min = float(Config.RERANK_MIN_SCORE if rerank_min_score is None else rerank_min_score)
    hybrid = bool(Config.RETRIEVAL_HYBRID if hybrid is None else hybrid)
    rerank = bool(Config.RETRIEVAL_RERANK if rerank is None else rerank)
    pool = max(Config.RETRIEVAL_CANDIDATES, top_k)

    levels = allowed_access_levels(user)
    stats = {"candidates": 0, "keyword_candidates": 0, "below_threshold": 0, "dropped_recheck": 0,
             "best_candidate_score": None, "relevance_gate": "meaning", "timings_ms": {}}
    result = RetrievalResult(query, [], top_k, min_score, hybrid, False, levels, stats)
    if not levels:
        return result  # fail closed: nobody to search for

    store = store or get_vector_store()
    timings = stats["timings_ms"]

    def lap(name, since):
        timings[name] = round((time.perf_counter() - since) * 1000, 1)

    # 3. meaning search (permission layer 1: the filter is applied inside ChromaDB)
    t = time.perf_counter()
    query_vector = embed_query(query)
    lap("embed", t)
    t = time.perf_counter()
    semantic_hits = store.query(query_vector, levels, top_k=pool)
    evidence = {h["chunk_id"]: {"score": h["score"], "metadata": h["metadata"]} for h in semantic_hits}
    semantic_order = [h["chunk_id"] for h in semantic_hits]
    lap("semantic", t)

    # 3b. keyword search over ONLY the chunks this user may read, then fuse both rankings
    keyword_score, fused = {}, {}
    ordered = semantic_order
    if hybrid:
        t = time.perf_counter()
        rows = db.execute(
            select(DocumentChunk.id, DocumentChunk.content, DocumentChunk.section_reference, Document.title)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(*retrievable_document_filters(user))
        ).all()
        ranked = keyword_ranking(
            query, [embedding_text(r.title, r.section_reference, r.content) for r in rows], pool)
        keyword_order = [rows[i].id for i, _ in ranked]
        keyword_score = {rows[i].id: s for i, s in ranked}
        missing = [cid for cid in keyword_order if cid not in evidence]
        if missing:  # give keyword-only hits a meaning score too (same permission filter)
            evidence.update(store.similarities(query_vector, missing, levels))
        keyword_order = [cid for cid in keyword_order if cid in evidence]
        stats["keyword_candidates"] = len(keyword_order)
        fused = reciprocal_rank_fusion([semantic_order, keyword_order], Config.RRF_K)
        ordered = sorted(fused, key=lambda cid: (-fused[cid], cid))
        lap("keyword", t)

    candidates = ordered[:pool]
    stats["candidates"] = len(candidates)
    stats["best_candidate_score"] = max((evidence[c]["score"] for c in candidates), default=None)

    # 4. permission layer 2: re-check every candidate against PostgreSQL; the text comes from there
    t = time.perf_counter()
    by_id = {}
    if candidates:
        rows = db.scalars(
            select(DocumentChunk)
            .options(joinedload(DocumentChunk.document).options(
                joinedload(Document.department), joinedload(Document.access_level)))
            .where(DocumentChunk.id.in_(candidates))
        ).unique().all()
        by_id = {c.id: c for c in rows}

    verified = []
    for chunk_id in candidates:
        chunk = by_id.get(chunk_id)
        if chunk is None:                       # the vector exists but the chunk is gone
            stats["dropped_recheck"] += 1
            continue
        doc, meta = chunk.document, evidence[chunk_id]["metadata"]
        if not (can_retrieve_document(user, doc)
                and meta.get("document_id") == doc.id
                and meta.get("access_level") == doc.access_level.name):
            stats["dropped_recheck"] += 1
            log.warning("Retrieval re-check dropped chunk %s (document %s)", chunk_id, doc.id)
            continue
        verified.append((chunk, doc))
    lap("recheck", t)

    # 5. relevance gate: reranker (normal) or meaning-similarity threshold (fallback)
    rerank_by_chunk = {}
    if rerank and verified:
        t = time.perf_counter()
        try:
            scores = reranker.rerank_scores(
                query, [embedding_text(doc.title, c.section_reference, c.content) for c, doc in verified])
            if len(scores) != len(verified):
                raise ValueError("reranker returned the wrong number of scores")
            rerank_by_chunk = {c.id: s for (c, _), s in zip(verified, scores)}
            result.reranked = True
        except Exception as error:  # a broken reranker must not break search
            log.warning("Reranker failed (%s); using the meaning-score threshold", type(error).__name__)
            stats["rerank_error"] = type(error).__name__
        lap("rerank", t)

    if result.reranked:
        stats["relevance_gate"] = "rerank"
        kept = [(c, d) for c, d in verified if rerank_by_chunk[c.id] >= rerank_min]
        kept.sort(key=lambda pair: -rerank_by_chunk[pair[0].id])  # stable: ties keep the old order
    else:
        stats["relevance_gate"] = "meaning"
        kept = [(c, d) for c, d in verified if evidence[c.id]["score"] >= min_score]
    stats["below_threshold"] = len(verified) - len(kept)

    # 6. keep the best top_k
    for rank, (chunk, doc) in enumerate(kept[:top_k], start=1):
        result.chunks.append(RetrievedChunk(
            rank=rank,
            chunk_id=chunk.id,
            document_id=doc.id,
            doc_code=doc.doc_code,
            document_title=doc.title,
            department=doc.department.name,
            access_level=doc.access_level.name,
            version=doc.version,
            file_type=doc.file_type,
            page_number=chunk.page_number,
            section_reference=chunk.section_reference,
            content=chunk.content,
            score=evidence[chunk.id]["score"],
            keyword_score=keyword_score.get(chunk.id),
            fused_score=fused.get(chunk.id),
            rerank_score=rerank_by_chunk.get(chunk.id),
        ))

    timings["total"] = round((time.perf_counter() - started) * 1000, 1)
    if not rerank or result.reranked:          # a full search worked, so every model is loaded
        _set_models_ready()
    return result


def _set_models_ready():
    global _models_ready
    _models_ready = True
