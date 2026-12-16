from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import List

import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database import MachineKnowledgeChunk, get_session_factory, init_vector_db

logger = logging.getLogger(__name__)

DEFAULT_MACHINES_DIR = Path(__file__).resolve().parents[3] / "data" / "machines"


def _chunk_markdown(content: str, source_file: str) -> List[tuple[str, str, str]]:
    """Split a Markdown machine sheet by '## ' sections for focused RAG retrieval."""
    lines = content.strip().splitlines()
    doc_title = lines[0].lstrip("# ").strip() if lines else source_file
    sections: List[tuple[str, str]] = []
    current_heading = doc_title
    buffer: List[str] = []

    for line in lines[1:]:
        if line.startswith("## "):
            if buffer:
                sections.append((current_heading, "\n".join(buffer).strip()))
            current_heading = f"{doc_title} — {line.lstrip('# ').strip()}"
            buffer = []
        else:
            buffer.append(line)
    if buffer:
        sections.append((current_heading, "\n".join(buffer).strip()))

    chunks: List[tuple[str, str, str]] = []
    for idx, (heading, body) in enumerate(sections):
        if not body:
            continue
        chunk_id = hashlib.sha256(f"{source_file}::{idx}".encode("utf-8")).hexdigest()[:32]
        chunks.append((chunk_id, heading, f"{heading}\n{body}"))
    return chunks


async def generate_embedding(text: str, dims: int = 768) -> List[float]:
    """
    Generate an embedding vector using configured Ollama or OpenAI-compatible endpoint.
    Falls back to a deterministic normalized hash projection only if the endpoint is unreachable.
    """
    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            if settings.embedding_base_url.endswith("/embeddings") and "/api/" in settings.embedding_base_url:
                resp = await client.post(
                    settings.embedding_base_url,
                    json={"model": settings.embedding_model, "prompt": text},
                )
                resp.raise_for_status()
                vec = resp.json().get("embedding")
                if isinstance(vec, list) and len(vec) == dims:
                    return [float(v) for v in vec]
            else:
                headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}
                resp = await client.post(
                    settings.embedding_base_url,
                    headers=headers,
                    json={"model": settings.embedding_model, "input": text},
                )
                resp.raise_for_status()
                data = resp.json().get("data", [])
                if data and isinstance(data[0].get("embedding"), list):
                    vec = data[0]["embedding"]
                    if len(vec) == dims:
                        return [float(v) for v in vec]
    except Exception as exc:
        logger.debug("Embedding endpoint unavailable (%s); using deterministic fallback.", exc)

    # Deterministic fallback embedding (preserves unit norm for pgvector cosine distance)
    digest = hashlib.sha256(text.lower().encode("utf-8")).digest()
    raw = [((digest[i % len(digest)] / 255.0) * 2.0 - 1.0) for i in range(dims)]
    norm = sum(v * v for v in raw) ** 0.5 or 1.0
    return [v / norm for v in raw]


async def ingest_machine_docs(machines_dir: Path = DEFAULT_MACHINES_DIR) -> int:
    """Idempotently ingest all Markdown machine sheets into pgvector."""
    if not machines_dir.exists():
        logger.warning("Machines knowledge directory not found: %s", machines_dir)
        return 0

    settings = get_settings()
    await init_vector_db()
    session_factory = get_session_factory()
    upserted = 0

    async with session_factory() as session:
        for md_path in sorted(machines_dir.glob("*.md")):
            raw_text = md_path.read_text(encoding="utf-8")
            for chunk_id, title, body in _chunk_markdown(raw_text, md_path.name):
                c_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
                existing = await session.scalar(
                    select(MachineKnowledgeChunk).where(MachineKnowledgeChunk.id == chunk_id)
                )
                if existing and existing.content_hash == c_hash:
                    continue

                emb = await generate_embedding(body, dims=settings.embedding_dimensions)
                if existing:
                    existing.title = title
                    existing.content = body
                    existing.content_hash = c_hash
                    existing.embedding = emb
                else:
                    session.add(
                        MachineKnowledgeChunk(
                            id=chunk_id,
                            source_file=md_path.name,
                            title=title,
                            content=body,
                            content_hash=c_hash,
                            embedding=emb,
                        )
                    )
                upserted += 1

        await session.commit()

    logger.info("Ingested/updated %d machine biomechanics chunks.", upserted)
    return upserted


async def ingest_coach_feedback(
    exercise_id: str,
    machine_brand_model: str | None,
    correction_note: str,
    machines_dir: Path = DEFAULT_MACHINES_DIR,
) -> str:
    """Persist trainer feedback into pgvector (with local Markdown fallback) for future RAG lookups."""
    settings = get_settings()
    title = f"Ajuste Entrenador — {machine_brand_model or exercise_id}"
    body = f"{title}\n- exercise_id: {exercise_id}\n- ajuste: {correction_note.strip()}"
    chunk_id = hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]
    c_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()

    try:
        await init_vector_db()
        emb = await generate_embedding(body, dims=settings.embedding_dimensions)
        session_factory = get_session_factory()
        async with session_factory() as session:
            existing = await session.scalar(
                select(MachineKnowledgeChunk).where(MachineKnowledgeChunk.id == chunk_id)
            )
            if not existing:
                session.add(
                    MachineKnowledgeChunk(
                        id=chunk_id,
                        source_file="coach_feedback",
                        title=title,
                        content=body,
                        content_hash=c_hash,
                        embedding=emb,
                    )
                )
                await session.commit()
        return chunk_id
    except Exception as exc:
        logger.warning("pgvector feedback store failed (%s); appending to local Markdown.", exc)
        machines_dir.mkdir(parents=True, exist_ok=True)
        fb_file = machines_dir / "_coach_feedback.md"
        with fb_file.open("a", encoding="utf-8") as f:
            f.write(f"\n## {title}\n{body}\n")
        return chunk_id
