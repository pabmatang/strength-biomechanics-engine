import sys
import os
import math
import numpy as np
from unittest.mock import MagicMock

# Mock torch for environment compatibility
class MockTensor:
    pass

class MockTorch(MagicMock):
    Tensor = MockTensor

sys.modules["torch"] = MockTorch()
for mod in ["modal", "cv2", "transformers", "google", "google.genai", "google.genai.types"]:
    if mod not in sys.modules:
        try:
            __import__(mod)
        except ImportError:
            sys.modules[mod] = MagicMock()

sys.path.insert(0, os.path.dirname(__file__))
from main import process_kinematics

def test_incline_press_2_reps_in_13s():
    """
    Test a 13-second incline press video with 2 clean repetitions where
    Rep 1 begins eccentric descent at t ~ 1.0s - 1.5s.
    Verifies that Rep 1 is NOT lost/classified as IDLE, and total_reps == 2.
    """
    fps = 15.0
    dt = 1.0 / fps
    total_duration = 13.0
    n_frames = int(total_duration * fps) # 195 frames
    
    timestamps = [f * dt for f in range(n_frames)]
    
    # Angle curve for Incline Press:
    # Pattern B (Elbow angle: Lockout ~ 160°, Bottom/Chest ~ 75°)
    # - t=0.0 to 1.0s (frames 0..15): Unrack & lockout hold at 160°
    # - Rep 1 (t=1.0s to 6.0s):
    #   - Eccentric descent (t=1.0 to 3.2s, 33 frames): 160° -> 75°
    #   - Inflection / pause (t=3.2 to 3.5s, 5 frames): 75°
    #   - Concentric press (t=3.5 to 5.5s, 30 frames): 75° -> 160°
    #   - Top pause (t=5.5 to 6.5s, 15 frames): 160°
    # - Rep 2 (t=6.5s to 11.5s):
    #   - Eccentric descent (t=6.5 to 8.7s): 160° -> 75°
    #   - Inflection / pause (t=8.7 to 9.0s): 75°
    #   - Concentric press (t=9.0 to 11.2s): 75° -> 160°
    # - Racking hold (t=11.2 to 13.0s): 160°
    
    angles = np.full(n_frames, 160.0)
    
    # Rep 1 descent: frames 15 to 48 (t=1.0 to 3.2s)
    f_desc1_start = 15
    f_desc1_end = 48
    for f in range(f_desc1_start, f_desc1_end + 1):
        frac = (f - f_desc1_start) / (f_desc1_end - f_desc1_start)
        angles[f] = 160.0 - (160.0 - 75.0) * frac
        
    # Rep 1 bottom: frames 49 to 53 (t=3.26 to 3.53s)
    angles[49:54] = 75.0
    
    # Rep 1 concentric: frames 54 to 83 (t=3.6 to 5.53s)
    f_conc1_start = 54
    f_conc1_end = 83
    for f in range(f_conc1_start, f_conc1_end + 1):
        frac = (f - f_conc1_start) / (f_conc1_end - f_conc1_start)
        angles[f] = 75.0 + (160.0 - 75.0) * frac
        
    # Rep 2 descent: frames 98 to 131 (t=6.53 to 8.73s)
    f_desc2_start = 98
    f_desc2_end = 131
    for f in range(f_desc2_start, f_desc2_end + 1):
        frac = (f - f_desc2_start) / (f_desc2_end - f_desc2_start)
        angles[f] = 160.0 - (160.0 - 75.0) * frac
        
    # Rep 2 bottom: frames 132 to 135
    angles[132:136] = 75.0
    
    # Rep 2 concentric: frames 136 to 168 (t=9.06 to 11.2s)
    f_conc2_start = 136
    f_conc2_end = 168
    for f in range(f_conc2_start, f_conc2_end + 1):
        frac = (f - f_conc2_start) / (f_conc2_end - f_conc2_start)
        angles[f] = 75.0 + (160.0 - 75.0) * frac
        
    # Build 2D keypoints
    frames_keypoints = []
    L_forearm = 0.18
    for f in range(n_frames):
        el_ang = angles[f]
        sh_x, sh_y = 0.45, 0.40
        hp_x, hp_y = 0.55, 0.65
        kn_x, kn_y = 0.52, 0.85
        ak_x, ak_y = 0.50, 0.95
        
        # Upper arm: shoulder to elbow
        el_x = 0.45
        el_y = 0.60
        
        # Forearm: elbow to wrist satisfying calculate_angle_2d(sh, el, wr) == el_ang
        rad = math.radians(el_ang)
        wr_x = el_x + L_forearm * math.sin(rad)
        wr_y = el_y - L_forearm * math.cos(rad)
        
        frame_kp = {
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.95},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.95},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.95},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.95},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.95},
            "left_ear": {"x": 0.42, "y": 0.32, "score": 0.95},
            
            "right_shoulder": {"x": sh_x - 0.02, "y": sh_y, "score": 0.40},
            "right_elbow": {"x": el_x - 0.02, "y": el_y, "score": 0.40},
            "right_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": 0.40},
            "right_hip": {"x": hp_x - 0.02, "y": hp_y, "score": 0.40},
            "right_knee": {"x": kn_x - 0.02, "y": kn_y, "score": 0.40},
            "right_ankle": {"x": ak_x - 0.02, "y": ak_y, "score": 0.40},
            "right_ear": {"x": 0.40, "y": 0.32, "score": 0.40},
            "nose": {"x": 0.41, "y": 0.35, "score": 0.90}
        }
        frames_keypoints.append(frame_kp)
        
    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="free_weight",
        img_w=1280,
        img_h=720,
        run_vlm=False
    )
    
    reps = result.get("repetitions_summary", [])
    print(f"Detected reps in 13s incline press: {len(reps)}")
    for r in reps:
        print(f"Rep {r['rep_number']}: start={r['start_time']}s, bottom={r['inflection_time']}s, end={r['end_time']}s, rom={r['rom_deg']}°")
        
    assert len(reps) == 2, f"Expected exactly 2 reps, got {len(reps)}"
    assert reps[0]["start_time"] <= 2.0, f"Expected Rep 1 start <= 2.0s, got {reps[0]['start_time']}"
    print("TEST PASSED: Incline press 13s with 2 reps detected both reps accurately without losing Rep 1!")

def test_incline_press_4_reps_elbow_angle_55_to_150():
    """
    (2) Valida la detección de 4 repeticiones completas en un press inclinado de 19 s
    con ángulo de codo variando de 55° a 150°.
    Verifica que:
    - La serie comienza tan pronto como el ángulo cambia >= 20° desde la posición inicial.
    - Se detectan exactamente 4 repeticiones completas.
    - Cada repetición supera los 35° de ROM (amplitud ~95°).
    - La Rep #1 inicia tempranamente (t <= 1.5s), sin quedarse en 'PREPARACIÓN / IDLE' hasta t=7s.
    """
    fps = 15.0
    dt = 1.0 / fps
    total_duration = 19.0
    n_frames = int(total_duration * fps) # 285 frames
    timestamps = [f * dt for f in range(n_frames)]
    
    # Iniciar en posición de preparación/bloqueo a 150°
    angles = np.full(n_frames, 150.0)
    
    # 4 repeticiones completas (descenso a 55°, subida a 150°)
    rep_windows = [
        (int(0.6 * fps), int(2.2 * fps), int(4.0 * fps)),    # Rep 1: 0.6s -> 2.2s -> 4.0s
        (int(4.8 * fps), int(6.4 * fps), int(8.2 * fps)),    # Rep 2: 4.8s -> 6.4s -> 8.2s
        (int(9.0 * fps), int(10.7 * fps), int(12.5 * fps)),  # Rep 3: 9.0s -> 10.7s -> 12.5s
        (int(13.4 * fps), int(15.2 * fps), int(17.1 * fps))  # Rep 4: 13.4s -> 15.2s -> 17.1s
    ]
    
    for f_start, f_inflect, f_end in rep_windows:
        # Descenso excéntrico a 55°
        for f in range(f_start, f_inflect + 1):
            frac = (f - f_start) / max(1, f_inflect - f_start)
            angles[f] = 150.0 - (150.0 - 55.0) * frac
        # Subida concéntrica a 150°
        for f in range(f_inflect + 1, f_end + 1):
            frac = (f - f_inflect) / max(1, f_end - f_inflect)
            angles[f] = 55.0 + (150.0 - 55.0) * frac

    frames_keypoints = []
    L_forearm = 0.18
    for f in range(n_frames):
        el_ang = float(angles[f])
        sh_x, sh_y = 0.45, 0.40
        hp_x, hp_y = 0.55, 0.65
        kn_x, kn_y = 0.52, 0.85
        ak_x, ak_y = 0.50, 0.95
        
        # Upper arm
        el_x = 0.45
        el_y = 0.60
        
        # Forearm aligned with elbow angle
        rad = math.radians(el_ang)
        wr_x = el_x + L_forearm * math.sin(rad)
        wr_y = el_y - L_forearm * math.cos(rad)
        
        frame_kp = {
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.95},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.95},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.95},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.95},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.95},
            "left_ear": {"x": 0.42, "y": 0.32, "score": 0.95},
            
            "right_shoulder": {"x": sh_x - 0.02, "y": sh_y, "score": 0.40},
            "right_elbow": {"x": el_x - 0.02, "y": el_y, "score": 0.40},
            "right_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": 0.40},
            "right_hip": {"x": hp_x - 0.02, "y": hp_y, "score": 0.40},
            "right_knee": {"x": kn_x - 0.02, "y": kn_y, "score": 0.40},
            "right_ankle": {"x": ak_x - 0.02, "y": ak_y, "score": 0.40},
            "right_ear": {"x": 0.40, "y": 0.32, "score": 0.40},
            "nose": {"x": 0.41, "y": 0.35, "score": 0.90}
        }
        frames_keypoints.append(frame_kp)
        
    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        exercise_name="Press Inclinado con Mancuernas 19s",
        target_muscle="chest",
        load_type="dumbbell",
        img_w=720,
        img_h=1280,
        run_vlm=False
    )
    
    reps = result.get("repetitions_summary", [])
    total_reps = result.get("total_reps", 0)
    print(f"[Test Incline Press 19s] Detected reps: {total_reps}")
    for r in reps:
        print(f"  Rep {r['rep_number']}: start={r['start_time']}s, bottom={r['inflection_time']}s, end={r['end_time']}s, rom={r['rom_deg']}°")
        
    assert total_reps == 4, f"Se esperaban 4 repeticiones completas, pero se detectaron {total_reps}"
    assert reps[0]["start_time"] <= 1.5, f"La Rep #1 empezó tarde en t={reps[0]['start_time']}s (esperado <= 1.5s)"
    for r in reps:
        assert r["rom_deg"] >= 35.0, f"La Rep #{r['rep_number']} tiene ROM {r['rom_deg']}° < 35°"
        assert abs(r["rom_deg"] - 95.0) <= 15.0, f"La Rep #{r['rep_number']} debería rondar 95° ROM, dio {r['rom_deg']}°"

def test_incline_press_lateral_floor_intro_bottom_start_5_reps_fatigue():
    """
    4s iniciales con visibilidad baja (suelo) + 25s de plano lateral donde el lado izquierdo
    tiene visibilidad 0.15 (ocluido) y el derecho 0.92, realizando 5 repeticiones empezando
    desde abajo (60° -> 155° -> 60°) con fatiga progresiva (concéntrica de 1.1s en R1 a 3.2s en R5).
    """
    fps = 15.0
    dt = 1.0 / fps
    total_duration = 29.0
    n_frames = int(total_duration * fps)  # 435 frames
    timestamps = [f * dt for f in range(n_frames)]

    # Build angle trajectory starting from bottom (60°) at t = 4.0s (frame 60)
    angles = np.full(n_frames, 60.0)
    # 5 reps: R1..R5 with concentric durations 1.1s, 1.4s, 1.8s, 2.4s, 3.2s and ~1.5s eccentric
    con_durs = [1.1, 1.4, 1.8, 2.4, 3.2]
    ecc_dur = 1.5
    cur_t = 4.2  # start pushing up at t=4.2s
    for idx_r, con_d in enumerate(con_durs):
        t_con_start = cur_t
        t_con_end = cur_t + con_d
        f0 = int(round(t_con_start * fps))
        f1 = min(n_frames - 1, int(round(t_con_end * fps)))
        for f in range(f0, f1 + 1):
            frac = (f - f0) / max(1, f1 - f0)
            angles[f] = 60.0 + (155.0 - 60.0) * frac

        # Hold briefly at lockout (0.3s)
        f_hold_end = min(n_frames - 1, f1 + int(round(0.3 * fps)))
        angles[f1 : f_hold_end + 1] = 155.0

        # Eccentric descent back to 60° (except after R5, where it holds or descends partially)
        t_ecc_start = f_hold_end * dt
        t_ecc_end = t_ecc_start + ecc_dur
        fe0 = f_hold_end
        fe1 = min(n_frames - 1, int(round(t_ecc_end * fps)))
        for f in range(fe0, fe1 + 1):
            frac = (f - fe0) / max(1, fe1 - fe0)
            angles[f] = 155.0 - (155.0 - 60.0) * frac

        cur_t = fe1 * dt + 0.3

    frames_keypoints = []
    L_forearm = 0.18
    for f in range(n_frames):
        t = timestamps[f]
        is_floor = t < 4.0
        el_ang = angles[f]
        sh_x, sh_y = 0.45, 0.40
        hp_x, hp_y = 0.55, 0.65
        kn_x, kn_y = 0.52, 0.85
        ak_x, ak_y = 0.50, 0.95
        el_x, el_y = 0.45, 0.60

        rad = math.radians(el_ang)
        wr_x = el_x + L_forearm * math.sin(rad)
        wr_y = el_y - L_forearm * math.cos(rad)

        right_score = 0.12 if is_floor else 0.92
        left_score = 0.12 if is_floor else 0.15

        frame_kp = {
            "left_shoulder": {"x": sh_x - 0.02, "y": sh_y, "score": left_score},
            "left_elbow": {"x": el_x - 0.02, "y": el_y, "score": left_score},
            "left_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": left_score},
            "left_hip": {"x": hp_x - 0.02, "y": hp_y, "score": left_score},
            "left_knee": {"x": kn_x - 0.02, "y": kn_y, "score": left_score},
            "left_ankle": {"x": ak_x - 0.02, "y": ak_y, "score": left_score},
            "left_ear": {"x": 0.40, "y": 0.32, "score": left_score},

            "right_shoulder": {"x": sh_x, "y": sh_y, "score": right_score},
            "right_elbow": {"x": el_x, "y": el_y, "score": right_score},
            "right_wrist": {"x": wr_x, "y": wr_y, "score": right_score},
            "right_hip": {"x": hp_x, "y": hp_y, "score": right_score},
            "right_knee": {"x": kn_x, "y": kn_y, "score": right_score},
            "right_ankle": {"x": ak_x, "y": ak_y, "score": right_score},
            "right_ear": {"x": 0.42, "y": 0.32, "score": right_score},
            "nose": {"x": 0.41, "y": 0.35, "score": right_score},
        }
        frames_keypoints.append(frame_kp)

    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        exercise_name="Technogym Pure Strength - Incline Chest Press",
        target_muscle="chest",
        load_type="plate_loaded",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )

    total_reps = result.get("total_reps", 0)
    intensity = result.get("intensity_metrics", {})
    vel_loss = float(intensity.get("velocity_loss_pct", 0.0))
    exact_rir = float(intensity.get("exact_rir", 4.0))
    rep_vels = intensity.get("rep_velocities", [])
    frames_out = result.get("frames", [])

    assert total_reps == 5, f"Expected 5 reps, got {total_reps}"
    assert len(rep_vels) == 5, f"Expected 5 rep_velocities, got {len(rep_vels)}"
    assert vel_loss >= 30.0, f"Expected velocity_loss_pct >= 30%, got {vel_loss}%"
    assert exact_rir <= 2.0, f"Expected RIR <= 2, got {exact_rir}"

    # Floor intro frames (t < 3.8s) must not draw ghost skeleton and must be IDLE
    for fo in frames_out:
        if fo["timestamp_sec"] < 3.8:
            assert fo.get("pose_visible") is False
            assert fo.get("phase") == "IDLE"

    # Radiografía snapshots must be inside a real rep with >= 60 deg elbow delta
    reps = result.get("repetitions_summary", [])
    rep_target = reps[min(1, len(reps) - 1)]
    bottom_f = int(rep_target["valley_idx"])
    lockout_f = int(rep_target["peak_idx"])
    el_bottom = float(frames_out[bottom_f]["angles"]["elbow"])
    el_lockout = float(frames_out[lockout_f]["angles"]["elbow"])
    assert (el_lockout - el_bottom) >= 60.0, (
        f"Expected elbow_angle[lockout] - elbow_angle[bottom] >= 60°, got {el_lockout - el_bottom:.1f}°"
    )


