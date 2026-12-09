"""
reranker.py - An optional "second opinion" that re-orders the best chunks.

The first search (embeddings) compares the question and each chunk SEPARATELY (fast).
A cross-encoder reads the question and one chunk TOGETHER and scores how well the chunk
answers the question (slower, usually more accurate). We only run it on the few chunks
that already passed the permission checks and the relevance threshold, so it never sees
text the user is not allowed to read.

Off by default (RETRIEVAL_RERANK=false). The model is downloaded on first use (~90 MB).
Its scores are raw numbers (not 0..1), so they are used ONLY for ordering, never for the
relevance threshold.
"""

import threading

from config import Config

_model = None
_lock = threading.Lock()


def get_model():
    """Load the cross-encoder the first time it is needed, then reuse it."""
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from sentence_transformers import CrossEncoder

                _model = CrossEncoder(Config.RERANK_MODEL, device="cpu")
    return _model


def rerank_scores(query, texts):
    """One score per text (higher = answers the question better)."""
    if not texts:
        return []
    scores = get_model().predict([(query, t) for t in texts], show_progress_bar=False)
    return [float(s) for s in scores]
