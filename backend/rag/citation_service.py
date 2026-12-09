"""
citation_service.py - Build the "sources" shown under an answer.

Citations are built by OUR code from the chunks we really sent to the AI. The AI only says
which source NUMBERS it used; we check those numbers and look up the details ourselves.
So a citation can never name a document the AI invented, or one it was never given.

Also here: a light "did the answer invent a number?" check (grounding).
"""

import re

from rag.retriever import tokenize
from services.chunking_service import split_sentences

MAX_EXCERPT_CHARS = 320

_LIST_NUMBER = re.compile(r"(?m)^\s*\d{1,2}[.)]\s+")        # "1. Submit ..." numbering of steps
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


# ----------------------------------------------------------------- excerpts --

def _units(content):
    """Lines and sentences of a chunk, in order."""
    units = []
    for line in content.splitlines():
        line = line.strip()
        if line:
            units.extend(split_sentences(line) or [line])
    return units


def make_excerpt(content, hint_text, max_chars=MAX_EXCERPT_CHARS):
    """
    The part of the chunk that matters most for this answer: the sentence sharing the most words
    with the question and answer, widened with its neighbours while it fits in max_chars.
    """
    flat = " ".join((content or "").split())
    if len(flat) <= max_chars:
        return flat

    units = _units(content)
    hint = set(tokenize(hint_text))
    scores = [len(hint & set(tokenize(u))) for u in units]
    best = max(range(len(units)), key=lambda i: (scores[i], -i))
    start = end = best
    length = len(units[best])
    while True:
        grew = False
        if end + 1 < len(units) and length + 1 + len(units[end + 1]) <= max_chars:
            end += 1
            length += 1 + len(units[end])
            grew = True
        if start > 0 and length + 1 + len(units[start - 1]) <= max_chars:
            start -= 1
            length += 1 + len(units[start])
            grew = True
        if not grew:
            break

    text = " ".join(units[start:end + 1])
    if len(text) > max_chars:                       # a single very long sentence: cut between words
        return text[:max_chars].rsplit(" ", 1)[0] + " ..."
    return ("... " if start > 0 else "") + text + (" ..." if end < len(units) - 1 else "")


# ---------------------------------------------------------------- citations --

def valid_source_numbers(reported, count):
    """Keep only whole numbers between 1 and count, without duplicates, in the given order."""
    numbers = []
    for n in reported if isinstance(reported, list) else []:
        if isinstance(n, bool) or not isinstance(n, int):
            continue
        if 1 <= n <= count and n not in numbers:
            numbers.append(n)
    return numbers


def build_citations(included, reported_numbers, hint_text):
    """
    included: the chunks that were really sent to the AI, in SOURCE order (1, 2, 3 ...).
    reported_numbers: what the AI said it used (untrusted).
    Returns (citations, inferred). 'inferred' is True when the AI named no valid source and we
    fell back to the best-ranked chunk.
    """
    numbers = valid_source_numbers(reported_numbers, len(included))
    inferred = not numbers
    if inferred and included:
        numbers = [1]

    citations = []
    for display, n in enumerate(numbers, start=1):
        c = included[n - 1]
        citations.append({
            "number": display,
            "chunk_id": c.chunk_id,
            "document_id": c.document_id,
            "doc_code": c.doc_code,
            "document_title": c.document_title,
            "department": c.department,
            "version": c.version,
            "file_type": c.file_type,
            "page_number": c.page_number,
            "section_reference": c.section_reference,
            "excerpt": make_excerpt(c.content, hint_text),
            "score": round(c.score, 4),
            "rerank_score": None if c.rerank_score is None else round(c.rerank_score, 3),
            # Opening the file is checked again by the document API (permissions!)
            "file_url": f"/api/documents/{c.document_id}/file" + (f"#page={c.page_number}" if c.page_number else ""),
        })
    return citations, inferred


# ---------------------------------------------------------------- grounding --

def _numbers_in(text):
    return {n.replace(",", "").rstrip(".") for n in _NUMBER.findall(text or "")}


def unverified_numbers(answer, included):
    """
    Numbers that appear in the answer but in NONE of the sources we sent. A number the AI
    invented is the most dangerous kind of mistake in policy answers, so we look for them.
    This is a warning signal (a small false-alarm rate is possible, e.g. words like 'two weeks'),
    not a reason to block the answer.
    """
    known = set()
    for chunk in included:
        known |= _numbers_in(chunk.content)
        known |= _numbers_in(chunk.document_title) | _numbers_in(chunk.section_reference or "")
    wanted = _numbers_in(_LIST_NUMBER.sub("", answer or ""))
    return sorted(wanted - known)