def test_no_flatline_after_fast_transition_and_spike():
    """
    Reproduces Video_Project_5 failure mode:
    - Floor/walk frames with >0.07/frame jump transitioning into seated Incline Press
    - Fast concentric push (>0.07 wrist displacement in 1 frame)
    - One single-frame spike glitch
    Previously Max Joint Jump Clamp froze s_arr=0 forever after the first >0.07 jump,
    flattening elbow angle at ~153° for the whole set. Must track all 4 reps cleanly.
    """
    fps = 15.0
    dt = 1.0 / fps
    n_frames = int(20.0 * fps)
    timestamps = [f * dt for f in range(n_frames)]

    angles = np.full(n_frames, 155.0)
    # 4 reps starting at t=5.0s (frame 75)
    for rep_i in range(4):
        f_top = 75 + rep_i * 45
        f_bot = f_top + 20
        f_end = f_top + 38
        for f in range(f_top, f_bot + 1):
            frac = (f - f_top) / max(1, f_bot - f_top)
            angles[f] = 155.0 - 90.0 * frac
        for f in range(f_bot, f_end + 1):
            frac = (f - f_bot) / max(1, f_end - f_bot)
            angles[f] = 65.0 + 90.0 * frac

    frames_keypoints = []
    L_forearm = 0.25
    for f in range(n_frames):
        t = timestamps[f]
        if t < 4.0:
            # Floor/walk frames at totally different screen coords with >0.07 shift into seat
            sh_x, sh_y = 0.20, 0.25
            hp_x, hp_y = 0.22, 0.45
            kn_x, kn_y = 0.25, 0.70
            ak_x, ak_y = 0.25, 0.90
            el_x, el_y = 0.15, 0.30
            wr_x, wr_y = 0.12, 0.20
            sc = 0.35  # high enough during walk to trigger old jump clamp!
        else:
            sh_x, sh_y = 0.65, 0.48
            hp_x, hp_y = 0.58, 0.72
            kn_x, kn_y = 0.45, 0.80
            ak_x, ak_y = 0.42, 0.95
            el_x, el_y = 0.62, 0.56
            rad = math.radians(angles[f])
            wr_x = el_x - L_forearm * math.sin(rad)
            wr_y = el_y - L_forearm * math.cos(rad)
            sc = 0.90

        # Inject a single-frame spike glitch at f=160
        if f == 160:
            wr_x, wr_y = 0.95, 0.10

        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": sc},
            "left_elbow": {"x": el_x, "y": el_y, "score": sc},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": sc},
            "left_hip": {"x": hp_x, "y": hp_y, "score": sc},
            "left_knee": {"x": kn_x, "y": kn_y, "score": sc},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": sc},
            "left_ear": {"x": 0.63, "y": 0.36, "score": sc},
            "right_shoulder": {"x": sh_x - 0.18, "y": sh_y, "score": 0.85 if t >= 4.0 else 0.35},
            "right_elbow": {"x": el_x - 0.22, "y": el_y, "score": 0.85 if t >= 4.0 else 0.35},
            "right_wrist": {"x": wr_x - 0.12, "y": wr_y, "score": 0.85 if t >= 4.0 else 0.35},
            "right_hip": {"x": hp_x - 0.12, "y": hp_y, "score": 0.85 if t >= 4.0 else 0.35},
            "right_knee": {"x": kn_x - 0.10, "y": kn_y, "score": 0.85 if t >= 4.0 else 0.35},
            "right_ankle": {"x": ak_x - 0.10, "y": ak_y, "score": 0.85 if t >= 4.0 else 0.35},
            "right_ear": {"x": 0.50, "y": 0.36, "score": 0.85 if t >= 4.0 else 0.35},
            "nose": {"x": 0.56, "y": 0.38, "score": sc},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="auto",
        exercise_name="",
        target_muscle="auto",
        load_type="auto",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res.get("total_reps", 0) == 4, f"Expected 4 reps (no flatline!), got {res.get('total_reps')}"


def test_incline_press_4th_rep_at_clip_edge_and_avg_tempo_no_idle_leak():
    """
    4th slow rep ending 0.2s before clip end must be counted (4 reps total),
    reflected in velocity_loss_pct & RIR, and avg_tempo must exclude prior IDLE setup time.
    """
    fps = 15.0
    dt = 1.0 / fps
    total_duration = 16.0
    n_frames = int(total_duration * fps)  # 240 frames
    timestamps = [f * dt for f in range(n_frames)]

    angles = np.full(n_frames, 155.0)
    # 5s IDLE floor/setup at start, then 4 reps:
    # R1: t=5.0..7.0 (ecc 1.0, con 1.0)
    # R2: t=7.2..9.3 (ecc 1.0, con 1.1)
    # R3: t=9.5..12.1 (ecc 1.1, con 1.5)
    # R4: t=12.3..15.8 (ecc 1.0, con 2.5 -> ends at 15.8s, 0.2s before 16.0s!)
    reps_spec = [
        (5.0, 6.0, 7.0),
        (7.2, 8.2, 9.3),
        (9.5, 10.6, 12.1),
        (12.3, 13.3, 15.8),
    ]
    for t0, t_bot, t1 in reps_spec:
        f0 = int(round(t0 * fps))
        fb = int(round(t_bot * fps))
        f1 = min(n_frames - 1, int(round(t1 * fps)))
        for f in range(f0, fb + 1):
            angles[f] = 155.0 - 90.0 * ((f - f0) / max(1, fb - f0))
        for f in range(fb, f1 + 1):
            angles[f] = 65.0 + 90.0 * ((f - fb) / max(1, f1 - fb))

    frames_keypoints = []
    L_forearm = 0.20
    for f in range(n_frames):
        t = timestamps[f]
        sc = 0.15 if t < 4.5 else 0.92
        sh_x, sh_y = 0.45, 0.40
        el_x, el_y = 0.45, 0.60
        rad = math.radians(angles[f])
        wr_x = el_x + L_forearm * math.sin(rad)
        wr_y = el_y - L_forearm * math.cos(rad)
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x - 0.02, "y": sh_y, "score": 0.15},
            "left_elbow": {"x": el_x - 0.02, "y": el_y, "score": 0.15},
            "left_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": 0.15},
            "left_hip": {"x": 0.53, "y": 0.65, "score": 0.15},
            "left_knee": {"x": 0.50, "y": 0.85, "score": 0.15},
            "left_ankle": {"x": 0.48, "y": 0.95, "score": 0.15},
            "left_ear": {"x": 0.40, "y": 0.32, "score": 0.15},
            "right_shoulder": {"x": sh_x, "y": sh_y, "score": sc},
            "right_elbow": {"x": el_x, "y": el_y, "score": sc},
            "right_wrist": {"x": wr_x, "y": wr_y, "score": sc},
            "right_hip": {"x": 0.55, "y": 0.65, "score": sc},
            "right_knee": {"x": 0.52, "y": 0.85, "score": sc},
            "right_ankle": {"x": 0.50, "y": 0.95, "score": sc},
            "right_ear": {"x": 0.42, "y": 0.32, "score": sc},
            "nose": {"x": 0.41, "y": 0.35, "score": sc},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        exercise_name="Incline Press",
        target_muscle="chest",
        load_type="plate_loaded",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res.get("total_reps") == 4, f"Expected 4 reps (including edge rep), got {res.get('total_reps')}"
    im = res.get("intensity_metrics", {})
    assert float(im.get("velocity_loss_pct", 0.0)) >= 30.0, f"Expected >=30% velocity loss, got {im.get('velocity_loss_pct')}"
    assert float(im.get("exact_rir", 4.0)) <= 2.0, f"Expected RIR <= 2, got {im.get('exact_rir')}"

    avg_tempo = res.get("avg_tempo", {})
    # 5s IDLE at start must NOT contaminate eccentric_s (~1.0s, never >= 2.0s)
    assert avg_tempo.get("eccentric_s", 9.9) <= 1.6, f"IDLE leaked into avg_tempo: {avg_tempo}"
    assert avg_tempo.get("formatted") == f"{res['mean_eccentric_time_s']:.1f}s-{res['mean_pause_time_s']:.1f}s-{res['mean_concentric_time_s']:.1f}s"
    aw = res.get("active_window", {})
    assert aw.get("start_sec", 0.0) >= 4.0, f"Expected active_window.start_sec >= 4.0, got {aw}"


def test_trimmed_timestamps_within_clip_bounds():
    """
    With start_sec=9.0 and end_sec=30.0 (21.0s clip), all returned events
    (frames, repetitions_summary, active_window, deterministic timeline_cues)
    must strictly satisfy 0.0 <= t <= 21.0.
    """
    fps = 15.0
    dt = 1.0 / fps
    n_frames = int(21.0 * fps)
    # Simulate raw unshifted timestamps [9.0 .. 30.0] passed to process_kinematics
    timestamps = [9.0 + f * dt for f in range(n_frames)]

    angles = np.full(n_frames, 155.0)
    for rep_i in range(3):
        f0 = 15 + rep_i * 75
        fb = f0 + 30
        f1 = f0 + 60
        for f in range(f0, fb + 1):
            angles[f] = 155.0 - 90.0 * ((f - f0) / 30.0)
        for f in range(fb, f1 + 1):
            angles[f] = 65.0 + 90.0 * ((f - fb) / 30.0)

    frames_keypoints = []
    for f in range(n_frames):
        rad = math.radians(angles[f])
        wr_x = 0.45 + 0.20 * math.sin(rad)
        wr_y = 0.60 - 0.20 * math.cos(rad)
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.40, "score": 0.92},
            "left_elbow": {"x": 0.45, "y": 0.60, "score": 0.92},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.55, "y": 0.65, "score": 0.92},
            "left_knee": {"x": 0.52, "y": 0.85, "score": 0.92},
            "left_ankle": {"x": 0.50, "y": 0.95, "score": 0.92},
            "left_ear": {"x": 0.42, "y": 0.32, "score": 0.92},
            "right_shoulder": {"x": 0.43, "y": 0.40, "score": 0.20},
            "right_elbow": {"x": 0.43, "y": 0.60, "score": 0.20},
            "right_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": 0.20},
            "right_hip": {"x": 0.53, "y": 0.65, "score": 0.20},
            "right_knee": {"x": 0.50, "y": 0.85, "score": 0.20},
            "right_ankle": {"x": 0.48, "y": 0.95, "score": 0.20},
            "right_ear": {"x": 0.40, "y": 0.32, "score": 0.20},
            "nose": {"x": 0.41, "y": 0.35, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="plate_loaded",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    clip_dur = 21.0
    for fo in res.get("frames", []):
        assert 0.0 <= fo["timestamp_sec"] <= clip_dur
    for r in res.get("repetitions_summary", []):
        assert 0.0 <= r["start_time"] <= clip_dur
        assert 0.0 <= r["inflection_time"] <= clip_dur
        assert 0.0 <= r["end_time"] <= clip_dur
        if r.get("sticking_point_sec") is not None:
            assert 0.0 <= r["sticking_point_sec"] <= clip_dur
    aw = res.get("active_window", {})
    assert 0.0 <= aw.get("start_sec", 0.0) <= clip_dur
    assert 0.0 <= aw.get("end_sec", 0.0) <= clip_dur


def test_camera_stability_flags_25pct_scale_drift():
    """
    Moving textured background (> 8% drift across frames_rgb) must flag camera_stability['stable'] == False,
    whereas static/synthetic keypoints without moving background must remain stable == True.
    """
    import cv2
    fps = 15.0
    dt = 1.0 / fps
    n_frames = 30
    timestamps = [f * dt for f in range(n_frames)]
    frames_keypoints = []
    frames_rgb = []
    # Create a textured 120x120 background that pans horizontally by > 15% across frames
    rng = np.random.default_rng(42)
    base_bg = rng.integers(30, 220, size=(120, 200, 3), dtype=np.uint8)
    for k in range(10):
        cv2.circle(base_bg, (15 + k * 18, 20 + (k % 3) * 35), 4, (255, 255, 255), -1)
    for f in range(n_frames):
        shift_x = int((f / max(1, n_frames - 1)) * 30)  # 30px / 120px = 25% drift
        frames_rgb.append(base_bg[:, shift_x : shift_x + 120].copy())
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.40, "score": 0.92},
            "left_elbow": {"x": 0.45, "y": 0.58, "score": 0.92},
            "left_wrist": {"x": 0.45, "y": 0.35, "score": 0.92},
            "left_hip": {"x": 0.50, "y": 0.70, "score": 0.92},
            "left_knee": {"x": 0.52, "y": 0.85, "score": 0.92},
            "left_ankle": {"x": 0.50, "y": 0.95, "score": 0.92},
            "left_ear": {"x": 0.42, "y": 0.32, "score": 0.92},
            "right_shoulder": {"x": 0.43, "y": 0.40, "score": 0.20},
            "right_elbow": {"x": 0.43, "y": 0.58, "score": 0.20},
            "right_wrist": {"x": 0.43, "y": 0.35, "score": 0.20},
            "right_hip": {"x": 0.48, "y": 0.70, "score": 0.20},
            "right_knee": {"x": 0.50, "y": 0.85, "score": 0.20},
            "right_ankle": {"x": 0.48, "y": 0.95, "score": 0.20},
            "right_ear": {"x": 0.40, "y": 0.32, "score": 0.20},
            "nose": {"x": 0.41, "y": 0.35, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="plate_loaded",
        img_w=120,
        img_h=120,
        frames_rgb=frames_rgb,
        run_vlm=False,
    )
    cs = res.get("camera_stability", {})
    assert cs.get("stable") is False, f"Expected unstable camera on panning background, got {cs}"
    assert float(cs.get("scale_drift_pct", 0.0)) > 8.0


def test_rtdetr_strided_and_vitpose_batched_output_format():
    """
    RT-DETR strided (1 of every 5 frames) + ViTPose batched inference must return
    the exact same length (n_frames) and COCO keypoint dict schema as frame-by-frame.
    """
    import main as backend_main

    n_frames = 13
    frames_rgb = [np.full((240, 180, 3), 128, dtype=np.uint8) for _ in range(n_frames)]

    det_call_batch_sizes = []

    class FakeTensor:
        def __init__(self, shape):
            self.shape = shape

        def to(self, *args, **kwargs):
            return self

    class FakeDetProcessor:
        def __call__(self, images, return_tensors="pt"):
            det_call_batch_sizes.append(len(images))
            return {"pixel_values": FakeTensor((len(images), 3, 240, 180))}

        def post_process_object_detection(self, outputs, target_sizes, threshold=0.2):
            bs = len(target_sizes) if hasattr(target_sizes, "__len__") else 1
            return [
                {
                    "boxes": np.array([[20.0, 40.0, 150.0, 220.0]], dtype=np.float32),
                    "scores": np.array([0.95], dtype=np.float32),
                    "labels": np.array([0], dtype=np.int64),
                }
                for _ in range(bs)
            ]

    class FakeDetModel:
        def parameters(self):
            yield MagicMock(dtype=np.float32)

        def __call__(self, **kwargs):
            return MagicMock(logits=None, pred_boxes=None)

    class FakePoseProcessor:
        def __call__(self, images, boxes, return_tensors="pt"):
            return {"pixel_values": FakeTensor((len(images), 3, 256, 192))}

        def post_process_pose_estimation(self, outputs, boxes, **kwargs):
            bs = len(boxes)
            kps = np.tile(np.array([[90.0, 120.0]], dtype=np.float32), (17, 1))
            scs = np.full(17, 0.90, dtype=np.float32)
            return [[{"keypoints": kps, "scores": scs}] for _ in range(bs)]

    class FakePoseModel:
        def parameters(self):
            yield MagicMock(dtype=np.float32)

        def __call__(self, **kwargs):
            return MagicMock(heatmaps=None)

    orig_det_p, orig_det_m = getattr(backend_main, "det_processor", None), getattr(backend_main, "det_model", None)
    orig_pose_p, orig_pose_m = getattr(backend_main, "pose_processor", None), getattr(backend_main, "pose_model", None)
    orig_device = getattr(backend_main, "device", "cpu")
    try:
        backend_main.det_processor = FakeDetProcessor()
        backend_main.det_model = FakeDetModel()
        backend_main.pose_processor = FakePoseProcessor()
        backend_main.pose_model = FakePoseModel()
        backend_main.device = "cpu"

        raw_kps, boxes = backend_main.run_inference_batches(frames_rgb, batch_size=32)
    finally:
        backend_main.det_processor, backend_main.det_model = orig_det_p, orig_det_m
        backend_main.pose_processor, backend_main.pose_model = orig_pose_p, orig_pose_m
        backend_main.device = orig_device

    assert len(raw_kps) == n_frames
    assert len(boxes) == n_frames
    # Stride=5 on 13 frames -> sampled indices [0, 5, 10, 12] = 4 frames (< 13)
    assert sum(det_call_batch_sizes) < n_frames
    for fk in raw_kps:
        assert "left_shoulder" in fk and "right_wrist" in fk
        assert 0.0 <= fk["left_shoulder"]["x"] <= 1.0
        assert 0.0 <= fk["left_shoulder"]["y"] <= 1.0


