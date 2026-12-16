from app.domain.biomechanics.guardrails import evaluate_guardrails
from app.domain.schemas import (
    AnalysisRequest,
    KeyframeLandmarks,
    KeyframesPayload,
    LandmarkPoint,
    TrainingContext,
)


def _valid_rdl_landmarks(hip_vis: float = 0.95) -> dict[str, LandmarkPoint]:
    return {
        "shoulder": LandmarkPoint(x=0.40, y=0.45, visibility=0.95),
        "hip": LandmarkPoint(x=0.62, y=0.48, visibility=hip_vis),
        "knee": LandmarkPoint(x=0.54, y=0.70, visibility=0.95),
        "ankle": LandmarkPoint(x=0.54, y=0.92, visibility=0.95),
        "wrist": LandmarkPoint(x=0.42, y=0.65, visibility=0.95),
    }


def test_guardrail_rejects_low_visibility() -> None:
    req = AnalysisRequest(
        exercise_id="romanian_deadlift",
        camera_view="lateral",
        keyframes=KeyframesPayload(
            peak_stretch=KeyframeLandmarks(landmarks=_valid_rdl_landmarks(hip_vis=0.42)),
            peak_contraction=KeyframeLandmarks(landmarks=_valid_rdl_landmarks(hip_vis=0.95)),
        ),
        training_context=TrainingContext(reps_completed=8, target_rir=2.0, set_number=1),
    )

    passed, blocking, _ = evaluate_guardrails(req, min_visibility=0.65)
    assert passed is False
    assert any("visibility" in r and "hip" in r for r in blocking)


def test_guardrail_rejects_frontal_camera_on_sagittal_exercise() -> None:
    req = AnalysisRequest(
        exercise_id="leg_press_45",
        machine_brand_model="Prensa Inclinada 45",
        camera_view="frontal",
        keyframes=KeyframesPayload(
            peak_stretch=KeyframeLandmarks(landmarks=_valid_rdl_landmarks()),
            peak_contraction=KeyframeLandmarks(landmarks=_valid_rdl_landmarks()),
        ),
        training_context=TrainingContext(reps_completed=10, target_rir=1.0, set_number=2),
    )

    passed, blocking, _ = evaluate_guardrails(req)
    assert passed is False
    assert any("frontal" in r.lower() for r in blocking)


def test_guardrail_rejects_collapsed_bone_segment() -> None:
    bad = _valid_rdl_landmarks()
    bad["knee"] = LandmarkPoint(x=0.62, y=0.48, visibility=0.95)  # identical to hip

    req = AnalysisRequest(
        exercise_id="romanian_deadlift",
        camera_view="lateral",
        keyframes=KeyframesPayload(
            peak_stretch=KeyframeLandmarks(landmarks=bad),
            peak_contraction=KeyframeLandmarks(landmarks=_valid_rdl_landmarks()),
        ),
        training_context=TrainingContext(reps_completed=6, target_rir=2.0, set_number=1),
    )

    passed, blocking, _ = evaluate_guardrails(req)
    assert passed is False
    assert any("Collapsed femur" in r for r in blocking)
