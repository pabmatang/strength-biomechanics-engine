"""
Real-world anonymized keypoint fixture tests for MIA Biomechanics Engine.
Place any exported `*.json` fixture inside `backend/tests/fixtures/` with:
  - raw_keypoints: List[Dict[str, Dict[str, float]]]
  - timestamps: List[float]
  - exercise_type: str
  - expected_duration_s: float
  - expected_reps: int
  - expected_camera_plane: Optional[str]
"""

import glob
import json
import os
import sys

import pytest

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from main import process_kinematics

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
FIXTURE_FILES = sorted(glob.glob(os.path.join(FIXTURES_DIR, "*.json")))


@pytest.mark.parametrize("fixture_path", FIXTURE_FILES, ids=[os.path.basename(p) for p in FIXTURE_FILES])
def test_real_fixture_invariants(fixture_path: str):
    with open(fixture_path, "r", encoding="utf-8") as fh:
        fx = json.load(fh)

    expected_dur = float(fx.get("expected_duration_s") or fx["timestamps"][-1])
    res = process_kinematics(
        raw_keypoints=fx["raw_keypoints"],
        timestamps=fx["timestamps"],
        exercise_type=fx.get("exercise_type", "auto"),
        img_w=int(fx.get("img_w", 720)),
        img_h=int(fx.get("img_h", 1280)),
        run_vlm=False,
    )

    if "expected_reps" in fx:
        assert res["total_reps"] == int(fx["expected_reps"]), (
            f"{os.path.basename(fixture_path)}: expected {fx['expected_reps']} reps, got {res['total_reps']}"
        )

    for rep in res.get("repetitions_summary", []):
        assert 0.0 <= rep["start_time"] <= expected_dur + 1e-3
        assert 0.0 <= rep["end_time"] <= expected_dur + 1e-3

    for af in res.get("alignment_frames", []):
        assert 0.0 <= af["timestamp_s"] <= expected_dur + 1e-3

    if "expected_camera_plane" in fx and fx["expected_camera_plane"]:
        assert res["camera_plane"] == fx["expected_camera_plane"]
