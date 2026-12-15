"""
Tests for Hybrid VLM Coach (backend/vlm_coach.py + integration in backend/main.py)
using mocked Gemini client responses validated against real Pydantic schemas.
"""

import json
import math
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np


class _MockTensor:
    pass


class _MockTorch(MagicMock):
    Tensor = _MockTensor


if "torch" not in sys.modules:
    sys.modules["torch"] = _MockTorch()
for _mod in ("transformers", "modal"):
    if _mod not in sys.modules:
        try:
            __import__(_mod)
        except ImportError:
            sys.modules[_mod] = MagicMock()

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
from vlm_coach import (  # noqa: E402
    AnchorPointSchema,
    FrameAlignmentEvalSchema,
    FrameLeverAnchorsSchema,
    KeyframeSelectionSchema,
    MomentArmSplitItem,
    SynergistItemSchema,
    TechniqueAuditSchema,
    TechniqueCueSchema,
    build_contact_sheet_4x3,
    compute_sampling_window,
    select_keyframes_vlm,
)


def _make_synthetic_rdl_clip(n_frames: int = 90, fps: float = 15.0):
    dt = 1.0 / fps
    timestamps = [f * dt for f in range(n_frames)]
    frames_rgb = [np.full((240, 180, 3), 28, dtype=np.uint8) for _ in range(n_frames)]
    kps = []
    boxes = []
    for f in range(n_frames):
        # 3 clean cycles
        p = 0.5 * (1.0 - math.cos(2.0 * math.pi * (f / 30.0)))
        rad = math.radians(100.0 * p)
        kn_x, kn_y = 0.46, 0.74
        ak_x, ak_y = 0.48, 0.94
        hp_x = 0.46 + 0.14 * p
        hp_y = 0.54 + 0.02 * p
        sh_x = hp_x - 0.24 * math.sin(rad)
        sh_y = hp_y - 0.24 * math.cos(rad)
        wr_x, wr_y = 0.46, sh_y + 0.25
        kps.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.94},
            "left_elbow": {"x": wr_x, "y": sh_y + 0.12, "score": 0.90},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.90},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.88},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.90},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.92},
            "left_ear": {"x": sh_x - 0.03, "y": sh_y - 0.06, "score": 0.88},
            "right_shoulder": {"x": sh_x + 0.01, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": wr_x + 0.01, "y": sh_y + 0.12, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.01, "y": wr_y, "score": 0.25},
            "right_hip": {"x": hp_x + 0.01, "y": hp_y, "score": 0.25},
            "right_knee": {"x": kn_x + 0.01, "y": kn_y, "score": 0.25},
            "right_ankle": {"x": ak_x + 0.01, "y": ak_y, "score": 0.25},
            "right_ear": {"x": sh_x - 0.02, "y": sh_y - 0.06, "score": 0.25},
            "nose": {"x": sh_x - 0.02, "y": sh_y - 0.05, "score": 0.85},
        })
        boxes.append({"x1": 0.20, "y1": 0.20, "x2": 0.72, "y2": 0.95, "conf": 0.90})
    return frames_rgb, timestamps, kps, boxes


def test_contact_sheet_4x3_and_tile_translation_guard():
    frames_rgb, timestamps, _, _ = _make_synthetic_rdl_clip(n_frames=90, fps=15.0)
    reps = [{"start_time": 2.0, "end_time": 4.0}]
    tile_idxs = compute_sampling_window(reps, timestamps, len(frames_rgb))
    assert len(tile_idxs) == 12
    sheet_bytes = build_contact_sheet_4x3(frames_rgb, tile_idxs, timestamps, target_width=1024, jpeg_quality=80)
    arr = np.frombuffer(sheet_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    assert img is not None
    assert img.shape[1] == 1024

    # Even if VLM returns identical stretch_tile_idx and peak_tile_idx, guard separates them
    same_payload = KeyframeSelectionSchema(
        scene_valid=True,
        invalid_reason=None,
        stretch_tile_idx=5,
        peak_tile_idx=5,
        camera_view="lateral",
    ).model_dump_json()
    mock_client = SimpleNamespace(
        models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text=same_payload))
    )
    sel, f_s, f_p, ts_s, ts_p = select_keyframes_vlm(
        frames_rgb=frames_rgb,
        timestamps=timestamps,
        repetitions_summary=reps,
        exercise_name="Peso Muerto Rumano",
        exercise_family="hip_hinge",
        api_key="dummy-key",
        expected_duration_s=float(timestamps[-1]),
        client=mock_client,
    )
    assert sel.scene_valid is True
    assert f_s != f_p
    assert 0.0 <= ts_s <= float(timestamps[-1])
    assert 0.0 <= ts_p <= float(timestamps[-1])


