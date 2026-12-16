from __future__ import annotations

from typing import Dict, Optional, Tuple

import numpy as np

from app.domain.schemas import (
    AnalysisRequest,
    ComputedMetrics,
    KeyframeLandmarks,
    LandmarkPoint,
)


def _to_vec(pt: LandmarkPoint) -> np.ndarray:
    return np.array([float(pt.x), float(pt.y)], dtype=np.float64)


def segment_length_2d(a: LandmarkPoint, b: LandmarkPoint) -> float:
    """Euclidean distance between two 2D landmarks."""
    return float(np.linalg.norm(_to_vec(a) - _to_vec(b)))


def calculate_angle_2d(a: LandmarkPoint, b: LandmarkPoint, c: LandmarkPoint) -> float:
    """
    Calculate the internal angle ABC (vertex at b) in degrees [0.0, 180.0]
    using dot product and arccos.
    """
    ba = _to_vec(a) - _to_vec(b)
    bc = _to_vec(c) - _to_vec(b)
    norm_ba = float(np.linalg.norm(ba))
    norm_bc = float(np.linalg.norm(bc))
    if norm_ba < 1e-6 or norm_bc < 1e-6:
        raise ValueError("Degenerate zero-length bone segment in angle calculation.")
    cos_theta = float(np.clip(np.dot(ba, bc) / (norm_ba * norm_bc), -1.0, 1.0))
    return float(np.degrees(np.arccos(cos_theta)))


def calculate_moment_arm_2d(
    joint_point: LandmarkPoint,
    force_origin: LandmarkPoint,
    force_direction_point: LandmarkPoint,
    segment_end_point: Optional[LandmarkPoint] = None,
) -> float:
    """
    Perpendicular distance from joint_point to the line of force defined by
    (force_origin -> force_direction_point), normalized by the bone segment length.
    """
    j = _to_vec(joint_point)
    o = _to_vec(force_origin)
    d = _to_vec(force_direction_point)

    line_vec = d - o
    line_len = float(np.linalg.norm(line_vec))
    if line_len < 1e-6:
        raise ValueError("Degenerate force line vector (origin == direction_point).")

    # 2D cross product magnitude |(j - o) x line_vec| / |line_vec|
    rel = j - o
    perp_dist = float(abs(rel[0] * line_vec[1] - rel[1] * line_vec[0]) / line_len)

    ref_end = _to_vec(segment_end_point) if segment_end_point is not None else o
    seg_len = float(np.linalg.norm(j - ref_end))
    if seg_len < 1e-6:
        raise ValueError("Degenerate zero-length reference bone segment for moment arm.")

    return round(perp_dist / seg_len, 4)


def resolve_exercise_pattern(exercise_id: str) -> str:
    ex = exercise_id.lower()
    if any(k in ex for k in ("hip_thrust", "glute_bridge")):
        return "hip_thrust"
    if any(k in ex for k in ("rdl", "romanian", "deadlift", "hinge", "peso_muerto")):
        return "hip_hinge"
    if any(k in ex for k in ("leg_extension", "leg_curl")):
        return "knee_isolation"
    if any(k in ex for k in ("squat", "leg_press", "hack", "sentadilla", "prensa")):
        return "squat"
    if any(k in ex for k in ("row", "remo", "t_bar", "pulldown", "jalon", "pull")):
        return "pull"
    return "push"


def required_landmarks_for_pattern(pattern: str) -> Tuple[str, ...]:
    if pattern in ("hip_hinge", "hip_thrust", "squat"):
        return ("shoulder", "hip", "knee", "ankle")
    if pattern == "knee_isolation":
        return ("hip", "knee", "ankle")
    return ("shoulder", "elbow", "wrist")


def _default_force_line(kf: KeyframeLandmarks, pattern: str) -> Tuple[LandmarkPoint, LandmarkPoint]:
    if kf.load_vector is not None:
        return kf.load_vector.origin, kf.load_vector.direction_point

    lms: Dict[str, LandmarkPoint] = kf.landmarks
    if pattern == "pull" and "wrist" in lms and "elbow" in lms:
        w = lms["wrist"]
        e = lms["elbow"]
        dir_pt = LandmarkPoint(
            x=w.x + (w.x - e.x),
            y=w.y + (w.y - e.y) * 0.35,
            visibility=1.0,
        )
        return w, dir_pt

    anchor = lms.get("wrist") or lms.get("ankle") or lms.get("hip") or next(iter(lms.values()))
    # Vertical gravity plumb line downward (+y in image coordinates)
    return anchor, LandmarkPoint(x=anchor.x, y=anchor.y + 0.25, visibility=1.0)


def _compute_single_keyframe(
    kf: KeyframeLandmarks,
    pattern: str,
) -> Tuple[float, Optional[float], Optional[float], str]:
    lms = kf.landmarks
    origin, dir_pt = _default_force_line(kf, pattern)

    if pattern in ("hip_hinge", "hip_thrust"):
        hip_ang = calculate_angle_2d(lms["shoulder"], lms["hip"], lms["knee"])
        knee_ang = calculate_angle_2d(lms["hip"], lms["knee"], lms["ankle"])
        ma = calculate_moment_arm_2d(lms["hip"], origin, dir_pt, segment_end_point=lms["knee"])
        return hip_ang, knee_ang, ma, "hip"

    if pattern in ("squat", "knee_isolation"):
        knee_ang = calculate_angle_2d(lms["hip"], lms["knee"], lms["ankle"])
        hip_ang = (
            calculate_angle_2d(lms["shoulder"], lms["hip"], lms["knee"])
            if "shoulder" in lms
            else None
        )
        ma = calculate_moment_arm_2d(lms["knee"], origin, dir_pt, segment_end_point=lms["ankle"])
        return knee_ang, hip_ang, ma, "knee"

    # Upper body push / pull
    elbow_ang = calculate_angle_2d(lms["shoulder"], lms["elbow"], lms["wrist"])
    sh_ang = (
        calculate_angle_2d(lms["hip"], lms["shoulder"], lms["elbow"])
        if "hip" in lms
        else None
    )
    ma = calculate_moment_arm_2d(lms["shoulder"], origin, dir_pt, segment_end_point=lms["elbow"])
    return elbow_ang, sh_ang, ma, "shoulder"


def compute_keyframe_metrics(request: AnalysisRequest) -> ComputedMetrics:
    """Deterministically compute all joint angles, ROM, and normalized moment arms."""
    pattern = resolve_exercise_pattern(request.exercise_id)

    s_prim, s_sec, s_ma, joint_name = _compute_single_keyframe(
        request.keyframes.peak_stretch, pattern
    )
    c_prim, c_sec, c_ma, _ = _compute_single_keyframe(
        request.keyframes.peak_contraction, pattern
    )

    return ComputedMetrics(
        stretch_primary_angle_deg=round(s_prim, 1),
        contraction_primary_angle_deg=round(c_prim, 1),
        rom_degrees=round(abs(c_prim - s_prim), 1),
        stretch_secondary_angle_deg=round(s_sec, 1) if s_sec is not None else None,
        contraction_secondary_angle_deg=round(c_sec, 1) if c_sec is not None else None,
        stretch_moment_arm_norm=s_ma,
        contraction_moment_arm_norm=c_ma,
        primary_joint_name=joint_name,
    )
