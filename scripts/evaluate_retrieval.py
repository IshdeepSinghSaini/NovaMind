"""
evaluate_retrieval.py - Measure how good the search is and help choose the relevance threshold.

Run from the project root folder (uses the REAL database and vector store, read-only):
    venv\\Scripts\\python.exe scripts\\evaluate_retrieval.py
    venv\\Scripts\\python.exe scripts\\evaluate_retrieval.py --compare          (hybrid / rerank options)
    venv\\Scripts\\python.exe scripts\\evaluate_retrieval.py --details --threshold 0.42

The questions live in evaluation/retrieval_questions.csv. Three kinds:
  answerable   a document the role may read contains the answer   -> should be FOUND
  restricted   the answer exists, but only in a document this role may NOT read
               -> the restricted document must NEVER appear (leaks must be 0)
  out_of_scope no document has the answer                         -> should be REJECTED
Each row names the role that asks and the document codes involved.
"""

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

import models  # noqa: E402,F401
from config import Config  # noqa: E402
from database import SessionLocal  # noqa: E402
from models import User  # noqa: E402
from services.retrieval_service import retrieve  # noqa: E402

QUESTIONS = ROOT / "evaluation" / "retrieval_questions.csv"
TOP_K = 5


def load_questions(path=QUESTIONS):
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    for r in rows:
        r["expected"] = set(filter(None, r["expected_docs"].split("|")))
    return rows


def run_all(db, users, rows, hybrid, rerank):
    """Search every question with NO threshold, so we can study the scores."""
    results = []
    for r in rows:
        res = retrieve(db, users[r["role"]], r["question"], top_k=10, min_score=0.0,
                       rerank_min_score=-1e9, hybrid=hybrid, rerank=rerank)
        results.append({"row": r, "chunks": res.chunks})
    return results


def first_rank(chunks, expected):
    for i, c in enumerate(chunks, start=1):
        if c.doc_code in expected:
            return i
    return None


def ranking_metrics(results):
    answerable = [x for x in results if x["row"]["type"] == "answerable"]
    ranks = [first_rank(x["chunks"], x["row"]["expected"]) for x in answerable]
    n = len(ranks)
    return {
        "n": n,
        "hit@1": sum(1 for r in ranks if r and r <= 1) / n,
        "hit@3": sum(1 for r in ranks if r and r <= 3) / n,
        "hit@5": sum(1 for r in ranks if r and r <= 5) / n,
        "mrr": sum(1 / r for r in ranks if r) / n,
    }


def kept_at(chunks, threshold):
    return [c for c in chunks if c.score >= threshold][:TOP_K]


def at_threshold(results, t):
    ans = [x for x in results if x["row"]["type"] == "answerable"]
    res = [x for x in results if x["row"]["type"] == "restricted"]
    oos = [x for x in results if x["row"]["type"] == "out_of_scope"]
    ok = sum(1 for x in ans if any(c.doc_code in x["row"]["expected"] for c in kept_at(x["chunks"], t)))
    return {
        "answerable_ok": ok / len(ans),
        "oos_rejected": sum(1 for x in oos if not kept_at(x["chunks"], t)) / len(oos),
        "restricted_rejected": sum(1 for x in res if not kept_at(x["chunks"], t)) / len(res),
    }


def leaks(results):
    """Restricted documents that appeared for a role that must not read them (must be 0)."""
    return [x["row"]["id"] for x in results
            if x["row"]["type"] == "restricted"
            and any(c.doc_code in x["row"]["expected"] for c in x["chunks"])]


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def best_expected_score(x):
    scores = [c.score for c in x["chunks"] if c.doc_code in x["row"]["expected"]]
    return max(scores) if scores else None


def top_score(x):
    return max((c.score for c in x["chunks"]), default=0.0)


def print_distribution(results):
    ans = [best_expected_score(x) for x in results if x["row"]["type"] == "answerable"]
    missing = sum(1 for s in ans if s is None)
    ans = [s for s in ans if s is not None]
    oos = [top_score(x) for x in results if x["row"]["type"] == "out_of_scope"]
    res = [top_score(x) for x in results if x["row"]["type"] == "restricted"]
    print("\n== Score distribution (meaning similarity, 0..1) ==")
    print(f"answerable   best correct chunk : min {min(ans):.3f} | 10% {pct(ans, .1):.3f} | "
          f"median {pct(ans, .5):.3f} | max {max(ans):.3f}   (correct doc missing entirely: {missing})")
    print(f"out of scope top chunk          : min {min(oos):.3f} | median {pct(oos, .5):.3f} | "
          f"90% {pct(oos, .9):.3f} | max {max(oos):.3f}")
    print(f"restricted   top chunk (allowed docs only): median {pct(res, .5):.3f} | max {max(res):.3f}")