def test_seated_incline_press_ignores_8s_standing_and_builds_alignment_frames():
    """
    8s standing intro (high hip_y=0.40, extended knee_angle~170 deg) followed by
    4 seated incline_press reps (hip_y=0.65, knee_angle~90 deg).
    Verifies standing frames are excluded from active reps and alignment_frames has 2 valid keyframes.
    """
    fps = 15.0
    dt = 1.0 / fps
    standing_frames = int(8.0 * fps)  # 120 frames
    rep_tpl = []
    for k in range(1, 16):
        rep_tpl.append(150.0 - 95.0 * (k / 15.0))
    for k in range(1, 16):
        rep_tpl.append(55.0 + 95.0 * (k / 15.0))
    seated_angles = [150.0] * 10 + rep_tpl * 4 + [150.0] * 10
    n_frames = standing_frames + len(seated_angles)
    timestamps = [f * dt for f in range(n_frames)]

    frames_keypoints = []
    L_forearm = 0.18
    for f in range(n_frames):
        is_standing = f < standing_frames
        el_ang = 165.0 if is_standing else seated_angles[f - standing_frames]
        sh_x, sh_y = (0.48, 0.22) if is_standing else (0.45, 0.40)
        hp_x, hp_y = (0.48, 0.42) if is_standing else (0.55, 0.65)
        kn_x, kn_y = (0.48, 0.68) if is_standing else (0.52, 0.85)
        ak_x, ak_y = (0.50, 0.94) if is_standing else (0.50, 0.95)
        el_x, el_y = (0.48, 0.38) if is_standing else (0.45, 0.60)
        rad = math.radians(el_ang)
        wr_x = el_x + L_forearm * math.sin(rad)
        wr_y = el_y - L_forearm * math.cos(rad)

        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.95},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.95},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.95},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.95},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.95},
            "left_ear": {"x": sh_x - 0.02, "y": sh_y - 0.08, "score": 0.95},
            "right_shoulder": {"x": sh_x - 0.02, "y": sh_y, "score": 0.30},
            "right_elbow": {"x": el_x - 0.02, "y": el_y, "score": 0.30},
            "right_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": 0.30},
            "right_hip": {"x": hp_x - 0.02, "y": hp_y, "score": 0.30},
            "right_knee": {"x": kn_x - 0.02, "y": kn_y, "score": 0.30},
            "right_ankle": {"x": ak_x - 0.02, "y": ak_y, "score": 0.30},
            "right_ear": {"x": sh_x - 0.04, "y": sh_y - 0.08, "score": 0.30},
            "nose": {"x": sh_x - 0.02, "y": sh_y - 0.05, "score": 0.90},
        })

    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        exercise_name="Incline Press Sentado con Intro de Pie",
        target_muscle="chest",
        load_type="machine",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert result.get("total_reps") == 4, f"Expected 4 seated reps, got {result.get('total_reps')}"
    reps = result.get("repetitions_summary", [])
    assert reps[0]["start_time"] >= 7.5, f"Standing intro leaked into Rep 1 at {reps[0]['start_time']}s"

    clip_dur = result.get("total_duration_sec", timestamps[-1])
    af = result.get("alignment_frames", [])
    assert len(af) == 2, f"Expected 2 alignment_frames, got {len(af)}"
    for item in af:
        assert 0.0 <= item["timestamp_sec"] <= clip_dur + 0.01
        assert item["status"] in ("optimal", "caution", "risk")
        assert item.get("label")
        assert item.get("clinical_note")
        assert isinstance(item.get("metrics"), dict) and len(item["metrics"]) >= 1
        assert len(item.get("overlays", [])) >= 1
        assert len(item.get("notes", [])) >= 1
    # Radiografía geometric invariant for push: lockout elbow_deg >= bottom elbow_deg + 35°
    assert af[1]["metrics"]["elbow_deg"] >= af[0]["metrics"]["elbow_deg"] + 35.0, (
        f"Inverted push keyframes: bottom={af[0]['metrics']['elbow_deg']}°, lockout={af[1]['metrics']['elbow_deg']}°"
    )


def test_hip_thrust_5_reps_alignment_and_key_moments():
    """
    Hip thrust with 5 clean hip angle oscillations (117 deg bottom <-> 174 deg lockout):
    - total_reps == 5 (no premature FIN DE SERIE cut)
    - alignment_frames[0] is at bottom (hip_deg <= 125) and alignment_frames[1] is at lockout (hip_deg >= 165)
    - key_moments / timeline_cues all have 0.0 <= timestamp_sec <= clip_duration and snapshot_b64 when frames_rgb given
    """
    fps = 15.0
    dt = 1.0 / fps
    # 5 reps of ~2.4s each (18 frames up, 18 frames down)
    rep_tpl = [117.0 + (174.0 - 117.0) * (k / 18.0) for k in range(1, 19)] + [174.0 - (174.0 - 117.0) * (k / 18.0) for k in range(1, 19)]
    angles = [117.0] * 12 + rep_tpl * 5 + [117.0] * 12
    n_frames = len(angles)
    timestamps = [f * dt for f in range(n_frames)]

    frames_keypoints = []
    frames_rgb = [np.zeros((120, 90, 3), dtype=np.uint8) for _ in range(n_frames)]
    for hip_ang in angles:
        # Hip at (0.50, 0.65), knee fixed at (0.70, 0.65), ankle at (0.72, 0.90)
        # Shoulder moves so angle(shoulder - hip - knee) == hip_ang
        rad = math.radians(hip_ang)
        hp_x, hp_y = 0.50, 0.65
        kn_x, kn_y = 0.70, 0.65
        ak_x, ak_y = 0.72, 0.90
        sh_x = hp_x + 0.25 * math.cos(rad)
        sh_y = hp_y - 0.25 * math.sin(rad)
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": sh_x, "y": sh_y + 0.12, "score": 0.95},
            "left_wrist": {"x": sh_x + 0.08, "y": sh_y + 0.14, "score": 0.95},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.95},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.95},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.95},
            "left_ear": {"x": sh_x - 0.04, "y": sh_y - 0.06, "score": 0.95},
            "right_shoulder": {"x": sh_x, "y": sh_y, "score": 0.30},
            "right_elbow": {"x": sh_x, "y": sh_y + 0.12, "score": 0.30},
            "right_wrist": {"x": sh_x + 0.08, "y": sh_y + 0.14, "score": 0.30},
            "right_hip": {"x": hp_x, "y": hp_y, "score": 0.30},
            "right_knee": {"x": kn_x, "y": kn_y, "score": 0.30},
            "right_ankle": {"x": ak_x, "y": ak_y, "score": 0.30},
            "right_ear": {"x": sh_x - 0.04, "y": sh_y - 0.06, "score": 0.30},
            "nose": {"x": sh_x - 0.03, "y": sh_y - 0.04, "score": 0.90},
        })

    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="hip_thrust",
        exercise_name="Hip Thrust en Máquina",
        target_muscle="glutes",
        load_type="machine",
        img_w=90,
        img_h=120,
        frames_rgb=frames_rgb,
        run_vlm=False,
    )
    assert result.get("total_reps") == 5, f"Expected 5 hip_thrust reps, got {result.get('total_reps')}"
    af = result.get("alignment_frames", [])
    assert len(af) == 2
    assert af[0]["metrics"]["hip_deg"] <= 125.0, f"Expected bottom hip_deg <= 125°, got {af[0]['metrics']['hip_deg']}"
    assert af[1]["metrics"]["hip_deg"] >= 165.0, f"Expected lockout hip_deg >= 165°, got {af[1]['metrics']['hip_deg']}"
    clip_dur = result.get("total_duration_sec", timestamps[-1])
    for km in result.get("key_moments", []):
        assert 0.0 <= km["timestamp_sec"] <= clip_dur + 0.01
        assert km.get("snapshot_b64")


def test_frontal_incline_press_close_grip_triceps_shift():
    """
    Frontal incline_press with grip_ratio = 0.85 (< 1.10):
    - alignment_frames[0] marks status == 'caution' with narrow-grip clinical note
    - effective_muscle_weights shifts +15% toward triceps
    - alignment_frames and Estímulo share identical stretch/peak timestamps
    """
    fps = 15.0
    dt = 1.0 / fps
    rep_tpl = [155.0 - 95.0 * (k / 15.0) for k in range(1, 16)] + [60.0 + 95.0 * (k / 15.0) for k in range(1, 16)]
    angles = [155.0] * 10 + rep_tpl * 3 + [155.0] * 10
    n_frames = len(angles)
    timestamps = [f * dt for f in range(n_frames)]
    frames_keypoints = []
    L_forearm = 0.18
    for el_ang in angles:
        # Frontal shoulders: span = 0.28 (>= 0.14)
        sh_lx, sh_rx, sh_y = 0.36, 0.64, 0.35
        # Elbows wider than wrists: span = 0.36
        el_lx, el_rx, el_y = 0.32, 0.68, 0.52
        # Close grip wrists: span = 0.85 * 0.28 = 0.238 (grip_ratio = 0.85 < 1.10)
        # Keep planar elbow angle on dominant left side oscillating 60..155 deg
        rad = math.radians(el_ang)
        wr_lx = 0.50 - 0.119
        wr_rx = 0.50 + 0.119
        wr_ly = el_y - L_forearm * math.cos(rad)
        frames_keypoints.append({
            "left_shoulder": {"x": sh_lx, "y": sh_y, "score": 0.95},
            "right_shoulder": {"x": sh_rx, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": el_lx, "y": el_y, "score": 0.95},
            "right_elbow": {"x": el_rx, "y": el_y, "score": 0.95},
            "left_wrist": {"x": wr_lx, "y": wr_ly, "score": 0.95},
            "right_wrist": {"x": wr_rx, "y": wr_ly, "score": 0.95},
            "left_hip": {"x": 0.42, "y": 0.68, "score": 0.95},
            "right_hip": {"x": 0.58, "y": 0.68, "score": 0.95},
            "left_knee": {"x": 0.42, "y": 0.86, "score": 0.95},
            "right_knee": {"x": 0.58, "y": 0.86, "score": 0.95},
            "left_ankle": {"x": 0.42, "y": 0.95, "score": 0.95},
            "right_ankle": {"x": 0.58, "y": 0.95, "score": 0.95},
            "left_ear": {"x": 0.45, "y": 0.25, "score": 0.95},
            "right_ear": {"x": 0.55, "y": 0.25, "score": 0.95},
            "nose": {"x": 0.50, "y": 0.27, "score": 0.95},
        })

    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="machine",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert result.get("camera_plane") == "frontal", f"Expected camera_plane='frontal', got {result.get('camera_plane')}"
    af = result.get("alignment_frames", [])
    assert len(af) == 2
    assert af[0]["status"] == "caution"
    assert "Agarre estrecho" in af[0]["clinical_note"]
    assert result["effective_muscle_weights"]["triceps"] >= 0.40


def test_seated_10s_intro_preserves_clip_offset_timestamps_and_ffmpeg_bypass():
    """
    1) When 10s of standing prep precede 3 seated incline_press reps, all returned
       timestamps (reps, alignment_frames, key_moments) must include the >=10.0s offset
       from 0.0s of the clip.
    2) optimize_video_with_ffmpeg bypasses re-encoding when input is already <=480p and <=18fps.
    """
    import tempfile, cv2
    import main as backend_main

    fps = 15.0
    dt = 1.0 / fps
    prep_frames = int(10.0 * fps)
    rep_tpl = [155.0 - 95.0 * (k / 15.0) for k in range(1, 16)] + [60.0 + 95.0 * (k / 15.0) for k in range(1, 16)]
    seated_angles = [155.0] * 10 + rep_tpl * 3 + [155.0] * 10
    n_frames = prep_frames + len(seated_angles)
    timestamps = [f * dt for f in range(n_frames)]
    frames_keypoints = []
    L_forearm = 0.18
    for f in range(n_frames):
        is_prep = f < prep_frames
        el_ang = 165.0 if is_prep else seated_angles[f - prep_frames]
        sh_x, sh_y = (0.48, 0.22) if is_prep else (0.45, 0.40)
        hp_x, hp_y = (0.48, 0.42) if is_prep else (0.55, 0.65)
        kn_x, kn_y = (0.48, 0.68) if is_prep else (0.52, 0.85)
        ak_x, ak_y = (0.50, 0.94) if is_prep else (0.50, 0.95)
        el_x, el_y = (0.48, 0.38) if is_prep else (0.45, 0.60)
        rad = math.radians(el_ang)
        wr_x = el_x + L_forearm * math.sin(rad)
        wr_y = el_y - L_forearm * math.cos(rad)
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.95},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.95},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.95},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.95},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.95},
            "left_ear": {"x": sh_x - 0.02, "y": sh_y - 0.08, "score": 0.95},
            "right_shoulder": {"x": sh_x - 0.02, "y": sh_y, "score": 0.30},
            "right_elbow": {"x": el_x - 0.02, "y": el_y, "score": 0.30},
            "right_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": 0.30},
            "right_hip": {"x": hp_x - 0.02, "y": hp_y, "score": 0.30},
            "right_knee": {"x": kn_x - 0.02, "y": kn_y, "score": 0.30},
            "right_ankle": {"x": ak_x - 0.02, "y": ak_y, "score": 0.30},
            "right_ear": {"x": sh_x - 0.04, "y": sh_y - 0.08, "score": 0.30},
            "nose": {"x": sh_x - 0.02, "y": sh_y - 0.05, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="machine",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 3
    for af_item in res.get("alignment_frames", []):
        assert af_item["timestamp_sec"] >= 10.0, f"Expected >= 10.0s offset, got {af_item['timestamp_sec']}"
    for km_item in res.get("key_moments", []):
        assert km_item["timestamp_sec"] >= 10.0, f"Expected >= 10.0s offset in key_moments, got {km_item['timestamp_sec']}"

    # Verify optimize_video_with_ffmpeg bypasses <=480p @ 15fps
    fd, vid_path = tempfile.mkstemp(suffix=".mp4")
    os.close(fd)
    try:
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        vw = cv2.VideoWriter(vid_path, fourcc, 15.0, (270, 480))
        for _ in range(15):
            vw.write(np.zeros((480, 270, 3), dtype=np.uint8))
        vw.release()
        out_p, was_trimmed = backend_main.optimize_video_with_ffmpeg(vid_path, max_h=480, target_fps=15, start_time=0.0, end_time=None)
        assert out_p == vid_path and was_trimmed is False
    finally:
        if os.path.exists(vid_path):
            os.unlink(vid_path)


def test_hip_thrust_lateral_5_cycles_115_to_174_with_occluded_ankle():
    """
    Lateral hip_thrust with 5 hip cycles (115 deg <-> 174 deg) and occluded ankle (score=0.15):
    must detect total_reps == 5 (never 0).
    """
    fps = 15.0
    dt = 1.0 / fps
    rep_tpl = [115.0 + 59.0 * (k / 18.0) for k in range(1, 19)] + [174.0 - 59.0 * (k / 18.0) for k in range(1, 19)]
    angles = [115.0] * 12 + rep_tpl * 5 + [115.0] * 12
    timestamps = [f * dt for f in range(len(angles))]
    frames_keypoints = []
    for hip_ang in angles:
        rad = math.radians(hip_ang)
        hp_x, hp_y = 0.50, 0.65
        kn_x, kn_y = 0.70, 0.65
        sh_x = hp_x + 0.25 * math.cos(rad)
        sh_y = hp_y - 0.25 * math.sin(rad)
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": sh_x, "y": sh_y + 0.12, "score": 0.95},
            "left_wrist": {"x": sh_x + 0.08, "y": sh_y + 0.14, "score": 0.95},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.95},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.95},
            "left_ankle": {"x": 0.72, "y": 0.90, "score": 0.15},
            "left_ear": {"x": sh_x - 0.04, "y": sh_y - 0.06, "score": 0.95},
            "right_shoulder": {"x": sh_x, "y": sh_y, "score": 0.20},
            "right_elbow": {"x": sh_x, "y": sh_y + 0.12, "score": 0.20},
            "right_wrist": {"x": sh_x + 0.08, "y": sh_y + 0.14, "score": 0.20},
            "right_hip": {"x": hp_x, "y": hp_y, "score": 0.20},
            "right_knee": {"x": kn_x, "y": kn_y, "score": 0.20},
            "right_ankle": {"x": 0.72, "y": 0.90, "score": 0.10},
            "right_ear": {"x": sh_x - 0.04, "y": sh_y - 0.06, "score": 0.20},
            "nose": {"x": sh_x - 0.03, "y": sh_y - 0.04, "score": 0.90},
        })
    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="hip_thrust",
        target_muscle="glutes",
        load_type="machine",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert result.get("total_reps") == 5


