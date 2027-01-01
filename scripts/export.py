"""Stage 8: MariaDB -> serving artifacts.

The app reads these four files and nothing else. No database, no GitHub API,
no secrets -- so nothing external can break the demo.

    python scripts/export.py [--out DIR]
    python scripts/export.py --publish MODEL_DIR   # also upload both to the Hub
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import db, repos  # noqa: E402
from src.eval import evaluate, format_result  # noqa: E402
from src.retrieve import PrecomputedEncoder, VectorRetriever  # noqa: E402
from src.testset import load  # noqa: E402

BASE_MODEL = "BAAI/bge-small-en-v1.5"
SNIPPET_CHARS = 600                  # enough to render a result card


def publish(repo: repos.Repo, out: Path, model_dir: Path, manifest: dict) -> None:
    """Upload the model, then the artifacts that name that exact model version."""
    from huggingface_hub import HfApi  # noqa: PLC0415
    api = HfApi(token=os.environ["HF_TOKEN"])

    # The card the trainer writes quotes whole issues as examples. Ours does not.
    (model_dir / "README.md").write_text(f"""---
license: mit
base_model: {BASE_MODEL}
library_name: sentence-transformers
pipeline_tag: sentence-similarity
---
`{BASE_MODEL}` fine-tuned to find duplicate issues in `{repo.slug}`, on
{repo.trained_pairs:,} maintainer-marked duplicate pairs with hard negatives.

recall@10 {manifest['recall_at_10']:.4f}, MRR {manifest['mrr']:.4f} on {manifest['test_pairs']}
later duplicates it never saw. Embed both issues the same way, with no prefix.
It is tuned to this repository and may do worse than the original on others.
""")
    api.create_repo(repo.hub_model, exist_ok=True)
    commit = api.upload_folder(repo_id=repo.hub_model, folder_path=model_dir,
                               ignore_patterns=["checkpoint*", "*.bin", "runs/*"])
    # Vectors only make sense with the model that produced them, so pin it.
    manifest["hub_revision"] = commit.oid
    write_manifest(out, manifest)

    (out / "README.md").write_text(f"""# {repo.slug} issue search index

Vectors, titles and short body excerpts of public `{repo.slug}` issues created
since {manifest['corpus_start']}, snapshot {manifest['snapshot_date']}. Read by a duplicate-issue
search demo. Issue text belongs to its authors; each row links to the original.
""")
    api.create_repo(repo.artifact_repo, repo_type="dataset", exist_ok=True)
    api.upload_folder(repo_id=repo.artifact_repo, repo_type="dataset", folder_path=out,
                      allow_patterns=["embeddings.npy", "issue_ids.npy", "issues.sqlite",
                                      "manifest.json", "README.md"])
    print(f"published {repo.hub_model}@{commit.oid[:8]} and {repo.artifact_repo}")


def write_manifest(out: Path, manifest: dict) -> None:
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))


def main() -> None:
    repo = repos.current()
    ap = argparse.ArgumentParser(description="Write the app's files")
    ap.add_argument("--out", type=Path, default=repo.artifacts_dir)
    ap.add_argument("--publish", type=Path, metavar="MODEL_DIR")
    args = ap.parse_args()
    OUT = args.out
    OUT.mkdir(parents=True, exist_ok=True)
    conn = db.connect()

    # --- vectors, ordered by created_at so the time filter is a slice ---
    numbers, dates, blobs = [], [], []
    with db.cursor(conn) as cur:
        cur.execute(
            "SELECT e.issue_number, i.created_at, e.vec "
            "FROM embeddings e JOIN issues i ON i.number = e.issue_number "
            "WHERE e.model_name = %s ORDER BY i.created_at, e.issue_number",
            (repo.model_key,),
        )
        while True:
            rows = cur.fetchmany(5000)
            if not rows:
                break
            for n, c, v in rows:
                numbers.append(n); dates.append(c); blobs.append(v)

    with db.cursor(conn) as cur:
        cur.execute("SELECT COUNT(*) FROM issues")
        total = cur.fetchone()[0]
    # An issue without a vector could never be found, with no error to show for it.
    if len(numbers) != total:
        sys.exit(f"{len(numbers)} vectors of {repo.model_key} for {total} issues")

    matrix = np.frombuffer(b"".join(blobs), dtype="<f4").reshape(len(numbers), -1)
    np.save(OUT / "embeddings.npy", matrix)
    np.save(OUT / "issue_ids.npy", np.array(numbers, dtype=np.int64))
    print(f"embeddings.npy  {matrix.shape}  {matrix.nbytes/1048576:.0f} MB")

    # --- metadata for rendering results ---
    sq = OUT / "issues.sqlite"
    sq.unlink(missing_ok=True)
    out = sqlite3.connect(sq)
    out.execute("""CREATE TABLE issues (
        number INTEGER PRIMARY KEY, title TEXT, snippet TEXT, state TEXT,
        state_reason TEXT, url TEXT, created_at TEXT, labels TEXT)""")
    with db.cursor(conn) as cur:
        cur.execute("""SELECT i.number, i.title, i.body, i.state, i.state_reason,
                              i.url, i.created_at,
                              GROUP_CONCAT(l.label ORDER BY l.label SEPARATOR ',')
                       FROM issues i
                       LEFT JOIN issue_labels l ON l.issue_number = i.number
                       GROUP BY i.number""")
        batch = []
        while True:
            rows = cur.fetchmany(5000)
            if not rows:
                break
            for n, t, b, st, sr, url, c, labels in rows:
                text = db.issue_text(t, b, SNIPPET_CHARS, clean=True)
                snippet = text[len(t or ""):].strip()[:SNIPPET_CHARS]
                batch.append((n, t, snippet, st, sr, url, str(c), labels or ""))
            out.executemany("INSERT INTO issues VALUES (?,?,?,?,?,?,?,?)", batch)
            batch = []
    out.commit()
    out.execute("CREATE INDEX idx_created ON issues(created_at)")
    out.commit(); out.close()
    print(f"issues.sqlite   {sq.stat().st_size/1048576:.0f} MB")

    # --- manifest: the UI shows this so the snapshot reads as deliberate ---
    # Scored here, not typed in, so the app cannot show a stale number.
    pairs = load("test")
    score = evaluate(VectorRetriever(conn, PrecomputedEncoder.for_issues(
        conn, [d for d, _ in pairs], repo.model_key), repo.model_key), pairs)
    print(format_result(repo.model_key, score))
    manifest = {
        "repo": repo.slug,
        "model": repo.model_key,
        "base_model": BASE_MODEL,
        "hub_model": repo.hub_model,
        "trained_pairs": repo.trained_pairs,
        "issues": len(numbers),
        "corpus_start": repo.corpus_start.strftime("%Y-%m-%d"),
        "snapshot_date": max(dates).strftime("%Y-%m-%d"),
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "recall_at_10": round(score["recall@10"], 4),
        "mrr": round(score["mrr"], 4),
        "test_pairs": score["n"],
    }
    write_manifest(OUT, manifest)
    print(json.dumps(manifest, indent=1))
    if args.publish:
        publish(repo, OUT, args.publish, manifest)
    conn.close()


if __name__ == "__main__":
    main()
