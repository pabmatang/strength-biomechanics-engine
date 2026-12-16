from __future__ import annotations

from typing import List, Optional, Tuple

from app.domain.biomechanics.geometry import (
    required_landmarks_for_pattern,
    resolve_exercise_pattern,
    segment_length_2d,
)
from app.domain.schemas import AnalysisRequest, KeyframeLandmarks

SAGITTAL_MOMENT_ARM_PATTERNS = {
    "hip_hinge",
    "hip_thrust",
    "squat",
    "knee_isolation",
    "pull",
}


def _check_keyframe_landmarks(
    kf: KeyframeLandmarks,
    kf_name: str,
    required: Tuple[str, ...],
    min_visibility: float,
) -> List[str]:
    errors: List[str] = []
    for joint in required:
        pt = kf.landmarks.get(joint)
        if pt is None:
            errors.append(f"Missing essential landmark '{joint}' in {kf_name}.")
            continue
        if pt.visibility < min_visibility:
            errors.append(
                f"Landmark '{joint}' visibility ({pt.visibility:.2f}) in {kf_name} "
                f"is below threshold ({min_visibility:.2f})."
            )
    return errors


def evaluate_guardrails(
    request: AnalysisRequest,
    min_visibility: float = 0.65,
) -> Tuple[bool, List[str], List[str]]:
    """
    Pre-LLM deterministic validation.
    Returns (passed, blocking_reasons, non_blocking_warnings).
    """
    pattern = resolve_exercise_pattern(request.exercise_id)
    required = required_landmarks_for_pattern(pattern)

    blocking: List[str] = []
    warnings: List[str] = []

    if request.camera_view == "frontal" and pattern in SAGITTAL_MOMENT_ARM_PATTERNS:
        blocking.append(
            f"Camera view 'frontal' cannot measure 2D sagittal moment arms or joint flexion "
            f"accurately for '{request.exercise_id}'. Use a lateral or diagonal view."
        )
    elif request.camera_view == "diagonal":
        warnings.append(
            "Diagonal camera angle introduces perspective foreshortening; 2D moment arms are approximate."
        )

    blocking.extend(
        _check_keyframe_landmarks(
            request.keyframes.peak_stretch, "peak_stretch", required, min_visibility
        )
    )
    blocking.extend(
        _check_keyframe_landmarks(
            request.keyframes.peak_contraction, "peak_contraction", required, min_visibility
        )
    )

    if not blocking:
        # Check for collapsed/impossible zero-length bone segments
        for kf_name, kf in (
            ("peak_stretch", request.keyframes.peak_stretch),
            ("peak_contraction", request.keyframes.peak_contraction),
        ):
            lms = kf.landmarks
            if "shoulder" in lms and "hip" in lms and segment_length_2d(lms["shoulder"], lms["hip"]) < 1e-4:
                blocking.append(f"Collapsed torso segment in {kf_name}.")
            if "hip" in lms and "knee" in lms and segment_length_2d(lms["hip"], lms["knee"]) < 1e-4:
                blocking.append(f"Collapsed femur segment in {kf_name}.")
            if "shoulder" in lms and "elbow" in lms and segment_length_2d(lms["shoulder"], lms["elbow"]) < 1e-4:
                blocking.append(f"Collapsed humerus segment in {kf_name}.")

    return (len(blocking) == 0, blocking, warnings)


def build_low_confidence_reason(reasons: List[str]) -> Optional[str]:
    if not reasons:
        return None
    return " ".join(reasons)
