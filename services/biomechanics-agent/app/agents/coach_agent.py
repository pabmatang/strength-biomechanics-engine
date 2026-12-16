from __future__ import annotations

import logging
from typing import Any, List, Optional

from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from app.agents.prompts import SYSTEM_PROMPT
from app.core.config import get_settings
from app.domain.biomechanics.geometry import compute_keyframe_metrics
from app.domain.biomechanics.guardrails import build_low_confidence_reason, evaluate_guardrails
from app.domain.rag.retriever import lookup_machine_knowledge
from app.domain.schemas import (
    AnalysisRequest,
    BiomechanicsAnalysisResponse,
    ComputedMetrics,
)

logger = logging.getLogger(__name__)

_coach_agent: Optional[Agent[None, BiomechanicsAnalysisResponse]] = None


def create_coach_agent() -> Agent[None, BiomechanicsAnalysisResponse]:
    settings = get_settings()
    provider = OpenAIProvider(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "ollama",
    )
    model = OpenAIChatModel(settings.llm_model, provider=provider)
    agent: Agent[None, BiomechanicsAnalysisResponse] = Agent(
        model=model,
        output_type=BiomechanicsAnalysisResponse,
        system_prompt=SYSTEM_PROMPT,
    )

    @agent.tool
    async def lookup_machine_biomechanics(ctx: RunContext[None], query: str) -> str:
        """Consulta en pgvector la ficha técnica biomecánica de la máquina o ejercicio."""
        return await lookup_machine_knowledge(query, top_k=3)

    return agent


def get_coach_agent() -> Agent[None, BiomechanicsAnalysisResponse]:
    global _coach_agent
    if _coach_agent is None:
        _coach_agent = create_coach_agent()
    return _coach_agent


def _build_user_prompt(request: AnalysisRequest, metrics: ComputedMetrics) -> str:
    machine_info = request.machine_brand_model or "No especificado (peso libre / genérico)"
    return (
        f"Analiza esta serie de entrenamiento:\n"
        f"- exercise_id: {request.exercise_id}\n"
        f"- machine_brand_model: {machine_info}\n"
        f"- camera_view: {request.camera_view}\n"
        f"- training_context: reps_completed={request.training_context.reps_completed}, "
        f"target_rir={request.training_context.target_rir}, "
        f"set_number={request.training_context.set_number}\n"
        f"- computed_metrics (INMUTABLES): {metrics.model_dump_json()}\n\n"
        f"Primero invoca `lookup_machine_biomechanics` con '{request.machine_brand_model or request.exercise_id}' "
        f"y luego genera el diagnóstico `BiomechanicsAnalysisResponse`."
    )


async def run_biomechanics_coaching(
    request: AnalysisRequest,
    agent_override: Optional[Any] = None,
) -> BiomechanicsAnalysisResponse:
    """
    Full deterministic + RAG + PydanticAI pipeline:
      1. Pre-LLM guardrails (never calls LLM on low_confidence).
      2. Deterministic NumPy geometry & normalized moment arms.
      3. PydanticAI coaching synthesis with forced immutable computed_metrics.
    """
    settings = get_settings()
    passed, blocking_reasons, warnings = evaluate_guardrails(
        request, min_visibility=settings.min_landmark_visibility
    )

    if not passed:
        reason = build_low_confidence_reason(blocking_reasons) or "Low landmark confidence."
        return BiomechanicsAnalysisResponse(
            status="low_confidence",
            computed_metrics=ComputedMetrics(),
            resistance_profile_match="No evaluado por baja confianza en captura 2D.",
            primary_correction=(
                "Regraba la serie desde un plano lateral despejado asegurando visibilidad completa "
                "de las articulaciones clave."
            ),
            hypertrophy_notes="No se emitieron recomendaciones de carga debido a oclusión o plano inadecuado.",
            confidence_warnings=[reason, *warnings],
        )

    metrics = compute_keyframe_metrics(request)
    agent = agent_override or get_coach_agent()
    prompt = _build_user_prompt(request, metrics)

    result = await agent.run(prompt)
    output: BiomechanicsAnalysisResponse = getattr(result, "output", None) or result.data

    merged_warnings: List[str] = list(dict.fromkeys([*warnings, *(output.confidence_warnings or [])]))
    if request.camera_view != "lateral" and not any("lateral" in w.lower() or "diagonal" in w.lower() for w in merged_warnings):
        merged_warnings.append(
            f"Vista de cámara '{request.camera_view}': los brazos de momento 2D tienen margen de aproximación."
        )

    return BiomechanicsAnalysisResponse(
        status="analyzed",
        computed_metrics=metrics,
        resistance_profile_match=output.resistance_profile_match,
        primary_correction=output.primary_correction,
        hypertrophy_notes=output.hypertrophy_notes,
        confidence_warnings=merged_warnings,
    )
