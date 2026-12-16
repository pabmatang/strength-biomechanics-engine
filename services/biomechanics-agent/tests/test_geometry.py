import pytest

from app.domain.biomechanics.geometry import (
    calculate_angle_2d,
    calculate_moment_arm_2d,
    compute_keyframe_metrics,
)
from app.domain.schemas import (
    AnalysisRequest,
    KeyframeLandmarks,
    KeyframesPayload,
    LandmarkPoint,
    LoadVector,
    TrainingContext,
)


def test_calculate_angle_2d_known_vectors() -> None:
    # 90-degree right angle at origin
    a = LandmarkPoint(x=0.0, y=1.0, visibility=1.0)
    b = LandmarkPoint(x=0.0, y=0.0, visibility=1.0)
    c = LandmarkPoint(x=1.0, y=0.0, visibility=1.0)
    assert calculate_angle_2d(a, b, c) == pytest.approx(90.0, abs=1e-4)

    # 180-degree straight line
    a2 = LandmarkPoint(x=-1.0, y=0.0, visibility=1.0)
    assert calculate_angle_2d(a2, b, c) == pytest.approx(180.0, abs=1e-4)

    # 45-degree angle
    a3 = LandmarkPoint(x=1.0, y=1.0, visibility=1.0)
    assert calculate_angle_2d(a3, b, c) == pytest.approx(45.0, abs=1e-4)


def test_calculate_moment_arm_2d_normalized() -> None:
    # Hip at (0.6, 0.5), knee at (0.6, 0.9) => bone segment length = 0.4
    # Vertical force line at x = 0.4 => perpendicular distance = 0.2 => normalized = 0.2 / 0.4 = 0.5
    hip = LandmarkPoint(x=0.6, y=0.5, visibility=1.0)
    knee = LandmarkPoint(x=0.6, y=0.9, visibility=1.0)
    force_origin = LandmarkPoint(x=0.4, y=0.6, visibility=1.0)
    force_dir = LandmarkPoint(x=0.4, y=0.9, visibility=1.0)

    norm_ma = calculate_moment_arm_2d(hip, force_origin, force_dir, segment_end_point=knee)
    assert norm_ma == pytest.approx(0.5, abs=1e-4)


def test_compute_keyframe_metrics_rdl() -> None:
    req = AnalysisRequest(
        exercise_id="romanian_deadlift",
        machine_brand_model="Barra Olímpica",
        camera_view="lateral",
        keyframes=KeyframesPayload(
            peak_stretch=KeyframeLandmarks(
                landmarks={
                    "shoulder": LandmarkPoint(x=0.35, y=0.45, visibility=0.95),
                    "hip": LandmarkPoint(x=0.65, y=0.45, visibility=0.95),
                    "knee": LandmarkPoint(x=0.55, y=0.70, visibility=0.95),
                    "ankle": LandmarkPoint(x=0.55, y=0.92, visibility=0.95),
                    "wrist": LandmarkPoint(x=0.42, y=0.68, visibility=0.95),
                },
                load_vector=LoadVector(
                    origin=LandmarkPoint(x=0.42, y=0.68, visibility=1.0),
                    direction_point=LandmarkPoint(x=0.42, y=0.95, visibility=1.0),
                ),
            ),
            peak_contraction=KeyframeLandmarks(
                landmarks={
                    "shoulder": LandmarkPoint(x=0.52, y=0.20, visibility=0.95),
                    "hip": LandmarkPoint(x=0.52, y=0.48, visibility=0.95),
                    "knee": LandmarkPoint(x=0.52, y=0.72, visibility=0.95),
                    "ankle": LandmarkPoint(x=0.52, y=0.94, visibility=0.95),
                    "wrist": LandmarkPoint(x=0.50, y=0.54, visibility=0.95),
                }
            ),
        ),
        training_context=TrainingContext(reps_completed=8, target_rir=1.5, set_number=2),
    )

    metrics = compute_keyframe_metrics(req)
    assert metrics.primary_joint_name == "hip"
    assert metrics.contraction_primary_angle_deg == pytest.approx(180.0, abs=0.5)
    assert metrics.stretch_primary_angle_deg is not None
    assert metrics.stretch_primary_angle_deg < 90.0
    assert metrics.rom_degrees is not None and metrics.rom_degrees > 90.0
    assert metrics.stretch_moment_arm_norm is not None
    assert metrics.contraction_moment_arm_norm is not None
    assert metrics.stretch_moment_arm_norm > metrics.contraction_moment_arm_norm
