from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.agents.coach_agent as coach_module
from app.domain.schemas import BiomechanicsAnalysisResponse, ComputedMetrics
from app.main import app


def _sample_payload(camera_view: str = "lateral", hip_vis: float = 0.95) -> dict:
    return {
        "exercise_id": "t_bar_row",
        "machine_brand_model": "Remo en T con apoyo al pecho",
        "camera_view": camera_view,
        "keyframes": {
            "peak_stretch": {
                "landmarks": {
                    "shoulder": {"x": 0.48, "y": 0.36, "visibility": 0.95},
                    "elbow": {"x": 0.34, "y": 0.48, "visibility": 0.95},
                    "wrist": {"x": 0.24, "y": 0.50, "visibility": 0.95},
                    "hip": {"x": 0.58, "y": 0.62, "visibility": hip_vis},
                }
            },
            "peak_contraction": {
                "landmarks": {
                    "shoulder": {"x": 0.48, "y": 0.36, "visibility": 0.95},
                    "elbow": {"x": 0.56, "y": 0.50, "visibility": 0.95},
                    "wrist": {"x": 0.40, "y": 0.50, "visibility": 0.95},
                    "hip": {"x": 0.58, "y": 0.62, "visibility": hip_vis},
                }
            },
        },
        "training_context": {
            "reps_completed": 10,
            "target_rir": 1.0,
            "set_number": 3,
        },
    }


def test_health_endpoint() -> None:
    client = TestClient(app)
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_analyze_endpoint_low_confidence_skips_llm(monkeypatch) -> None:
    called = {"count": 0}

    class SpyAgent:
        async def run(self, _prompt: str):
            called["count"] += 1
            raise AssertionError("LLM should not be called when guardrails fail")

    monkeypatch.setattr(coach_module, "get_coach_agent", lambda: SpyAgent())

    client = TestClient(app)
    resp = client.post("/api/v1/analyze", json=_sample_payload(camera_view="frontal"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "low_confidence"
    assert called["count"] == 0
    assert len(body["confidence_warnings"]) >= 1


def test_analyze_endpoint_analyzed_preserves_deterministic_metrics(monkeypatch) -> None:
    fake_llm_output = BiomechanicsAnalysisResponse(
        status="analyzed",
        # Deliberately wrong values from LLM; backend MUST overwrite with deterministic NumPy metrics
        computed_metrics=ComputedMetrics(stretch_primary_angle_deg=999.0, rom_degrees=0.0),
        resistance_profile_match="Perfil descendente en remo con apoyo pectoral bien aprovechado.",
        primary_correction="Lleva los codos hacia la cadera manteniendo el pecho fijo en el cojín.",
        hypertrophy_notes="Buen estímulo de dorsal ancho a RIR 1.",
        confidence_warnings=[],
    )

    class FakeAgent:
        async def run(self, _prompt: str):
            return SimpleNamespace(data=fake_llm_output)

    monkeypatch.setattr(coach_module, "get_coach_agent", lambda: FakeAgent())

    client = TestClient(app)
    resp = client.post("/api/v1/analyze", json=_sample_payload(camera_view="diagonal"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "analyzed"
    assert body["computed_metrics"]["stretch_primary_angle_deg"] != 999.0
    assert body["computed_metrics"]["rom_degrees"] > 10.0
    assert any("diagonal" in w.lower() for w in body["confidence_warnings"])


def test_feedback_endpoint_stores_correction(monkeypatch, tmp_path) -> None:
    async def fake_ingest(exercise_id: str, machine_brand_model: str | None, correction_note: str) -> str:
        assert exercise_id == "t_bar_row"
        assert "codos" in correction_note
        return "fb-chunk-123"

    import app.api.v1.endpoints.analyze as analyze_ep

    monkeypatch.setattr(analyze_ep, "ingest_coach_feedback", fake_ingest)
    client = TestClient(app)
    resp = client.post(
        "/api/v1/feedback",
        json={
            "exercise_id": "t_bar_row",
            "machine_brand_model": "Technogym Pure Strength Row",
            "correction_note": "Con agarre estrecho priorizar Dorsal Ancho llevando codos a la cadera.",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "stored"
    assert resp.json()["stored_id"] == "fb-chunk-123"
