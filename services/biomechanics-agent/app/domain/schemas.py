from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class LandmarkPoint(BaseModel):
    x: float = Field(..., description="Normalized horizontal coordinate [0..1]")
    y: float = Field(..., description="Normalized vertical coordinate [0..1]")
    visibility: float = Field(1.0, ge=0.0, le=1.0, description="Landmark confidence [0..1]")


class LoadVector(BaseModel):
    origin: LandmarkPoint
    direction_point: LandmarkPoint


class KeyframeLandmarks(BaseModel):
    landmarks: Dict[str, LandmarkPoint] = Field(
        ...,
        description="Joint landmarks keyed by anatomical name (shoulder, elbow, wrist, hip, knee, ankle)",
    )
    load_vector: Optional[LoadVector] = Field(
        default=None,
        description="Optional external resistance line of action; defaults to vertical gravity through wrist/load",
    )


class KeyframesPayload(BaseModel):
    peak_stretch: KeyframeLandmarks
    peak_contraction: KeyframeLandmarks


class TrainingContext(BaseModel):
    reps_completed: int = Field(..., ge=0)
    target_rir: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    set_number: int = Field(default=1, ge=1)


class AnalysisRequest(BaseModel):
    exercise_id: str = Field(..., min_length=1)
    machine_brand_model: Optional[str] = Field(default=None)
    camera_view: Literal["lateral", "frontal", "diagonal"] = "lateral"
    keyframes: KeyframesPayload
    training_context: TrainingContext


class ComputedMetrics(BaseModel):
    stretch_primary_angle_deg: Optional[float] = None
    contraction_primary_angle_deg: Optional[float] = None
    rom_degrees: Optional[float] = None
    stretch_secondary_angle_deg: Optional[float] = None
    contraction_secondary_angle_deg: Optional[float] = None
    stretch_moment_arm_norm: Optional[float] = None
    contraction_moment_arm_norm: Optional[float] = None
    primary_joint_name: str = "hip"


class BiomechanicsAnalysisResponse(BaseModel):
    status: Literal["analyzed", "low_confidence"]
    computed_metrics: ComputedMetrics
    resistance_profile_match: str
    primary_correction: str = Field(
        ...,
        description="Single actionable coaching cue (maximum 2 sentences)",
    )
    hypertrophy_notes: str
    confidence_warnings: List[str] = Field(default_factory=list)


class FeedbackRequest(BaseModel):
    exercise_id: str = Field(..., min_length=1)
    machine_brand_model: Optional[str] = Field(default=None)
    correction_note: str = Field(..., min_length=5)
    camera_view: Optional[Literal["lateral", "frontal", "diagonal"]] = None


class FeedbackResponse(BaseModel):
    status: str
    stored_id: str
    message: str
