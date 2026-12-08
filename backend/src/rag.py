import logging
import math
import os
import re
import sqlite3
from collections import Counter

from dotenv import load_dotenv

load_dotenv(".env.local", override=True)
load_dotenv(".env", override=True)

logger = logging.getLogger("rag")

ASSISTANT_NAME = "murfai"
SQLITE_PATH = os.path.join(os.path.dirname(__file__), "..", "agri_rag.db")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "should",
        "the",
        "to",
        "what",
        "which",
        "with",
    }
)

_pc_client: object | None = None
_local_index: dict | None = None


def _tokenize(text: str) -> list[str]:
    return [
        tok
        for tok in re.findall(r"[a-z0-9]+", text.lower())
        if len(tok) > 1 and tok not in _STOPWORDS
    ]


def _load_local_index() -> dict | None:
    """Load agricultural PDF chunks from local agri_rag.db into a BM25 index."""
    global _local_index
    if _local_index is not None:
        return _local_index
    if not os.path.exists(SQLITE_PATH):
        return None

    try:
        conn = sqlite3.connect(SQLITE_PATH)
        rows = conn.execute(
            "SELECT doc_name, page_num, content FROM chunks WHERE content IS NOT NULL"
        ).fetchall()
        conn.close()
    except Exception as e:
        logger.warning(f"Failed to load local agri_rag.db: {e}")
        return None

    if not rows:
        return None

    docs: list[tuple[str, int, str, Counter[str], int]] = []
    df: Counter[str] = Counter()
    total_len = 0

    for doc_name, page_num, content in rows:
        tokens = _tokenize(f"{doc_name} {content}")
        tf = Counter(tokens)
        doc_len = len(tokens)
        total_len += doc_len
        docs.append((doc_name, page_num, content.strip(), tf, doc_len))
        for term in tf:
            df[term] += 1

    n_docs = len(docs)
    avgdl = total_len / n_docs if n_docs else 1.0
    idf = {
        term: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
        for term, freq in df.items()
    }
    _local_index = {"docs": docs, "idf": idf, "avgdl": avgdl}
    logger.info(f"Loaded local RAG index with {n_docs} chunks from agri_rag.db")
    return _local_index


def _search_local_bm25(query: str, top_k: int = 2) -> str | None:
    """Search local agri_rag.db chunks via in-memory BM25 (<5 ms)."""
    index = _load_local_index()
    if index is None:
        return None

    q_tokens = _tokenize(query)
    if not q_tokens:
        return None

    docs = index["docs"]
    idf = index["idf"]
    avgdl = index["avgdl"]
    k1 = 1.5
    b = 0.75

    scored: list[tuple[float, str, int, str]] = []
    for doc_name, page_num, content, tf, doc_len in docs:
        score = 0.0
        for term in q_tokens:
            freq = tf.get(term, 0)
            if freq == 0:
                continue
            term_idf = idf.get(term, 0.0)
            denom = freq + k1 * (1.0 - b + b * doc_len / avgdl)
            score += term_idf * (freq * (k1 + 1.0)) / denom
        if score > 0.0:
            scored.append((score, doc_name, page_num, content))

    if not scored:
        return None

    scored.sort(key=lambda item: item[0], reverse=True)
    top_chunks = [
        f"[{doc_name} p.{page_num}] {content[:1200]}"
        for _, doc_name, page_num, content in scored[:top_k]
    ]
    return "\n\n".join(top_chunks)


def warm_up() -> None:
    """Preload the local agri_rag.db BM25 index into memory."""
    _load_local_index()


def _get_pinecone_client():
    """Return a cached Pinecone client when PINECONE_API_KEY is configured."""
    global _pc_client
    api_key = os.getenv("PINECONE_API_KEY")
    if not api_key:
        return None
    if _pc_client is None:
        from pinecone import Pinecone

        _pc_client = Pinecone(api_key=api_key)
    return _pc_client


def _extract_snippet_text(snippet: object) -> str:
    """Extract readable text from a Pinecone TextSnippet or MultimodalSnippet."""
    content = getattr(snippet, "content", None)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for block in content:
            text = getattr(block, "text", None) or getattr(block, "caption", None)
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        return "\n".join(parts)
    return ""


def search_knowledge_base(query: str, top_k: int = 2) -> str:
    """Search the agricultural knowledge base (local SQLite BM25 first, Pinecone fallback)."""
    local_result = _search_local_bm25(query, top_k=top_k)
    if local_result:
        return local_result

    pc = _get_pinecone_client()
    if pc is None:
        return "No specific agricultural guidelines found in document knowledge base for this exact phrase."

    try:
        resp = pc.assistants.context(
            assistant_name=ASSISTANT_NAME,
            query=query,
            top_k=top_k,
            snippet_size=300,
        )
        chunks: list[str] = []
        for snippet in getattr(resp, "snippets", []) or []:
            text = _extract_snippet_text(snippet)
            if not text:
                continue
            ref = getattr(snippet, "reference", None)
            file_obj = getattr(ref, "file", None)
            source = getattr(file_obj, "name", None)
            chunks.append(f"[{source}] {text}" if source else text)

        if not chunks:
            return "No specific agricultural guidelines found in document knowledge base for this exact phrase."
        return "\n\n".join(chunks)
    except Exception as e:
        logger.error(f"Pinecone Assistant error: {e}")
        return f"Error retrieving knowledge: {e}"