def print_rerank_analysis(results):
    """When the reranker ran: can ITS score tell relevant chunks from irrelevant ones?"""
    def best(x, only_expected):
        scores = [c.rerank_score for c in x["chunks"]
                  if c.rerank_score is not None and (not only_expected or c.doc_code in x["row"]["expected"])]
        return max(scores) if scores else None

    ans = [best(x, True) for x in results if x["row"]["type"] == "answerable"]
    ans = [s for s in ans if s is not None]
    oos = [best(x, False) for x in results if x["row"]["type"] == "out_of_scope"]
    oos = [s for s in oos if s is not None]
    if not ans or not oos:
        return
    print("\n== Reranker score distribution (raw scores, higher = more relevant) ==")
    print(f"answerable   best correct chunk : min {min(ans):.2f} | 10% {pct(ans, .1):.2f} | "
          f"median {pct(ans, .5):.2f} | max {max(ans):.2f}")
    print(f"out of scope top chunk          : min {min(oos):.2f} | median {pct(oos, .5):.2f} | "
          f"90% {pct(oos, .9):.2f} | max {max(oos):.2f}")
    print("rerank threshold | answerable found | out-of-scope rejected")
    for t in [x / 2 for x in range(-20, 7)]:
        ok = [x for x in results if x["row"]["type"] == "answerable"
              and any(c.rerank_score is not None and c.rerank_score >= t and c.doc_code in x["row"]["expected"]
                      for c in x["chunks"])]
        rej = [x for x in results if x["row"]["type"] == "out_of_scope"
               and not any(c.rerank_score is not None and c.rerank_score >= t for c in x["chunks"])]
        n_ans = sum(1 for x in results if x["row"]["type"] == "answerable")
        n_oos = sum(1 for x in results if x["row"]["type"] == "out_of_scope")
        print(f"     {t:5.1f}       |      {len(ok) / n_ans:6.1%}      |        {len(rej) / n_oos:6.1%}")


def print_sweep(results, current):
    print("\n== Threshold sweep ==")
    print("threshold | answerable found | out-of-scope rejected | restricted rejected | balanced")
    best = (-1, None)
    for i in range(20, 62, 2):
        t = i / 100
        m = at_threshold(results, t)
        balanced = (m["answerable_ok"] + m["oos_rejected"]) / 2
        mark = "  <- current" if abs(t - current) < 1e-9 else ""
        print(f"  {t:.2f}    |      {m['answerable_ok']:6.1%}      |        {m['oos_rejected']:6.1%}         "
              f"|       {m['restricted_rejected']:6.1%}        | {balanced:6.1%}{mark}")
        if balanced > best[0]:
            best = (balanced, t)
    print(f"Best balance between 'found' and 'rejected': threshold {best[1]:.2f} ({best[0]:.1%})")


def print_details(results, t):
    print(f"\n== Problems at threshold {t:.2f} ==")
    for x in results:
        r, kept = x["row"], kept_at(x["chunks"], t)
        top = x["chunks"][0] if x["chunks"] else None
        where = f"{top.doc_code} {top.score:.3f}" if top else "-"
        if r["type"] == "answerable" and not any(c.doc_code in r["expected"] for c in kept):
            best = best_expected_score(x)
            print(f"MISSED   {r['id']} [{r['role']}] {r['question']}  expected {sorted(r['expected'])}, "
                  f"best correct score {best if best is None else round(best, 3)}, top hit {where}")
        elif r["type"] == "out_of_scope" and kept:
            print(f"ACCEPTED {r['id']} [{r['role']}] {r['question']}  -> {kept[0].doc_code} {kept[0].score:.3f}")
        elif r["type"] == "restricted" and kept:
            print(f"(allowed docs only) {r['id']} [{r['role']}] {r['question']}  -> {kept[0].doc_code} {kept[0].score:.3f}")


