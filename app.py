"""Stage 8: Streamlit UI.

Reads artifacts/ and nothing else -- no database, no GitHub API, no secrets, so
nothing external can break the demo. One Python process renders server-side over
a websocket; there is no API layer and no client build.
"""
from __future__ import annotations

import html
import json
import re
import sqlite3
from pathlib import Path

import numpy as np
import streamlit as st

# Artifacts live in public HF datasets rather than the git repo: they are too big
# for GitHub, and Streamlit Community Cloud deploys from GitHub. They are
# downloaded once and cached on the container's disk. Scores, dates and the model
# come from each repo's manifest.
ART = Path(__file__).parent / "artifacts"
REPOS = {
    "microsoft/vscode": {
        "artifacts": "Musab6969/vscode-issue-rag-artifacts",
        "local": ART,
        "clean_help": "Measured +2.2 points of recall@10: VS Code's bug template is "
                      "~47% of the text the model reads.",
        "label_note": "from the labels of similar issues — 79% contain a correct one",
        "example": "Terminal freezes when running a long command\n\n"
                   "Steps to reproduce:\n1. Open a terminal\n2. Run a build…",
    },
    "flutter/flutter": {
        "artifacts": "Musab6969/flutter-issue-rag-artifacts",
        "local": ART / "flutter_flutter",
        "clean_help": "Matches how the indexed issues were cleaned. It made no "
                      "measurable difference on Flutter.",
        "label_note": "from the labels of similar issues — accuracy not measured for Flutter",
        "example": "ListView jumps to the top when the keyboard opens\n\n"
                   "Steps to reproduce:\n1. Focus a TextField inside a ListView…",
    },
}
FALLBACK_MODEL = "BAAI/bge-small-en-v1.5"
MAX_CHARS = 2000

st.set_page_config(page_title="Duplicate issue finder", page_icon="🔎", layout="wide")


@st.cache_resource(show_spinner="Fetching index (first run only)…")
def artifact_dir(repo: str) -> Path:
    """Local artifacts if present (dev), otherwise the HF dataset (deployed)."""
    local = REPOS[repo]["local"]
    if (local / "embeddings.npy").exists():
        return local
    from huggingface_hub import snapshot_download
    # One snapshot, so a publish halfway through cannot mix old and new files.
    return Path(snapshot_download(
        REPOS[repo]["artifacts"], repo_type="dataset",
        allow_patterns=["embeddings.npy", "issue_ids.npy", "issues.sqlite", "manifest.json"]))


@st.cache_resource(show_spinner="Loading index…")
def load_index(repo: str):
    art = artifact_dir(repo)
    mat = np.load(art / "embeddings.npy", mmap_mode="r")
    ids = np.load(art / "issue_ids.npy")
    manifest = json.loads((art / "manifest.json").read_text())
    return mat, ids, manifest


@st.cache_resource(show_spinner="Loading model…")
def load_model(model_id: str, revision: str | None):
    from sentence_transformers import SentenceTransformer
    try:
        return SentenceTransformer(model_id, revision=revision)
    except Exception:
        # The app still works without the fine-tune, just less well. Better a
        # degraded demo than a stack trace.
        return SentenceTransformer(FALLBACK_MODEL)


@st.cache_resource
def meta_db(repo: str):
    return sqlite3.connect(artifact_dir(repo) / "issues.sqlite", check_same_thread=False)


def strip_boilerplate(body: str) -> str:
    """Mirror of db.strip_boilerplate. The serving path must not import src/."""
    body = re.sub(r"<details>.*?</details>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<!--.*?-->", " ", body, flags=re.S)
    body = re.sub(r"^\s*Type:\s*<b>.*?</b>\s*$", "", body, flags=re.I | re.M)
    body = re.sub(
        r"^\s*(?:VS Code version|Extension version|OS version|Modes|Remote OS version"
        r"|Local OS version|Extension Host Version|Steps to Reproduce)\s*:.*$",
        "", body, flags=re.I | re.M)
    return re.sub(r"\n{3,}", "\n\n", body).strip()


PROCESS_LABELS = {
    "info-needed", "triage-needed", "verified", "verification-needed",
    "verification-found", "verification-steps-needed", "insiders-released",
    "unreleased", "new release", "candidate", "confirmed", "spam",
    "author-verification-requested", "z-author-verified", "ai-translated",
}
# Flutter has far more workflow labels than content ones, so list what to keep.
FLUTTER_CONTENT = re.compile(
    r"(a|c|d|e|f|p|t|perf|browser|dependency): |platform-|(framework|engine|tool|package)$")


def is_content_label(repo: str, label: str) -> bool:
    """Workflow labels describe what triage did, not what the issue is."""
    if repo == "flutter/flutter":
        return bool(FLUTTER_CONTENT.match(label))
    return not label.startswith("*") and label not in PROCESS_LABELS