def test_hybrid_vlm_rdl_165deg_shared_timestamps_and_no_duplicate_synergists():
    frames_rgb, timestamps, kps, boxes = _make_synthetic_rdl_clip(n_frames=90, fps=15.0)

    kf_schema = KeyframeSelectionSchema(
        scene_valid=True,
        invalid_reason=None,
        stretch_tile_idx=4,
        peak_tile_idx=10,
        camera_view="lateral",
    )
    tech_schema = TechniqueAuditSchema(
        detected_equipment="barra",
        stretch_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=74,
            knee_angle=165,
            torso_inclination=68,
            elbow_angle=None,
            clinical_note="Bisagra limpia con piernas semirrígidas (165°) y barra pegada al eje.",
        ),
        peak_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=176,
            knee_angle=174,
            torso_inclination=4,
            elbow_angle=None,
            clinical_note="Bloqueo erguido completo sin hiperextensión lumbar.",
        ),
        stretch_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=460, y=580),
            primary_joint=AnchorPointSchema(x=600, y=550),
            secondary_joint=AnchorPointSchema(x=465, y=740),
            tension_minimal=False,
            moment_arm_split=[
                MomentArmSplitItem(label="Isquiosurales-Glúteo", pct=86.0),
                MomentArmSplitItem(label="Rodilla", pct=14.0),
            ],
        ),
        peak_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=470, y=490),
            primary_joint=AnchorPointSchema(x=472, y=540),
            secondary_joint=AnchorPointSchema(x=468, y=740),
            tension_minimal=True,
            moment_arm_split=[],
        ),
        primary_muscle="Isquiosurales (Femoral)",
        limiting_factor_reason="Mínima flexión de rodilla (165°): máxima elongación y demanda mecánica en isquiosurales.",
        synergists=[
            SynergistItemSchema(muscle_name="Isquiosurales (Femoral)", effective_set_credit=0.5),  # should be deduped!
            SynergistItemSchema(muscle_name="Glúteo Mayor", effective_set_credit=0.5),
            SynergistItemSchema(muscle_name="Erectores Espinales", effective_set_credit=0.4),
            SynergistItemSchema(muscle_name="Trapecio", effective_set_credit=0.3),
        ],
        actionable_adjustments=[
            "Mantén la barra pegada a las piernas durante todo el recorrido.",
        ],
        technique_cues=[
            TechniqueCueSchema(
                badge="Bisagra Dominante",
                type="positive",
                frame_target="stretch",
                message="Buena longitud de isquios con barra pegada al eje.",
                technical_fix="Sostén la presión en talones al iniciar la subida.",
                affected_joint="hip",
            )
        ],
    )

    from vlm_coach import _dedupe_synergists
    sanitized_tech = tech_schema.model_copy(
        update={"synergists": _dedupe_synergists(tech_schema.primary_muscle, tech_schema.synergists)}
    )

    with patch("main.select_keyframes_vlm", return_value=(kf_schema, 38, 56, 2.53, 3.73)), \
         patch("main.analyze_technique_vlm", return_value=sanitized_tech):
        res = main.process_kinematics(
            raw_keypoints=kps,
            timestamps=timestamps,
            exercise_type="romanian_deadlift",
            exercise_name="Peso Muerto Rumano",
            target_muscle="Isquiosurales",
            load_type="free_weight",
            athlete_boxes=boxes,
            frames_rgb=frames_rgb,
            img_w=180,
            img_h=240,
            run_vlm=True,
            gemini_api_key="dummy-key",
        )

    assert res["vlm_mode"] == "hybrid_vlm"
    assert res["debug_pose_audit"]["vlm_anchors_received"] is True
    assert res["stimulus_and_specificity"]["limiting_factor"]["muscle_name"] == "Isquiosurales (Femoral)"
    syn_names = [s["muscle_name"] for s in res["stimulus_and_specificity"]["synergists"]]
    assert "Trapecio" in syn_names and "Erectores Espinales" in syn_names
    assert not any("isquio" in n.lower() for n in syn_names)

    af = res["alignment_frames"]
    rad = res["radiography"]
    assert af[0]["timestamp_sec"] == rad["stretch_timestamp_sec"]
    assert af[1]["timestamp_sec"] == rad["peak_timestamp_sec"]
    assert rad["peak_lever_pct"]["tension_minimal"] is True
    assert rad["vector_rendered"] is True
    # Null elbow_angle omitted cleanly
    assert "elbow_deg" not in af[0]["metrics"]


def test_hybrid_vlm_empty_scene_returns_insufficient():
    frames_rgb, timestamps, kps, boxes = _make_synthetic_rdl_clip(n_frames=45, fps=15.0)
    empty_sel = KeyframeSelectionSchema(
        scene_valid=False,
        invalid_reason="Banco vacío sin persona entrenando.",
        stretch_tile_idx=0,
        peak_tile_idx=1,
        camera_view="lateral",
    )
    with patch("main.select_keyframes_vlm", return_value=(empty_sel, 0, 1, 0.0, 0.07)):
        res = main.process_kinematics(
            raw_keypoints=kps,
            timestamps=timestamps,
            exercise_type="incline_press",
            exercise_name="Press Inclinado",
            target_muscle="Pectoral",
            load_type="machine",
            athlete_boxes=boxes,
            frames_rgb=frames_rgb,
            img_w=180,
            img_h=240,
            run_vlm=True,
            gemini_api_key="dummy-key",
        )
    assert res["analysis_quality"] == "insufficient"
    assert "Banco vacío" in res["quality_reason"]


