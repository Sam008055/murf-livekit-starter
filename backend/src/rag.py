import logging
import os

from dotenv import load_dotenv
from pinecone import Pinecone

load_dotenv(".env.local", override=True)
load_dotenv(".env", override=True)

logger = logging.getLogger("rag")

ASSISTANT_NAME = "murfai"
_pc_client: Pinecone | None = None


def _get_pinecone_client() -> Pinecone | None:
    """Return a cached Pinecone client when PINECONE_API_KEY is configured."""
    global _pc_client
    api_key = os.getenv("PINECONE_API_KEY")
    if not api_key:
        return None
    if _pc_client is None:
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


def search_knowledge_base(query: str, top_k: int = 3) -> str:
    """Search the agricultural knowledge base via Pinecone Assistant context retrieval."""
    pc = _get_pinecone_client()
    if pc is None:
        return "Pinecone API key is not configured. Please ask general guidance for now."

    try:
        resp = pc.assistants.context(
            assistant_name=ASSISTANT_NAME,
            query=query,
            top_k=top_k,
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
