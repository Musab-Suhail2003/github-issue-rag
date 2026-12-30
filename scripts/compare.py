"""Compare every encoded model on the current repo's test split.

    ISSUE_REPO=flutter/flutter python scripts/compare.py [model_key ...]

Scores each model, says whether a difference is more than luck, and lists queries
that changed, for NOTES.md.
"""
from __future__ import annotations

import sys
from itertools import combinations
from math import comb
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import db  # noqa: E402
from src.eval import _query_rows, evaluate, format_result  # noqa: E402
from src.retrieve import PrecomputedEncoder, VectorRetriever  # noqa: E402
from src.testset import load  # noqa: E402

DEPTH = 100
K = 10


def mcnemar(gained: int, lost: int) -> float:
    """Exact two-sided McNemar: only queries where the two models disagree count."""
    n = gained + lost
    tail = sum(comb(n, i) for i in range(min(gained, lost) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def ranks(conn, key: str, pairs, rows) -> dict[int, int | None]:
    """{duplicate: rank of its canonical, or None if below DEPTH}"""
    retriever = VectorRetriever(conn, PrecomputedEncoder.for_issues(
        conn, [d for d, _ in pairs], key), key)
    print(format_result(key, evaluate(retriever, pairs)))
    out = {}
    for dup, canonical in pairs:
        text, created = rows[dup]
        found = [n for n in retriever(text, created, DEPTH + 1) if n != dup][:DEPTH]
        out[dup] = found.index(canonical) + 1 if canonical in found else None
    return out


def main() -> None:
    pairs = load("test")
    conn = db.connect()
    rows = _query_rows(conn, [d for d, _ in pairs])
    pairs = [p for p in pairs if p[0] in rows]
    with db.cursor(conn) as cur:
        cur.execute("SELECT DISTINCT model_name FROM embeddings ORDER BY model_name")
        keys = sys.argv[1:] or [r[0] for r in cur.fetchall()]
        numbers = sorted({n for p in pairs for n in p})
        cur.execute(f"SELECT number, title FROM issues WHERE number IN "
                    f"({','.join(['%s'] * len(numbers))})", numbers)
        title = dict(cur.fetchall())
    result = {k: ranks(conn, k, pairs, rows) for k in keys}

    for key, r in result.items():
        hits = sum(1 for v in r.values() if v and v <= K)
        deep = sum(1 for v in r.values() if v)
        print(f"{key:<26} recall@{K} {hits / len(pairs):.4f}   "
              f"recall@{DEPTH} {deep / len(pairs):.4f}   (n={len(pairs)})")

    canonical = dict(pairs)
    for a, b in combinations(keys, 2):
        hit = {k: {d for d, v in result[k].items() if v and v <= K} for k in (a, b)}
        gained, lost = sorted(hit[b] - hit[a]), sorted(hit[a] - hit[b])
        print(f"\n{a} -> {b}: gained {len(gained)}, lost {len(lost)}, "
              f"p={mcnemar(len(gained), len(lost)):.4f}")
        for name, dups in (("gained", gained[:3]), ("lost", lost[:3])):
            for d in dups:
                c = canonical[d]
                print(f"  {name}: #{d} {title[d][:70]!r} -> #{c} {title[c][:70]!r} "
                      f"rank {result[a][d] or f'>{DEPTH}'} -> {result[b][d] or f'>{DEPTH}'}")


if __name__ == "__main__":
    main()