def test_hybrid_vlm_timeout_falls_back_cleanly_with_vlm_error():
    frames_rgb, timestamps, kps, boxes = _make_synthetic_rdl_clip(n_frames=90, fps=15.0)
    with patch("main.select_keyframes_vlm", side_effect=TimeoutError("Gemini request timed out after 15s")):
        res = main.process_kinematics(
            raw_keypoints=kps,
            timestamps=timestamps,
            exercise_type="romanian_deadlift",
            exercise_name="Peso Muerto Rumano",
            target_muscle="Isquiosurales",
            load_type="free_weight",
            athlete_boxes=boxes,
            frames_rgb=frames_rgb,
            img_w=180,
            img_h=240,
            run_vlm=True,
            gemini_api_key="dummy-key",
        )
    assert res["vlm_used"] is False
    assert res["vlm_mode"] == "deterministic"
    assert res["vlm_error"] is not None and "timed out" in res["vlm_error"]
    assert res["total_reps"] >= 2
    assert len(res["alignment_frames"]) == 2


def test_vlm_503_falls_back_to_secondary_gemini_model():
    frames_rgb, timestamps, _, _ = _make_synthetic_rdl_clip(n_frames=45, fps=15.0)
    payload = KeyframeSelectionSchema(
        scene_valid=True,
        invalid_reason=None,
        stretch_tile_idx=3,
        peak_tile_idx=9,
        camera_view="lateral",
    ).model_dump_json()
    called_models = []

    def _gen(**kw):
        called_models.append(kw.get("model"))
        if len(called_models) == 1:
            raise RuntimeError("503 UNAVAILABLE. high demand")
        return SimpleNamespace(text=payload)

    mock_client = SimpleNamespace(models=SimpleNamespace(generate_content=_gen))
    sel, f_s, f_p, _, _ = select_keyframes_vlm(
        frames_rgb=frames_rgb,
        timestamps=timestamps,
        repetitions_summary=[{"start_time": 0.5, "end_time": 2.5}],
        exercise_name="Peso Muerto Rumano",
        exercise_family="hip_hinge",
        api_key="dummy-key",
        client=mock_client,
    )
    assert sel.scene_valid is True
    assert len(called_models) == 2
    assert called_models[1] == "gemini-3.5-flash-lite"
    assert f_s != f_p


def test_subject_lock_corridor_ignores_edge_bystander_under_plate_occlusion():
    eff_w, eff_h = 480, 640
    # Centered subject: cx=240 (0.50), w=210, h=410 -> area ~ 86100 (~0.28 * 307200)
    center_box = [135.0, 115.0, 345.0, 525.0]
    # Edge bystander: cx=58 (0.12), w=140, h=395 -> area ~ 55300 (~0.18 * 307200)
    bystander_box = [0.0, 140.0, 116.0, 535.0]

    all_dets = []
    for f in range(120):
        if 40 <= f < 46:
            # 6 frames of plate occlusion: center athlete missing, bystander still present
            all_dets.append([(bystander_box, 0.92)])
        else:
            all_dets.append([(bystander_box, 0.88), (center_box, 0.90)])

    tracked_boxes, confs = main.track_primary_subject_corridor(all_dets, eff_w, eff_h)
    assert len(tracked_boxes) == 120
    for f, b in enumerate(tracked_boxes):
        cx_norm = ((b[0] + b[2]) * 0.5) / float(eff_w)
        assert 0.42 <= cx_norm <= 0.58, f"Frame {f} jumped to bystander cx={cx_norm:.2f}"
    # During occluded frames, conf is 0.0 and box is expanded +10% around center_box
    assert all(confs[f] == 0.0 for f in range(40, 46))
    assert tracked_boxes[42][0] < center_box[0] and tracked_boxes[42][2] > center_box[2]


