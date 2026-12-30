"""Duplicate pairs whose original is outside the corpus, for TRAINING only.

    python -m src.extra_pairs      # writes repos.current().extra_path, once

These originals must never enter the issues table. They would be the only old
issues there, all of them known answers, and recall would look better than it is.
"""
from __future__ import annotations

import json
import os

import requests
from dotenv import load_dotenv

from src import db, repos, testset
from src.fetch import clean, gql, respect_rate_limit, ts

CHUNK = 40


def outside_pairs(conn) -> list[tuple[int, int]]:
    """(duplicate, original) pairs the test set dropped, before the test period."""
    with db.cursor(conn) as cur:
        cur.execute("SELECT number, created_at FROM issues")
        created = dict(cur.fetchall())
    # Same rule as the train split: nothing filed after the first test query.
    first_test = min(created[d] for d, _ in testset.load("test"))
    comments = testset.comments_by_issue(conn)
    out = []
    for num in testset.duplicate_ids(conn):
        got = testset.extract(num, comments.get(num, []))
        if got and got[0] not in created and created[num] < first_test:
            out.append((num, got[0]))
    return sorted(out)


def fetch_originals(session, numbers: list[int]) -> dict[int, dict]:
    repo = repos.current()
    found = {}
    for i in range(0, len(numbers), CHUNK):
        fields = "\n".join(f"n{n}: issue(number: {n}) {{ number title body createdAt }}"
                           for n in numbers[i:i + CHUNK])
        data = gql(session, "query($owner: String!, $name: String!) { "
                   f"repository(owner: $owner, name: $name) {{ {fields} }} "
                   "rateLimit { remaining resetAt } }",
                   {"owner": repo.owner, "name": repo.name})
        # null means a pull request or a deleted issue: skip it.
        found.update({n["number"]: n for n in data["repository"].values() if n})
        respect_rate_limit(data["rateLimit"])
    return found


def load(path=None) -> list[dict]:
    return json.loads((path or repos.current().extra_path).read_text())


def main() -> None:
    path = repos.current().extra_path
    if path.exists():
        print(f"{path.name} exists ({len(load()):,} pairs), keeping it")
        return
    load_dotenv()
    session = requests.Session()
    session.headers.update({"Authorization": f"bearer {os.environ['GITHUB_TOKEN']}",
                            "User-Agent": "issue-rag-fetch"})
    conn = db.connect()
    pairs = outside_pairs(conn)
    found = fetch_originals(session, sorted({c for _, c in pairs}))
    # Anything created inside the window is missing for another reason, such as
    # being transferred, so only genuinely old issues are kept.
    start = repos.current().corpus_start
    rows = [{"duplicate": d, "canonical": c, "title": clean(found[c]["title"]),
             "body": clean(found[c]["body"])}
            for d, c in pairs if c in found and ts(found[c]["createdAt"]) < start]
    path.write_text(json.dumps(rows))
    print(f"{len(pairs):,} pairs point outside the corpus before the test period; "
          f"kept {len(rows):,} with {len({r['canonical'] for r in rows}):,} old originals")


if __name__ == "__main__":
    main()
