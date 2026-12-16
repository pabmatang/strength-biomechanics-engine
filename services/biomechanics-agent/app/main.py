from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.endpoints import analyze, health
from app.core.config import get_settings
from app.domain.rag.ingest import ingest_machine_docs

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    if settings.auto_ingest_on_startup:
        try:
            await ingest_machine_docs()
        except Exception as exc:
            logger.warning("Startup RAG ingestion skipped (DB unavailable): %s", exc)
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="MIA Biomechanics Agent",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health.router, prefix="/api/v1")
    app.include_router(analyze.router, prefix="/api/v1")
    return app


app = create_app()