def test_rdl_8_reps_counted_and_alignment_omits_elbow_shoulder_abduction():
    # 8 full cycles over 240 frames @ 15 fps (30 frames = 2.0s per cycle)
    frames_rgb, timestamps, kps, boxes = _make_synthetic_rdl_clip(n_frames=240, fps=15.0)

    fake_sel = KeyframeSelectionSchema(
        scene_valid=True,
        invalid_reason=None,
        stretch_tile_idx=4,
        peak_tile_idx=10,
        camera_view="lateral",
    )
    fake_tech = TechniqueAuditSchema(
        stretch_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=75,
            knee_angle=165,
            torso_inclination=70,
            elbow_angle=170,
            shoulder_abduction=25,
            clinical_note="Bisagra dominante con piernas semirrígidas.",
        ),
        peak_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=176,
            knee_angle=174,
            torso_inclination=4,
            elbow_angle=172,
            shoulder_abduction=20,
            clinical_note="Bloqueo erguido completo.",
        ),
        stretch_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=460, y=580),
            primary_joint=AnchorPointSchema(x=600, y=550),
            secondary_joint=AnchorPointSchema(x=465, y=740),
            tension_minimal=False,
            moment_arm_split=[
                MomentArmSplitItem(label="Isquiosurales-Glúteo", pct=86.0),
                MomentArmSplitItem(label="Rodilla", pct=14.0),
            ],
        ),
        peak_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=470, y=490),
            primary_joint=AnchorPointSchema(x=472, y=540),
            secondary_joint=AnchorPointSchema(x=468, y=740),
            tension_minimal=True,
            moment_arm_split=[],
        ),
        primary_muscle="Isquiosurales (Femoral)",
        limiting_factor_reason="Mínima flexión de rodilla (165°): máxima elongación en isquiosurales.",
        synergists=[
            SynergistItemSchema(muscle_name="Glúteo Mayor", effective_set_credit=0.5),
            SynergistItemSchema(muscle_name="Erectores Espinales", effective_set_credit=0.4),
        ],
        actionable_adjustments=["Mantén la barra pegada a las piernas."],
        technique_cues=[],
    )

    with patch("main.select_keyframes_vlm", return_value=(fake_sel, 105, 120, 7.0, 8.0)), \
         patch("main.analyze_technique_vlm", return_value=fake_tech):
        res = main.process_kinematics(
            raw_keypoints=kps,
            timestamps=timestamps,
            exercise_type="romanian_deadlift",
            exercise_name="Peso Muerto Rumano (Barra/Mancuernas)",
            target_muscle="Isquiosurales (Femoral)",
            load_type="free_weight",
            athlete_boxes=boxes,
            frames_rgb=frames_rgb,
            img_w=180,
            img_h=240,
            run_vlm=True,
            gemini_api_key="dummy-key",
        )

    assert res["total_reps"] == 8
    for af in res["alignment_frames"]:
        assert "elbow_deg" not in af["metrics"]
        assert "shoulder_abduction_deg" not in af["metrics"]
        assert "hip_deg" in af["metrics"]
        assert "knee_deg" in af["metrics"]
        assert "torso_deg" in af["metrics"]


def test_rdl_47s_8_reps_with_occlusion_ripples_no_double_counting():
    """Replicate 47s RDL signal with 8 real reps (~5.5s apart) and 1.0-1.4s 25% occlusion ripples."""
    from rep_counter import smooth_1d_savgol, count_reps_sliding_window

    fps = 15.0
    dur_s = 47.0
    n_frames = int(round(dur_s * fps))
    timestamps = [i / fps for i in range(n_frames)]

    # 8 clean reps across [2.5s, 45.5s] (5.7s period -> peaks at 4.7, 10.4, ..., 44.6), with 25% 1.2s ripples
    t_arr = np.asarray(timestamps, dtype=np.float64)
    sig = np.zeros(n_frames, dtype=np.float64)
    rep_centers = [4.7 + 5.7 * i for i in range(8)]
    for idx_f, t in enumerate(t_arr):
        base = 0.5 * (1.0 + np.cos(2.0 * np.pi * (t - 4.7) / 5.7))
        ripple = 0.0
        for rc in rep_centers:
            if abs(t - rc) < 0.7:
                ripple = -0.25 * np.exp(-((t - rc) / 0.25) ** 2)
        sig[idx_f] = base + ripple

    smoothed = smooth_1d_savgol(sig, fps, 0, n_frames - 1, person_present_mask=np.ones(n_frames, dtype=bool))
    dbg: dict = {}
    reps, _ = count_reps_sliding_window(
        pca_smooth=smoothed,
        timestamps=timestamps,
        valid_start=0,
        valid_end=n_frames - 1,
        effective_fps=fps,
        min_amp_floor=0.03,
        person_present_mask=np.ones(n_frames, dtype=bool),
        debug_out=dbg,
        heavy_compound=True,
    )
    assert len(reps) == 8, f"Expected 8 reps, got {len(reps)} (debug={dbg})"
    peak_times = dbg.get("peak_times_s", [])
    assert all((peak_times[i + 1] - peak_times[i]) >= 1.5 for i in range(len(peak_times) - 1))


