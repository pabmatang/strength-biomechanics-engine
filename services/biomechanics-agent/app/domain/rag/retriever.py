from __future__ import annotations

import logging
from pathlib import Path
from typing import List

from sqlalchemy import select

from app.core.config import get_settings
from app.domain.rag.ingest import DEFAULT_MACHINES_DIR, generate_embedding
from app.infrastructure.database import MachineKnowledgeChunk, get_session_factory

logger = logging.getLogger(__name__)


def _local_markdown_fallback(query: str, machines_dir: Path, top_k: int) -> List[str]:
    if not machines_dir.exists():
        return []
    tokens = [t.strip(".,:;()").lower() for t in query.split() if len(t.strip()) >= 3]
    scored: List[tuple[int, str]] = []
    for md_path in sorted(machines_dir.glob("*.md")):
        text = md_path.read_text(encoding="utf-8")
        low = text.lower()
        score = sum(low.count(tok) for tok in tokens)
        if score > 0:
            scored.append((score, text.strip()))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [doc for _, doc in scored[:top_k]]


async def lookup_machine_knowledge(query: str, top_k: int = 3) -> str:
    """
    Semantic search in pgvector for machine resistance profiles and alignment rules.
    Falls back gracefully to local Markdown matching if pgvector is unreachable.
    """
    settings = get_settings()
    try:
        query_emb = await generate_embedding(query, dims=settings.embedding_dimensions)
        session_factory = get_session_factory()
        async with session_factory() as session:
            stmt = (
                select(MachineKnowledgeChunk)
                .order_by(MachineKnowledgeChunk.embedding.cosine_distance(query_emb))
                .limit(top_k)
            )
            rows = (await session.scalars(stmt)).all()
            if rows:
                return "\n\n---\n\n".join(r.content for r in rows)
    except Exception as exc:
        logger.warning("pgvector lookup failed (%s); using local Markdown fallback.", exc)

    local_hits = _local_markdown_fallback(query, DEFAULT_MACHINES_DIR, top_k)
    if local_hits:
        return "\n\n---\n\n".join(local_hits)
    return "No specific machine sheet found; rely on general biomechanical leverage principles."
