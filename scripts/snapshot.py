"""Move a repo's database between Hugging Face and a throwaway CI MariaDB.

    python scripts/snapshot.py load   # download, if a snapshot exists
    python scripts/snapshot.py save   # upload

Only moves files. The workflow runs mariadb-dump and the restore. Embeddings are
not in here: they are derived data.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from huggingface_hub import HfApi, hf_hub_download

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import repos  # noqa: E402

# Private: it holds full comment text and usernames.
SNAPSHOT_REPO = os.getenv("SNAPSHOT_REPO", "Musab6969/issue-rag-snapshots")
DUMP = repos.ROOT / "db.sql.gz"


def files(repo: repos.Repo) -> dict[str, Path]:
    folder = f"{repo.owner}_{repo.name}"
    return {f"{folder}/db.sql.gz": DUMP, f"{folder}/testset.json": repo.testset_path,
            f"{folder}/extra_pairs.json": repo.extra_path}


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    api = HfApi(token=os.environ["HF_TOKEN"])
    api.create_repo(SNAPSHOT_REPO, repo_type="dataset", private=True, exist_ok=True)
    # exist_ok would silently accept a repo that is already public.
    if not api.dataset_info(SNAPSHOT_REPO).private:
        sys.exit(f"{SNAPSHOT_REPO} is public, refusing to use it")

    for remote, local in files(repos.current()).items():
        if mode == "load":
            # An auth or network error raises here, so it cannot be mistaken for
            # "no snapshot yet" and later overwrite a good one.
            if api.file_exists(SNAPSHOT_REPO, remote, repo_type="dataset"):
                # copyfile, not copy: cached files are read-only, and copying that
                # mode would stop the later dump from overwriting this one.
                shutil.copyfile(hf_hub_download(SNAPSHOT_REPO, remote, repo_type="dataset",
                                                token=api.token), local)
                print(f"loaded {remote}")
            else:
                print(f"no {remote} yet")
        elif mode == "save":
            if local.exists():
                api.upload_file(path_or_fileobj=local, path_in_repo=remote,
                                repo_id=SNAPSHOT_REPO, repo_type="dataset")
                print(f"saved {remote} ({local.stat().st_size / 1048576:.1f} MB)")
        else:
            sys.exit("usage: snapshot.py load|save")


if __name__ == "__main__":
    main()