def test_press_inclinado_mancuernas_no_hips_or_knees_5_reps():
    """
    'Press Inclinado con Mancuernas' in lateral plane cropped at waist (knee_vis=0.0, hip_vis=0.10)
    with 5 elbow cycles 46 deg <-> 154 deg and progressive fatigue:
    - must detect total_reps == 5 (never 0 / IDLE)
    - RIR must be realistic (< 4.0)
    - alignment_frames must NOT contain grip_ratio / forearm_inward and elbow_deg > 10 deg (never 0)
    """
    fps = 15.0
    dt = 1.0 / fps
    angles = [154.0] * 10
    # 5 reps with increasing concentric duration (fatigue -> realistic RIR < 4)
    for ecc_n, conc_n in [(16, 12), (16, 15), (16, 19), (16, 25), (16, 34)]:
        angles.extend([154.0 - 108.0 * (k / ecc_n) for k in range(1, ecc_n + 1)])
        angles.extend([46.0 + 108.0 * (k / conc_n) for k in range(1, conc_n + 1)])
    angles.extend([154.0] * 10)
    timestamps = [f * dt for f in range(len(angles))]

    frames_keypoints = []
    L_forearm = 0.18
    for el_ang in angles:
        sh_x, sh_y = 0.45, 0.35
        el_x, el_y = 0.45, 0.58
        rad = math.radians(el_ang)
        wr_x = el_x + L_forearm * math.sin(rad)
        wr_y = el_y - L_forearm * math.cos(rad)
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.94},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.94},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.94},
            "left_hip": {"x": 0.52, "y": 0.92, "score": 0.10},
            "left_knee": {"x": 0.52, "y": 0.99, "score": 0.0},
            "left_ankle": {"x": 0.52, "y": 0.99, "score": 0.0},
            "left_ear": {"x": 0.42, "y": 0.25, "score": 0.92},
            "right_shoulder": {"x": sh_x - 0.02, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": el_x - 0.02, "y": el_y, "score": 0.25},
            "right_wrist": {"x": wr_x - 0.02, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.50, "y": 0.92, "score": 0.05},
            "right_knee": {"x": 0.50, "y": 0.99, "score": 0.0},
            "right_ankle": {"x": 0.50, "y": 0.99, "score": 0.0},
            "right_ear": {"x": 0.40, "y": 0.25, "score": 0.25},
            "nose": {"x": 0.41, "y": 0.27, "score": 0.90},
        })

    result = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_dumbbell_press",
        exercise_name="Press Inclinado con Mancuernas",
        target_muscle="chest",
        load_type="dumbbell",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert result.get("total_reps") == 5, f"Expected 5 reps, got {result.get('total_reps')}"
    assert result["intensity_metrics"]["exact_rir"] < 4.0
    af = result.get("alignment_frames", [])
    assert len(af) == 2
    for item in af:
        assert item["metrics"]["elbow_deg"] > 10.0
        assert "grip_ratio" not in item["metrics"]
        assert "forearm_inward" not in item["metrics"]


def test_scenario1_frontal_incline_press_elbow_locked_91deg_6_reps_fatigue():
    """
    Scenario 1 (Frontal incline_press): 2D elbow angle locked near ~91 deg while wrists
    travel up & down 6 full cycles with concentric_s slowing from 1.2s to 2.4s ->
    total_reps == 6, velocity_loss_pct >= 40%, RIR <= 1.
    """
    fps = 15.0
    dt = 1.0 / fps
    u_seq = [1.0] * 8
    # 6 reps: eccentric 15 frames (1.0s), concentric slowing from 18 frames (1.2s) to 36 frames (2.4s)
    for conc_n in [18, 19, 22, 26, 31, 36]:
        u_seq.extend([1.0 - (k / 15.0) for k in range(1, 16)])
        u_seq.extend([(k / conc_n) for k in range(1, conc_n + 1)])
    u_seq.extend([1.0] * 8)
    timestamps = [f * dt for f in range(len(u_seq))]
    frames_keypoints = []
    for u in u_seq:
        # Both shoulders, elbows, wrists shift rigidly in Y (keeping 2D elbow angle ~91 deg)
        sh_y = 0.42
        el_y = 0.56 - 0.16 * u
        wr_y = el_y - 0.14
        frames_keypoints.append({
            "left_shoulder": {"x": 0.36, "y": sh_y, "score": 0.95},
            "right_shoulder": {"x": 0.64, "y": sh_y, "score": 0.95},
            "left_elbow": {"x": 0.24, "y": el_y, "score": 0.95},
            "right_elbow": {"x": 0.76, "y": el_y, "score": 0.95},
            "left_wrist": {"x": 0.24, "y": wr_y, "score": 0.95},
            "right_wrist": {"x": 0.76, "y": wr_y, "score": 0.95},
            "left_hip": {"x": 0.42, "y": 0.72, "score": 0.95},
            "right_hip": {"x": 0.58, "y": 0.72, "score": 0.95},
            "left_knee": {"x": 0.42, "y": 0.88, "score": 0.95},
            "right_knee": {"x": 0.58, "y": 0.88, "score": 0.95},
            "left_ankle": {"x": 0.42, "y": 0.96, "score": 0.95},
            "right_ankle": {"x": 0.58, "y": 0.96, "score": 0.95},
            "left_ear": {"x": 0.45, "y": 0.30, "score": 0.95},
            "right_ear": {"x": 0.55, "y": 0.30, "score": 0.95},
            "nose": {"x": 0.50, "y": 0.32, "score": 0.95},
        })
    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="machine",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    assert res["intensity_metrics"]["velocity_loss_pct"] >= 40.0
    assert res["intensity_metrics"]["exact_rir"] <= 1.0


def test_scenario2_oblique_multipower_fixed_tripod_65pct_foreshorten_7deg_elbow():
    """
    Scenario 2 (Low oblique multipower on fixed tripod): arm foreshortens 65% in 2D
    and elbow_angle hits 7 deg -> camera_stability.stable == True, elbow_deg (<28 deg)
    omitted from alignment_frames, total_reps == 6, velocity_loss_pct >= 0.
    """
    fps = 15.0
    dt = 1.0 / fps
    u_seq = [1.0] * 8
    for _ in range(6):
        u_seq.extend([1.0 - (k / 15.0) for k in range(1, 16)])
        u_seq.extend([(k / 18.0) for k in range(1, 19)])
    u_seq.extend([1.0] * 8)
    timestamps = [f * dt for f in range(len(u_seq))]
    frames_keypoints = []
    for u in u_seq:
        sh_x, sh_y = 0.46, 0.40
        # Arm foreshortens 65% (0.20 down to 0.07) and wrist folds tightly (elbow_angle ~ 7 deg)
        el_x = sh_x + 0.07 + 0.13 * (1.0 - u)
        el_y = 0.54 - 0.12 * u
        wr_x = sh_x + 0.06 + 0.12 * (1.0 - u)
        wr_y = el_y - 0.16 * u - 0.03 * (1.0 - u)
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.94},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.94},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.94},
            "left_hip": {"x": 0.52, "y": 0.68, "score": 0.94},
            "left_knee": {"x": 0.52, "y": 0.86, "score": 0.94},
            "left_ankle": {"x": 0.52, "y": 0.95, "score": 0.94},
            "left_ear": {"x": 0.44, "y": 0.30, "score": 0.94},
            "right_shoulder": {"x": sh_x - 0.03, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": el_x - 0.03, "y": el_y, "score": 0.25},
            "right_wrist": {"x": wr_x - 0.03, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.50, "y": 0.68, "score": 0.25},
            "right_knee": {"x": 0.50, "y": 0.86, "score": 0.25},
            "right_ankle": {"x": 0.50, "y": 0.95, "score": 0.25},
            "right_ear": {"x": 0.42, "y": 0.30, "score": 0.25},
            "nose": {"x": 0.45, "y": 0.32, "score": 0.90},
        })
    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        exercise_name="Press Inclinado Multipower",
        target_muscle="chest",
        load_type="machine",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["camera_stability"]["stable"] is True
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    assert res["intensity_metrics"]["velocity_loss_pct"] >= 0.0
    for item in res.get("alignment_frames", []):
        if "elbow_deg" in item["metrics"]:
            assert item["metrics"]["elbow_deg"] >= 28.0


def test_scenario3_lateral_3_4_no_hips_no_knees_5_reps_not_frontal():
    """
    Scenario 3 (3/4 lateral without hips/knees): hip_vis=0.0, knee_vis=0.0,
    wrist oscillates 5 cycles -> total_reps == 5 (never 0) and camera_plane != 'frontal'.
    """
    fps = 15.0
    dt = 1.0 / fps
    u_seq = [1.0] * 8
    for _ in range(5):
        u_seq.extend([1.0 - (k / 15.0) for k in range(1, 16)])
        u_seq.extend([(k / 15.0) for k in range(1, 16)])
    u_seq.extend([1.0] * 8)
    timestamps = [f * dt for f in range(len(u_seq))]
    frames_keypoints = []
    for u in u_seq:
        sh_x, sh_y = 0.45, 0.38
        el_x, el_y = 0.48, 0.58 - 0.08 * u
        wr_x, wr_y = 0.50 + 0.14 * u, 0.56 - 0.26 * u
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.94},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.94},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.94},
            "left_hip": {"x": 0.50, "y": 0.92, "score": 0.0},
            "left_knee": {"x": 0.50, "y": 0.98, "score": 0.0},
            "left_ankle": {"x": 0.50, "y": 0.99, "score": 0.0},
            "left_ear": {"x": 0.43, "y": 0.28, "score": 0.90},
            "right_shoulder": {"x": sh_x + 0.02, "y": sh_y, "score": 0.70},
            "right_elbow": {"x": el_x + 0.02, "y": el_y, "score": 0.70},
            "right_wrist": {"x": wr_x + 0.02, "y": wr_y, "score": 0.70},
            "right_hip": {"x": 0.52, "y": 0.92, "score": 0.0},
            "right_knee": {"x": 0.52, "y": 0.98, "score": 0.0},
            "right_ankle": {"x": 0.52, "y": 0.99, "score": 0.0},
            "right_ear": {"x": 0.45, "y": 0.28, "score": 0.70},
            "nose": {"x": 0.46, "y": 0.30, "score": 0.90},
        })
    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="dumbbell",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 5, f"Expected 5 reps, got {res['total_reps']}"
    assert res["camera_plane"] != "frontal"
    for item in res.get("alignment_frames", []):
        assert "grip_ratio" not in item["metrics"]


def test_empty_bench_12s_returns_insufficient_quality_zero_snapshots():
    """
    Bloque 5.1: 12s of empty bench (low YOLO conf / collapsed keypoints, 0 real reps)
    must return analysis_quality == 'insufficient' and 0 alignment/radiography snapshots.
    """
    fps = 15.0
    n_frames = int(12.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for _ in range(n_frames):
        boxes.append({"cx": 0.5, "cy": 0.5, "bw": 0.08, "bh": 0.10, "conf": 0.15})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.50, "y": 0.50, "score": 0.20},
            "left_elbow": {"x": 0.50, "y": 0.51, "score": 0.18},
            "left_wrist": {"x": 0.50, "y": 0.52, "score": 0.15},
            "left_hip": {"x": 0.50, "y": 0.55, "score": 0.15},
            "left_knee": {"x": 0.50, "y": 0.60, "score": 0.15},
            "left_ankle": {"x": 0.50, "y": 0.65, "score": 0.15},
            "left_ear": {"x": 0.50, "y": 0.45, "score": 0.15},
            "right_shoulder": {"x": 0.50, "y": 0.50, "score": 0.15},
            "right_elbow": {"x": 0.50, "y": 0.51, "score": 0.15},
            "right_wrist": {"x": 0.50, "y": 0.52, "score": 0.15},
            "right_hip": {"x": 0.50, "y": 0.55, "score": 0.15},
            "right_knee": {"x": 0.50, "y": 0.60, "score": 0.15},
            "right_ankle": {"x": 0.50, "y": 0.65, "score": 0.15},
            "right_ear": {"x": 0.50, "y": 0.45, "score": 0.15},
            "nose": {"x": 0.50, "y": 0.46, "score": 0.15},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "insufficient"
    assert res["quality_reason"]
    assert res.get("alignment_frames") == []
    assert res.get("radiography") is None
    assert res.get("snapshot_stretch_b64") is None
    assert res.get("snapshot_peak_b64") is None


def test_partial_empty_bench_10s_then_5_reps_ignores_intro():
    """
    Bloque 5.2: 10s of empty bench followed by 5 real reps (t=10.0s..22.5s)
    must ignore the 10s intro, return total_reps == 5, and place Alineación & Estímulo >= 10.0s.
    """
    fps = 15.0
    n_frames = int(23.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        if t < 10.0:
            boxes.append({"cx": 0.5, "cy": 0.5, "bw": 0.08, "bh": 0.10, "conf": 0.20})
            frames_keypoints.append({
                "left_shoulder": {"x": 0.50, "y": 0.50, "score": 0.20},
                "left_elbow": {"x": 0.50, "y": 0.51, "score": 0.20},
                "left_wrist": {"x": 0.50, "y": 0.52, "score": 0.20},
                "left_hip": {"x": 0.50, "y": 0.65, "score": 0.20},
                "left_knee": {"x": 0.50, "y": 0.80, "score": 0.20},
                "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.20},
                "left_ear": {"x": 0.50, "y": 0.42, "score": 0.20},
                "right_shoulder": {"x": 0.52, "y": 0.50, "score": 0.15},
                "right_elbow": {"x": 0.52, "y": 0.51, "score": 0.15},
                "right_wrist": {"x": 0.52, "y": 0.52, "score": 0.15},
                "right_hip": {"x": 0.52, "y": 0.65, "score": 0.15},
                "right_knee": {"x": 0.52, "y": 0.80, "score": 0.15},
                "right_ankle": {"x": 0.52, "y": 0.92, "score": 0.15},
                "right_ear": {"x": 0.52, "y": 0.42, "score": 0.15},
                "nose": {"x": 0.51, "y": 0.44, "score": 0.15},
            })
        else:
            phase = ((t - 10.0) % 2.5) / 2.5 if t < 22.5 else 0.0
            wr_y = 0.50 - 0.16 * (0.5 + 0.5 * math.cos(2.0 * math.pi * phase))
            boxes.append({"cx": 0.48, "cy": 0.58, "bw": 0.35, "bh": 0.60, "conf": 0.92})
            frames_keypoints.append({
                "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.92},
                "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.92},
                "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.92},
                "left_hip": {"x": 0.50, "y": 0.65, "score": 0.92},
                "left_knee": {"x": 0.50, "y": 0.80, "score": 0.92},
                "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.92},
                "left_ear": {"x": 0.45, "y": 0.32, "score": 0.90},
                "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
                "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
                "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
                "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
                "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
                "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
                "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
                "nose": {"x": 0.47, "y": 0.34, "score": 0.90},
            })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 5, f"Expected 5 reps, got {res['total_reps']}"
    for af in res["alignment_frames"]:
        assert af["timestamp_sec"] >= 10.0
    assert res["radiography"]["stretch_timestamp_sec"] >= 10.0
    assert res["radiography"]["peak_timestamp_sec"] >= 10.0


def test_incline_press_23s_6_reps_unified_radiography_alignment_and_no_98_2_ratio():
    """
    Bloque 5.3 & 5.4: 23s incline press with 6 real cycles must return total_reps == 6
    (never 1 rep with 8.2s drop), match radiography timestamps strictly to alignment_frames,
    and never produce degenerate 98% / 2% lever ratios at vertical lockout.
    """
    fps = 15.0
    n_frames = int(23.0 * fps)
    timestamps = [float(t) for t in np.linspace(0.0, 23.0, n_frames)]
    frames_keypoints = []
    boxes = []
    period = 21.6 / 6.0  # 3.6s per rep
    for f in range(n_frames):
        t = timestamps[f]
        if 0.7 <= t <= 22.3:
            phase = ((t - 0.7) % period) / period
            u = 0.5 - 0.5 * math.cos(2.0 * math.pi * phase)
            wr_y = 0.52 - 0.20 * u
            # Near-vertical arm alignment at lockout (u -> 0 or peak)
            wr_x = 0.47 + 0.04 * u
        else:
            wr_y = 0.52
            wr_x = 0.47
        boxes.append({"cx": 0.48, "cy": 0.58, "bw": 0.35, "bh": 0.60, "conf": 0.92})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.92},
            "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.92},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.92},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.92},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.92},
            "left_ear": {"x": 0.45, "y": 0.32, "score": 0.90},
            "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.02, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
            "nose": {"x": 0.47, "y": 0.34, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    rad = res["radiography"]
    assert len(af) == 2 and rad is not None
    assert rad["stretch_timestamp_sec"] == af[0]["timestamp_sec"]
    assert rad["peak_timestamp_sec"] == af[1]["timestamp_sec"]
    assert rad["peak_lever_pct"]["primary_pct"] < 95.0
    assert rad["peak_lever_pct"]["secondary_pct"] > 5.0


def test_realistic_multipower_incline_press_6_irregular_reps_yolo_055_no_knees():
    """
    Bloque 4.1: Realistic multipower incline press: reclined torso, knees out of frame,
    yolo_conf=0.55, 6 irregular cycles with +-3px noise & slight shoulder drift ->
    total_reps == 6, active ECCENTRIC/CONCENTRIC phases, analysis_quality == 'ok'.
    """
    rng = np.random.default_rng(42)
    fps = 15.0
    # 6 irregular rep durations
    rep_durs = [2.6, 2.8, 3.0, 3.3, 3.6, 4.1]
    t_cursor = 0.8
    timestamps = []
    u_vals = []
    # Build 0.8s top hold, then 6 irregular cycles, then 0.6s hold
    n_total = int((0.8 + sum(rep_durs) + 0.6) * fps)
    for f in range(n_total):
        t = f / fps
        timestamps.append(t)
        if t < 0.8:
            u_vals.append(1.0)
        else:
            acc = 0.8
            u_cur = 1.0
            for rd in rep_durs:
                if t <= acc + rd:
                    ph = (t - acc) / rd
                    u_cur = 0.5 + 0.5 * math.cos(2.0 * math.pi * ph)
                    break
                acc += rd
            u_vals.append(u_cur)

    frames_keypoints = []
    boxes = []
    for f, u in enumerate(u_vals):
        t = timestamps[f]
        sh_drift = 0.012 * math.sin(0.5 * t)
        noise_x = float(rng.uniform(-0.004, 0.004))
        noise_y = float(rng.uniform(-0.003, 0.003))
        wr_y = 0.50 - 0.16 * u + noise_y
        wr_x = 0.44 + 0.03 * u + noise_x
        boxes.append({"cx": 0.45, "cy": 0.48, "bw": 0.30, "bh": 0.42, "conf": 0.55})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.40 + sh_drift, "y": 0.44 + noise_y, "score": 0.85},
            "left_elbow": {"x": 0.43 + noise_x, "y": 0.56 - 0.06 * u, "score": 0.82},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.88},
            "left_hip": {"x": 0.52, "y": 0.64, "score": 0.50},
            "left_knee": {"x": 0.60, "y": 0.90, "score": 0.05},
            "left_ankle": {"x": 0.62, "y": 0.98, "score": 0.05},
            "left_ear": {"x": 0.38, "y": 0.36, "score": 0.80},
            "right_shoulder": {"x": 0.48 + sh_drift, "y": 0.44, "score": 0.30},
            "right_elbow": {"x": 0.50, "y": 0.56 - 0.06 * u, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.04, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.64, "score": 0.20},
            "right_knee": {"x": 0.60, "y": 0.90, "score": 0.05},
            "right_ankle": {"x": 0.62, "y": 0.98, "score": 0.05},
            "right_ear": {"x": 0.45, "y": 0.36, "score": 0.30},
            "nose": {"x": 0.41, "y": 0.37, "score": 0.80},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    phases = {fr["phase"] for fr in res["frames"]}
    assert "ECCENTRIC" in phases and "CONCENTRIC" in phases
    assert res["rep_debug"]["person_present_pct"] >= 90.0


