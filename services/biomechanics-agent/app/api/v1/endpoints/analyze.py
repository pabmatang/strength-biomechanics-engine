from fastapi import APIRouter

from app.agents.coach_agent import run_biomechanics_coaching
from app.domain.schemas import AnalysisRequest, BiomechanicsAnalysisResponse

router = APIRouter(tags=["biomechanics"])


@router.post("/analyze", response_model=BiomechanicsAnalysisResponse)
async def analyze_biomechanics(request: AnalysisRequest) -> BiomechanicsAnalysisResponse:
    return await run_biomechanics_coaching(request)
