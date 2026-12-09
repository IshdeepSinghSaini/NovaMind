"""
retriever.py - Keyword search (BM25) and result fusion (RRF).

Pure functions: no database, no AI model. They only work on the text they are given,
so they cannot leak anything: the caller decides WHICH chunks are passed in
(the retrieval service only passes chunks the user is allowed to see).

Why keyword search next to meaning search ("hybrid")?
- Meaning search (embeddings) is great when the words differ:
    "money back for a trip"  ->  "reimbursement for travel"
- Keyword search is great for exact terms the embedding model may blur:
    "E-401", "INR 22,00,000", "NovaSecure VPN"
Combining both gives better ranking than either one alone.

BM25 in one sentence: a chunk scores higher when it contains the question's words
(especially RARE words), more times, and is not very long.

RRF (Reciprocal Rank Fusion) in one sentence: merge two ranked lists by giving each
item 1/(k + position) from every list it appears in, then add them up. Items that
rank well in BOTH lists win. It needs no score calibration between the two lists.
"""

import math
import re
from collections import Counter

STOPWORDS = frozenset("""
a an and are as at be been but by can could did do does for from had has have how i if in into
is it its me my of on or our so than that the their them then there these they this to was we
were what when where which who whom why will with would you your
""".split())

_TOKEN = re.compile(r"[a-z0-9]+")


def _stem(token):
    """Very light stemming: 'leaves' -> 'leave', 'policies' -> 'policy' (same for question and text)."""
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def tokenize(text):
    """'How many Leaves?' -> ['many', 'leave']  (lowercase, no stop words, light stemming)."""
    tokens = []
    for raw in _TOKEN.findall((text or "").lower()):
        if raw in STOPWORDS:
            continue
        if len(raw) < 2 and not raw.isdigit():
            continue
        tokens.append(_stem(raw))
    return tokens


class BM25:
    """Okapi BM25 over a small list of tokenised texts."""

    def __init__(self, tokenized_docs, k1=1.5, b=0.75):
        self.k1, self.b = k1, b
        self.docs = tokenized_docs
        self.n = len(tokenized_docs)
        self.avg_len = (sum(len(d) for d in tokenized_docs) / self.n) if self.n else 0.0
        self.term_counts = [Counter(d) for d in tokenized_docs]
        doc_freq = Counter()
        for d in tokenized_docs:
            doc_freq.update(set(d))
        # "+1" inside the log keeps every weight positive, even for very common words
        self.idf = {t: math.log(1 + (self.n - c + 0.5) / (c + 0.5)) for t, c in doc_freq.items()}

    def score(self, query_tokens):
        scores = [0.0] * self.n
        if not self.n or not self.avg_len:
            return scores
        for term in set(query_tokens):
            idf = self.idf.get(term)
            if idf is None:
                continue
            for i, counts in enumerate(self.term_counts):
                tf = counts.get(term, 0)
                if tf:
                    length_norm = 1 - self.b + self.b * len(self.docs[i]) / self.avg_len
                    scores[i] += idf * tf * (self.k1 + 1) / (tf + self.k1 * length_norm)
        return scores


def keyword_ranking(query, texts, top_n):
    """
    Rank texts by BM25 against the question.
    Returns [(index_in_texts, score)], best first, only texts with a score above 0.
    """
    query_tokens = tokenize(query)
    if not query_tokens or not texts:
        return []
    scores = BM25([tokenize(t) for t in texts]).score(query_tokens)
    ranked = sorted(((i, s) for i, s in enumerate(scores) if s > 0), key=lambda p: (-p[1], p[0]))
    return ranked[:top_n]


def reciprocal_rank_fusion(rankings, k=60):
    """
    Merge ranked lists of IDs (best first). Returns {id: fused_score}; higher = better.
    An item in several lists gets the sum of 1/(k + position) of each list.
    """
    fused = {}
    for ranking in rankings:
        for position, item in enumerate(ranking, start=1):
            fused[item] = fused.get(item, 0.0) + 1.0 / (k + position)
    return fused
