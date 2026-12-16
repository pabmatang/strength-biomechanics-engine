from fastapi import APIRouter

from app.agents.coach_agent import run_biomechanics_coaching
from app.domain.rag.ingest import ingest_coach_feedback
from app.domain.schemas import (
    AnalysisRequest,
    BiomechanicsAnalysisResponse,
    FeedbackRequest,
    FeedbackResponse,
)

router = APIRouter(tags=["biomechanics"])


@router.post("/analyze", response_model=BiomechanicsAnalysisResponse)
async def analyze_biomechanics(request: AnalysisRequest) -> BiomechanicsAnalysisResponse:
    return await run_biomechanics_coaching(request)


@router.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(request: FeedbackRequest) -> FeedbackResponse:
    stored_id = await ingest_coach_feedback(
        exercise_id=request.exercise_id,
        machine_brand_model=request.machine_brand_model,
        correction_note=request.correction_note,
    )
    return FeedbackResponse(
        status="stored",
        stored_id=stored_id,
        message="Ajuste guardado en memoria RAG para futuros análisis.",
    )