def test_vlm_rdl_142deg_knee_classifies_gluteo_mayor_with_coherent_reason():
    from vlm_coach import analyze_technique_vlm

    frames_rgb, _, _, _ = _make_synthetic_rdl_clip(n_frames=30, fps=15.0)
    raw_tech = TechniqueAuditSchema(
        stretch_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=82,
            knee_angle=142,
            torso_inclination=85,
            clinical_note="Flexión notable de rodilla (142°) con tibia vertical.",
        ),
        peak_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=176,
            knee_angle=174,
            torso_inclination=4,
            clinical_note="Bloqueo erguido completo.",
        ),
        stretch_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=460, y=580),
            primary_joint=AnchorPointSchema(x=600, y=550),
            secondary_joint=AnchorPointSchema(x=465, y=740),
            tension_minimal=False,
            moment_arm_split=[
                MomentArmSplitItem(label="Glúteo Mayor", pct=78.0),
                MomentArmSplitItem(label="Rodilla", pct=22.0),
            ],
        ),
        peak_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=470, y=490),
            primary_joint=AnchorPointSchema(x=472, y=540),
            secondary_joint=AnchorPointSchema(x=468, y=740),
            tension_minimal=True,
            moment_arm_split=[],
        ),
        # Deliberately pass stale Isquiosurales + grip reason to verify deterministic guard enforces Glúteo Mayor
        primary_muscle="Isquiosurales (Femoral)",
        limiting_factor_reason="Fatiga del agarre y erectores espinales.",
        synergists=[
            SynergistItemSchema(muscle_name="Isquiosurales (Femoral)", effective_set_credit=0.5),
            SynergistItemSchema(muscle_name="Erectores Espinales", effective_set_credit=0.4),
        ],
        actionable_adjustments=["Empuja la cadera atrás manteniendo la tibia vertical."],
        technique_cues=[],
    )
    mock_client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=lambda **kw: SimpleNamespace(text=raw_tech.model_dump_json())
        )
    )
    audit = analyze_technique_vlm(
        stretch_frame_rgb=frames_rgb[10],
        peak_frame_rgb=frames_rgb[20],
        context={
            "exercise_name": "Peso Muerto Rumano (Barra/Mancuernas)",
            "exercise_type": "romanian_deadlift",
            "machine_name": "Libre",
            "equipment": "free_weight",
            "catalog_primary_muscle": "Isquiosurales (Femoral)",
            "total_reps": 8,
            "avg_tempo_str": "2.0s-0.2s-2.0s",
            "velocity_loss_pct": 28,
            "estimated_rir": "1-2",
            "camera_view": "lateral",
        },
        api_key="dummy-key",
        client=mock_client,
    )
    assert audit.primary_muscle == "Glúteo Mayor"
    assert audit.stretch_alignment.knee_angle == 142
    assert "glúteo" in audit.limiting_factor_reason.lower()


def test_vlm_swaps_inverted_hip_knee_anchors_and_preserves_knee_angle():
    from vlm_coach import analyze_technique_vlm

    frames_rgb, timestamps, kps, boxes = _make_synthetic_rdl_clip(n_frames=90, fps=15.0)
    # Deliberately invert hip_joint (y=750, lower in image) and knee_joint (y=540, higher in image)
    inverted_tech = TechniqueAuditSchema(
        stretch_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=78,
            knee_angle=164,
            torso_inclination=72,
            clinical_note="Bisagra estable.",
        ),
        peak_alignment=FrameAlignmentEvalSchema(
            status="optimal",
            hip_angle=176,
            knee_angle=175,
            torso_inclination=5,
            clinical_note="Bloqueo erguido.",
        ),
        stretch_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=460, y=580),
            hip_joint=AnchorPointSchema(x=465, y=750),   # inverted!
            knee_joint=AnchorPointSchema(x=610, y=540),  # inverted!
            tension_minimal=False,
            moment_arm_split=[
                MomentArmSplitItem(label="Isquios-Glúteo/Cadera", pct=20.0),
                MomentArmSplitItem(label="Rodilla/Flexión", pct=80.0),
            ],
        ),
        peak_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=470, y=490),
            hip_joint=AnchorPointSchema(x=472, y=540),
            knee_joint=AnchorPointSchema(x=468, y=740),
            tension_minimal=True,
            moment_arm_split=[],
        ),
        primary_muscle="Isquiosurales (Femoral)",
        limiting_factor_reason="Máxima elongación de isquiosurales.",
        synergists=[SynergistItemSchema(muscle_name="Glúteo Mayor", effective_set_credit=0.5)],
        actionable_adjustments=["Barra pegada a las piernas."],
        technique_cues=[],
    )
    mock_client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=lambda **kw: SimpleNamespace(text=inverted_tech.model_dump_json())
        )
    )
    audit = analyze_technique_vlm(
        stretch_frame_rgb=frames_rgb[20],
        peak_frame_rgb=frames_rgb[40],
        context={
            "exercise_name": "Peso Muerto Rumano (Barra/Mancuernas)",
            "exercise_type": "romanian_deadlift",
            "machine_name": "Libre",
            "equipment": "free_weight",
            "catalog_primary_muscle": "Isquiosurales (Femoral)",
            "total_reps": 3,
            "avg_tempo_str": "2.0s-0.2s-2.0s",
            "velocity_loss_pct": 15,
            "estimated_rir": "2",
            "camera_view": "lateral",
        },
        api_key="dummy-key",
        client=mock_client,
    )
    assert audit.stretch_lever.hip_joint.y < audit.stretch_lever.knee_joint.y
    assert audit.stretch_lever.hip_joint.x == 610
    assert audit.stretch_lever.knee_joint.x == 465
    # d_hip = |460 - 610| = 150, d_knee = |460 - 465| = 5 -> hip_pct >> knee_pct
    assert audit.stretch_lever.moment_arm_split[0].pct > 90.0
    assert 105 <= audit.stretch_alignment.knee_angle <= 180