def nearest(repo: str, query: str, k: int) -> list[tuple[int, float]]:
    """The k most similar issues, as (number, similarity)."""
    mat, ids, manifest = load_index(repo)
    model = load_model(manifest["hub_model"], manifest.get("hub_revision"))
    vec = model.encode(query[:MAX_CHARS], normalize_embeddings=True,
                       convert_to_numpy=True).astype(np.float32)
    sims = np.asarray(mat) @ vec
    kth = np.partition(sims, len(sims) - k)[len(sims) - k]
    near = np.flatnonzero(sims >= kth - 1e-5)
    # Same rule as VectorRetriever: identical issues tie, the oldest goes first.
    exact = np.round(np.asarray(mat[near], dtype=np.float64) @ vec.astype(np.float64), 6)
    order = np.argsort(-exact, kind="stable")[:k]
    return [(int(ids[near[i]]), float(exact[i])) for i in order]


def suggest_labels(repo: str, query: str, n: int = 4, k: int = 25):
    """Predict labels by letting the k nearest issues vote, weighted by similarity."""
    cur = meta_db(repo).cursor()
    votes: dict[str, float] = {}
    for number, sim in nearest(repo, query, k):
        row = cur.execute("SELECT labels FROM issues WHERE number=?", (number,)).fetchone()
        for lab in (row[0] or "").split(",") if row else []:
            if lab and is_content_label(repo, lab):
                votes[lab] = votes.get(lab, 0.0) + max(0.0, sim)
    total = sum(votes.values()) or 1.0
    return [(l, v / total) for l, v in sorted(votes.items(), key=lambda x: -x[1])[:n]]


def search(repo: str, query: str, k: int = 10):
    cur = meta_db(repo).cursor()
    rows = []
    for number, sim in nearest(repo, query, k):
        r = cur.execute(
            "SELECT number,title,snippet,state,state_reason,url,created_at,labels "
            "FROM issues WHERE number=?", (number,)).fetchone()
        if r:
            rows.append((sim, r))
    return rows


st.title("🔎 Duplicate issue finder")
# ?repo=flutter/flutter opens the app on that repo, so it can be linked to.
names = list(REPOS)
asked = st.query_params.get("repo")
repo = st.selectbox("Repository", names, index=names.index(asked) if asked in names else 0)
cfg = REPOS[repo]
_, _, manifest = load_index(repo)

st.caption(
    f"Semantic search over **{manifest['issues']:,}** `{repo}` issues "
    f"created since {manifest['corpus_start']} · snapshot {manifest['snapshot_date']}"
)

with st.sidebar:
    st.subheader("How well does it work?")
    st.metric("recall@10", f"{manifest['recall_at_10']:.3f}")
    st.metric("MRR", f"{manifest['mrr']:.3f}")
    st.caption(
        f"Measured on {manifest['test_pairs']} maintainer-marked duplicate pairs "
        "the model never saw, with a time filter so only issues predating each "
        "query are searchable."
    )
    st.divider()
    st.caption(
        f"**Model** · `{manifest['base_model']}` fine-tuned on "
        f"{manifest.get('trained_pairs', 2000):,} duplicate pairs with MultipleNegativesRankingLoss."
    )
    st.caption(
        f"**Why {manifest['recall_at_10']:.2f} and not 0.9** · ground truth is maintainer-marked, so real "
        "duplicates nobody linked count as misses. The number is a floor."
    )
    k = st.slider("Results", 5, 25, 10)

st.markdown("Paste an issue — title on the first line, body below.")
query = st.text_area(
    "New issue", height=180, label_visibility="collapsed",
    placeholder=cfg["example"],
)

col1, col2 = st.columns([1, 4])
go = col1.button("Find duplicates", type="primary")
clean = col2.checkbox("Strip template boilerplate", value=True,
                      help=cfg["clean_help"])

if go and query.strip():
    text = query if not clean else (
        query.split("\n", 1)[0] + "\n\n" +
        strip_boilerplate(query.split("\n", 1)[1] if "\n" in query else "")
    )
    with st.spinner("Searching…"):
        results = search(repo, text, k)
        labels = suggest_labels(repo, text)
    if labels:
        st.markdown("**Suggested labels** "
                    "<span style='opacity:.6;font-size:.85em'>"
                    f"({cfg['label_note']})"
                    "</span>", unsafe_allow_html=True)
        st.markdown(" ".join(f"`{l}` <span style='opacity:.5'>{c:.0%}</span>"
                             for l, c in labels), unsafe_allow_html=True)
        st.divider()
    if not results:
        st.info("No matches.")
    for score, (n, title, snippet, state, reason, url, created, labels) in results:
        with st.container(border=True):
            a, b = st.columns([6, 1])
            a.markdown(f"**[#{n} — {title}]({url})**")
            b.markdown(f"`{score:.3f}`")
            bits = [created[:10], state]
            if reason:
                bits.append(reason)
            st.caption(" · ".join(bits) + (f" · {labels}" if labels else ""))
            if snippet:
                # One plain line, or a template's "### Steps" renders as a huge heading.
                snippet = " ".join(re.sub(r"^#+ ", "", snippet, flags=re.M).split())
                st.markdown(
                    f"<div style='opacity:.75;font-size:.9em'>{html.escape(snippet[:320])}…</div>",
                    unsafe_allow_html=True)
elif go:
    st.warning("Paste an issue first.")