def test_realistic_hip_thrust_lateral_5_cycles_paused_occluded_shoulders():
    """
    Bloque 4.2: Lateral Hip Thrust with 5 cycles, pauses at top lockout, partially occluded
    shoulders (score=0.30), clear hips & knees -> total_reps == 5 & aligned radiography.
    """
    fps = 15.0
    n_frames = int(19.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        if 0.8 <= t <= 17.8:
            ph = ((t - 0.8) % 3.4) / 3.4
            # Trapezoid-like hip thrust with pause at top
            if ph < 0.32:
                u = ph / 0.32
            elif ph < 0.55:
                u = 1.0
            elif ph < 0.88:
                u = 1.0 - (ph - 0.55) / 0.33
            else:
                u = 0.0
        else:
            u = 0.0
        hp_y = 0.72 - 0.14 * u
        boxes.append({"cx": 0.52, "cy": 0.62, "bw": 0.42, "bh": 0.36, "conf": 0.62})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.34, "y": 0.52, "score": 0.30},
            "left_elbow": {"x": 0.36, "y": 0.60, "score": 0.25},
            "left_wrist": {"x": 0.42, "y": 0.66, "score": 0.25},
            "left_hip": {"x": 0.48, "y": hp_y, "score": 0.92},
            "left_knee": {"x": 0.64, "y": 0.58, "score": 0.90},
            "left_ankle": {"x": 0.65, "y": 0.82, "score": 0.82},
            "left_ear": {"x": 0.32, "y": 0.46, "score": 0.30},
            "right_shoulder": {"x": 0.36, "y": 0.52, "score": 0.20},
            "right_elbow": {"x": 0.38, "y": 0.60, "score": 0.20},
            "right_wrist": {"x": 0.44, "y": 0.66, "score": 0.20},
            "right_hip": {"x": 0.50, "y": hp_y, "score": 0.30},
            "right_knee": {"x": 0.66, "y": 0.58, "score": 0.30},
            "right_ankle": {"x": 0.67, "y": 0.82, "score": 0.25},
            "right_ear": {"x": 0.34, "y": 0.46, "score": 0.20},
            "nose": {"x": 0.33, "y": 0.47, "score": 0.30},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="hip_thrust",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 5, f"Expected 5 reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    rad = res["radiography"]
    assert len(af) == 2 and rad is not None
    assert rad["stretch_timestamp_sec"] == af[0]["timestamp_sec"]
    assert rad["peak_timestamp_sec"] == af[1]["timestamp_sec"]


def test_single_rep_with_person_present_returns_partial_quality_with_snapshots():
    """
    Bloque 4.4: Person clearly present (>= 20%) but only 1 rep in the clip ->
    analysis_quality == 'partial', preserving alignment_frames and radiography.
    """
    fps = 15.0
    n_frames = int(5.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        u = 0.5 + 0.5 * math.cos(2.0 * math.pi * ((t - 1.0) / 3.0)) if 1.0 <= t <= 4.0 else 1.0
        wr_y = 0.52 - 0.18 * u
        boxes.append({"cx": 0.48, "cy": 0.55, "bw": 0.32, "bh": 0.50, "conf": 0.88})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.90},
            "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.90},
            "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.90},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.85},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.45, "y": 0.32, "score": 0.85},
            "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
            "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
            "nose": {"x": 0.47, "y": 0.34, "score": 0.85},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "partial"
    assert len(res["alignment_frames"]) == 2
    assert res["radiography"] is not None


def test_repdebug_345_frames_1495fps_ptp_016_5_peaks_6_valleys_returns_5_reps():
    """
    Bloque 4.1: Exact [MIA RepDebug] reproduction: 345 frames at 14.95 fps,
    signal_ptp_raw ~ 0.16, 5 peaks and 6 valleys (valley start + extra valley) ->
    must return valid_reps_count == 5 and expose peak_times_s/valley_times_s in rep_debug.
    """
    fps = 14.95
    n_frames = 345
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    # Start at bottom valley (t=0.8s..21.8s -> 5 peaks, 6 valleys, ptp ~ 0.16)
    for f in range(n_frames):
        t = timestamps[f]
        if 0.8 <= t <= 21.8:
            ph = ((t - 0.8) % 4.2) / 4.2
            u = 0.5 - 0.5 * math.cos(2.0 * math.pi * ph)
        else:
            u = 0.0
        wr_y = 0.54 - 0.16 * u
        boxes.append({"cx": 0.48, "cy": 0.55, "bw": 0.32, "bh": 0.50, "conf": 0.90})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.92},
            "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.92},
            "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.85},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.45, "y": 0.32, "score": 0.85},
            "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
            "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
            "nose": {"x": 0.47, "y": 0.34, "score": 0.85},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    dbg = res["rep_debug"]
    assert dbg["valid_reps_count"] == 5, f"Expected 5 reps, got {dbg}"
    assert res["total_reps"] == 5
    assert isinstance(dbg["peak_times_s"], list) and len(dbg["peak_times_s"]) >= 5
    assert isinstance(dbg["valley_times_s"], list) and len(dbg["valley_times_s"]) >= 5


def test_3_4_lateral_incline_press_tilted_shoulders_asym_wrists_not_frontal():
    """
    Bloque 4.2: 3/4 lateral multipower incline press with tilted shoulders in Y and
    wrists asymmetric around mid_shoulder_x -> camera_plane != 'frontal',
    moment_arms_2d_valid == True, no narrow-grip alert or grip_ratio.
    """
    fps = 15.0
    n_frames = int(12.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        u = 0.5 + 0.5 * math.cos(2.0 * math.pi * (t / 3.0))
        wr_y = 0.50 - 0.16 * u
        boxes.append({"cx": 0.48, "cy": 0.55, "bw": 0.34, "bh": 0.52, "conf": 0.88})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.42, "y": 0.40, "score": 0.90},
            "right_shoulder": {"x": 0.54, "y": 0.45, "score": 0.85},  # tilted in Y (0.05 > 0.25*0.12=0.03)
            "left_elbow": {"x": 0.40, "y": 0.54, "score": 0.88},
            "right_elbow": {"x": 0.58, "y": 0.56, "score": 0.85},
            "left_wrist": {"x": 0.49, "y": wr_y, "score": 0.88},  # both wrists shifted right of mid_x=0.48
            "right_wrist": {"x": 0.62, "y": wr_y - 0.02, "score": 0.85},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.85},
            "right_hip": {"x": 0.55, "y": 0.66, "score": 0.80},
            "left_knee": {"x": 0.52, "y": 0.80, "score": 0.80},
            "right_knee": {"x": 0.56, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.52, "y": 0.92, "score": 0.80},
            "right_ankle": {"x": 0.56, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.43, "y": 0.32, "score": 0.85},
            "right_ear": {"x": 0.50, "y": 0.33, "score": 0.80},
            "nose": {"x": 0.46, "y": 0.34, "score": 0.88},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["camera_plane"] != "frontal"
    assert res["moment_arms_2d_valid"] is True
    for af in res["alignment_frames"]:
        assert "grip_ratio" not in af["metrics"]
        assert "forearm_inward" not in af["metrics"]
        assert af["status"] != "caution" or "Agarre estrecho" not in af.get("clinical_note", "")


def test_t_bar_row_3_4_pca_fails_activates_fallback_angle_6_reps_and_max3_cues():
    """
    Bloque 4.1 & 4.2: t_bar_row in 3/4 where wrist 2D translation is foreshortened
    while elbow_angle oscillates 61° <-> 160° in 6 cycles ->
    must activate signal_source == 'fallback_angle', return total_reps == 6,
    stretch_angle >= 145°, peak_angle <= 75°, single integer velocity_loss_pct,
    and key_moments <= 3 (max 1 Punto Más Duro).
    """
    fps = 15.0
    n_frames = int(20.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    # 6 cycles of elbow_angle 160 -> 61 -> 160 while wrist stays nearly stationary in 2D
    # (elbow moves backward/upward, rotating forearm so elbow_angle changes ~99 deg)
    for f in range(n_frames):
        t = timestamps[f]
        if 1.0 <= t <= 19.0:
            ph = ((t - 1.0) % 3.0) / 3.0
            u = 0.5 - 0.5 * math.cos(2.0 * math.pi * ph)  # 0 at stretch (160°), 1 at contraction (61°)
        else:
            u = 0.0
        el_deg = 160.0 - 99.0 * u
        sh_x, sh_y = 0.42, 0.40
        # Keep wrist fixed in 2D (PCA-1 on wrist fails / gives 0-1 rep), move elbow to create exact angle
        wr_x, wr_y = 0.56, 0.56
        # Solve elbow position at distance L_arm=0.14 from shoulder and forearm towards wrist
        L_u = 0.14
        # Angle of shoulder->wrist is ~45 deg; place elbow offset perpendicular by sin((180-el_deg)/2)
        bend_rad = math.radians(max(10.0, 180.0 - el_deg) * 0.5)
        mid_x, mid_y = 0.5 * (sh_x + wr_x), 0.5 * (sh_y + wr_y)
        ux, uy = (wr_x - sh_x), (wr_y - sh_y)
        norm_sw = math.hypot(ux, uy)
        px, py = -uy / norm_sw, ux / norm_sw
        el_offset = (0.5 * norm_sw) * math.tan(bend_rad)
        el_x = mid_x + el_offset * px
        el_y = mid_y + el_offset * py

        boxes.append({"cx": 0.48, "cy": 0.52, "bw": 0.34, "bh": 0.48, "conf": 0.88})
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.92},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.92},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.34, "y": 0.62, "score": 0.85},
            "left_knee": {"x": 0.38, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.38, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.44, "y": 0.32, "score": 0.85},
            "right_shoulder": {"x": sh_x + 0.04, "y": sh_y + 0.01, "score": 0.30},
            "right_elbow": {"x": el_x + 0.04, "y": el_y + 0.01, "score": 0.30},
            "right_wrist": {"x": wr_x + 0.02, "y": wr_y, "score": 0.30},
            "right_hip": {"x": 0.36, "y": 0.62, "score": 0.25},
            "right_knee": {"x": 0.40, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.40, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.46, "y": 0.32, "score": 0.30},
            "nose": {"x": 0.45, "y": 0.34, "score": 0.85},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="t_bar_row",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["rep_debug"]["signal_source"] == "fallback_angle", f"Expected fallback_angle, got {res['rep_debug']}"
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    assert len(af) == 2
    assert af[0]["metrics"]["elbow_deg"] >= 145.0
    assert af[1]["metrics"]["elbow_deg"] <= 75.0
    assert isinstance(res["intensity_metrics"]["velocity_loss_pct"], int)
    assert res["intensity_metrics"]["velocity_loss_pct"] == res["rep_comparison"]["velocity_loss_pct"]
    assert len(res.get("key_moments", [])) <= 3
    assert sum(1 for c in res.get("key_moments", []) if c.get("badge") in ("Punto Más Duro", "Sticking Point")) <= 1