def test_hybrid_rdl_lever_guard_fixes_elbow_hip_drift_and_uses_vitpose_wrist():
    lever = FrameLeverAnchorsSchema(
        load_point=AnchorPointSchema(x=540, y=580),   # drifted onto plate edge
        hip_joint=AnchorPointSchema(x=460, y=500),    # drifted onto elbow/chest near bar
        knee_joint=AnchorPointSchema(x=490, y=740),   # farther than drifted hip -> inverted 42/58
        tension_minimal=False,
        moment_arm_split=[
            MomentArmSplitItem(label="Isquios-Glúteo/Cadera", pct=42.0),
            MomentArmSplitItem(label="Rodilla/Flexión", pct=58.0),
        ],
    )
    primary_joints = {
        "wrist": {"x": [0.45], "y": [0.60], "score": [0.92]},
        "hip": {"x": [0.64], "y": [0.52], "score": [0.88]},
        "ankle": {"x": [0.50], "y": [0.94], "score": [0.90]},
    }
    guarded = main.apply_hybrid_rdl_lever_guard(
        lever=lever,
        f_idx=0,
        primary_joints=primary_joints,
        is_standing_hip_hinge=True,
        ex_combined="romanian_deadlift",
    )
    # ViTPose wrist prioritized for load_point.x (450)
    assert guarded.load_point.x == 450
    # Hip anchor restored to posterior pelvis (640), d_hip = 190 > d_knee = 40
    assert guarded.hip_joint.x == 640
    d_hip = abs(guarded.load_point.x - guarded.hip_joint.x)
    d_knee = abs(guarded.load_point.x - guarded.knee_joint.x)
    assert d_hip > d_knee
    assert guarded.moment_arm_split[0].pct >= 65.0


def test_schmitt_trigger_standing_start_rep1_eccentric_trimmed_and_8_cycles():
    from rep_counter import smooth_1d_savgol, count_reps_sliding_window

    fps = 15.0
    # 5.5s standing upright at 0.92, followed by 8 full 3.5s cycles -> total 33.5s
    stand_n = int(round(5.5 * fps))
    cycle_n = int(round(8 * 3.5 * fps))
    n_frames = stand_n + cycle_n
    timestamps = [i / fps for i in range(n_frames)]
    sig = np.empty(n_frames, dtype=np.float64)
    sig[:stand_n] = 0.92
    for i in range(cycle_n):
        t_c = i / fps
        sig[stand_n + i] = 0.5 * (1.0 + np.cos(2.0 * np.pi * t_c / 3.5))

    smoothed = smooth_1d_savgol(sig, fps, 0, n_frames - 1, person_present_mask=np.ones(n_frames, dtype=bool))
    reps, _ = count_reps_sliding_window(
        pca_smooth=smoothed,
        timestamps=timestamps,
        valid_start=0,
        valid_end=n_frames - 1,
        effective_fps=fps,
        min_amp_floor=0.03,
        person_present_mask=np.ones(n_frames, dtype=bool),
        heavy_compound=True,
    )
    assert len(reps) == 8
    sf0, vf0, pf0 = reps[0]
    assert (timestamps[vf0] - timestamps[sf0]) < 4.5
    for idx in range(len(reps) - 1):
        assert timestamps[reps[idx][0]] < timestamps[reps[idx + 1][0]]


def test_vbt_ignores_late_noise_spike_in_rep6_no_false_rir0():
    # 7 reps: #1..#4 = 2.0s, #5 = 2.1s, #6 = 1.2s (noise spike!), #7 = 2.3s
    con_durs = [2.0, 2.0, 2.0, 2.0, 2.1, 1.2, 2.3]
    reps_in = [
        {
            "rep_number": i + 1,
            "pca_rom": 1.0,
            "rom_px": 100.0,
            "concentric_sec": d,
            "mean_concentric_vel": 48.2 if i == 5 else 24.0,
            "start_time": i * 4.0,
            "end_time": i * 4.0 + d,
        }
        for i, d in enumerate(con_durs)
    ]
    intensity, _, _ = main.compute_vbt_and_rom_metrics(
        repetitions_summary=reps_in,
        camera_plane="lateral_right",
    )
    assert 10 <= intensity["velocity_loss_pct"] <= 18
    assert intensity["exact_rir"] >= 2.0
    assert intensity["rep_velocities"][0] == 100.0
    assert intensity["rep_velocities"][-1] < 92.0


