"""Per-repository settings.

    ISSUE_REPO=flutter/flutter python -m src.fetch

An environment variable, not a flag on each script, so eval.py and every other
module that calls db.connect() follows it without being changed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = "microsoft/vscode"


@dataclass(frozen=True)
class Repo:
    slug: str                      # "owner/name"
    dup_labels: tuple[str, ...]    # labels meaning "closed as duplicate"
    # None = DB_NAME from .env. Issue numbers are only unique within a repo, so
    # each repo gets its own database instead of a repo column in every key.
    db_name: str | None = None
    corpus_start: datetime = datetime(2024, 1, 1)
    corpus_est: int = 0            # progress ETA only
    # Accept "closing this as a duplicate" when the comment names one issue.
    # Off unless the matches have been read by hand for that repo.
    closing_single_ref: bool = False
    # What scripts/export.py publishes for the app.
    model_key: str = ""            # the winning model's name in the embeddings table
    hub_model: str = ""            # public model repo
    artifact_repo: str = ""        # public dataset the app reads
    trained_pairs: int = 0         # duplicate pairs the model was trained on

    @property
    def owner(self) -> str:
        return self.slug.split("/")[0]

    @property
    def name(self) -> str:
        return self.slug.split("/")[1]

    @property
    def testset_path(self) -> Path:
        if self.slug == DEFAULT:
            return ROOT / "testset.json"
        return ROOT / f"testset_{self.owner}_{self.name}.json"

    @property
    def artifacts_dir(self) -> Path:
        out = ROOT / "artifacts"
        return out if self.slug == DEFAULT else out / f"{self.owner}_{self.name}"

    @property
    def extra_path(self) -> Path:
        """Training-only pairs, see extra_pairs.py."""
        return ROOT / f"extra_pairs_{self.owner}_{self.name}.json"


REPOS = {r.slug: r for r in (
    Repo("microsoft/vscode", ("*duplicate",), corpus_est=84_877,
         model_key="bge-small-ft-hardneg",
         hub_model="Musab6969/bge-small-vscode-dup-hardneg",
         artifact_repo="Musab6969/vscode-issue-rag-artifacts", trained_pairs=2_000),
    Repo("flutter/flutter", ("r: duplicate",), db_name="issue_rag_flutter",
         corpus_est=27_838, closing_single_ref=True,
         model_key="ft-hardneg",
         hub_model="Musab6969/bge-small-flutter-dup-hardneg",
         artifact_repo="Musab6969/flutter-issue-rag-artifacts", trained_pairs=1_043),
)}


def current() -> Repo:
    slug = os.getenv("ISSUE_REPO", DEFAULT)
    if slug not in REPOS:
        raise SystemExit(f"ISSUE_REPO={slug!r} is not in src/repos.py "
                         f"(known: {', '.join(REPOS)})")
    return REPOS[slug]