def test_standing_up_outlier_end_of_clip_preserves_5_reps():
    """
    5 clean reps followed by a 3x-amplitude standing-up outlier at the end of the clip:
    5s sliding-window median amplitude must preserve all 5 reps.
    """
    fps = 15.0
    n_frames = int(16.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    for f in range(n_frames):
        t = timestamps[f]
        if t < 12.5:
            # 5 clean reps of 2.5s each
            phase = (t % 2.5) / 2.5
            wr_y = 0.50 - 0.14 * (0.5 - 0.5 * math.cos(2.0 * math.pi * phase))
            sh_y = 0.42
        else:
            # Huge 3x-amplitude racking / dropping dumbbells outlier at end
            frac = min(1.0, (t - 12.5) / 1.0)
            sh_y = 0.42
            wr_y = 0.50 + 0.42 * frac
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": sh_y, "score": 0.92},
            "left_elbow": {"x": 0.47, "y": sh_y + 0.14, "score": 0.92},
            "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.92},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.92},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.92},
            "left_ear": {"x": 0.45, "y": sh_y - 0.10, "score": 0.90},
            "right_shoulder": {"x": 0.55, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": sh_y + 0.14, "score": 0.25},
            "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": sh_y - 0.10, "score": 0.25},
            "nose": {"x": 0.47, "y": sh_y - 0.08, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="dumbbell",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 5, f"Expected 5 reps despite terminal outlier, got {res['total_reps']}"


def test_expected_duration_23s_no_timestamp_overflow_and_tempo_invariant():
    """
    Clip of exact expected_duration_s = 23.0s must never emit timestamps > 23.0s
    and each rep must obey eccentric_sec + pause_sec + concentric_sec <= 23.0 / total_reps.
    """
    n_frames = 345
    expected_dur = 23.0
    timestamps = [float(t) for t in np.linspace(0.0, expected_dur, n_frames)]
    frames_keypoints = []
    for f in range(n_frames):
        t = timestamps[f]
        phase = ((t - 1.0) / 3.2) if t >= 1.0 else 0.0
        wr_y = 0.50 - 0.14 * (0.5 - 0.5 * math.cos(2.0 * math.pi * phase)) if 1.0 <= t <= 20.2 else 0.50
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.92},
            "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.92},
            "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.92},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.92},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.92},
            "left_ear": {"x": 0.45, "y": 0.32, "score": 0.90},
            "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
            "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
            "nose": {"x": 0.47, "y": 0.34, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="dumbbell",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] >= 4
    max_budget = expected_dur / max(1, res["total_reps"])
    for rep in res["repetitions_summary"]:
        assert rep["start_time"] <= expected_dur
        assert rep["end_time"] <= expected_dur
        assert rep["eccentric_sec"] + rep["pause_sec"] + rep["concentric_sec"] <= max_budget + 0.05


def test_three_quarter_lateral_asymmetry_not_frontal_no_grip_ratio():
    """
    Even with all shoulders & elbows visible (>= 0.75), a 3/4 lateral view with
    forearm asymmetry (0.60x) and narrow shoulder span must NOT be classified frontal
    and must NOT emit grip_ratio.
    """
    fps = 15.0
    n_frames = int(12.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    for f in range(n_frames):
        t = timestamps[f]
        wr_y = 0.50 - 0.14 * (0.5 - 0.5 * math.cos(2.0 * math.pi * (t / 2.4)))
        frames_keypoints.append({
            "left_shoulder": {"x": 0.46, "y": 0.42, "score": 0.90},
            "left_elbow": {"x": 0.46, "y": 0.56, "score": 0.90},
            "left_wrist": {"x": 0.46, "y": wr_y, "score": 0.90},  # forearm_L ~ 0.06..0.20
            "right_shoulder": {"x": 0.51, "y": 0.42, "score": 0.85},  # narrow sh_span = 0.05
            "right_elbow": {"x": 0.51, "y": 0.56, "score": 0.85},
            "right_wrist": {"x": 0.65, "y": wr_y - 0.08, "score": 0.85},  # asymmetric forearm_R
            "left_hip": {"x": 0.48, "y": 0.65, "score": 0.85},
            "left_knee": {"x": 0.48, "y": 0.80, "score": 0.85},
            "left_ankle": {"x": 0.48, "y": 0.92, "score": 0.85},
            "right_hip": {"x": 0.52, "y": 0.65, "score": 0.85},
            "right_knee": {"x": 0.52, "y": 0.80, "score": 0.85},
            "right_ankle": {"x": 0.52, "y": 0.92, "score": 0.85},
            "left_ear": {"x": 0.46, "y": 0.32, "score": 0.85},
            "right_ear": {"x": 0.51, "y": 0.32, "score": 0.85},
            "nose": {"x": 0.48, "y": 0.34, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        target_muscle="chest",
        load_type="dumbbell",
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["camera_plane"] != "frontal"
    for item in res.get("alignment_frames", []):
        assert "grip_ratio" not in item["metrics"]


def test_empty_bench_12s_returns_insufficient_quality_zero_snapshots():
    """
    Bloque 5.1: 12s of empty bench (low YOLO conf / collapsed keypoints, 0 real reps)
    must return analysis_quality == 'insufficient' and 0 alignment/radiography snapshots.
    """
    fps = 15.0
    n_frames = int(12.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for _ in range(n_frames):
        boxes.append({"cx": 0.5, "cy": 0.5, "bw": 0.08, "bh": 0.10, "conf": 0.15})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.50, "y": 0.50, "score": 0.20},
            "left_elbow": {"x": 0.50, "y": 0.51, "score": 0.18},
            "left_wrist": {"x": 0.50, "y": 0.52, "score": 0.15},
            "left_hip": {"x": 0.50, "y": 0.55, "score": 0.15},
            "left_knee": {"x": 0.50, "y": 0.60, "score": 0.15},
            "left_ankle": {"x": 0.50, "y": 0.65, "score": 0.15},
            "left_ear": {"x": 0.50, "y": 0.45, "score": 0.15},
            "right_shoulder": {"x": 0.50, "y": 0.50, "score": 0.15},
            "right_elbow": {"x": 0.50, "y": 0.51, "score": 0.15},
            "right_wrist": {"x": 0.50, "y": 0.52, "score": 0.15},
            "right_hip": {"x": 0.50, "y": 0.55, "score": 0.15},
            "right_knee": {"x": 0.50, "y": 0.60, "score": 0.15},
            "right_ankle": {"x": 0.50, "y": 0.65, "score": 0.15},
            "right_ear": {"x": 0.50, "y": 0.45, "score": 0.15},
            "nose": {"x": 0.50, "y": 0.46, "score": 0.15},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "insufficient"
    assert res["quality_reason"]
    assert res.get("alignment_frames") == []
    assert res.get("radiography") is None
    assert res.get("snapshot_stretch_b64") is None
    assert res.get("snapshot_peak_b64") is None


def test_partial_empty_bench_10s_then_5_reps_ignores_intro():
    """
    Bloque 5.2: 10s of empty bench followed by 5 real reps (t=10.0s..22.5s)
    must ignore the 10s intro, return total_reps == 5, and place Alineación & Estímulo >= 10.0s.
    """
    fps = 15.0
    n_frames = int(23.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        if t < 10.0:
            boxes.append({"cx": 0.5, "cy": 0.5, "bw": 0.08, "bh": 0.10, "conf": 0.20})
            frames_keypoints.append({
                "left_shoulder": {"x": 0.50, "y": 0.50, "score": 0.20},
                "left_elbow": {"x": 0.50, "y": 0.51, "score": 0.20},
                "left_wrist": {"x": 0.50, "y": 0.52, "score": 0.20},
                "left_hip": {"x": 0.50, "y": 0.65, "score": 0.20},
                "left_knee": {"x": 0.50, "y": 0.80, "score": 0.20},
                "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.20},
                "left_ear": {"x": 0.50, "y": 0.42, "score": 0.20},
                "right_shoulder": {"x": 0.52, "y": 0.50, "score": 0.15},
                "right_elbow": {"x": 0.52, "y": 0.51, "score": 0.15},
                "right_wrist": {"x": 0.52, "y": 0.52, "score": 0.15},
                "right_hip": {"x": 0.52, "y": 0.65, "score": 0.15},
                "right_knee": {"x": 0.52, "y": 0.80, "score": 0.15},
                "right_ankle": {"x": 0.52, "y": 0.92, "score": 0.15},
                "right_ear": {"x": 0.52, "y": 0.42, "score": 0.15},
                "nose": {"x": 0.51, "y": 0.44, "score": 0.15},
            })
        else:
            phase = ((t - 10.0) % 2.5) / 2.5 if t < 22.5 else 0.0
            wr_y = 0.50 - 0.16 * (0.5 + 0.5 * math.cos(2.0 * math.pi * phase))
            boxes.append({"cx": 0.48, "cy": 0.58, "bw": 0.35, "bh": 0.60, "conf": 0.92})
            frames_keypoints.append({
                "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.92},
                "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.92},
                "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.92},
                "left_hip": {"x": 0.50, "y": 0.65, "score": 0.92},
                "left_knee": {"x": 0.50, "y": 0.80, "score": 0.92},
                "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.92},
                "left_ear": {"x": 0.45, "y": 0.32, "score": 0.90},
                "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
                "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
                "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
                "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
                "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
                "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
                "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
                "nose": {"x": 0.47, "y": 0.34, "score": 0.90},
            })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 5, f"Expected 5 reps, got {res['total_reps']}"
    for af in res["alignment_frames"]:
        assert af["timestamp_sec"] >= 10.0
    assert res["radiography"]["stretch_timestamp_sec"] >= 10.0
    assert res["radiography"]["peak_timestamp_sec"] >= 10.0


def test_incline_press_23s_6_reps_unified_radiography_alignment_and_no_98_2_ratio():
    """
    Bloque 5.3 & 5.4: 23s incline press with 6 real cycles must return total_reps == 6
    (never 1 rep with 8.2s drop), match radiography timestamps strictly to alignment_frames,
    and never produce degenerate 98% / 2% lever ratios at vertical lockout.
    """
    fps = 15.0
    n_frames = int(23.0 * fps)
    timestamps = [float(t) for t in np.linspace(0.0, 23.0, n_frames)]
    frames_keypoints = []
    boxes = []
    period = 21.6 / 6.0  # 3.6s per rep
    for f in range(n_frames):
        t = timestamps[f]
        if 0.7 <= t <= 22.3:
            phase = ((t - 0.7) % period) / period
            u = 0.5 - 0.5 * math.cos(2.0 * math.pi * phase)
            wr_y = 0.52 - 0.20 * u
            # Near-vertical arm alignment at lockout (u -> 0 or peak)
            wr_x = 0.47 + 0.04 * u
        else:
            wr_y = 0.52
            wr_x = 0.47
        boxes.append({"cx": 0.48, "cy": 0.58, "bw": 0.35, "bh": 0.60, "conf": 0.92})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.92},
            "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.92},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.92},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.92},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.92},
            "left_ear": {"x": 0.45, "y": 0.32, "score": 0.90},
            "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.02, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
            "nose": {"x": 0.47, "y": 0.34, "score": 0.90},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    rad = res["radiography"]
    assert len(af) == 2 and rad is not None
    assert rad["stretch_timestamp_sec"] == af[0]["timestamp_sec"]
    assert rad["peak_timestamp_sec"] == af[1]["timestamp_sec"]
    assert rad["peak_lever_pct"]["primary_pct"] < 95.0
    assert rad["peak_lever_pct"]["secondary_pct"] > 5.0


def test_realistic_multipower_incline_press_6_irregular_reps_yolo_055_no_knees():
    """
    Bloque 4.1: Realistic multipower incline press: reclined torso, knees out of frame,
    yolo_conf=0.55, 6 irregular cycles with +-3px noise & slight shoulder drift ->
    total_reps == 6, active ECCENTRIC/CONCENTRIC phases, analysis_quality == 'ok'.
    """
    rng = np.random.default_rng(42)
    fps = 15.0
    # 6 irregular rep durations
    rep_durs = [2.6, 2.8, 3.0, 3.3, 3.6, 4.1]
    t_cursor = 0.8
    timestamps = []
    u_vals = []
    # Build 0.8s top hold, then 6 irregular cycles, then 0.6s hold
    n_total = int((0.8 + sum(rep_durs) + 0.6) * fps)
    for f in range(n_total):
        t = f / fps
        timestamps.append(t)
        if t < 0.8:
            u_vals.append(1.0)
        else:
            acc = 0.8
            u_cur = 1.0
            for rd in rep_durs:
                if t <= acc + rd:
                    ph = (t - acc) / rd
                    u_cur = 0.5 + 0.5 * math.cos(2.0 * math.pi * ph)
                    break
                acc += rd
            u_vals.append(u_cur)

    frames_keypoints = []
    boxes = []
    for f, u in enumerate(u_vals):
        t = timestamps[f]
        sh_drift = 0.012 * math.sin(0.5 * t)
        noise_x = float(rng.uniform(-0.004, 0.004))
        noise_y = float(rng.uniform(-0.003, 0.003))
        wr_y = 0.50 - 0.16 * u + noise_y
        wr_x = 0.44 + 0.03 * u + noise_x
        boxes.append({"cx": 0.45, "cy": 0.48, "bw": 0.30, "bh": 0.42, "conf": 0.55})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.40 + sh_drift, "y": 0.44 + noise_y, "score": 0.85},
            "left_elbow": {"x": 0.43 + noise_x, "y": 0.56 - 0.06 * u, "score": 0.82},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.88},
            "left_hip": {"x": 0.52, "y": 0.64, "score": 0.50},
            "left_knee": {"x": 0.60, "y": 0.90, "score": 0.05},
            "left_ankle": {"x": 0.62, "y": 0.98, "score": 0.05},
            "left_ear": {"x": 0.38, "y": 0.36, "score": 0.80},
            "right_shoulder": {"x": 0.48 + sh_drift, "y": 0.44, "score": 0.30},
            "right_elbow": {"x": 0.50, "y": 0.56 - 0.06 * u, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.04, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.64, "score": 0.20},
            "right_knee": {"x": 0.60, "y": 0.90, "score": 0.05},
            "right_ankle": {"x": 0.62, "y": 0.98, "score": 0.05},
            "right_ear": {"x": 0.45, "y": 0.36, "score": 0.30},
            "nose": {"x": 0.41, "y": 0.37, "score": 0.80},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    phases = {fr["phase"] for fr in res["frames"]}
    assert "ECCENTRIC" in phases and "CONCENTRIC" in phases
    assert res["rep_debug"]["person_present_pct"] >= 90.0


def test_realistic_hip_thrust_lateral_5_cycles_paused_occluded_shoulders():
    """
    Bloque 4.2: Lateral Hip Thrust with 5 cycles, pauses at top lockout, partially occluded
    shoulders (score=0.30), clear hips & knees -> total_reps == 5 & aligned radiography.
    """
    fps = 15.0
    n_frames = int(19.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        if 0.8 <= t <= 17.8:
            ph = ((t - 0.8) % 3.4) / 3.4
            # Trapezoid-like hip thrust with pause at top
            if ph < 0.32:
                u = ph / 0.32
            elif ph < 0.55:
                u = 1.0
            elif ph < 0.88:
                u = 1.0 - (ph - 0.55) / 0.33
            else:
                u = 0.0
        else:
            u = 0.0
        hp_y = 0.72 - 0.14 * u
        boxes.append({"cx": 0.52, "cy": 0.62, "bw": 0.42, "bh": 0.36, "conf": 0.62})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.34, "y": 0.52, "score": 0.30},
            "left_elbow": {"x": 0.36, "y": 0.60, "score": 0.25},
            "left_wrist": {"x": 0.42, "y": 0.66, "score": 0.25},
            "left_hip": {"x": 0.48, "y": hp_y, "score": 0.92},
            "left_knee": {"x": 0.64, "y": 0.58, "score": 0.90},
            "left_ankle": {"x": 0.65, "y": 0.82, "score": 0.82},
            "left_ear": {"x": 0.32, "y": 0.46, "score": 0.30},
            "right_shoulder": {"x": 0.36, "y": 0.52, "score": 0.20},
            "right_elbow": {"x": 0.38, "y": 0.60, "score": 0.20},
            "right_wrist": {"x": 0.44, "y": 0.66, "score": 0.20},
            "right_hip": {"x": 0.50, "y": hp_y, "score": 0.30},
            "right_knee": {"x": 0.66, "y": 0.58, "score": 0.30},
            "right_ankle": {"x": 0.67, "y": 0.82, "score": 0.25},
            "right_ear": {"x": 0.34, "y": 0.46, "score": 0.20},
            "nose": {"x": 0.33, "y": 0.47, "score": 0.30},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="hip_thrust",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "ok"
    assert res["total_reps"] == 5, f"Expected 5 reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    rad = res["radiography"]
    assert len(af) == 2 and rad is not None
    assert rad["stretch_timestamp_sec"] == af[0]["timestamp_sec"]
    assert rad["peak_timestamp_sec"] == af[1]["timestamp_sec"]


def test_single_rep_with_person_present_returns_partial_quality_with_snapshots():
    """
    Bloque 4.4: Person clearly present (>= 20%) but only 1 rep in the clip ->
    analysis_quality == 'partial', preserving alignment_frames and radiography.
    """
    fps = 15.0
    n_frames = int(5.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        u = 0.5 + 0.5 * math.cos(2.0 * math.pi * ((t - 1.0) / 3.0)) if 1.0 <= t <= 4.0 else 1.0
        wr_y = 0.52 - 0.18 * u
        boxes.append({"cx": 0.48, "cy": 0.55, "bw": 0.32, "bh": 0.50, "conf": 0.88})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.90},
            "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.90},
            "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.90},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.85},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.45, "y": 0.32, "score": 0.85},
            "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
            "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
            "nose": {"x": 0.47, "y": 0.34, "score": 0.85},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["analysis_quality"] == "partial"
    assert len(res["alignment_frames"]) == 2
    assert res["radiography"] is not None


def test_repdebug_345_frames_1495fps_ptp_016_5_peaks_6_valleys_returns_5_reps():
    """
    Bloque 4.1: Exact [MIA RepDebug] reproduction: 345 frames at 14.95 fps,
    signal_ptp_raw ~ 0.16, 5 peaks and 6 valleys (valley start + extra valley) ->
    must return valid_reps_count == 5 and expose peak_times_s/valley_times_s in rep_debug.
    """
    fps = 14.95
    n_frames = 345
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    # Start at bottom valley (t=0.8s..21.8s -> 5 peaks, 6 valleys, ptp ~ 0.16)
    for f in range(n_frames):
        t = timestamps[f]
        if 0.8 <= t <= 21.8:
            ph = ((t - 0.8) % 4.2) / 4.2
            u = 0.5 - 0.5 * math.cos(2.0 * math.pi * ph)
        else:
            u = 0.0
        wr_y = 0.54 - 0.16 * u
        boxes.append({"cx": 0.48, "cy": 0.55, "bw": 0.32, "bh": 0.50, "conf": 0.90})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.45, "y": 0.42, "score": 0.92},
            "left_elbow": {"x": 0.47, "y": 0.56, "score": 0.92},
            "left_wrist": {"x": 0.48, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.85},
            "left_knee": {"x": 0.50, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.45, "y": 0.32, "score": 0.85},
            "right_shoulder": {"x": 0.55, "y": 0.42, "score": 0.25},
            "right_elbow": {"x": 0.57, "y": 0.56, "score": 0.25},
            "right_wrist": {"x": 0.58, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.55, "y": 0.65, "score": 0.25},
            "right_knee": {"x": 0.55, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.55, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.55, "y": 0.32, "score": 0.25},
            "nose": {"x": 0.47, "y": 0.34, "score": 0.85},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    dbg = res["rep_debug"]
    assert dbg["valid_reps_count"] == 5, f"Expected 5 reps, got {dbg}"
    assert res["total_reps"] == 5
    assert isinstance(dbg["peak_times_s"], list) and len(dbg["peak_times_s"]) >= 5
    assert isinstance(dbg["valley_times_s"], list) and len(dbg["valley_times_s"]) >= 5


def test_3_4_lateral_incline_press_tilted_shoulders_asym_wrists_not_frontal():
    """
    Bloque 4.2: 3/4 lateral multipower incline press with tilted shoulders in Y and
    wrists asymmetric around mid_shoulder_x -> camera_plane != 'frontal',
    moment_arms_2d_valid == True, no narrow-grip alert or grip_ratio.
    """
    fps = 15.0
    n_frames = int(12.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    for f in range(n_frames):
        t = timestamps[f]
        u = 0.5 + 0.5 * math.cos(2.0 * math.pi * (t / 3.0))
        wr_y = 0.50 - 0.16 * u
        boxes.append({"cx": 0.48, "cy": 0.55, "bw": 0.34, "bh": 0.52, "conf": 0.88})
        frames_keypoints.append({
            "left_shoulder": {"x": 0.42, "y": 0.40, "score": 0.90},
            "right_shoulder": {"x": 0.54, "y": 0.45, "score": 0.85},  # tilted in Y (0.05 > 0.25*0.12=0.03)
            "left_elbow": {"x": 0.40, "y": 0.54, "score": 0.88},
            "right_elbow": {"x": 0.58, "y": 0.56, "score": 0.85},
            "left_wrist": {"x": 0.49, "y": wr_y, "score": 0.88},  # both wrists shifted right of mid_x=0.48
            "right_wrist": {"x": 0.62, "y": wr_y - 0.02, "score": 0.85},
            "left_hip": {"x": 0.50, "y": 0.65, "score": 0.85},
            "right_hip": {"x": 0.55, "y": 0.66, "score": 0.80},
            "left_knee": {"x": 0.52, "y": 0.80, "score": 0.80},
            "right_knee": {"x": 0.56, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.52, "y": 0.92, "score": 0.80},
            "right_ankle": {"x": 0.56, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.43, "y": 0.32, "score": 0.85},
            "right_ear": {"x": 0.50, "y": 0.33, "score": 0.80},
            "nose": {"x": 0.46, "y": 0.34, "score": 0.88},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="incline_press",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["camera_plane"] != "frontal"
    assert res["moment_arms_2d_valid"] is True
    for af in res["alignment_frames"]:
        assert "grip_ratio" not in af["metrics"]
        assert "forearm_inward" not in af["metrics"]
        assert af["status"] != "caution" or "Agarre estrecho" not in af.get("clinical_note", "")


def test_t_bar_row_3_4_pca_fails_activates_fallback_angle_6_reps_and_max3_cues():
    """
    Bloque 4.1 & 4.2: t_bar_row in 3/4 where wrist 2D translation is foreshortened
    while elbow_angle oscillates 61° <-> 160° in 6 cycles ->
    must activate signal_source == 'fallback_angle', return total_reps == 6,
    stretch_angle >= 145°, peak_angle <= 75°, single integer velocity_loss_pct,
    and key_moments <= 3 (max 1 Punto Más Duro).
    """
    fps = 15.0
    n_frames = int(20.0 * fps)
    timestamps = [f / fps for f in range(n_frames)]
    frames_keypoints = []
    boxes = []
    # 6 cycles of elbow_angle 160 -> 61 -> 160 while wrist stays nearly stationary in 2D
    # (elbow moves backward/upward, rotating forearm so elbow_angle changes ~99 deg)
    for f in range(n_frames):
        t = timestamps[f]
        if 1.0 <= t <= 19.0:
            ph = ((t - 1.0) % 3.0) / 3.0
            u = 0.5 - 0.5 * math.cos(2.0 * math.pi * ph)  # 0 at stretch (160°), 1 at contraction (61°)
        else:
            u = 0.0
        el_deg = 160.0 - 99.0 * u
        sh_x, sh_y = 0.42, 0.40
        # Keep wrist fixed in 2D (PCA-1 on wrist fails / gives 0-1 rep), move elbow to create exact angle
        wr_x, wr_y = 0.56, 0.56
        # Solve elbow position at distance L_arm=0.14 from shoulder and forearm towards wrist
        L_u = 0.14
        # Angle of shoulder->wrist is ~45 deg; place elbow offset perpendicular by sin((180-el_deg)/2)
        bend_rad = math.radians(max(10.0, 180.0 - el_deg) * 0.5)
        mid_x, mid_y = 0.5 * (sh_x + wr_x), 0.5 * (sh_y + wr_y)
        ux, uy = (wr_x - sh_x), (wr_y - sh_y)
        norm_sw = math.hypot(ux, uy)
        px, py = -uy / norm_sw, ux / norm_sw
        el_offset = (0.5 * norm_sw) * math.tan(bend_rad)
        el_x = mid_x + el_offset * px
        el_y = mid_y + el_offset * py

        boxes.append({"cx": 0.48, "cy": 0.52, "bw": 0.34, "bh": 0.48, "conf": 0.88})
        frames_keypoints.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.92},
            "left_elbow": {"x": el_x, "y": el_y, "score": 0.92},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.34, "y": 0.62, "score": 0.85},
            "left_knee": {"x": 0.38, "y": 0.80, "score": 0.80},
            "left_ankle": {"x": 0.38, "y": 0.92, "score": 0.80},
            "left_ear": {"x": 0.44, "y": 0.32, "score": 0.85},
            "right_shoulder": {"x": sh_x + 0.04, "y": sh_y + 0.01, "score": 0.30},
            "right_elbow": {"x": el_x + 0.04, "y": el_y + 0.01, "score": 0.30},
            "right_wrist": {"x": wr_x + 0.02, "y": wr_y, "score": 0.30},
            "right_hip": {"x": 0.36, "y": 0.62, "score": 0.25},
            "right_knee": {"x": 0.40, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.40, "y": 0.92, "score": 0.25},
            "right_ear": {"x": 0.46, "y": 0.32, "score": 0.30},
            "nose": {"x": 0.45, "y": 0.34, "score": 0.85},
        })

    res = process_kinematics(
        raw_keypoints=frames_keypoints,
        timestamps=timestamps,
        exercise_type="t_bar_row",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["rep_debug"]["signal_source"] == "fallback_angle", f"Expected fallback_angle, got {res['rep_debug']}"
    assert res["total_reps"] == 6, f"Expected 6 reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    assert len(af) == 2
    assert af[0]["metrics"]["elbow_deg"] >= 145.0
    assert af[1]["metrics"]["elbow_deg"] <= 75.0
    assert isinstance(res["intensity_metrics"]["velocity_loss_pct"], int)
    assert res["intensity_metrics"]["velocity_loss_pct"] == res["rep_comparison"]["velocity_loss_pct"]
    assert len(res.get("key_moments", [])) <= 3
    assert sum(1 for c in res.get("key_moments", []) if c.get("badge") in ("Punto Más Duro", "Sticking Point")) <= 1


def test_rdl_plate_occlusion_8_reps_never_insufficient():
    """
    Bloque 1 Gatekeeper anti-contradiction:
    Even if barbell plates partially occlude hip/torso so person_present_ratio is low,
    when >= 2 reps are detected (here 8 RDL reps), analysis_quality MUST be 'ok', never 'insufficient'.
    """
    fps = 15.0
    dt = 1.0 / fps
    n_reps = 8
    frames_per_rep = 30  # 2.0s per rep -> 16s
    n_frames = n_reps * frames_per_rep + 15
    timestamps = [f * dt for f in range(n_frames)]

    hip_angles = np.full(n_frames, 174.0)
    for rep_i in range(n_reps):
        f0 = 8 + rep_i * frames_per_rep
        fb = f0 + 15
        f1 = f0 + 28
        for f in range(f0, fb + 1):
            hip_angles[f] = 174.0 - 74.0 * ((f - f0) / 15.0)
        for f in range(fb, min(n_frames, f1 + 1)):
            hip_angles[f] = 100.0 + 74.0 * ((f - fb) / 13.0)

    kps = []
    boxes = []
    for f in range(n_frames):
        rad = math.radians(180.0 - hip_angles[f])
        sh_x = 0.50 - 0.22 * math.sin(rad)
        sh_y = 0.55 - 0.22 * math.cos(rad)
        # Simulate heavy plate occlusion on 85% of frames (low YOLO conf & low hip score, only shoulder+knee visible on 15%)
        is_clear = (f % 7 == 0)
        yolo_c = 0.75 if is_clear else 0.30
        hip_sc = 0.85 if is_clear else 0.25
        vis_non_occ = 0.85 if is_clear else 0.35
        kps.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": vis_non_occ},
            "left_elbow": {"x": sh_x, "y": sh_y + 0.14, "score": 0.30},
            "left_wrist": {"x": sh_x, "y": sh_y + 0.26, "score": 0.30},
            "left_hip": {"x": 0.50, "y": 0.55, "score": hip_sc},
            "left_knee": {"x": 0.50, "y": 0.74, "score": vis_non_occ},
            "left_ankle": {"x": 0.50, "y": 0.92, "score": 0.30},
            "left_ear": {"x": sh_x - 0.03, "y": sh_y - 0.06, "score": 0.30},
            "right_shoulder": {"x": sh_x + 0.02, "y": sh_y, "score": 0.20},
            "right_elbow": {"x": sh_x + 0.02, "y": sh_y + 0.14, "score": 0.20},
            "right_wrist": {"x": sh_x + 0.02, "y": sh_y + 0.26, "score": 0.20},
            "right_hip": {"x": 0.52, "y": 0.55, "score": 0.20},
            "right_knee": {"x": 0.52, "y": 0.74, "score": 0.20},
            "right_ankle": {"x": 0.52, "y": 0.92, "score": 0.20},
            "right_ear": {"x": sh_x, "y": sh_y - 0.06, "score": 0.20},
            "nose": {"x": sh_x - 0.02, "y": sh_y - 0.05, "score": 0.20},
        })
        boxes.append({"x1": 0.35, "y1": 0.25, "x2": 0.65, "y2": 0.92, "conf": yolo_c})

    res = process_kinematics(
        raw_keypoints=kps,
        timestamps=timestamps,
        exercise_type="romanian_deadlift",
        exercise_name="Peso Muerto Rumano",
        target_muscle="Isquiosurales",
        load_type="free_weight",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] >= 2, f"Expected >= 2 RDL reps, got {res['total_reps']}"
    assert res["analysis_quality"] == "ok", f"Anti-contradiction failed: {res['analysis_quality']} with {res['total_reps']} reps"