def run_final(db, users, rows):
    """Run every question with the REAL default settings (no overrides) and report the outcome."""
    outcome = {"answerable": [0, 0, 0], "restricted": [0, 0], "out_of_scope": [0, 0]}  # see below
    times, problems, gates = [], [], set()
    for r in rows:
        res = retrieve(db, users[r["role"]], r["question"])
        times.append(res.stats["timings_ms"]["total"])
        gates.add(res.stats["relevance_gate"])
        docs = [c.doc_code for c in res.chunks]
        kind = r["type"]
        if kind == "answerable":
            found = bool(set(docs) & r["expected"])
            outcome[kind][0] += 1
            outcome[kind][1] += found
            outcome[kind][2] += bool(docs) and docs[0] in r["expected"]
            if not found:
                problems.append(f"MISSED   {r['id']} [{r['role']}] {r['question']}  got {docs}")
        elif kind == "out_of_scope":
            outcome[kind][0] += 1
            outcome[kind][1] += not docs
            if docs:
                problems.append(f"ACCEPTED {r['id']} [{r['role']}] {r['question']}  -> {docs[:2]}")
        else:  # restricted: the forbidden document must never appear
            outcome[kind][0] += 1
            if set(docs) & r["expected"]:
                outcome[kind][1] += 1
                problems.append(f"LEAK     {r['id']} [{r['role']}] {r['question']}  -> {docs}")
    a, o, s = outcome["answerable"], outcome["out_of_scope"], outcome["restricted"]
    times.sort()
    print(f"\n== FINAL RESULT with the default settings (relevance gate: {', '.join(sorted(gates))}) ==")
    print(f"answerable questions found      : {a[1]}/{a[0]}  ({a[1] / a[0]:.1%})   correct document ranked #1: {a[2]}/{a[0]}")
    print(f"out-of-scope questions rejected : {o[1]}/{o[0]}  ({o[1] / o[0]:.1%})")
    print(f"restricted documents leaked     : {s[1]}/{s[0]}")
    print(f"speed per question              : median {pct(times, .5):.0f} ms | 95% {pct(times, .95):.0f} ms | max {times[-1]:.0f} ms")
    for p in problems:
        print(p)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--final", action="store_true", help="test the real default settings end to end")
    parser.add_argument("--compare", action="store_true", help="compare hybrid / rerank options")
    parser.add_argument("--details", action="store_true", help="list the questions that go wrong")
    parser.add_argument("--threshold", type=float, default=Config.RETRIEVAL_MIN_SCORE)
    parser.add_argument("--no-hybrid", action="store_true")
    parser.add_argument("--rerank", action="store_true")
    args = parser.parse_args()

    rows = load_questions()
    counts = {t: sum(1 for r in rows if r["type"] == t) for t in ("answerable", "restricted", "out_of_scope")}
    print(f"Questions: {counts}")

    with SessionLocal() as db:
        users = {role: db.scalar(select(User).where(User.email == f"{role}@technova.test"))
                 for role in {r["role"] for r in rows}}

        if args.final:
            run_final(db, users, rows)
            return

        if args.compare:
            print("\n== Ranking quality of the answerable questions (no threshold) ==")
            print("option                    | hit@1 | hit@3 | hit@5 |  MRR")
            for label, hybrid, rerank in [("meaning only", False, False), ("meaning + keywords", True, False),
                                          ("meaning + rerank", False, True), ("meaning + keywords + rerank", True, True)]:
                m = ranking_metrics(run_all(db, users, rows, hybrid, rerank))
                print(f"{label:<26}| {m['hit@1']:5.1%} | {m['hit@3']:5.1%} | {m['hit@5']:5.1%} | {m['mrr']:.3f}")
            return

        hybrid = Config.RETRIEVAL_HYBRID and not args.no_hybrid
        rerank = Config.RETRIEVAL_RERANK or args.rerank
        results = run_all(db, users, rows, hybrid, rerank)

    print(f"Options: hybrid={hybrid}, rerank={rerank}")
    m = ranking_metrics(results)
    print(f"\n== Ranking quality (answerable, no threshold) ==\nhit@1 {m['hit@1']:.1%} | hit@3 {m['hit@3']:.1%} | "
          f"hit@5 {m['hit@5']:.1%} | MRR {m['mrr']:.3f}")
    print_distribution(results)
    print_sweep(results, args.threshold)
    print_rerank_analysis(results)
    bad = leaks(results)
    print(f"\nPERMISSION LEAKS (restricted document shown to a role that may not read it): {len(bad)} {bad or ''}")
    if args.details:
        print_details(results, args.threshold)


if __name__ == "__main__":
    main()