def test_rdl_strict_binary_separation_gluteo_vs_femoral():
    from vlm_coach import analyze_technique_vlm

    frames_rgb, _, _, _ = _make_synthetic_rdl_clip(n_frames=30, fps=15.0)
    for kn_val, expected_prim, expected_syn in [
        (140, "Glúteo Mayor", "isquio"),
        (165, "Isquiosurales (Femoral)", "glúteo"),
    ]:
        payload = TechniqueAuditSchema(
            knee_angle_bottom=kn_val,
            stretch_alignment=FrameAlignmentEvalSchema(
                status="optimal",
                hip_angle=80,
                knee_angle=kn_val,
                torso_inclination=75,
                clinical_note="Evaluación RDL.",
            ),
            peak_alignment=FrameAlignmentEvalSchema(
                status="optimal",
                hip_angle=176,
                knee_angle=174,
                torso_inclination=4,
                clinical_note="Bloqueo.",
            ),
            stretch_lever=FrameLeverAnchorsSchema(
                load_point=AnchorPointSchema(x=460, y=580),
                hip_joint=AnchorPointSchema(x=610, y=540),
                knee_joint=AnchorPointSchema(x=468, y=740),
                tension_minimal=False,
            ),
            peak_lever=FrameLeverAnchorsSchema(
                load_point=AnchorPointSchema(x=470, y=490),
                hip_joint=AnchorPointSchema(x=472, y=540),
                knee_joint=AnchorPointSchema(x=468, y=740),
                tension_minimal=True,
            ),
            primary_muscle="Isquiosurales y Glúteo",  # generic wildcard must be overridden!
            limiting_factor_reason="Patrón RDL.",
            synergists=[SynergistItemSchema(muscle_name="Erectores Espinales", effective_set_credit=0.4)],
            actionable_adjustments=["Controla la bajada."],
            technique_cues=[],
        )
        mock_c = SimpleNamespace(
            models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text=payload.model_dump_json()))
        )
        res = analyze_technique_vlm(
            stretch_frame_rgb=frames_rgb[10],
            peak_frame_rgb=frames_rgb[20],
            context={
                "exercise_name": "Peso Muerto Rumano",
                "exercise_type": "romanian_deadlift",
                "equipment": "free_weight",
                "catalog_primary_muscle": "Isquiosurales (Femoral)",
            },
            api_key="dummy",
            client=mock_c,
        )
        assert res.primary_muscle == expected_prim
        assert any(expected_syn in s.muscle_name.lower() for s in res.synergists)
        assert res.stretch_alignment.knee_angle == kn_val


def test_hip_thrust_knee_lockout_rules_and_stimulus_copy():
    from vlm_coach import analyze_technique_vlm

    frames_rgb, _, _, _ = _make_synthetic_rdl_clip(n_frames=30, fps=15.0)
    for kn_lock, exp_status, exp_note_sub, exp_top_syn in [
        (76, "caution", "adelanta los pies", "cuádriceps"),
        (108, "caution", "acerca los talones", "isquiosurales"),
        (90, "optimal", "tibia vertical", "isquiosurales"),
    ]:
        payload = TechniqueAuditSchema(
            knee_angle_lockout=kn_lock,
            stretch_alignment=FrameAlignmentEvalSchema(
                status="optimal",
                hip_angle=95,
                knee_angle=92,
                torso_inclination=45,
                clinical_note="Fondo controlado.",
            ),
            peak_alignment=FrameAlignmentEvalSchema(
                status="optimal",
                hip_angle=176,
                knee_angle=kn_lock,
                torso_inclination=85,
                clinical_note="Bloqueo.",
            ),
            stretch_lever=FrameLeverAnchorsSchema(
                load_point=AnchorPointSchema(x=500, y=680),
                hip_joint=AnchorPointSchema(x=500, y=690),
                knee_joint=AnchorPointSchema(x=660, y=620),
                tension_minimal=False,
            ),
            peak_lever=FrameLeverAnchorsSchema(
                load_point=AnchorPointSchema(x=500, y=500),
                hip_joint=AnchorPointSchema(x=500, y=510),
                knee_joint=AnchorPointSchema(x=660, y=515),
                tension_minimal=True,  # must be stripped for hip_thrust!
            ),
            primary_muscle="Glúteo Mayor",
            limiting_factor_reason="Limitado por la máxima flexión de cadera en la posición inferior.",
            synergists=[],
            actionable_adjustments=["Pausa arriba."],
            technique_cues=[],
        )
        mock_c = SimpleNamespace(
            models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text=payload.model_dump_json()))
        )
        res = analyze_technique_vlm(
            stretch_frame_rgb=frames_rgb[10],
            peak_frame_rgb=frames_rgb[20],
            context={
                "exercise_name": "Hip Thrust con Barra",
                "exercise_type": "hip_thrust",
                "equipment": "free_weight",
                "catalog_primary_muscle": "Glúteo Mayor",
            },
            api_key="dummy",
            client=mock_c,
        )
        assert res.primary_muscle == "Glúteo Mayor"
        assert "extensión completa de cadera" in res.limiting_factor_reason.lower()
        assert "posición inferior" not in res.limiting_factor_reason.lower()
        assert res.peak_lever.tension_minimal is False
        assert res.peak_alignment.status == exp_status
        assert exp_note_sub in res.peak_alignment.clinical_note.lower()
        assert exp_top_syn in res.synergists[0].muscle_name.lower()