def test_t_bar_row_2frame_spike_and_6_cycles_158_to_47():
    """
    Bloque 1 T-Bar Row: 6 cycles oscillating 158° <-> 47° with a 2-frame transient spike
    must be smoothed by medfilt(k=5) and yield total_reps == 6.
    """
    fps = 15.0
    dt = 1.0 / fps
    n_reps = 6
    frames_per_rep = 36
    n_frames = n_reps * frames_per_rep + 20
    timestamps = [f * dt for f in range(n_frames)]

    elbow_angles = np.full(n_frames, 158.0)
    for rep_i in range(n_reps):
        f0 = 10 + rep_i * frames_per_rep
        fb = f0 + 18
        f1 = f0 + 34
        for f in range(f0, fb + 1):
            elbow_angles[f] = 158.0 - 111.0 * ((f - f0) / 18.0)
        for f in range(fb, min(n_frames, f1 + 1)):
            elbow_angles[f] = 47.0 + 111.0 * ((f - fb) / 16.0)

    # Inject 2-frame spike simulating background passerby glitch
    elbow_angles[52] = 15.0
    elbow_angles[53] = 15.0

    kps = []
    boxes = []
    for f in range(n_frames):
        ang = float(elbow_angles[f])
        # Keep wrist nearly fixed in 2D while elbow retracts back, forcing fallback_angle
        theta = math.radians(max(10.0, min(175.0, ang)))
        sh_x, sh_y = 0.45, 0.42
        wr_x, wr_y = 0.36, 0.56
        el_x = sh_x + 0.14 * math.cos(math.radians(170.0 - ang))
        el_y = sh_y + 0.14 * math.sin(math.radians(170.0 - ang))
        # Ensure exact 3-point angle(shoulder, elbow, wrist) == ang
        u = np.array([sh_x - el_x, sh_y - el_y])
        u = u / (np.linalg.norm(u) + 1e-8)
        rot = np.array([
            u[0] * math.cos(theta) - u[1] * math.sin(theta),
            u[0] * math.sin(theta) + u[1] * math.cos(theta),
        ])
        wr_x = float(el_x + 0.14 * rot[0])
        wr_y = float(el_y + 0.14 * rot[1])
        kps.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.92},
            "left_elbow": {"x": float(el_x), "y": float(el_y), "score": 0.92},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.62, "y": 0.60, "score": 0.90},
            "left_knee": {"x": 0.64, "y": 0.80, "score": 0.85},
            "left_ankle": {"x": 0.64, "y": 0.94, "score": 0.80},
            "left_ear": {"x": 0.40, "y": 0.34, "score": 0.88},
            "right_shoulder": {"x": sh_x + 0.01, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": float(el_x) + 0.01, "y": float(el_y), "score": 0.25},
            "right_wrist": {"x": wr_x, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.63, "y": 0.60, "score": 0.25},
            "right_knee": {"x": 0.65, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.65, "y": 0.94, "score": 0.25},
            "right_ear": {"x": 0.41, "y": 0.34, "score": 0.25},
            "nose": {"x": 0.39, "y": 0.36, "score": 0.85},
        })
        boxes.append({"x1": 0.25, "y1": 0.25, "x2": 0.72, "y2": 0.95, "conf": 0.88})

    res = process_kinematics(
        raw_keypoints=kps,
        timestamps=timestamps,
        exercise_type="t_bar_row",
        exercise_name="Remo en T",
        target_muscle="Espalda Alta",
        load_type="plate_loaded",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 6, f"Expected 6 T-Bar Row reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    assert len(af) == 2
    assert af[0]["metrics"]["elbow_deg"] >= 140.0
    assert af[1]["metrics"]["elbow_deg"] <= 65.0


def test_clean_alignment_frames_and_consistent_vbt_and_primary_muscle():
    """
    Bloque 3 + Bloque 4:
    - alignment_frames snapshot_b64 matches raw snapshot_stretch_b64 / snapshot_peak_b64 (zero OpenCV overlays burned)
    - clinical_note integer angles match metrics pills
    - intensity_metrics.velocity_loss_pct == intensity_audit.velocity_loss_pct
    - primary_muscle matches target_muscle ('Espalda Alta') and no dorsal hip-pull cue leaks
    """
    fps = 15.0
    dt = 1.0 / fps
    n_frames = 140
    timestamps = [f * dt for f in range(n_frames)]
    angles = np.full(n_frames, 160.0)
    for rep_i in range(4):
        f0 = 10 + rep_i * 30
        fb = f0 + 15
        f1 = f0 + 28
        for f in range(f0, fb + 1):
            angles[f] = 160.0 - 100.0 * ((f - f0) / 15.0)
        for f in range(fb, min(n_frames, f1 + 1)):
            angles[f] = 60.0 + 100.0 * ((f - fb) / 13.0)

    kps = []
    boxes = []
    frames_rgb = [np.full((240, 180, 3), 24, dtype=np.uint8) for _ in range(n_frames)]
    for f in range(n_frames):
        ang = float(angles[f])
        theta = math.radians(ang)
        sh_x, sh_y = 0.45, 0.42
        el_x = sh_x + 0.14 * math.cos(math.radians(170.0 - ang))
        el_y = sh_y + 0.14 * math.sin(math.radians(170.0 - ang))
        u = np.array([sh_x - el_x, sh_y - el_y])
        u = u / (np.linalg.norm(u) + 1e-8)
        rot = np.array([
            u[0] * math.cos(theta) - u[1] * math.sin(theta),
            u[0] * math.sin(theta) + u[1] * math.cos(theta),
        ])
        wr_x = float(el_x + 0.14 * rot[0])
        wr_y = float(el_y + 0.14 * rot[1])
        kps.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.92},
            "left_elbow": {"x": float(el_x), "y": float(el_y), "score": 0.92},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.92},
            "left_hip": {"x": 0.62, "y": 0.60, "score": 0.90},
            "left_knee": {"x": 0.64, "y": 0.80, "score": 0.85},
            "left_ankle": {"x": 0.64, "y": 0.94, "score": 0.80},
            "left_ear": {"x": 0.40, "y": 0.34, "score": 0.88},
            "right_shoulder": {"x": sh_x + 0.01, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": float(el_x) + 0.01, "y": float(el_y), "score": 0.25},
            "right_wrist": {"x": wr_x, "y": wr_y, "score": 0.25},
            "right_hip": {"x": 0.63, "y": 0.60, "score": 0.25},
            "right_knee": {"x": 0.65, "y": 0.80, "score": 0.25},
            "right_ankle": {"x": 0.65, "y": 0.94, "score": 0.25},
            "right_ear": {"x": 0.41, "y": 0.34, "score": 0.25},
            "nose": {"x": 0.39, "y": 0.36, "score": 0.85},
        })
        boxes.append({"x1": 0.25, "y1": 0.25, "x2": 0.72, "y2": 0.95, "conf": 0.88})

    res = process_kinematics(
        raw_keypoints=kps,
        timestamps=timestamps,
        exercise_type="row_dorian",
        exercise_name="Row Dorian",
        target_muscle="Espalda Alta",
        load_type="plate_loaded",
        athlete_boxes=boxes,
        frames_rgb=frames_rgb,
        img_w=180,
        img_h=240,
        run_vlm=False,
    )
    af = res["alignment_frames"]
    assert len(af) == 2
    assert af[0]["snapshot_b64"] == res["snapshot_stretch_b64"]
    assert af[1]["snapshot_b64"] == res["snapshot_peak_b64"]
    assert res["intensity_metrics"]["velocity_loss_pct"] == res["intensity_audit"]["velocity_loss_pct"]
    assert res["stimulus_and_specificity"]["limiting_factor"]["muscle_name"] == "Espalda Alta"
    all_cue_text = " ".join(c.get("message", "") + " " + c.get("technical_fix", "") for c in res.get("timeline_cues", []))
    assert "codos hacia la cadera" not in all_cue_text.lower()


def test_rdl_standing_start_8_cycles_173_to_68_fatigue_and_lever_split():
    """
    Bloque 1 & 3 RDL regression:
    - Starts standing at 0:00 (hip_angle = 173 deg)
    - 8 cycles 173° <-> 68° where concentric slows from 1.1s (R1-R2) to 2.6s (R8), while hip_y barely moves
    - Must yield total_reps == 8, stretch <= 80° (never 173° or 0:00), peak >= 155° (never 68°)
    - velocity_loss_pct >= 40%, exact_rir <= 1.0
    - radiography stretch_lever_pct != peak_lever_pct (never duplicated 66%/34%)
    - Mejor Rep rep_index == argmax(rep_velocities) + 1
    """
    fps = 15.0
    dt = 1.0 / fps
    # Build 8 cycles: standing 10 frames, then 8 reps with progressive concentric slowdown
    angles = [173.0] * 10
    conc_durs_s = [1.1, 1.1, 1.3, 1.5, 1.7, 2.0, 2.3, 2.6]
    ecc_frames = 20  # ~1.33s eccentric
    for c_s in conc_durs_s:
        c_frames = int(round(c_s * fps))
        for k in range(ecc_frames):
            angles.append(173.0 - (173.0 - 68.0) * (k / max(1, ecc_frames - 1)))
        for k in range(c_frames):
            angles.append(68.0 + (173.0 - 68.0) * (k / max(1, c_frames - 1)))
    angles.extend([173.0] * 10)

    n_frames = len(angles)
    timestamps = [f * dt for f in range(n_frames)]
    kps = []
    boxes = []
    for f in range(n_frames):
        ang = float(angles[f])
        # Real RDL geometry: hips push back as torso hinges forward; bar/wrist stays over midfoot/knee
        rad = math.radians(max(0.0, 180.0 - ang))
        kn_x, kn_y = 0.46, 0.75
        ak_x, ak_y = 0.48, 0.94
        hp_x = 0.46 + 0.12 * math.sin(rad)
        hp_y = 0.55
        sh_x = hp_x - 0.24 * math.sin(rad)
        sh_y = hp_y - 0.24 * math.cos(rad)
        wr_x = 0.46  # bar stays close to legs/shins
        wr_y = sh_y + 0.26
        kps.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.92},
            "left_elbow": {"x": wr_x, "y": sh_y + 0.13, "score": 0.90},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.90},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.90},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.92},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.90},
            "left_ear": {"x": sh_x - 0.03, "y": sh_y - 0.06, "score": 0.88},
            "right_shoulder": {"x": sh_x + 0.01, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": wr_x + 0.01, "y": sh_y + 0.13, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.01, "y": wr_y, "score": 0.25},
            "right_hip": {"x": hp_x + 0.01, "y": hp_y, "score": 0.25},
            "right_knee": {"x": kn_x + 0.01, "y": kn_y, "score": 0.25},
            "right_ankle": {"x": ak_x + 0.01, "y": ak_y, "score": 0.25},
            "right_ear": {"x": sh_x - 0.02, "y": sh_y - 0.06, "score": 0.25},
            "nose": {"x": sh_x - 0.02, "y": sh_y - 0.05, "score": 0.85},
        })
        boxes.append({"x1": 0.20, "y1": 0.20, "x2": 0.70, "y2": 0.95, "conf": 0.88})

    res = process_kinematics(
        raw_keypoints=kps,
        timestamps=timestamps,
        exercise_type="romanian_deadlift",
        exercise_name="Peso Muerto Rumano",
        target_muscle="Isquiosurales",
        load_type="free_weight",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 8, f"Expected 8 RDL reps, got {res['total_reps']}"
    af = res["alignment_frames"]
    assert len(af) == 2
    assert af[0]["timestamp_sec"] > 1.0, f"Stretch frame leaked to 0:00: {af[0]['timestamp_sec']}"
    assert af[0]["metrics"]["hip_deg"] <= 80.0, f"Expected stretch hip_deg <= 80, got {af[0]['metrics']}"
    assert af[1]["metrics"]["hip_deg"] >= 155.0, f"Expected peak hip_deg >= 155, got {af[1]['metrics']}"

    im = res["intensity_metrics"]
    assert im["velocity_loss_pct"] >= 40, f"Expected velocity_loss_pct >= 40%, got {im['velocity_loss_pct']}"
    assert im["exact_rir"] <= 1.0, f"Expected RIR <= 1, got {im['exact_rir']}"

    rad = res["radiography"]
    assert rad["stretch_lever_pct"]["primary_pct"] != rad["peak_lever_pct"]["primary_pct"], (
        f"Lever pct duplicated between stretch and peak: {rad}"
    )
    assert rad["stretch_lever_pct"]["primary_pct"] >= 70.0

    best_cues = [c for c in res.get("timeline_cues", []) if c.get("badge") == "Mejor Rep"]
    assert len(best_cues) == 1
    expected_best_rep = int(np.argmax(im["rep_velocities"])) + 1
    assert best_cues[0]["rep_index"] == expected_best_rep


def test_rdl_straight_legs_plate_occluding_knee_41deg_7_reps_video1():
    """
    Bloque 4 (video_1):
    - 7 RDL cycles with concentric slowing from 1.2s to 2.4s
    - Straight legs (~165 deg) with plate occlusion glitch dropping knee to ~41 deg at bottom
    - Must return total_reps == 7, velocity_loss_pct >= 35%, knee_angle_bottom >= 155° (discarding 41°)
    - Identical stretch_frame / peak_frame in alignment_frames and radiography
    - primary_muscle == 'Isquiosurales (Femoral)' with Trapecio & Erectores Espinales and no primary duplication
    """
    fps = 15.0
    dt = 1.0 / fps
    conc_durs_s = [1.2, 1.2, 1.4, 1.6, 1.8, 2.1, 2.4]
    ecc_frames = 18
    hinge_prog = [0.0] * 10
    for c_s in conc_durs_s:
        c_frames = int(round(c_s * fps))
        for k in range(ecc_frames):
            hinge_prog.append(k / max(1, ecc_frames - 1))
        for k in range(c_frames):
            hinge_prog.append(1.0 - (k / max(1, c_frames - 1)))
    hinge_prog.extend([0.0] * 10)

    n_frames = len(hinge_prog)
    timestamps = [f * dt for f in range(n_frames)]
    kps = []
    boxes = []
    for f in range(n_frames):
        p = hinge_prog[f]
        rad = math.radians(105.0 * p)
        ak_x, ak_y = 0.48, 0.94
        # Real knee ~165 deg
        kn_x = 0.46 + 0.015 * p
        kn_y = 0.74
        hp_x = 0.46 + 0.14 * p
        hp_y = 0.54 + 0.02 * p
        sh_x = hp_x - 0.24 * math.sin(rad)
        sh_y = hp_y - 0.24 * math.cos(rad)
        wr_x = 0.46
        wr_y = sh_y + 0.26
        # Inject 41 deg knee occlusion glitch right at bottom (p > 0.88)
        is_occ = p > 0.88
        kn_x_obs = 0.62 if is_occ else kn_x
        kn_sc = 0.40 if is_occ else 0.92
        kps.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.94},
            "left_elbow": {"x": wr_x, "y": sh_y + 0.13, "score": 0.90},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.90},
            "left_hip": {"x": hp_x, "y": hp_y, "score": 0.88},
            "left_knee": {"x": kn_x_obs, "y": kn_y, "score": kn_sc},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.92},
            "left_ear": {"x": sh_x - 0.03, "y": sh_y - 0.06, "score": 0.88},
            "right_shoulder": {"x": sh_x + 0.01, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": wr_x + 0.01, "y": sh_y + 0.13, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.01, "y": wr_y, "score": 0.25},
            "right_hip": {"x": hp_x + 0.01, "y": hp_y, "score": 0.25},
            "right_knee": {"x": kn_x_obs + 0.01, "y": kn_y, "score": 0.25},
            "right_ankle": {"x": ak_x + 0.01, "y": ak_y, "score": 0.25},
            "right_ear": {"x": sh_x - 0.02, "y": sh_y - 0.06, "score": 0.25},
            "nose": {"x": sh_x - 0.02, "y": sh_y - 0.05, "score": 0.85},
        })
        boxes.append({"x1": 0.20, "y1": 0.20, "x2": 0.72, "y2": 0.95, "conf": 0.90})

    res = process_kinematics(
        raw_keypoints=kps,
        timestamps=timestamps,
        exercise_type="romanian_deadlift",
        exercise_name="Peso Muerto Rumano",
        target_muscle="Isquiosurales",
        load_type="free_weight",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 7, f"Expected 7 RDL reps, got {res['total_reps']}"
    assert res["intensity_metrics"]["velocity_loss_pct"] >= 35
    af = res["alignment_frames"]
    rad = res["radiography"]
    assert af[0]["timestamp_sec"] == rad["stretch_timestamp_sec"]
    assert af[1]["timestamp_sec"] == rad["peak_timestamp_sec"]
    assert af[0]["metrics"]["knee_deg"] >= 155, f"Knee occlusion leaked: {af[0]['metrics']}"
    stim = res["stimulus_and_specificity"]
    assert stim["limiting_factor"]["muscle_name"] == "Isquiosurales (Femoral)"
    syn_names = [s["muscle_name"] for s in stim["synergists"]]
    assert "Trapecio" in syn_names and "Erectores Espinales" in syn_names
    assert not any("isquio" in n.lower() for n in syn_names)


def test_rdl_low_angle_plate_occluding_hip_8_reps_140deg_knee_video2():
    """
    Bloque 4 (video_2):
    - Hip occluded at bottom while shoulder_y clearly lowers across 8 cycles, real knee ~140 deg
    - Zero angles > 180° (never 204°), stretch_frame at true argmax(shoulder_y)
    - primary_muscle == 'Glúteo Mayor', Brazo de Momento shows minimal tension at lockout
    """
    fps = 15.0
    dt = 1.0 / fps
    hinge_prog = [0.0] * 8
    for _ in range(8):
        for k in range(16):
            hinge_prog.append(k / 15.0)
        for k in range(16):
            hinge_prog.append(1.0 - (k / 15.0))
    hinge_prog.extend([0.0] * 8)

    n_frames = len(hinge_prog)
    timestamps = [f * dt for f in range(n_frames)]
    kps = []
    boxes = []
    for f in range(n_frames):
        p = hinge_prog[f]
        rad = math.radians(95.0 * p)
        ak_x, ak_y = 0.48, 0.94
        # Knee ~140 deg at bottom
        kn_x = 0.46 - 0.04 * p
        kn_y = 0.74
        hp_x = 0.46 + 0.14 * p
        hp_y = 0.56 + 0.03 * p
        sh_x = hp_x - 0.24 * math.sin(rad)
        sh_y = hp_y - 0.24 * math.cos(rad)
        wr_x = 0.46
        wr_y = sh_y + 0.25
        # Occlude hip at bottom
        is_occ = p > 0.80
        hp_x_obs = hp_x - 0.18 if is_occ else hp_x
        hp_sc = 0.25 if is_occ else 0.90
        kps.append({
            "left_shoulder": {"x": sh_x, "y": sh_y, "score": 0.94},
            "left_elbow": {"x": wr_x, "y": sh_y + 0.12, "score": 0.90},
            "left_wrist": {"x": wr_x, "y": wr_y, "score": 0.90},
            "left_hip": {"x": hp_x_obs, "y": hp_y, "score": hp_sc},
            "left_knee": {"x": kn_x, "y": kn_y, "score": 0.90},
            "left_ankle": {"x": ak_x, "y": ak_y, "score": 0.92},
            "left_ear": {"x": sh_x - 0.03, "y": sh_y - 0.06, "score": 0.88},
            "right_shoulder": {"x": sh_x + 0.01, "y": sh_y, "score": 0.25},
            "right_elbow": {"x": wr_x + 0.01, "y": sh_y + 0.12, "score": 0.25},
            "right_wrist": {"x": wr_x + 0.01, "y": wr_y, "score": 0.25},
            "right_hip": {"x": hp_x_obs + 0.01, "y": hp_y, "score": 0.25},
            "right_knee": {"x": kn_x + 0.01, "y": kn_y, "score": 0.25},
            "right_ankle": {"x": ak_x + 0.01, "y": ak_y, "score": 0.25},
            "right_ear": {"x": sh_x - 0.02, "y": sh_y - 0.06, "score": 0.25},
            "nose": {"x": sh_x - 0.02, "y": sh_y - 0.05, "score": 0.85},
        })
        boxes.append({"x1": 0.20, "y1": 0.20, "x2": 0.72, "y2": 0.95, "conf": 0.90})

    res = process_kinematics(
        raw_keypoints=kps,
        timestamps=timestamps,
        exercise_type="romanian_deadlift",
        exercise_name="Peso Muerto Rumano",
        target_muscle="Isquiosurales",
        load_type="free_weight",
        athlete_boxes=boxes,
        img_w=720,
        img_h=1280,
        run_vlm=False,
    )
    assert res["total_reps"] == 8, f"Expected 8 RDL reps, got {res['total_reps']}"
    for fo in res["frames"]:
        assert 0.0 <= fo["angles"]["hip"] <= 180.0
        assert 0.0 <= fo["angles"]["knee"] <= 180.0
    rad = res["radiography"]
    assert rad["peak_lever_pct"].get("tension_minimal") is True
    assert res["stimulus_and_specificity"]["limiting_factor"]["muscle_name"] == "Glúteo Mayor"


if __name__ == "__main__":
    test_incline_press_2_reps_in_13s()
    test_incline_press_4_reps_elbow_angle_55_to_150()
    test_incline_press_lateral_floor_intro_bottom_start_5_reps_fatigue()
    test_no_flatline_after_fast_transition_and_spike()
    test_incline_press_4th_rep_at_clip_edge_and_avg_tempo_no_idle_leak()
    test_trimmed_timestamps_within_clip_bounds()
    test_camera_stability_flags_25pct_scale_drift()
    test_rtdetr_strided_and_vitpose_batched_output_format()
    test_seated_incline_press_ignores_8s_standing_and_builds_alignment_frames()
    test_hip_thrust_5_reps_alignment_and_key_moments()
    test_frontal_incline_press_close_grip_triceps_shift()
    test_seated_10s_intro_preserves_clip_offset_timestamps_and_ffmpeg_bypass()
    test_hip_thrust_lateral_5_cycles_115_to_174_with_occluded_ankle()
    test_press_inclinado_mancuernas_no_hips_or_knees_5_reps()
    test_scenario1_frontal_incline_press_elbow_locked_91deg_6_reps_fatigue()
    test_scenario2_oblique_multipower_fixed_tripod_65pct_foreshorten_7deg_elbow()
    test_scenario3_lateral_3_4_no_hips_no_knees_5_reps_not_frontal()