def test_hip_thrust_keyframe_guard_and_joint_overlay_and_row_fallback():
    # 1. Verify Remo Dorian deterministic fallback no longer throws NameError: target_muscle
    diag = main.generate_deterministic_clinical_audit(
        exercise_type="t_bar_row",
        body_region="upper",
        total_reps=6,
        intensity_metrics={"velocity_loss_pct": 20.0, "estimated_rir": "2", "estimated_rpe": 8.0, "failure_proximity": "effective_growth", "coach_verdict": "OK"},
        repetitions_summary=[],
        exercise_name="Technogym Pure Strength - Row (Remo Dorian)",
    )
    assert diag["stimulus_and_specificity"]["limiting_factor"]["muscle_name"]

    # 2. Verify Hip Thrust keyframe guard replaces two nearly-identical top frames + emits joint_overlay
    fps = 15.0
    n_frames = 150
    timestamps = [i / fps for i in range(n_frames)]
    frames_rgb = [np.full((240, 180, 3), 24, dtype=np.uint8) for _ in range(n_frames)]
    kps = []
    boxes = [{"cx": 0.5, "cy": 0.58, "bw": 0.45, "bh": 0.40, "conf": 0.92} for _ in range(n_frames)]
    for i in range(n_frames):
        # 5 cycles of 30 frames (bottom at i=15, top at i=0/30)
        p = 0.5 * (1.0 + math.cos(2.0 * math.pi * (i / 30.0)))
        hp_y = 0.74 - 0.22 * p  # 0.74 bottom, 0.52 top
        sh_y = 0.48
        kn_y = 0.56
        ak_y = 0.84
        kps.append({
            "left_shoulder": {"x": 0.32, "y": sh_y, "score": 0.92},
            "left_elbow": {"x": 0.36, "y": 0.58, "score": 0.90},
            "left_wrist": {"x": 0.45, "y": hp_y, "score": 0.90},
            "left_hip": {"x": 0.48, "y": hp_y, "score": 0.94},
            "left_knee": {"x": 0.65, "y": kn_y, "score": 0.92},
            "left_ankle": {"x": 0.66, "y": ak_y, "score": 0.90},
            "left_ear": {"x": 0.30, "y": 0.42, "score": 0.88},
        })

    # Mock VLM returning two top frames (i=60 and i=62) -> guard must override to (bottom, top)
    bad_sel = KeyframeSelectionSchema(
        scene_valid=True,
        invalid_reason=None,
        stretch_tile_idx=0,
        peak_tile_idx=1,
        camera_view="lateral",
    )
    ok_tech = TechniqueAuditSchema(
        knee_angle_lockout=90,
        stretch_alignment=FrameAlignmentEvalSchema(
            status="optimal", hip_angle=92, knee_angle=92, torso_inclination=45, clinical_note="Fondo."
        ),
        peak_alignment=FrameAlignmentEvalSchema(
            status="optimal", hip_angle=176, knee_angle=90, torso_inclination=85, clinical_note="Bloqueo."
        ),
        stretch_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=480, y=720),
            hip_joint=AnchorPointSchema(x=480, y=740),
            knee_joint=AnchorPointSchema(x=650, y=560),
            tension_minimal=False,
        ),
        peak_lever=FrameLeverAnchorsSchema(
            load_point=AnchorPointSchema(x=480, y=520),
            hip_joint=AnchorPointSchema(x=480, y=520),
            knee_joint=AnchorPointSchema(x=650, y=560),
            tension_minimal=False,
        ),
        primary_muscle="Glúteo Mayor",
        limiting_factor_reason="Pico de tensión en extensión completa de cadera.",
        synergists=[SynergistItemSchema(muscle_name="Isquiosurales (Femoral)", effective_set_credit=0.3)],
        actionable_adjustments=["Sostén 1s arriba."],
        technique_cues=[],
    )

    with patch("main.select_keyframes_vlm", return_value=(bad_sel, 60, 62, 4.0, 4.13)), \
         patch("main.analyze_technique_vlm", return_value=ok_tech):
        res = main.process_kinematics(
            raw_keypoints=kps,
            timestamps=timestamps,
            exercise_type="hip_thrust",
            exercise_name="Hip Thrust con Barra",
            target_muscle="Glúteo Mayor",
            load_type="free_weight",
            athlete_boxes=boxes,
            frames_rgb=frames_rgb,
            img_w=180,
            img_h=240,
            run_vlm=True,
            gemini_api_key="dummy-key",
        )

    assert res["moment_arm_applicable"] is False
    assert res["radiography"] is None
    af = res["alignment_frames"]
    assert len(af) == 2
    # Guard overrode top/top to real bottom (hip y=0.74 -> 740) vs top (hip y=0.52 -> 520)
    assert af[0]["joint_overlay"]["hip"][1] > af[1]["joint_overlay"]["hip"][1]
    assert len(af[1]["angle_arcs"]) >= 1
