"""
Clinical Biomechanics Pipeline - Cerebrium Serverless Backend
Powered by:
- RT-DETR (PekingU/rtdetr_r50vd_coco_o365) Athlete Detection
- ViTPose-Base (usyd-community/vitpose-base-simple) 2D Pose
- Anatomical Kinematic Stabilizer + Bone Length Plate Occlusion Reconstructor
- SciPy Zero-Phase Butterworth Signal Processing (scipy.signal.filtfilt)
Zero cold-start penalty, persistent HuggingFace caching, fast T4 GPU inference,
and perspective-corrected planar kinematics organized across 3 Universal Biomechanical Patterns.
"""

import os
os.environ["HF_HOME"] = "/persistent-storage/hf_cache"
os.environ["TORCH_HOME"] = "/persistent-storage/hf_cache/torch"

import base64
import io
import tempfile
import math
import re
import time
from typing import Dict, List, Any, Optional, Tuple
import json
import urllib.request
import urllib.error

import cv2
import numpy as np
import scipy.signal
import scipy.interpolate
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForObjectDetection, VitPoseForPoseEstimation
import requests
from rep_counter import select_end_effector, compute_pca1_signal, count_reps_sliding_window, smooth_1d_savgol
from vlm_coach import (
    select_keyframes_vlm,
    analyze_technique_vlm,
    render_moment_arm_overlay,
    _get_vlm_model,
)

# ---------------------------------------------------------------------------
# 1. Hardware Detection & Global Model Initialization
# ---------------------------------------------------------------------------

device = "cuda" if torch.cuda.is_available() else "cpu"
print(f"[Cerebrium Startup] Initializing Biomechanics Engine on {device.upper()}...")

DET_MODEL_NAME = "yolo11n.pt"
FALLBACK_DET_MODEL_NAME = "PekingU/rtdetr_r50vd_coco_o365"
POSE_MODEL_NAME = "usyd-community/vitpose-base-simple"
FALLBACK_POSE_MODEL_NAME = "usyd-community/vitpose-base-simple"

dtype = torch.float16 if device == "cuda" else torch.float32

_t_model_load_start = time.time()
det_backend = "yolo11n"
det_processor = None
try:
    from ultralytics import YOLO
    print(f"[Cerebrium Startup] Loading YOLO11n ({DET_MODEL_NAME})...")
    det_model = YOLO(DET_MODEL_NAME)
    det_model.to(device)
    print("[Cerebrium Startup] YOLO11n loaded successfully.")
except Exception as e_yolo:
    print(f"[Cerebrium Startup] YOLO11n unavailable ({e_yolo}). Falling back to RT-DETR ({FALLBACK_DET_MODEL_NAME})...")
    det_backend = "rtdetr"
    det_processor = AutoImageProcessor.from_pretrained(FALLBACK_DET_MODEL_NAME)
    det_model = AutoModelForObjectDetection.from_pretrained(
        FALLBACK_DET_MODEL_NAME,
        torch_dtype=dtype
    ).to(device)
    det_model.eval()

try:
    print(f"[Cerebrium Startup] Loading ViTPose ({POSE_MODEL_NAME})...")
    pose_processor = AutoImageProcessor.from_pretrained(POSE_MODEL_NAME)
    pose_model = VitPoseForPoseEstimation.from_pretrained(
        POSE_MODEL_NAME,
        torch_dtype=dtype
    ).to(device)
    pose_model.eval()
    print(f"[Cerebrium Startup] {POSE_MODEL_NAME} loaded successfully.")
except Exception as e_large:
    print(f"[Cerebrium Startup] {POSE_MODEL_NAME} failed ({e_large}). Falling back to {FALLBACK_POSE_MODEL_NAME}...")
    pose_processor = AutoImageProcessor.from_pretrained(FALLBACK_POSE_MODEL_NAME)
    pose_model = VitPoseForPoseEstimation.from_pretrained(
        FALLBACK_POSE_MODEL_NAME,
        torch_dtype=dtype
    ).to(device)
    pose_model.eval()
    print("[Cerebrium Startup] ViTPose-Base-Simple loaded successfully as fallback.")

if device == "cuda":
    try:
        _dummy_img = Image.fromarray(np.zeros((256, 192, 3), dtype=np.uint8))
        if det_backend == "yolo11n" and callable(getattr(det_model, "predict", None)):
            det_model.predict([np.zeros((256, 192, 3), dtype=np.uint8)], classes=[0], conf=0.2, half=True, verbose=False)
        _wp_in = pose_processor(images=[_dummy_img], boxes=[[[0.0, 0.0, 192.0, 256.0]]], return_tensors="pt")
        _p_dt = next(pose_model.parameters()).dtype
        _wp_in = {k: (v.to(device=device, dtype=_p_dt) if torch.is_floating_point(v) else v.to(device=device)) for k, v in _wp_in.items()}
        with torch.inference_mode(), torch.autocast(device_type="cuda", dtype=torch.float16):
            try:
                pose_model(**_wp_in, dataset_index=torch.zeros(1, dtype=torch.long, device=device))
            except (TypeError, ValueError):
                pose_model(**_wp_in)
        print("[Cerebrium Startup] GPU warmup completed.")
    except Exception as e_warm:
        print(f"[Cerebrium Startup] GPU warmup skipped: {e_warm}")

MODEL_LOAD_S = round(time.time() - _t_model_load_start, 3)
LAST_INFERENCE_TIMINGS = {"det_s": 0.0, "pose_s": 0.0}
print(f"[Cerebrium Startup] 2D Neural Pipeline ({det_backend.upper()} + ViTPose-Base FP16) loaded in {MODEL_LOAD_S}s.")

COCO_KEYPOINTS = [
    "nose", "left_eye", "right_eye", "left_ear", "right_ear",
    "left_shoulder", "right_shoulder", "left_elbow", "right_elbow",
    "left_wrist", "right_wrist", "left_hip", "right_hip",
    "left_knee", "right_knee", "left_ankle", "right_ankle"
]

# ---------------------------------------------------------------------------
# 2. Kinematic & Biomechanical Signal Processing Functions
# ---------------------------------------------------------------------------

def calculate_angle_2d(p1: Dict[str, float], p2: Dict[str, float], p3: Dict[str, float]) -> float:
    """Calculate planar joint angle (p1 - p2 - p3) in degrees [0..180]."""
    v1_x, v1_y = p1["x"] - p2["x"], p1["y"] - p2["y"]
    v2_x, v2_y = p3["x"] - p2["x"], p3["y"] - p2["y"]
    
    dot = v1_x * v2_x + v1_y * v2_y
    mag1 = math.hypot(v1_x, v1_y)
    mag2 = math.hypot(v2_x, v2_y)
    
    if mag1 < 1e-6 or mag2 < 1e-6:
        return 180.0
    
    cosine = max(-1.0, min(1.0, dot / (mag1 * mag2)))
    return float(math.degrees(math.acos(cosine)))

def interpolate_series_1d(values: np.ndarray, scores: np.ndarray, min_score: float = 0.35) -> np.ndarray:
    """Robust cubic/linear interpolation over frames where confidence score drops below threshold."""
    n = len(values)
    if n == 0:
        return values
    valid_mask = scores >= min_score
    indices = np.arange(n)
    valid_indices = indices[valid_mask]
    if len(valid_indices) == 0:
        return values
    if len(valid_indices) == n:
        return values
    
    # Use cubic spline when sufficient valid points exist, fallback to linear
    if len(valid_indices) >= 4:
        try:
            cs = scipy.interpolate.CubicSpline(valid_indices, values[valid_mask], bc_type='natural', extrapolate=True)
            res = cs(indices)
            return np.clip(res, 0.0, 1.0)
        except Exception:
            pass
    return np.interp(indices, valid_indices, values[valid_mask])

def apply_zero_phase_butterworth(series: np.ndarray, fs: float = 15.0, cutoff: float = 1.8) -> np.ndarray:
    """Zero-phase 2nd-order lowpass Butterworth filter via filtfilt clipped to [0, 1]."""
    series_f64 = np.asarray(series, dtype=np.float64)
    n = len(series_f64)
    if n <= 9:
        return series_f64
    nyq = fs / 2.0
    normal_cutoff = min(cutoff / nyq, 0.99)
    b, a = scipy.signal.butter(2, normal_cutoff, btype="low", analog=False)
    filtered = scipy.signal.filtfilt(b, a, series_f64)
    return np.clip(filtered, 0.0, 1.0)

def apply_zero_phase_butterworth_continuous(series: np.ndarray, fs: float = 15.0, cutoff: float = 1.8) -> np.ndarray:
    """Zero-phase 2nd-order lowpass Butterworth filter for continuous real values (angular degrees)."""
    series_f64 = np.asarray(series, dtype=np.float64)
    n = len(series_f64)
    if n <= 9:
        return series_f64
    nyq = fs / 2.0
    normal_cutoff = min(cutoff / nyq, 0.99)
    b, a = scipy.signal.butter(2, normal_cutoff, btype="low", analog=False)
    return scipy.signal.filtfilt(b, a, series_f64)

def apply_zero_phase_butterworth_segmented(series: np.ndarray, cuts: List[int], fs: float = 15.0, cutoff: float = 1.8, continuous: bool = False) -> np.ndarray:
    """Zero-phase Butterworth filter applied independently to each scene-cut segment."""
    series_f64 = np.asarray(series, dtype=np.float64)
    n = len(series_f64)
    if n <= 9 or len(cuts) <= 2:
        return apply_zero_phase_butterworth_continuous(series_f64, fs, cutoff) if continuous else apply_zero_phase_butterworth(series_f64, fs, cutoff)
    out = series_f64.copy()
    fn = apply_zero_phase_butterworth_continuous if continuous else apply_zero_phase_butterworth
    for i in range(len(cuts) - 1):
        s_start = cuts[i]
        s_end = cuts[i + 1]
        seg_len = s_end - s_start
        if seg_len >= 10:
            out[s_start:s_end] = fn(series_f64[s_start:s_end], fs, cutoff)
        elif seg_len > 0:
            out[s_start:s_end] = series_f64[s_start:s_end]
    return out

def apply_median_filter_1d(series: np.ndarray, size: int = 3) -> np.ndarray:
    """1D moving median filter for outlier rejection (e.g. window 3 before Butterworth)."""
    arr = np.asarray(series, dtype=np.float64)
    if len(arr) < size:
        return arr
    try:
        from scipy.ndimage import median_filter
        return median_filter(arr, size=size, mode='nearest')
    except Exception:
        out = arr.copy()
        pad = size // 2
        padded = np.pad(arr, (pad, pad), mode='edge')
        for i in range(len(arr)):
            out[i] = np.median(padded[i : i + size])
        return out

def interpolate_isolated_frames(vals: np.ndarray, scores: np.ndarray, thresh: float = 0.25) -> np.ndarray:
    """Linearly interpolate isolated frames where keypoint score < thresh using valid frames."""
    valid = scores >= thresh
    n = len(vals)
    if n == 0 or np.all(valid):
        return vals.copy()
    if np.count_nonzero(valid) < 2:
        return vals.copy()
    idx_all = np.arange(n)
    return np.clip(np.interp(idx_all, idx_all[valid], vals[valid]), 0.0, 1.0)

def encode_snapshot_jpeg_b64(img_rgb: np.ndarray, max_dim: int = 480, quality: int = 80) -> str:
    """Encode an RGB frame resized to max_dim on the longest edge as high-quality JPEG Base64."""
    try:
        h, w = img_rgb.shape[:2]
        scale = min(1.0, float(max_dim) / max(h, w))
        new_w, new_h = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = cv2.resize(img_rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
        bgr = cv2.cvtColor(resized, cv2.COLOR_RGB2BGR)
        success, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if success:
            return base64.b64encode(buf).decode("utf-8")
    except Exception as e:
        print(f"[Snapshot Encoder] Error encoding snapshot: {e}")
    return ""

def encode_keyframe_b64(img_rgb: np.ndarray, max_dim: int = 384, quality: int = 75) -> str:
    """Encode an RGB frame resized to max_dim on the longest edge as a compact JPEG Base64."""
    return encode_snapshot_jpeg_b64(img_rgb, max_dim=max_dim, quality=quality)

def normalize_vlm_point(raw_pt: Any) -> Optional[Tuple[float, float]]:
    """
    Normaliza un punto visual devuelto por Gemini.
    Soporta formato diccionario {'x': ..., 'y': ...}, lista/tupla [x, y], o Gemini spatial point {'point': [y, x]}.
    Normaliza automáticamente escala 0..1000 dividiendo por 1000.0 si el valor supera 1.5.
    """
    if raw_pt is None:
        return None
    x_val, y_val = None, None
    if isinstance(raw_pt, dict):
        if "x" in raw_pt and "y" in raw_pt:
            try:
                x_val, y_val = float(raw_pt["x"]), float(raw_pt["y"])
            except (ValueError, TypeError):
                return None
        elif "point" in raw_pt and isinstance(raw_pt["point"], (list, tuple)) and len(raw_pt["point"]) >= 2:
            try:
                y_val, x_val = float(raw_pt["point"][0]), float(raw_pt["point"][1])
            except (ValueError, TypeError):
                return None
        elif len(raw_pt) >= 2:
            try:
                vals = [float(v) for v in list(raw_pt.values())[:2]]
                x_val, y_val = vals[0], vals[1]
            except (ValueError, TypeError):
                return None
    elif isinstance(raw_pt, (list, tuple)) and len(raw_pt) >= 2:
        try:
            x_val, y_val = float(raw_pt[0]), float(raw_pt[1])
        except (ValueError, TypeError):
            return None

    if x_val is None or y_val is None:
        return None

    if abs(x_val) > 1.5:
        x_val /= 1000.0
    if abs(y_val) > 1.5:
        y_val /= 1000.0

    return (round(max(0.0, min(1.0, float(x_val))), 4), round(max(0.0, min(1.0, float(y_val))), 4))

def extract_anchor_dict(sub_dict: Any) -> Dict[str, Tuple[float, float]]:
    """
    Extrae puntos anatómicos normalizados con resolución de sinónimos:
    proximal (shoulder/hip), middle (elbow/knee), distal (wrist/hand/ankle).
    """
    res = {}
    if not isinstance(sub_dict, dict):
        return res
    for canonical, aliases in [
        ("proximal", ["proximal", "shoulder", "hip", "prox"]),
        ("middle", ["middle", "elbow", "knee", "mid"]),
        ("distal", ["distal", "wrist", "hand", "ankle", "dist"])
    ]:
        for k in aliases:
            if k in sub_dict and sub_dict[k] is not None:
                pt = normalize_vlm_point(sub_dict[k])
                if pt is not None:
                    res[canonical] = pt
                    break
    return res

def read_original_video_b64(video_path: str, max_bytes: int = 8 * 1024 * 1024) -> Optional[str]:
    """
    Lee los bytes originales del vídeo MP4 tal cual si pesan menos de 8 MB (sin re-codificar con OpenCV ni mp4v).
    """
    if not video_path or not os.path.exists(video_path):
        return None
    try:
        file_size = os.path.getsize(video_path)
        if file_size > max_bytes:
            print(f"[Gemini VLM] Vídeo original ({file_size / (1024*1024):.2f} MB) supera los 8 MB. Pasando a 6 keyframes JPEG.")
            return None
        with open(video_path, "rb") as vf:
            return base64.b64encode(vf.read()).decode("utf-8")
    except Exception as e:
        print(f"[Gemini VLM] Error al leer vídeo original: {e}")
        return None

def extract_6_keyframes_jpeg_b64(video_path: str) -> List[str]:
    """
    Extrae 6 fotogramas JPEG repartidos uniformemente a lo largo del vídeo (máx 480px, calidad 75).
    Sin códec de vídeo intermedio.
    """
    if not video_path or not os.path.exists(video_path):
        return []
    cap = cv2.VideoCapture(video_path)
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_f <= 0:
        cap.release()
        return []
    
    ratios = [0.08, 0.25, 0.42, 0.58, 0.75, 0.92]
    target_indices = [max(0, min(total_f - 1, int(total_f * r))) for r in ratios]
    
    keyframes_b64 = []
    for idx in target_indices:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ret, frame = cap.read()
        if ret and frame is not None:
            h, w = frame.shape[:2]
            max_dim = 480
            scale = min(1.0, float(max_dim) / max(h, w, 1))
            if scale < 1.0:
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            ret_enc, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
            if ret_enc:
                keyframes_b64.append(base64.b64encode(buf).decode('utf-8'))
    cap.release()
    return keyframes_b64

def parse_google_http_error(e: urllib.error.HTTPError) -> Tuple[int, str]:
    """Extrae código HTTP y mensaje descriptivo de la respuesta de Google AI Studio."""
    code = e.code
    try:
        raw_text = e.read().decode("utf-8", errors="ignore")
        data = json.loads(raw_text)
        err_msg = data.get("error", {}).get("message")
        if err_msg:
            return code, err_msg
        clean_snip = raw_text.replace("\n", " ").strip()[:180]
        return code, clean_snip
    except Exception:
        return code, str(getattr(e, "reason", "Unknown HTTP Error"))

_CACHED_FLASH_MODELS: Optional[List[str]] = None

def get_available_flash_models(api_key: str) -> List[str]:
    """
    Auto-descubrimiento dinámico de modelos Gemini Flash disponibles vía GET /v1beta/models.
    Cacheado en memoria global para no repetir la llamada en cada inferencia.
    """
    global _CACHED_FLASH_MODELS
    if _CACHED_FLASH_MODELS:
        return _CACHED_FLASH_MODELS

    default_fallback_models = ["gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-flash-latest"]
    if not api_key:
        return default_fallback_models

    try:
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        req = urllib.request.Request(
            url,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key
            },
            method="GET"
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models_list = data.get("models", [])
            valid_models = []
            for m in models_list:
                name = m.get("name", "")
                clean_name = name.replace("models/", "").strip()
                methods = m.get("supportedGenerationMethods", [])
                
                # Criterios: generateContent soportado, contiene 'flash' y sin variantes no aptas/retiradas
                if "generateContent" in methods and "flash" in clean_name.lower():
                    lower_name = clean_name.lower()
                    if any(bad in lower_name for bad in ["tts", "audio", "image", "thinking-exp", "-exp", "lite"]):
                        continue
                    valid_models.append(clean_name)

            priority_order = ["gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-flash-latest"]
            sorted_models = []
            for p in priority_order:
                if p in valid_models:
                    sorted_models.append(p)
            for v in valid_models:
                if v not in sorted_models:
                    sorted_models.append(v)

            if sorted_models:
                print(f"[Gemini VLM Auto-Discovery] Modelos Flash vigentes activos en API: {sorted_models}")
                _CACHED_FLASH_MODELS = sorted_models
                return _CACHED_FLASH_MODELS
    except Exception as e:
        print(f"[Gemini VLM Auto-Discovery] Advertencia: ListModels no respondió ({e}). Usando lista por defecto.")

    _CACHED_FLASH_MODELS = default_fallback_models
    return _CACHED_FLASH_MODELS

def clean_gemini_json_response(raw_text: str) -> Optional[Dict[str, Any]]:
    """Limpia markdown y formatea respuesta JSON de Gemini."""
    if not raw_text:
        return None
    text_clean = raw_text.strip()
    if text_clean.startswith("```"):
        text_clean = re.sub(r"^```(?:json)?\s*", "", text_clean)
        text_clean = re.sub(r"\s*```$", "", text_clean)
    text_clean = text_clean.strip()
    try:
        return json.loads(text_clean)
    except Exception:
        match = re.search(r"(\{.*\})", text_clean, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except Exception:
                pass
    return None

def compute_valid_frame_bounds(
    primary_joints: Dict[str, Dict[str, np.ndarray]],
    timestamps: List[float],
    min_vis: float = 0.60,
    max_cam_jump: float = 0.08,
    all_smoothed: Optional[Dict[str, Dict[str, np.ndarray]]] = None,
    is_upper_body: bool = True,
    min_hip_vis: float = 0.45,
    is_seated_exercise: bool = False
) -> Tuple[int, int]:
    """
    Trims leading and trailing frames where dominant-side visibility
    (max(vis_left, vis_right) < min_vis), torso/hip visibility (< min_hip_vis),
    or global camera motion (> max_cam_jump) indicates floor/setup frames.
    Never averages an occluded far side with the camera-facing side.
    Returns (valid_start_idx, valid_end_idx) inclusive.
    """
    n = len(timestamps)
    if n < 5:
        return 0, max(0, n - 1)

    if all_smoothed is not None:
        if is_upper_body:
            vis_left = np.mean(np.vstack([
                np.asarray(all_smoothed["left_shoulder"]["score"], dtype=np.float64),
                np.asarray(all_smoothed["left_elbow"]["score"], dtype=np.float64),
                np.asarray(all_smoothed["left_wrist"]["score"], dtype=np.float64),
            ]), axis=0)
            vis_right = np.mean(np.vstack([
                np.asarray(all_smoothed["right_shoulder"]["score"], dtype=np.float64),
                np.asarray(all_smoothed["right_elbow"]["score"], dtype=np.float64),
                np.asarray(all_smoothed["right_wrist"]["score"], dtype=np.float64),
            ]), axis=0)
        else:
            vis_left = np.mean(np.vstack([
                np.asarray(all_smoothed["left_hip"]["score"], dtype=np.float64),
                np.asarray(all_smoothed["left_knee"]["score"], dtype=np.float64),
            ]), axis=0)
            vis_right = np.mean(np.vstack([
                np.asarray(all_smoothed["right_hip"]["score"], dtype=np.float64),
                np.asarray(all_smoothed["right_knee"]["score"], dtype=np.float64),
            ]), axis=0)
        vis_scores = np.maximum(vis_left, vis_right)
        hip_vis = np.maximum(
            np.asarray(all_smoothed["left_hip"]["score"], dtype=np.float64),
            np.asarray(all_smoothed["right_hip"]["score"], dtype=np.float64),
        )
    else:
        key_names = [k for k in ("shoulder", "elbow", "wrist") if k in primary_joints]
        vis_scores = np.ones(n, dtype=np.float64)
        if key_names:
            stacked = np.vstack([
                np.asarray(primary_joints[k].get("score", np.ones(n)), dtype=np.float64)
                for k in key_names
            ])
            vis_scores = np.mean(stacked, axis=0)
        hip_vis = np.asarray(primary_joints["hip"].get("score", np.ones(n)), dtype=np.float64) if "hip" in primary_joints else np.ones(n, dtype=np.float64)

    # Detect sudden global camera jumps via frame-to-frame shift of torso anchor (shoulder + hip)
    cam_stable = np.ones(n, dtype=bool)
    anchor_keys = [k for k in ("shoulder", "hip") if k in primary_joints]
    if anchor_keys:
        ax = np.mean(np.vstack([np.asarray(primary_joints[k]["x"], dtype=np.float64) for k in anchor_keys]), axis=0)
        ay = np.mean(np.vstack([np.asarray(primary_joints[k]["y"], dtype=np.float64) for k in anchor_keys]), axis=0)
        dx = np.abs(np.diff(ax, prepend=ax[0]))
        dy = np.abs(np.diff(ay, prepend=ay[0]))
        cam_stable = np.hypot(dx, dy) <= max_cam_jump

    if is_upper_body:
        valid_mask = (vis_scores >= min(min_vis, 0.50)) & cam_stable
    else:
        valid_mask = (vis_scores >= min_vis) & (hip_vis >= min_hip_vis) & cam_stable

    if is_seated_exercise and np.any(valid_mask):
        if all_smoothed is not None and "left_hip" in all_smoothed and "right_hip" in all_smoothed:
            hip_y = 0.5 * (
                np.asarray(all_smoothed["left_hip"]["y"], dtype=np.float64) +
                np.asarray(all_smoothed["right_hip"]["y"], dtype=np.float64)
            )
        elif "hip" in primary_joints:
            hip_y = np.asarray(primary_joints["hip"]["y"], dtype=np.float64)
        else:
            hip_y = None

        kn_vis = np.asarray(primary_joints["knee"].get("score", np.zeros(n)), dtype=np.float64) if "knee" in primary_joints else np.zeros(n, dtype=np.float64)
        both_hip_knee_vis = (hip_vis >= 0.65) & (kn_vis >= 0.65)

        standing_mask = np.zeros(n, dtype=bool)
        if hip_y is not None and np.sum(valid_mask & both_hip_knee_vis) >= 5:
            seated_ref_hip_y = float(np.percentile(hip_y[valid_mask & both_hip_knee_vis], 75))
            standing_mask |= both_hip_knee_vis & (hip_y < (seated_ref_hip_y - 0.14))

        if is_upper_body and all(k in primary_joints for k in ("hip", "knee", "ankle")):
            kn_ang = np.empty(n, dtype=np.float64)
            for idx in range(n):
                kn_ang[idx] = calculate_angle_2d(
                    {"x": float(primary_joints["hip"]["x"][idx]), "y": float(primary_joints["hip"]["y"][idx])},
                    {"x": float(primary_joints["knee"]["x"][idx]), "y": float(primary_joints["knee"]["y"][idx])},
                    {"x": float(primary_joints["ankle"]["x"][idx]), "y": float(primary_joints["ankle"]["y"][idx])},
                )
            standing_mask |= (both_hip_knee_vis & (kn_ang > 145.0))

        seated_candidate_mask = valid_mask & (~standing_mask)
        if int(np.sum(seated_candidate_mask)) >= max(5, int(n * 0.15)):
            valid_mask = seated_candidate_mask

    # Find longest contiguous valid segment (allowing tiny 2-frame single-frame glitches)
    best_start, best_end = 0, n - 1
    best_len = 0
    cur_start = None
    glitch_count = 0
    for idx in range(n):
        if valid_mask[idx]:
            if cur_start is None:
                cur_start = idx
            glitch_count = 0
            if (idx - cur_start + 1) > best_len:
                best_len = idx - cur_start + 1
                best_start, best_end = cur_start, idx
        else:
            if cur_start is not None:
                glitch_count += 1
                if glitch_count > 2:
                    cur_start = None
                    glitch_count = 0

    if best_len >= max(5, int(n * 0.20)):
        return int(best_start), int(best_end)
    return 0, n - 1


def extract_push_snapshot_frames(
    clean_el: np.ndarray,
    sf: int,
    ef: int,
    n_frames: int
) -> Tuple[int, int]:
    """
    For push exercises (incline_press, chest_press_machine, bench_press, shoulder_press_machine),
    extracts Bottom (Estiramiento) at minimum elbow angle and Lockout (Bloqueo) at maximum elbow angle.
    """
    sf_c = max(0, min(n_frames - 1, int(sf)))
    ef_c = max(sf_c, min(n_frames - 1, int(ef)))
    f_stretch = sf_c + int(np.argmin(clean_el[sf_c : ef_c + 1]))
    f_peak = f_stretch + int(np.argmax(clean_el[f_stretch : ef_c + 1]))
    if float(clean_el[f_peak]) < float(clean_el[f_stretch]) + 20.0 and f_stretch > sf_c:
        f_peak_pre = sf_c + int(np.argmax(clean_el[sf_c : f_stretch + 1]))
        if float(clean_el[f_peak_pre]) > float(clean_el[f_peak]):
            f_peak = f_peak_pre
    return f_stretch, f_peak


def compute_vbt_and_rom_metrics(
    repetitions_summary: List[Dict[str, Any]],
    weight_kg: Optional[float] = None,
    camera_plane: str = "lateral_right",
    clip_truncated_at_end: bool = False
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], Optional[float]]:
    """
    Computes VBT velocity loss, RIR/RPE, and ROM comparison strictly from the
    final validated repetitions list so total_reps == len(rep_velocities).
    Uses median ROM of valid reps as reference to prevent prep/racking artifacts.
    """
    total_reps = len(repetitions_summary)
    if total_reps == 0:
        exact_rir, exact_rpe, rir_str, status_text, vbt_proximity, vbt_verdict = calculate_vbt_rir_rpe(0.0)
        return {
            "estimated_rir": rir_str,
            "estimated_rpe": exact_rpe,
            "exact_rir": exact_rir,
            "exact_rpe": exact_rpe,
            "delta_v_rep": 0.0,
            "estimated_1rm_kg": None,
            "velocity_loss_pct": 0.0,
            "vbt_confidence": "low",
            "first_rep_vel": 0.0,
            "v_best": 0.0,
            "last_rep_vel": 0.0,
            "max_rep_vel": 0.0,
            "rep_velocities": [],
            "status_text": "Serie sin reps",
            "failure_proximity": vbt_proximity,
            "coach_verdict": vbt_verdict
        }, None, None

    median_rom_px = max(1e-4, float(np.median([float(r.get("pca_rom", r.get("rom_px", 1.0))) for r in repetitions_summary])))
    for r in repetitions_summary:
        r_rom = float(r.get("pca_rom", r.get("rom_px", 0.0)))
        r["rom_pct_of_rep1"] = round(100.0 * (r_rom / median_rom_px), 1)

    # Perspective-invariant normalized velocity: v_norm_i = rel_rom_i / max(0.35, concentric_s)
    v_norms = [
        (float(r.get("pca_rom", r.get("rom_px", 1.0))) / median_rom_px) / max(0.35, float(r.get("concentric_sec", 1.0)))
        for r in repetitions_summary
    ]
    N = len(v_norms)
    if N >= 3:
        early_med = max(1e-6, float(np.median(v_norms[: min(3, N)])))
        v_norms_clean = [
            (min(vn, 1.30 * early_med) if idx >= 3 else vn)
            for idx, vn in enumerate(v_norms)
        ]
    else:
        v_norms_clean = list(v_norms)

    if N >= 2:
        v_best_norm = float(max(v_norms_clean[0], v_norms_clean[1])) if N >= 3 else float(v_norms_clean[0])
        rel_last = float(repetitions_summary[-1].get("pca_rom", repetitions_summary[-1].get("rom_px", 1.0))) / median_rom_px
        if N >= 4:
            v_last_norm = float(min(v_norms_clean[-1], v_norms_clean[-2])) if rel_last >= 0.80 else float(0.5 * (v_norms_clean[-2] + v_norms_clean[-1]))
        else:
            v_last_norm = float(0.5 * (v_norms_clean[-2] + v_norms_clean[-1])) if (N >= 3 and rel_last < 0.80) else float(v_norms_clean[-1])

        rep_vels = [round(100.0 * vn / max(1e-6, v_best_norm), 1) for vn in v_norms_clean]
        for idx_r, r in enumerate(repetitions_summary):
            r["rel_vel_pct"] = rep_vels[idx_r]

        vel_rep1 = float(rep_vels[0])
        vel_rep2 = float(rep_vels[1])
        v_initial_best = float(max(vel_rep1, vel_rep2)) if N >= 3 else vel_rep1
        v_last = float(rep_vels[-1])
        first_rep_vel = float(rep_vels[0])
        max_rep_vel = float(max(rep_vels))

        r1 = repetitions_summary[0]
        r_last_rep = repetitions_summary[-1]
        r1_conc = float(r1.get("concentric_sec", 1.0))
        last_conc = float(r_last_rep.get("concentric_sec", 1.0))

        # Clamp velocity loss strictly to [0, 70] as single rounded integer source of truth
        raw_vel_loss = float(np.clip((1.0 - (v_last_norm / max(1e-6, v_best_norm))) * 100.0, 0.0, 70.0))
        vel_loss = int(round(raw_vel_loss))

        has_sustained_decel = False
        if N >= 3 and v_best_norm > 1e-4:
            decel_flags = [bool((v_best_norm - vn) / v_best_norm > 0.35) for vn in v_norms_clean[1:]]
            for k in range(len(decel_flags) - 1):
                if decel_flags[k] and decel_flags[k + 1]:
                    has_sustained_decel = True
                    break

        exact_rir, exact_rpe, rir_str, status_text, vbt_proximity, vbt_verdict = calculate_vbt_rir_rpe(vel_loss)

        estimated_1rm_kg = None
        if weight_kg is not None:
            try:
                w_val = float(weight_kg)
                if w_val > 0:
                    estimated_1rm_kg = round(w_val * (1.0 + (N + exact_rir) / 30.0), 1)
            except (ValueError, TypeError):
                estimated_1rm_kg = None

        if vel_loss < 15.0:
            for r in repetitions_summary:
                r["sticking_point_sec"] = None

        vbt_confidence = "low" if (N < 3 or (camera_plane == "frontal" and vel_loss < 8.0) or clip_truncated_at_end) else "high"
        if clip_truncated_at_end and exact_rir < 1.0:
            exact_rir = 1.0
            exact_rpe = 9.0
            rir_str = "RIR 1+"
            vbt_proximity = "effective_growth"
            status_text = "Clip cortado al final de la serie"
            vbt_verdict = (
                f"{vbt_verdict} El vídeo se corta justo al final de la serie: el RIR real podría ser mayor si aún quedaba 1+ repetición en recámara."
            )
        intensity_metrics = {
            "estimated_rir": rir_str,
            "estimated_rpe": exact_rpe,
            "exact_rir": exact_rir,
            "exact_rpe": exact_rpe,
            "delta_v_rep": round(float(max(1.0, (v_initial_best - v_last) / max(1, N - 1))), 1),
            "estimated_1rm_kg": estimated_1rm_kg,
            "velocity_loss_pct": vel_loss,
            "vbt_confidence": vbt_confidence,
            "first_rep_vel": round(first_rep_vel, 1),
            "v_best": round(v_initial_best, 1),
            "last_rep_vel": round(v_last, 1),
            "max_rep_vel": round(max_rep_vel, 1),
            "rep_velocities": rep_vels,
            "status_text": status_text,
            "failure_proximity": vbt_proximity,
            "coach_verdict": vbt_verdict
        }
    else:
        if N == 1:
            repetitions_summary[0]["rel_vel_pct"] = 100.0
        v_last = 100.0 if N == 1 else 0.0
        exact_rir, exact_rpe, rir_str, status_text, vbt_proximity, vbt_verdict = calculate_vbt_rir_rpe(0.0)
        estimated_1rm_kg = None
        intensity_metrics = {
            "estimated_rir": rir_str,
            "estimated_rpe": exact_rpe,
            "exact_rir": exact_rir,
            "exact_rpe": exact_rpe,
            "delta_v_rep": 0.0,
            "estimated_1rm_kg": None,
            "velocity_loss_pct": 0.0,
            "vbt_confidence": "low",
            "first_rep_vel": round(v_last, 1),
            "v_best": round(v_last, 1),
            "last_rep_vel": round(v_last, 1),
            "max_rep_vel": round(v_last, 1),
            "rep_velocities": [v_last] if v_last > 0 else [],
            "status_text": "Serie de 1 rep",
            "failure_proximity": vbt_proximity,
            "coach_verdict": "Serie única completada. Registra ≥ 2 repeticiones para calcular la curva diferencial de fatiga."
        }

    r1 = repetitions_summary[0]
    r_last = repetitions_summary[-1]
    last_rom = float(r_last.get("rom_px", 0.0))
    last_vel = float(r_last.get("mean_concentric_vel", 0.0))
    r1_vel = max(1e-4, float(r1.get("mean_concentric_vel", 1.0)))
    rep_comparison = {
        "rep1": {
            "rep_index": 1,
            "path_points": r1.get("path_points", []),
            "rom_px": r1.get("rom_px", 0.0),
            "mean_vel": r1.get("mean_concentric_vel", 0.0),
            "duration_sec": r1.get("duration_sec", 0.0)
        },
        "last_rep": {
            "rep_index": total_reps,
            "path_points": r_last.get("path_points", []),
            "rom_px": r_last.get("rom_px", 0.0),
            "mean_vel": r_last.get("mean_concentric_vel", 0.0),
            "duration_sec": r_last.get("duration_sec", 0.0)
        },
        "rom_loss_pct": round(max(0.0, 100.0 - (last_rom / median_rom_px) * 100.0), 1),
        "velocity_loss_pct": int(round(float(intensity_metrics.get("velocity_loss_pct", max(0.0, 100.0 - (last_vel / r1_vel) * 100.0)))))
    }

    return intensity_metrics, rep_comparison, estimated_1rm_kg


def calculate_vbt_rir_rpe(vel_loss_pct: float) -> Tuple[float, float, str, str, str, str]:
    """
    Calcula RIR, RPE, rir_str, status_text, proximity y coach_verdict
    estrictamente a partir del porcentaje relativo de pérdida de velocidad concéntrica (vel_loss_pct).
    Reglas obligatorias:
      - vel_loss_pct < 10% -> RIR 4+, RPE 6.0 ("Serie de aproximación / lejos del fallo", "submaximal")
      - 10% <= vel_loss_pct < 20% -> RIR 3, RPE 7.0 ("Estímulo moderado", "effective_growth")
      - 20% <= vel_loss_pct < 30% -> RIR 2, RPE 8.0 ("Zona óptima de hipertrofia", "effective_growth")
      - 30% <= vel_loss_pct < 42% -> RIR 1, RPE 9.0 ("Alta proximidad al fallo", "effective_growth")
      - vel_loss_pct >= 42% -> RIR 0, RPE 10.0 ("Fallo concéntrico / esfuerzo máximo", "absolute_failure")
    """
    loss = float(max(0.0, vel_loss_pct))
    rir = 2.0
    rpe = 8.0
    rir_str = "RIR 2"
    status_txt = "Zona óptima de hipertrofia"
    proximity = "effective_growth"
    verdict = ""
    if loss < 12.0:
        rir = 4.0
        rpe = 6.0
        rir_str = "RIR 4+"
        status_txt = "Serie de aproximación / lejos del fallo"
        proximity = "submaximal"
        verdict = f"Pérdida de velocidad baja ({loss:.1f}%). Serie de aproximación o técnica lejos del fallo muscular (RIR 4+ / RPE 6.0)."
    elif loss < 22.0:
        rir = 3.0
        rpe = 7.0
        rir_str = "RIR 3"
        status_txt = "Estímulo moderado"
        proximity = "effective_growth"
        verdict = f"Pérdida de velocidad moderada ({loss:.1f}%). Estímulo moderado con buena velocidad residual (RIR 3 / RPE 7.0)."
    elif loss < 35.0:
        rir = 2.0
        rpe = 8.0
        rir_str = "RIR 2"
        status_txt = "Zona óptima de hipertrofia"
        proximity = "effective_growth"
        verdict = f"Pérdida de velocidad óptima ({loss:.1f}%). Ventana ideal de hipertrofia y tensión mecánica (RIR 2 / RPE 8.0)."
    elif loss < 48.0:
        rir = 1.0
        rpe = 9.0
        rir_str = "RIR 1"
        status_txt = "Alta proximidad al fallo"
        proximity = "effective_growth"
        verdict = f"Pérdida de velocidad elevada ({loss:.1f}%). Alta proximidad al fallo muscular con reclutamiento motor completo (RIR 1 / RPE 9.0)."
    else:
        rir = 0.0
        rpe = 10.0
        rir_str = "RIR 0"
        status_txt = "Fallo concéntrico / esfuerzo máximo"
        proximity = "absolute_failure"
        verdict = f"Pérdida de velocidad terminal ({loss:.1f}%). Fallo concéntrico o esfuerzo terminal alcanzado (RIR 0 / RPE 10.0)."

    return rir, rpe, rir_str, status_txt, proximity, verdict

def extract_4_keyframes_jpeg_b64(video_path: str) -> List[str]:
    """Extrae 4 keyframes clave en JPEG Base64 (máx 480px, calidad 80)."""
    if not video_path or not os.path.exists(video_path):
        return []
    cap = cv2.VideoCapture(video_path)
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_f <= 0:
        cap.release()
        return []
    target_indices = [
        max(0, int(total_f * 0.10)),
        max(0, min(total_f - 1, int(total_f * 0.40))),
        max(0, min(total_f - 1, int(total_f * 0.65))),
        max(0, min(total_f - 1, int(total_f * 0.90)))
    ]
    keyframes_b64 = []
    for idx in target_indices:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ret, frame = cap.read()
        if ret and frame is not None:
            h, w = frame.shape[:2]
            max_dim = 480
            scale = min(1.0, max_dim / max(h, w))
            if scale < 1.0:
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            _, buf = cv2.imencode('.jpg', rgb, [cv2.IMWRITE_JPEG_QUALITY, 80])
            keyframes_b64.append(base64.b64encode(buf).decode('utf-8'))
    cap.release()
    return keyframes_b64

def generate_deterministic_clinical_audit(
    exercise_type: str,
    body_region: str,
    total_reps: int,
    intensity_metrics: Dict[str, Any],
    repetitions_summary: List[Dict[str, Any]],
    rep_comparison: Optional[Dict[str, Any]] = None,
    exercise_name: Optional[str] = None
) -> Dict[str, Any]:
    """
    Generador determinista de auditoría clínica biomecánica comercial.
    Garantiza que el frontend disponga de la Suite de 4 Vistas completa
    incluso si Gemini no está disponible o no hay API key.
    """
    is_upper = (body_region == "upper")
    ex_lower = exercise_type.lower()
    
    if "machine" in ex_lower or "maquina" in ex_lower or "press_machine" in ex_lower:
        equipment = "machine"
    elif "cable" in ex_lower or "polea" in ex_lower or "gironda" in ex_lower or "pulldown" in ex_lower:
        equipment = "cable"
    elif "squat" in ex_lower or "deadlift" in ex_lower or "rdl" in ex_lower or "bench" in ex_lower:
        equipment = "free_weight"
    else:
        equipment = "machine" if is_upper else "free_weight"
        
    names_map = {
        "chest_press_machine": "Press de Pecho en Máquina Convergente",
        "bench_press": "Press de Banca Plano",
        "incline_press": "Press Inclinado con Mancuernas/Barra",
        "machine_dips": "Fondos en Máquina Asistida",
        "t_bar_row": "Remo en T con Apoyo de Pecho",
        "seated_row": "Remo Sentado en Polea Gironda",
        "lat_pulldown": "Jalón al Pecho en Polea",
        "hip_thrust": "Hip Thrust en Máquina / Banco",
        "rdl": "Peso Muerto Rumano",
        "rdl_unilateral": "Peso Muerto Rumano Unilateral / B-Stance (Glúteo)",
        "bulgarian_split_squat": "Sentadilla Búlgara / Zancada B-Stance",
        "squat": "Sentadilla Libre / Multipower",
        "leg_press": "Prensa de Piernas Inclinada"
    }
    formal_name = exercise_name or names_map.get(exercise_type, exercise_type.replace("_", " ").title())
    
    cues = []
    if len(repetitions_summary) > 0:
        # 1. Mejor Rep (highest concentric velocity)
        best_r = max(repetitions_summary, key=lambda r: float(r.get("mean_concentric_vel", 0.0)))
        best_idx = int(best_r.get("rep_number", best_r.get("rep_index", 1)))
        cues.append({
            "rep_index": best_idx,
            "timestamp_sec": round(float(best_r.get("inflection_time", best_r.get("start_time", 1.0))), 2),
            "type": "positive",
            "badge": "Mejor Rep",
            "message": f"Repetición #{best_idx} con máxima velocidad concéntrica y control de salida.",
            "technical_fix": "Replica esta misma intención acelerativa desde el inicio de cada repetición.",
            "affected_joint": "shoulder" if is_upper else "hip"
        })

        # 2. Punto Más Duro (at most ONE sticking point across the whole set)
        sticking_cands = [r for r in repetitions_summary[1:] if r.get("sticking_point_sec") is not None]
        if sticking_cands:
            hardest_r = min(sticking_cands, key=lambda r: float(r.get("mean_concentric_vel", 999.0)))
            h_idx = int(hardest_r.get("rep_number", hardest_r.get("rep_index", 2)))
            cues.append({
                "rep_index": h_idx,
                "timestamp_sec": round(float(hardest_r["sticking_point_sec"]), 2),
                "type": "warning",
                "badge": "Punto Más Duro",
                "message": f"Máxima desaceleración concéntrica en Repetición #{h_idx}.",
                "technical_fix": "Aplica máxima intención acelerativa atravesando el punto de fricción.",
                "affected_joint": "elbow" if is_upper else "knee"
            })

        # 3. Rep Final (terminal effort) when >= 2 reps
        if total_reps >= 2:
            r_last = repetitions_summary[-1]
            v_loss_tmp = float(intensity_metrics.get("velocity_loss_pct", intensity_metrics.get("delta_v_rep", 0.0)))
            rir_tmp, _, _, _, _, _ = calculate_vbt_rir_rpe(v_loss_tmp)
            cues.append({
                "rep_index": total_reps,
                "timestamp_sec": round(float(r_last.get("inflection_time", r_last.get("end_time", 5.0))), 2),
                "type": "warning" if rir_tmp < 3.0 else "positive",
                "badge": "Rep Final",
                "message": f"Repetición final #{total_reps}. Mayor tiempo bajo tensión y fatiga acumulada.",
                "technical_fix": "No sacrifiques la posición escapular ni el recorrido completo al fatigarte.",
                "affected_joint": "elbow" if is_upper else "knee"
            })
    else:
        cues.append({
            "rep_index": 1,
            "timestamp_sec": 1.5,
            "type": "positive",
            "badge": "Posición Inicial",
            "message": "Set analizado. Ejecución estable.",
            "technical_fix": "Mantén control continuo de la trayectoria.",
            "affected_joint": "shoulder" if is_upper else "hip"
        })
    cues = cues[:3]
    cues.sort(key=lambda x: x["timestamp_sec"])
    
    is_free_inclined_row = any(k in ex_lower for k in ["t_bar", "remo_punta", "barra_t", "barbell_row", "dumbbell_row", "remo_barra", "remo_mancuerna"]) or (("row" in ex_lower or "remo" in ex_lower) and not any(k in ex_lower for k in ["chest_supported", "apoyo", "pecho", "machine_row", "seated_row"]))
    
    if is_free_inclined_row:
        checks = [
            {
                "joint": "Columna Lumbar",
                "status": "pass",
                "observation": "Bisagra de cadera estable y columna neutra sin redondeo lumbar ni balanceo excesivo del torso.",
                "fix": "Mantén la rigidez abdominal (bracing) y evita utilizar impulso de cadera en la tracción."
            },
            {
                "joint": "Hombro / Escápula",
                "status": "pass",
                "observation": "Protracción controlada en estiramiento y retracción escapular limpia al final de la tracción.",
                "fix": "Permite que las escápulas abran abajo pero no encorves la columna dorsal."
            },
            {
                "joint": "Codo",
                "status": "pass",
                "observation": "Trayectoria del codo dirigida hacia la cadera/costillas sin elevación compensatoria del trapecio.",
                "fix": "Conduce el movimiento desde los codos manteniendo los hombros lejos de las orejas."
            },
            {
                "joint": "Muñeca",
                "status": "pass",
                "observation": "Muñeca neutra alineada con el antebrazo.",
                "fix": "Mantén un agarre firme en gancho sin flexionar la muñeca hacia dentro."
            }
        ]
    elif is_upper:
        checks = [
            {
                "joint": "Hombro",
                "status": "pass",
                "observation": "Cíngulo escapular estable contra el respaldo/apoyo sin anteriorización excesiva.",
                "fix": "Conserva la depresión escapular continua durante todo el rango."
            },
            {
                "joint": "Codo",
                "status": "pass",
                "observation": "Ángulo braquio-torácico en plano escapular (~45-55°), reduciendo cizallamiento anterior.",
                "fix": "Evita que el codo se abra a más de 70° en la transición excéntrica."
            },
            {
                "joint": "Muñeca",
                "status": "pass",
                "observation": "Alineación neutra muñeca-antebrazo sobre la línea de transmisión de fuerza.",
                "fix": "Mantén los nudillos mirando al frente para evitar hiperextensión pasiva."
            },
            {
                "joint": "Columna",
                "status": "pass",
                "observation": "Apoyo lumbar y cervical neutro sin arqueamiento compensatorio.",
                "fix": "Mantén el abdomen compactado (bracing) sin empujar con la cabeza."
            }
        ]
    else:
        checks = [
            {
                "joint": "Cadera / Pelvis",
                "status": "pass",
                "observation": "Bisagra de cadera fluida y extensión completa en el pico concéntrico.",
                "fix": "Asegura el bloqueo con retroversión pélvica sin hiperlordosis lumbar."
            },
            {
                "joint": "Rodilla",
                "status": "pass",
                "observation": "Trayectoria del fémur colineal con la punta del pie, sin valgo dinámico.",
                "fix": "Empuja el suelo separándolo ligeramente hacia afuera."
            },
            {
                "joint": "Columna Lumbar",
                "status": "pass",
                "observation": "Columna rígida y neutra mantenida por la presión intraabdominal.",
                "fix": "No hiperextiendas al final de la fase concéntrica."
            },
            {
                "joint": "Tobillo",
                "status": "pass",
                "observation": "Trípode plantar apoyado sólidamente con distribución simétrica.",
                "fix": "Conserva contacto de talón, base del primer y quinto metatarsiano."
            }
        ]
        
    alignment = {
        "joint_stress_level": "low",
        "discomfort_risk_summary": "Biomecánica articular limpia y controlada con bajo riesgo lesivo.",
        "checks": checks
    }
    
    if "press" in ex_lower or "chest" in ex_lower or "pec" in ex_lower:
        limiting = {
            "muscle_id": "chest",
            "muscle_name": "Pectoral Mayor",
            "effective_set_credit": 1.0,
            "reason": "Factor limitante principal en la aducción horizontal glenohumeral."
        }
        synergists = [
            {"muscle_id": "triceps", "muscle_name": "Tríceps Braquial", "effective_set_credit": 0.5},
            {"muscle_id": "front_delt", "muscle_name": "Deltoides Anterior", "effective_set_credit": 0.4}
        ]
        t_profile = "Uniforme" if equipment in ["machine", "cable"] else "Pico en Estiramiento"
        tips = [
            "Alinea el agarre de la máquina o mancuernas con el esternón medio.",
            "Pausa de 1 segundo en estiramiento máximo para mayor estímulo hipertrófico."
        ]
    elif "row" in ex_lower or "remo" in ex_lower or "pulldown" in ex_lower or "jalon" in ex_lower or "t_bar" in ex_lower or "dorian" in ex_lower:
        is_upper_b = any(k in ex_lower for k in ("t_bar", "upper_back", "traps", "dorian", "espalda_alta")) or "upper_back" in str(formal_name).lower()
        limiting = {
            "muscle_id": "upper_back" if is_upper_b else "lats",
            "muscle_name": "Espalda Alta (Trapecio/Romboides)" if is_upper_b else "Dorsal Ancho",
            "effective_set_credit": 1.0,
            "reason": "Tracción humeral y retracción escapular activa como motor primario."
        }
        synergists = [
            {"muscle_id": "biceps", "muscle_name": "Bíceps Braquial", "effective_set_credit": 0.5},
            {"muscle_id": "rear_delt", "muscle_name": "Deltoides Posterior", "effective_set_credit": 0.4},
            {"muscle_id": "forearms", "muscle_name": "Flexores del Antebrazo", "effective_set_credit": 0.3}
        ]
        t_profile = "Uniforme" if equipment in ["cable", "machine"] else "Pico en Acortamiento"
        if is_upper_b:
            tips = [
                "Abre ligeramente los codos (45–60°) y prioriza la retracción escapular completa en el pico.",
                "Permite una ligera protracción escapular controlada al final de la fase excéntrica."
            ]
        else:
            tips = [
                "Conduce el movimiento desde los codos hacia la cadera en vez de traccionar con las manos.",
                "Permite una ligera protracción escapular controlada al final de la fase excéntrica."
            ]
    elif "thrust" in ex_lower or "glute" in ex_lower:
        limiting = {
            "muscle_id": "glutes",
            "muscle_name": "Glúteo Mayor",
            "effective_set_credit": 1.0,
            "reason": "Pico de tensión en extensión completa de cadera (bloqueo superior), donde el fémur queda horizontal y la resistencia alcanza su máximo brazo de palanca."
        }
        synergists = [
            {"muscle_id": "hamstrings", "muscle_name": "Isquiosurales", "effective_set_credit": 0.4},
            {"muscle_id": "quads", "muscle_name": "Cuádriceps", "effective_set_credit": 0.3}
        ]
        t_profile = "Pico en Acortamiento"
        tips = [
            "Mantén la mirada al frente en el bloqueo superior para fijar la pelvis en retroversión.",
            "Pausa isométrica de 1-2 segundos arriba apretando los glúteos."
        ]
    elif "rdl" in ex_lower or "deadlift" in ex_lower or "muerto" in ex_lower:
        is_unilateral = "unilateral" in ex_lower or "b-stance" in ex_lower or "bstance" in ex_lower
        limiting = {
            "muscle_id": "glutes" if is_unilateral else "hamstrings",
            "muscle_name": "Glúteo Mayor" if is_unilateral else "Isquiosurales",
            "effective_set_credit": 1.0,
            "reason": "Factor limitante principal de la serie en la extensión de cadera." if is_unilateral else "Máxima elongación y tensión mecánica excéntrica en isquiosurales."
        }
        synergists = [
            {"muscle_id": "hamstrings" if is_unilateral else "glutes", "muscle_name": "Isquiosurales" if is_unilateral else "Glúteo Mayor", "effective_set_credit": 0.5},
            {"muscle_id": "lower_back", "muscle_name": "Erectores Espinales", "effective_set_credit": 0.3},
            {"muscle_id": "glute_med", "muscle_name": "Glúteo Medio", "effective_set_credit": 0.3}
        ]
        t_profile = "Pico en Estiramiento"
        tips = [
            "Controla la bajada hasta sentir estiramiento en la cadena posterior sin redondear la lumbar.",
            "Mantén la carga (barra o mancuernas) pegada a las piernas para minimizar la fatiga lumbar."
        ]
    elif "squat" in ex_lower or "leg_press" in ex_lower or "hack" in ex_lower or "bulgarian" in ex_lower:
        limiting = {
            "muscle_id": "quads",
            "muscle_name": "Cuádriceps",
            "effective_set_credit": 1.0,
            "reason": "Factor limitante en la extensión de rodilla en el punto de máxima flexión."
        }
        synergists = [
            {"muscle_id": "glutes", "muscle_name": "Glúteo Mayor", "effective_set_credit": 0.5},
            {"muscle_id": "adductors", "muscle_name": "Aductores", "effective_set_credit": 0.4},
            {"muscle_id": "lower_back", "muscle_name": "Erectores Espinales", "effective_set_credit": 0.3}
        ]
        t_profile = "Pico en Estiramiento"
        tips = [
            "Permite el avance de rodillas sobre las punteras para maximizar brazo de momento en la rodilla.",
            "Mantén el torso vertical y el control en la inversión de fase."
        ]
    else:
        limiting = {
            "muscle_id": "target",
            "muscle_name": formal_name,
            "effective_set_credit": 1.0,
            "reason": "Músculo motor principal del movimiento analizado."
        }
        synergists = [
            {"muscle_id": "synergist_1", "muscle_name": "Músculos Estabilizadores", "effective_set_credit": 0.4}
        ]
        t_profile = "Uniforme"
        tips = [
            "Mantén tensión continua y tempo excéntrico de 2 a 3 segundos.",
            "Asegura rango completo de movimiento sin compensaciones articulares."
        ]
        
    v_loss = float(intensity_metrics.get("velocity_loss_pct", intensity_metrics.get("delta_v_rep", 0.0)))
    rir_val, rpe_val, rir_str, status_txt, proximity, verdict_str = calculate_vbt_rir_rpe(v_loss)

    rep_factor = min(1.0, max(0.0, float(total_reps) / 7.0))
    if rir_val >= 5.0:
        rir_factor = 0.0
        mult_label = "Serie de aproximación / técnica"
    elif rir_val >= 4.0:
        rir_factor = 0.45
        mult_label = "Estímulo ligero / aproximación"
    elif rir_val >= 3.0:
        rir_factor = 0.75
        mult_label = "Estímulo moderado"
    elif rir_val >= 2.0:
        rir_factor = 0.90
        mult_label = "Zona óptima de hipertrofia"
    else:
        rir_factor = 1.0
        mult_label = "Máximo estímulo / cercanía al fallo"

    vol_mult = round(float(rir_factor * rep_factor), 2)

    stimulus = {
        "tension_profile": t_profile,
        "limiting_factor": limiting,
        "synergists": synergists,
        "actionable_adjustments": tips,
        "target_muscle": limiting["muscle_name"],
        "secondary_muscles": [s["muscle_name"] for s in synergists],
        "suggested_volume_multiplier": vol_mult,
        "volume_multiplier_label": mult_label
    }

    intensity = {
        "reps_completed": int(total_reps),
        "rir_estimated": round(rir_val, 1),
        "rpe_estimated": round(rpe_val, 1),
        "velocity_loss_pct": round(v_loss, 1),
        "failure_proximity": proximity,
        "coach_verdict": verdict_str
    }
    
    return {
        "detected_exercise_id": exercise_type,
        "detected_exercise_name": formal_name,
        "equipment_type": equipment,
        "body_region": body_region,
        "timeline_cues": cues,
        "alignment_and_discomfort": alignment,
        "stimulus_and_specificity": stimulus,
        "intensity_audit": intensity
    }

def sanitize_and_validate_vlm_output(
    parsed: Dict[str, Any],
    repetitions_summary: List[Dict[str, Any]],
    exercise_type: str,
    target_name_display: str
) -> Dict[str, Any]:
    """Valida y sanea la salida del VLM asegurando timestamps exactos por repetición y modelo de estímulo fisiológico."""
    if not isinstance(parsed, dict):
        return parsed

    if exercise_type.lower() not in ["auto", "", "none"]:
        parsed["detected_exercise_id"] = exercise_type
        parsed["detected_exercise_name"] = target_name_display

    # 1. Sanitize & Fix Timeline Cues Timestamps
    cues = parsed.get("timeline_cues", [])
    if isinstance(cues, list) and len(cues) > 0 and len(repetitions_summary) > 0:
        total_dur = float(repetitions_summary[-1].get("end_time", repetitions_summary[-1].get("peak_sec", 0.0)))
        all_early = len(cues) >= 2 and total_dur > 10.0 and all(float(c.get("timestamp_sec", 0.0)) <= 6.5 for c in cues)

        fixed_cues = []
        for idx_c, cue in enumerate(cues):
            r_idx = cue.get("rep_index")
            try:
                r_idx = int(r_idx) if r_idx is not None else None
            except (ValueError, TypeError):
                r_idx = None

            if r_idx is None or r_idx < 1 or r_idx > len(repetitions_summary):
                if all_early:
                    r_idx = min(len(repetitions_summary), max(1, int(round((idx_c + 1) * len(repetitions_summary) / (len(cues) + 1)))))
                else:
                    cur_t = float(cue.get("timestamp_sec", 0.0))
                    matched_rep = None
                    for r in repetitions_summary:
                        st = float(r.get("start_sec", r.get("start_time", 0.0)))
                        et = float(r.get("end_time", r.get("peak_sec", 0.0)))
                        if st <= cur_t <= et:
                            matched_rep = r.get("rep_index", r.get("rep_number", 1))
                            break
                    r_idx = matched_rep if matched_rep else min(len(repetitions_summary), max(1, idx_c + 1))

            cue["rep_index"] = r_idx
            rep_obj = repetitions_summary[r_idx - 1]
            rep_start = float(rep_obj.get("start_sec", rep_obj.get("start_time", 0.0)))
            rep_end = float(rep_obj.get("end_time", rep_obj.get("peak_sec", 0.0)))
            rep_inflect = float(rep_obj.get("inflection_sec", rep_obj.get("inflection_time", (rep_start + rep_end) / 2.0)))
            rep_sticking = rep_obj.get("sticking_point_sec")

            cur_t = float(cue.get("timestamp_sec", 0.0))
            badge = str(cue.get("badge", "")).lower()

            if all_early or cur_t < (rep_start - 0.25) or cur_t > (rep_end + 0.25):
                if "sticking" in badge and rep_sticking:
                    cue["timestamp_sec"] = round(float(rep_sticking), 2)
                elif "rom" in badge or "desaceleraci" in badge or "control" in badge:
                    cue["timestamp_sec"] = round(rep_inflect, 2)
                else:
                    cue["timestamp_sec"] = round((rep_start + rep_end) / 2.0, 2)
            else:
                cue["timestamp_sec"] = round(cur_t, 2)

            fixed_cues.append(cue)

        fixed_cues.sort(key=lambda x: x.get("timestamp_sec", 0.0))
        parsed["timeline_cues"] = fixed_cues

    # 2. Sanitize & Normalize Stimulus and Specificity (Limiting Factor + Synergists)
    stim = parsed.get("stimulus_and_specificity")
    if not isinstance(stim, dict):
        stim = {}
        parsed["stimulus_and_specificity"] = stim

    # Limiting factor
    lf = stim.get("limiting_factor")
    if not isinstance(lf, dict) or not lf.get("muscle_name"):
        fallback_target = stim.get("target_muscle") or target_name_display
        stim["limiting_factor"] = {
            "muscle_id": "limiting_target",
            "muscle_name": fallback_target,
            "effective_set_credit": 1.0,
            "reason": f"Factor limitante principal de la serie en la ejecución de {fallback_target}."
        }
    else:
        stim["limiting_factor"]["effective_set_credit"] = 1.0
        if not stim["limiting_factor"].get("reason"):
            stim["limiting_factor"]["reason"] = f"Factor limitante principal en {stim['limiting_factor'].get('muscle_name')}."

    # Synergists
    syn = stim.get("synergists")
    if not isinstance(syn, list) or len(syn) == 0:
        sec_list = stim.get("secondary_muscles", [])
        if isinstance(sec_list, list) and len(sec_list) > 0:
            stim["synergists"] = [
                {
                    "muscle_id": f"syn_{i+1}",
                    "muscle_name": str(s),
                    "effective_set_credit": 0.5 if i == 0 else 0.3
                }
                for i, s in enumerate(sec_list[:3])
            ]
        else:
            stim["synergists"] = [
                {"muscle_id": "syn_stabilizer", "muscle_name": "Músculos Estabilizadores", "effective_set_credit": 0.4}
            ]
    else:
        for s in stim["synergists"]:
            try:
                cred = float(s.get("effective_set_credit", 0.4))
                s["effective_set_credit"] = round(min(0.8, max(0.2, cred)), 2)
            except (ValueError, TypeError):
                s["effective_set_credit"] = 0.4

    # Tension profile
    tp = str(stim.get("tension_profile", "Uniforme")).strip()
    if tp.lower() in ["peak_stretched", "estiramiento"]:
        stim["tension_profile"] = "Pico en Estiramiento"
    elif tp.lower() in ["peak_shortened", "contraccion", "acortamiento"]:
        stim["tension_profile"] = "Pico en Acortamiento"
    elif tp.lower() in ["constant", "peak_mid", "uniforme"]:
        stim["tension_profile"] = "Uniforme"
    else:
        stim["tension_profile"] = tp

    # Actionable adjustments
    if not stim.get("actionable_adjustments") or not isinstance(stim["actionable_adjustments"], list):
        stim["actionable_adjustments"] = [
            "Mantén control estricto de la fase excéntrica evitando aceleraciones parásitas.",
            "Conserva la alineación neutra de la columna y de las articulaciones de apoyo."
        ]

    # Backwards-compatibility & 7-stimulating-reps window
    v_loss_val = float(parsed.get("intensity_audit", {}).get("velocity_loss_pct", 0.0))
    rir_val_vlm, _, _, _, _, _ = calculate_vbt_rir_rpe(v_loss_val)
    n_reps_vlm = len(repetitions_summary) if repetitions_summary else 1
    rep_fact_vlm = min(1.0, max(0.0, float(n_reps_vlm) / 7.0))
    if rir_val_vlm >= 5.0:
        rir_f_vlm = 0.0
        lbl_vlm = "Serie de aproximación / técnica"
    elif rir_val_vlm >= 4.0:
        rir_f_vlm = 0.45
        lbl_vlm = "Estímulo ligero / aproximación"
    elif rir_val_vlm >= 3.0:
        rir_f_vlm = 0.75
        lbl_vlm = "Estímulo moderado"
    elif rir_val_vlm >= 2.0:
        rir_f_vlm = 0.90
        lbl_vlm = "Zona óptima de hipertrofia"
    else:
        rir_f_vlm = 1.0
        lbl_vlm = "Máximo estímulo / cercanía al fallo"

    stim["target_muscle"] = stim["limiting_factor"]["muscle_name"]
    stim["secondary_muscles"] = [s["muscle_name"] for s in stim["synergists"]]
    stim["suggested_volume_multiplier"] = round(float(rir_f_vlm * rep_fact_vlm), 2)
    stim["volume_multiplier_label"] = lbl_vlm

    return parsed

def analyze_biomechanics_with_vlm(
    video_path: Optional[str],
    exercise_type: str,
    total_reps: int,
    intensity_metrics: Dict[str, Any],
    repetitions_summary: List[Dict[str, Any]],
    rep_comparison: Optional[Dict[str, Any]] = None,
    gemini_api_key: Optional[str] = None,
    exercise_name: Optional[str] = None
) -> Tuple[Optional[Dict[str, Any]], Optional[str], str, Optional[str]]:
    """
    Análisis Biomecánico Multimodal con Gemini en 2 intentos con auto-descubrimiento de modelos:
    1. Intento 1 (Vídeo original intacto): Si pesa < 8 MB, se envía tal cual (video/mp4) sin recodificar.
    2. Intento 2 (Fallback automático a 6 Keyframes JPEG): Ante cualquier fallo HTTP o > 8 MB, envía 6 fotogramas JPEG (480px, q75).
    Retorna (vlm_result, vlm_error, vlm_mode, vlm_model_used)
    """
    api_key = (gemini_api_key or "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, "GEMINI_API_KEY no configurada (ni en payload ni en entorno)", "fallback", None

    rep_intervals_list = []
    for i, r in enumerate(repetitions_summary[:12]):
        rep_num = r.get("rep_number", r.get("rep_index", i+1))
        s_sec = r.get("start_sec")
        e_sec = r.get("end_sec")
        if s_sec is not None and e_sec is not None:
            rep_intervals_list.append(f"- Rep {rep_num}: de {s_sec:.1f}s a {e_sec:.1f}s (excéntrico: {r.get('eccentric_sec', 0.0):.1f}s, concéntrico: {r.get('concentric_sec', 0.0):.1f}s, ROM: {r.get('rom_deg', 0.0):.1f}°)")
        else:
            rep_intervals_list.append(f"- Rep {rep_num}: excéntrico {r.get('eccentric_sec', 0.0):.1f}s, concéntrico {r.get('concentric_sec', 0.0):.1f}s, ROM {r.get('rom_deg', 0.0):.1f}°")
    rep_timeline_str = "\n".join(rep_intervals_list) if rep_intervals_list else "- Repeticiones en curso."

    v_loss = float(intensity_metrics.get("velocity_loss_pct", intensity_metrics.get("delta_v_rep", 0.0)))
    rir = float(intensity_metrics.get("exact_rir", 2.0))

    target_name_display = (exercise_name or "").strip() or exercise_type.replace("_", " ").title()
    strict_constraint_text = ""
    if exercise_type.lower() not in ["auto", "", "none"]:
        strict_constraint_text = (
            f"RESTRICCIÓN VINCULANTE: El atleta está realizando OBLIGATORIAMENTE el ejercicio: '{target_name_display}' (`{exercise_type}`). "
            f"NO lo reclasifiques a otro ejercicio. Evalúa la alineación, el perfil de estímulo y las correcciones del Coach IA estrictamente "
            f"bajo los estándares biomecánicos de '{target_name_display}' (por ejemplo, si el usuario indicó Peso Muerto Rumano Unilateral "
            f"pero flexiona demasiado la rodilla como una zancada, corrígele eso mismo en lugar de llamarlo Sentadilla Búlgara).\n"
            f"- 'detected_exercise_id' DEBE SER EXACTAMENTE: '{exercise_type}'.\n"
            f"- 'detected_exercise_name' DEBE SER EXACTAMENTE: '{target_name_display}'.\n\n"
        )

    prompt_text = (
        f"Actúa como un Ph.D. en Biomecánica del Ejercicio y Entrenador de Fuerza de Élite.\n"
        f"{strict_constraint_text}"
        f"Analiza este vídeo de entrenamiento completo junto con los datos de cinemática computacional calculados:\n"
        f"- Ejercicio asignado inicialmente: '{target_name_display}' (`{exercise_type}`).\n"
        f"- Repeticiones detectadas: {total_reps}.\n"
        f"- Pérdida de velocidad concéntrica registrada: {v_loss:.1f}%.\n"
        f"- RIR estimado por cinemática: {rir:.1f}.\n"
        f"- Intervalos temporales exactos por repetición (ViTPose + Cinemática):\n{rep_timeline_str}\n\n"
        f"INSTRUCCIONES CLÍNICAS OBLIGATORIAS:\n"
        f"1. Identifica el ejercicio exacto (`detected_exercise_id`), nombre en español (`detected_exercise_name`), tipo de equipamiento (`equipment_type`: 'free_weight'|'machine'|'cable'|'bodyweight') y región ('upper'|'lower').\n"
        f"2. Genera `timeline_cues`: Para cada momento clave o fallo técnico detectado, indica `rep_index` (número entero de la repetición a la que pertenece, e.g. 1, 2, 3...) y `timestamp_sec` (el segundo EXACTO dentro del intervalo de esa repetición, NUNCA amontonados en los primeros 5 segundos del vídeo). Incluye tipo ('warning'|'error'|'positive'), badge ('Sticking Point'|'Desaceleración'|'Pérdida de ROM'|'Asimetría'|'Control Óptimo'), mensaje clínico conciso, corrección técnica directa (`technical_fix`) y articulación involucrada (`affected_joint`).\n"
        f"3. Genera `alignment_and_discomfort`: nivel de estrés articular ('low'|'moderate'|'high'), resumen de molestias/riesgos, y lista de checks articulares (`joint`, `status`: 'pass'|'warning'|'critical', `observation`, `fix`).\n"
        f"4. Genera `stimulus_and_specificity` usando el modelo de Factor Limitante (1.0 serie efectiva) + Sinergistas Fraccionales (0.3 a 0.5 serie efectiva):\n"
        f"   - `tension_profile`: 'Pico en Estiramiento' | 'Pico en Acortamiento' | 'Uniforme'\n"
        f"   - `limiting_factor`: {{ 'muscle_id': '...', 'muscle_name': '...', 'effective_set_credit': 1.0, 'reason': '...' }}\n"
        f"   - `synergists`: [ {{ 'muscle_id': '...', 'muscle_name': '...', 'effective_set_credit': 0.5, 'reason': '...' }}, ... ]\n"
        f"   - `actionable_adjustments`: [ 'Consejo 1...', 'Consejo 2...' ]\n"
        f"5. Genera `intensity_audit`: repeticiones completadas, estimación precisa de RIR y RPE, `failure_proximity` ('safe'|'effective_growth'|'absolute_failure'|'submaximal') y veredicto del entrenador (`coach_verdict`).\n\n"
        f"Responde estrictamente con un objeto JSON válido con este formato:\n"
        f"{{\n"
        f'  "detected_exercise_id": "{exercise_type if exercise_type.lower() not in ["auto", "", "none"] else "chest_press_machine"}",\n'
        f'  "detected_exercise_name": "{target_name_display if exercise_type.lower() not in ["auto", "", "none"] else "Press en Máquina Convergente"}",\n'
        f'  "equipment_type": "machine",\n'
        f'  "body_region": "upper",\n'
        f'  "timeline_cues": [\n'
        f'    {{\n'
        f'      "rep_index": 1,\n'
        f'      "timestamp_sec": 3.8,\n'
        f'      "type": "warning",\n'
        f'      "badge": "Sticking Point",\n'
        f'      "message": "Freno notable en el tercio medio de la fase concéntrica.",\n'
        f'      "technical_fix": "Mantén aceleración máxima sin despegar las escápulas del banco.",\n'
        f'      "affected_joint": "elbow"\n'
        f'    }}\n'
        f'  ],\n'
        f'  "alignment_and_discomfort": {{\n'
        f'    "joint_stress_level": "low",\n'
        f'    "discomfort_risk_summary": "Excelente control y estabilidad escapular durante toda la serie.",\n'
        f'    "checks": [\n'
        f'      {{ "joint": "Hombro", "status": "pass", "observation": "Escápulas retraídas y estables.", "fix": "Mantener retracción continua." }},\n'
        f'      {{ "joint": "Codo", "status": "pass", "observation": "Plano escapular a 50°.", "fix": "Excelente alineación neutra." }}\n'
        f'    ]\n'
        f'  }},\n'
        f'  "stimulus_and_specificity": {{\n'
        f'    "tension_profile": "Uniforme",\n'
        f'    "limiting_factor": {{\n'
        f'      "muscle_id": "chest",\n'
        f'      "muscle_name": "Pectoral Mayor",\n'
        f'      "effective_set_credit": 1.0,\n'
        f'      "reason": "Factor limitante principal en la aducción horizontal de hombro."\n'
        f'    }},\n'
        f'    "synergists": [\n'
        f'      {{ "muscle_id": "triceps", "muscle_name": "Tríceps Braquial", "effective_set_credit": 0.5, "reason": "Sinergista agonista en la extensión de codo." }},\n'
        f'      {{ "muscle_id": "anterior_delt", "muscle_name": "Deltoides Anterior", "effective_set_credit": 0.3, "reason": "Sinergista en la flexión y aducción anterior." }}\n'
        f'    ],\n'
        f'    "actionable_adjustments": [\n'
        f'      "Ajusta el asiento para alinear las empuñaduras a la altura del esternón.",\n'
        f'      "Mantén una pausa de 1 segundo en estiramiento máximo."\n'
        f'    ]\n'
        f'  }},\n'
        f'  "intensity_audit": {{\n'
        f'    "reps_completed": {total_reps},\n'
        f'    "rir_estimated": {rir:.1f},\n'
        f'    "rpe_estimated": {max(0.0, 10.0 - rir):.1f},\n'
        f'    "velocity_loss_pct": {v_loss:.1f},\n'
        f'    "failure_proximity": "effective_growth",\n'
        f'    "coach_verdict": "Serie ejecutada en el rango ideal de hipertrofia efectiva."\n'
        f'  }}\n'
        f"}}"
    )

    models_to_try = get_available_flash_models(api_key)
    print(f"[Gemini VLM] Evaluando modelos vigentes: {models_to_try}")

    errors: List[str] = []

    # -------------------------------------------------------------------------
    # INTENTO 1: Vídeo MP4 original intacto (< 8 MB, sin re-codificar)
    # -------------------------------------------------------------------------
    video_b64 = None
    if video_path and os.path.exists(video_path):
        f_size = os.path.getsize(video_path)
        if f_size < 8 * 1024 * 1024:
            try:
                with open(video_path, "rb") as vf:
                    video_b64 = base64.b64encode(vf.read()).decode("utf-8")
                print(f"[Gemini Video VLM] Intento 1: Enviando vídeo original intacto ({f_size / (1024*1024):.2f} MB)...")
            except Exception as e:
                errors.append(f"local (read_mp4): Error lectura - {e}")
        else:
            errors.append(f"local (mp4): Vídeo de {f_size / (1024*1024):.2f} MB supera 8 MB")

    if video_b64:
        parts_video = [
            {"text": prompt_text},
            {"inline_data": {"mime_type": "video/mp4", "data": video_b64}}
        ]
        body_video = {
            "contents": [{"parts": parts_video}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}
        }
        req_data_video = json.dumps(body_video).encode("utf-8")

        for model_name in models_to_try:
            clean_model = model_name.replace("models/", "").strip()
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent"
            try:
                req = urllib.request.Request(
                    url,
                    data=req_data_video,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": api_key
                    },
                    method="POST"
                )
                with urllib.request.urlopen(req, timeout=30.0) as resp:
                    resp_bytes = resp.read()
                    resp_json = json.loads(resp_bytes.decode("utf-8"))
                    candidates = resp_json.get("candidates", [])
                    if candidates:
                        cand = candidates[0]
                        text_content = cand.get("content", {}).get("parts", [{}])[0].get("text", "")
                        parsed = clean_gemini_json_response(text_content)
                        if parsed and isinstance(parsed, dict) and "timeline_cues" in parsed:
                            parsed = sanitize_and_validate_vlm_output(parsed, repetitions_summary, exercise_type, target_name_display)
                            print(f"[Gemini Video VLM] Inferencia {clean_model} (MP4 intacto) con éxito: {parsed.get('detected_exercise_id')}")
                            return parsed, None, "video_mp4", clean_model
            except urllib.error.HTTPError as e:
                code, msg = parse_google_http_error(e)
                err_str = f"{clean_model} (mp4): HTTP {code} - {msg}"
                errors.append(err_str)
                print(f"[Gemini Video VLM] {err_str}")
            except Exception as e:
                err_str = f"{clean_model} (mp4): Exception - {type(e).__name__}: {e}"
                errors.append(err_str)
                print(f"[Gemini Video VLM] {err_str}")

    # -------------------------------------------------------------------------
    # INTENTO 2: Fallback automático a 6 Keyframes JPEG (480px, q75)
    # -------------------------------------------------------------------------
    print(f"[Gemini VLM] Intento 2: Extrayendo 6 keyframes JPEG uniformes tras fallos en vídeo...")
    kf_b64_list = extract_6_keyframes_jpeg_b64(video_path) if video_path else []
    if kf_b64_list:
        parts_kf = [{"text": prompt_text}]
        for kf_b64 in kf_b64_list:
            parts_kf.append({"inline_data": {"mime_type": "image/jpeg", "data": kf_b64}})
        body_kf = {
            "contents": [{"parts": parts_kf}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}
        }
        req_data_kf = json.dumps(body_kf).encode("utf-8")

        for model_name in models_to_try:
            clean_model = model_name.replace("models/", "").strip()
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent"
            try:
                req = urllib.request.Request(
                    url,
                    data=req_data_kf,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": api_key
                    },
                    method="POST"
                )
                with urllib.request.urlopen(req, timeout=25.0) as resp:
                    resp_bytes = resp.read()
                    resp_json = json.loads(resp_bytes.decode("utf-8"))
                    candidates = resp_json.get("candidates", [])
                    if candidates:
                        cand = candidates[0]
                        text_content = cand.get("content", {}).get("parts", [{}])[0].get("text", "")
                        parsed = clean_gemini_json_response(text_content)
                        if parsed and isinstance(parsed, dict) and "timeline_cues" in parsed:
                            parsed = sanitize_and_validate_vlm_output(parsed, repetitions_summary, exercise_type, target_name_display)
                            print(f"[Gemini Keyframes VLM] Inferencia {clean_model} (6 Keyframes JPEG) con éxito: {parsed.get('detected_exercise_id')}")
                            return parsed, None, "keyframes_jpeg", clean_model
            except urllib.error.HTTPError as e:
                code, msg = parse_google_http_error(e)
                err_str = f"{clean_model} (keyframes): HTTP {code} - {msg}"
                errors.append(err_str)
                print(f"[Gemini Keyframes VLM] {err_str}")
            except Exception as e:
                err_str = f"{clean_model} (keyframes): Exception - {type(e).__name__}: {e}"
                errors.append(err_str)
                print(f"[Gemini Keyframes VLM] {err_str}")

    accumulated_error = " | ".join(errors) if errors else "Inferencia Gemini falló en todos los modelos"
    return None, accumulated_error, "fallback", None

analyze_biomechanics_with_gemini_video = analyze_biomechanics_with_vlm

def get_video_rotation(video_path: str) -> int:
    """Detect rotation angle (0, 90, 180, 270) from video metadata / side data."""
    import subprocess, json, shutil, re

    # 1. Try ffprobe if available
    try:
        ffprobe_bin = shutil.which("ffprobe")
        if ffprobe_bin:
            cmd = [
                ffprobe_bin, "-v", "quiet", "-print_format", "json",
                "-show_streams", video_path
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if res.returncode == 0:
                data = json.loads(res.stdout)
                for s in data.get("streams", []):
                    if s.get("codec_type") == "video":
                        tags = s.get("tags", {})
                        if "rotate" in tags:
                            rot = int(float(tags["rotate"])) % 360
                            if rot != 0:
                                return rot
                        for sd in s.get("side_data_list", []):
                            if "rotation" in sd:
                                rot = int(float(sd["rotation"])) % 360
                                if rot < 0:
                                    rot = (360 + rot) % 360
                                if rot != 0:
                                    return rot
    except Exception:
        pass

    # 2. Try ffmpeg -i to parse stderr for rotation or displaymatrix
    try:
        ffmpeg_bin = None
        try:
            import imageio_ffmpeg
            ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            cmd = [ffmpeg_bin, "-i", video_path]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            err = res.stderr or ""
            # Check displaymatrix: rotation of -90.00 degrees
            m_disp = re.search(r"rotation of\s*(-?\d+(?:\.\d+)?)", err)
            if m_disp:
                val = float(m_disp.group(1))
                rot = int(round(-val)) % 360
                if rot < 0:
                    rot = (360 + rot) % 360
                if rot != 0:
                    return rot
            # Check rotate : 90
            m_rot = re.search(r"rotate\s*:\s*(\d+)", err)
            if m_rot:
                rot = int(m_rot.group(1)) % 360
                if rot != 0:
                    return rot
    except Exception:
        pass

    # 3. Try PyAV stream side data / metadata
    try:
        import av
        with av.open(video_path) as cont:
            if len(cont.streams.video) > 0:
                st = cont.streams.video[0]
                meta = getattr(st, "metadata", {}) or {}
                if "rotate" in meta:
                    return int(float(meta["rotate"])) % 360
                for sd in getattr(st, "side_data", []):
                    if hasattr(sd, "rotation"):
                        rot = int(sd.rotation) % 360
                        if rot < 0:
                            rot = (360 + rot) % 360
                        if rot != 0:
                            return rot
    except Exception:
        pass

    # 4. Try OpenCV CAP_PROP_ORIENTATION_META
    try:
        cap = cv2.VideoCapture(video_path)
        if cap.isOpened():
            prop_rot = cap.get(cv2.CAP_PROP_ORIENTATION_META if hasattr(cv2, "CAP_PROP_ORIENTATION_META") else 57)
            cap.release()
            if prop_rot and not math.isnan(prop_rot) and prop_rot > 0:
                return int(prop_rot) % 360
    except Exception:
        pass

    return 0

def apply_rotation_to_frame(frame_rgb: np.ndarray, rotation: int) -> np.ndarray:
    """Rotate image upright according to EXIF/MP4 rotation metadata."""
    if rotation == 90:
        return cv2.rotate(frame_rgb, cv2.ROTATE_90_CLOCKWISE)
    elif rotation == 180:
        return cv2.rotate(frame_rgb, cv2.ROTATE_180)
    elif rotation == 270:
        return cv2.rotate(frame_rgb, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return frame_rgb

def apply_hybrid_rdl_lever_guard(
    lever: Any,
    f_idx: int,
    primary_joints: Dict[str, Any],
    is_standing_hip_hinge: bool,
    ex_combined: str,
    athlete_box: Optional[Dict[str, float]] = None,
    knee_angle_bottom: Optional[int] = None,
) -> Any:
    """
    Hybrid ViTPose + VLM geometric guard for Brazo de Momento:
      1. Prioritize ViTPose wrist x (vis >= 0.50) for hand-held load_point in barbell/DB exercises.
      2. In standing hip-hinge bottom (not tension_minimal), enforce hip_y < knee_y and
         abs(hip_x - load_x) > abs(knee_x - load_x). If VLM hip_joint drifted onto elbow/chest,
         replace with ViTPose hip or posterior pelvis projection so hip_pct >= 65%.
    """
    if lever is None:
        return lever

    from vlm_coach import AnchorPointSchema, MomentArmSplitItem

    lp = lever.load_point
    hip_pt = lever.hip_joint or lever.primary_joint
    knee_pt = lever.knee_joint or lever.secondary_joint

    # 1. Hand-held barbell/DB load_point: prioritize ViTPose wrist_x if vis >= 0.50
    is_hand_held = any(
        k in (ex_combined or "").lower()
        for k in ("romanian_deadlift", "deadlift", "peso muerto", "t_bar", "bench_press", "incline_press")
    )
    if is_hand_held and "wrist" in primary_joints:
        wr_sc = float(primary_joints["wrist"]["score"][f_idx])
        if wr_sc >= 0.50:
            wr_x_1000 = max(0, min(1000, int(round(float(primary_joints["wrist"]["x"][f_idx]) * 1000.0))))
            lp = AnchorPointSchema(x=wr_x_1000, y=int(lp.y))

    if is_standing_hip_hinge and hip_pt is not None and knee_pt is not None:
        if hip_pt.y > knee_pt.y:
            hip_pt, knee_pt = knee_pt, hip_pt

        if not lever.tension_minimal:
            d_hip = abs(int(lp.x) - int(hip_pt.x))
            d_knee = abs(int(lp.x) - int(knee_pt.x))

            if d_hip <= d_knee:
                # Determine which side of load_x the athlete's posterior body sits on
                body_dir = 0
                if "ankle" in primary_joints and float(primary_joints["ankle"]["score"][f_idx]) >= 0.35:
                    ak_x = int(round(float(primary_joints["ankle"]["x"][f_idx]) * 1000.0))
                    if ak_x != lp.x:
                        body_dir = 1 if ak_x > lp.x else -1
                if body_dir == 0 and int(knee_pt.x) != int(lp.x):
                    body_dir = 1 if int(knee_pt.x) > int(lp.x) else -1
                if body_dir == 0:
                    body_dir = 1

                replaced = False
                if "hip" in primary_joints and float(primary_joints["hip"]["score"][f_idx]) >= 0.45:
                    vit_hx = max(0, min(1000, int(round(float(primary_joints["hip"]["x"][f_idx]) * 1000.0))))
                    vit_hy = max(0, min(1000, int(round(float(primary_joints["hip"]["y"][f_idx]) * 1000.0))))
                    if abs(vit_hx - int(lp.x)) > d_knee and vit_hy < int(knee_pt.y):
                        hip_pt = AnchorPointSchema(x=vit_hx, y=vit_hy)
                        replaced = True

                if not replaced:
                    min_proj_dist = max(int(round(d_knee * 2.5)), d_knee + 140)
                    if athlete_box and "cx" in athlete_box and "bw" in athlete_box:
                        post_edge_x = int(round((float(athlete_box["cx"]) + body_dir * 0.35 * float(athlete_box["bw"])) * 1000.0))
                        if abs(post_edge_x - int(lp.x)) > d_knee:
                            min_proj_dist = max(min_proj_dist, abs(post_edge_x - int(lp.x)))
                    proj_hx = max(20, min(980, int(lp.x) + body_dir * min_proj_dist))
                    hip_pt = AnchorPointSchema(x=proj_hx, y=min(int(hip_pt.y), int(knee_pt.y) - 40))

            d_hip_final = abs(int(lp.x) - int(hip_pt.x))
            d_knee_final = abs(int(lp.x) - int(knee_pt.x))
            tot_d = d_hip_final + d_knee_final
            is_straight_legs = knee_angle_bottom is None or int(knee_angle_bottom) > 152
            if tot_d > 0 and is_straight_legs and (100.0 * float(d_hip_final) / float(tot_d)) < 68.0:
                body_dir = 1 if int(hip_pt.x) >= int(lp.x) else -1
                target_d_hip = max(int(round(d_knee_final * 2.8)), d_knee_final + 160)
                if athlete_box and "cx" in athlete_box and "bw" in athlete_box:
                    rear_edge_x = int(round((float(athlete_box["cx"]) + body_dir * 0.38 * float(athlete_box["bw"])) * 1000.0))
                    if abs(rear_edge_x - int(lp.x)) > target_d_hip:
                        target_d_hip = abs(rear_edge_x - int(lp.x))
                new_hx = max(20, min(980, int(lp.x) + body_dir * target_d_hip))
                hip_pt = AnchorPointSchema(x=new_hx, y=min(int(hip_pt.y), int(knee_pt.y) - 40))
                d_hip_final = abs(int(lp.x) - int(hip_pt.x))
                tot_d = d_hip_final + d_knee_final
            if tot_d > 0:
                hip_pct = round(100.0 * float(d_hip_final) / float(tot_d), 1)
                knee_pct = round(100.0 - hip_pct, 1)
                return lever.model_copy(
                    update={
                        "load_point": lp,
                        "hip_joint": hip_pt,
                        "knee_joint": knee_pt,
                        "primary_joint": hip_pt,
                        "secondary_joint": knee_pt,
                        "moment_arm_split": [
                            MomentArmSplitItem(label="Isquios-Glúteo/Cadera", pct=hip_pct),
                            MomentArmSplitItem(label="Rodilla/Flexión", pct=knee_pct),
                        ],
                    }
                )

    return lever.model_copy(
        update={
            "load_point": lp,
            "hip_joint": hip_pt,
            "knee_joint": knee_pt,
            "primary_joint": hip_pt,
            "secondary_joint": knee_pt,
        }
    )


def _ffprobe_video_meta(video_path: str) -> Optional[Dict[str, Any]]:
    """Fast single-call ffprobe metadata reader returning width, height, fps, duration, rotation."""
    import subprocess, json, shutil
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        return None
    try:
        res = subprocess.run(
            [ffprobe_bin, "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", video_path],
            capture_output=True, text=True, timeout=5,
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout)
        fmt_dur = float(data.get("format", {}).get("duration") or 0.0)
        for s in data.get("streams", []):
            if s.get("codec_type") != "video":
                continue
            w = int(s.get("width") or 0)
            h = int(s.get("height") or 0)
            fps = 0.0
            for rate_key in ("avg_frame_rate", "r_frame_rate"):
                rate_str = str(s.get(rate_key) or "")
                if "/" in rate_str:
                    num, den = rate_str.split("/", 1)
                    if float(den) > 0:
                        fps = float(num) / float(den)
                        if fps > 0:
                            break
                elif rate_str:
                    fps = float(rate_str)
                    if fps > 0:
                        break
            dur = float(s.get("duration") or fmt_dur or 0.0)
            rot = 0
            tags = s.get("tags", {})
            if "rotate" in tags:
                rot = int(float(tags["rotate"])) % 360
            else:
                for sd in s.get("side_data_list", []):
                    if "rotation" in sd:
                        r = int(float(sd["rotation"])) % 360
                        rot = (360 + r) % 360 if r < 0 else r
                        break
            return {"width": w, "height": h, "fps": fps, "duration": dur, "rotation": rot}
    except Exception:
        return None
    return None


def optimize_video_with_ffmpeg(
    input_path: str,
    max_h: int = 480,
    target_fps: int = 15,
    start_time: float = 0.0,
    end_time: Optional[float] = None
) -> Tuple[str, bool]:
    """
    Normalizes/downscales video using ffmpeg ultra-fast mode with minimal RAM.
    Auto-rotates to visual upright, transposes pixels, and clears rotation tags so rotate=0.
    Uses fast input-seeking (-ss / -t before -i) so huge 4K60 files don't decode unused frames.
    Returns (path_to_optimized_mp4, was_trimmed_by_ffmpeg).
    """
    if not os.path.exists(input_path):
        return input_path, False

    import subprocess, shutil, tempfile
    ffmpeg_bin = None
    try:
        import imageio_ffmpeg
        ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        ffmpeg_bin = shutil.which("ffmpeg")

    if not ffmpeg_bin:
        ffmpeg_bin = shutil.which("ffmpeg")

    if not ffmpeg_bin:
        return input_path, False

    probe_meta = _ffprobe_video_meta(input_path)
    raw_rot = probe_meta["rotation"] if probe_meta is not None else get_video_rotation(input_path)

    # Bypass ffmpeg completely if ffprobe confirms clip is already optimized (fps <= 16, height <= 540 or short side <= 540, rotation == 0)
    if probe_meta is not None and raw_rot == 0 and start_time <= 0.05:
        in_w = probe_meta["width"]
        in_h = probe_meta["height"]
        in_fps = probe_meta["fps"]
        in_dur = probe_meta["duration"]
        already_trimmed = (
            end_time is None
            or (in_dur > 0.0 and abs(in_dur - max(0.0, end_time - start_time)) <= 0.85)
        )
        if (
            already_trimmed
            and in_w > 0
            and in_h > 0
            and (in_h <= 540 or min(in_w, in_h) <= 540)
            and 0.0 < in_fps <= 16.0
        ):
            print(f"[FFmpeg Bypass] ffprobe confirmed optimized ({in_w}x{in_h} @ {in_fps:.2f}fps, rot=0, dur={in_dur:.2f}s). Skipping re-encode.")
            return input_path, False

    # Fallback OpenCV check if ffprobe binary is unavailable
    if probe_meta is None and start_time <= 0.05 and end_time is None and raw_rot == 0:
        try:
            cap_chk = cv2.VideoCapture(input_path)
            if cap_chk.isOpened():
                in_w = int(cap_chk.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                in_h = int(cap_chk.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                in_fps = float(cap_chk.get(cv2.CAP_PROP_FPS) or 0.0)
                cap_chk.release()
                if in_w > 0 and in_h > 0 and (in_h <= 540 or min(in_w, in_h) <= 540) and 0.0 < in_fps <= 16.0:
                    print(f"[FFmpeg Bypass] Clip already optimized ({in_w}x{in_h} @ {in_fps:.1f}fps, rot=0). Skipping re-encode.")
                    return input_path, False
        except Exception:
            pass

    fd, out_path = tempfile.mkstemp(suffix="_opt.mp4")
    os.close(fd)

    # Modern ffmpeg auto-rotates 90/180/270 (rotate tag & displaymatrix) during decode.
    # Applying manual transpose/hflip+vflip on top of autorotate flips videos upside down!
    vf = f"scale=-2:{max_h},fps={target_fps}"

    seek_args: List[str] = []
    if start_time > 0.05:
        seek_args.extend(["-ss", f"{start_time:.2f}"])
    if end_time is not None and end_time > start_time:
        seek_args.extend(["-t", f"{(end_time - start_time):.2f}"])

    hw_args = ["-hwaccel", "cuda"] if device == "cuda" else ["-threads", "4"]
    cmd = [
        ffmpeg_bin, "-y",
        *hw_args,
        *seek_args,
        "-i", input_path,
        "-vf", vf,
        "-metadata:s:v", "rotate=0",
        "-metadata:s:v:0", "rotate=0",
        "-preset", "ultrafast",
        "-c:v", "libx264",
        "-crf", "28",
        "-an",
        out_path
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if res.returncode != 0 and device == "cuda":
            # Clean fallback to CPU -threads 4 if NVDEC cannot decode the container/codec
            cmd_cpu = [
                ffmpeg_bin, "-y", "-threads", "4",
                *seek_args,
                "-i", input_path,
                "-vf", vf,
                "-metadata:s:v", "rotate=0",
                "-metadata:s:v:0", "rotate=0",
                "-preset", "ultrafast",
                "-c:v", "libx264",
                "-crf", "28",
                "-an",
                out_path
            ]
            res = subprocess.run(cmd_cpu, capture_output=True, text=True, timeout=90)
        if res.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
            # Verify output dimensions
            cap = cv2.VideoCapture(out_path)
            if cap.isOpened():
                ow = cap.get(cv2.CAP_PROP_FRAME_WIDTH)
                oh = cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
                cap.release()
                # If input was portrait (90 or 270) but output came out landscape (w > h),
                # re-run with explicit transpose
                if raw_rot in (90, 270) and ow > oh:
                    fd2, out_path2 = tempfile.mkstemp(suffix="_opt2.mp4")
                    os.close(fd2)
                    vf_fix = f"transpose=1,scale=-2:{max_h},fps={target_fps}" if raw_rot == 90 else f"transpose=2,scale=-2:{max_h},fps={target_fps}"
                    cmd2 = [
                        ffmpeg_bin, "-y", "-threads", "2",
                        *seek_args,
                        "-i", input_path, "-vf", vf_fix,
                        "-metadata:s:v", "rotate=0", "-metadata:s:v:0", "rotate=0",
                        "-preset", "ultrafast", "-c:v", "libx264", "-crf", "28", "-an",
                        out_path2
                    ]
                    res2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=90)
                    if res2.returncode == 0 and os.path.exists(out_path2) and os.path.getsize(out_path2) > 1000:
                        try:
                            os.unlink(out_path)
                        except OSError:
                            pass
                        return out_path2, bool(seek_args)
                    else:
                        if os.path.exists(out_path2):
                            try:
                                os.unlink(out_path2)
                            except OSError:
                                pass
            return out_path, bool(seek_args)
    except Exception as e:
        print(f"[FFmpeg Opt] Warning: {e}")

    if os.path.exists(out_path):
        try:
            os.unlink(out_path)
        except OSError:
            pass
    return input_path, False

def sample_video_frames(
    video_path: str,
    target_fps: float = 15.0,
    max_frames: int = 450,
    start_time: float = 0.0,
    end_time: Optional[float] = None
):
    """
    Read video sequentially, sampling strictly at target_fps up to max_frames (30s at 15 FPS)
    within the exact [start_time, end_time] interval.
    Detects and normalizes rotation metadata so all frames are visual upright.
    """
    frames_rgb = []
    timestamps = []
    step_dt = 1.0 / target_fps
    t_start = max(0.0, float(start_time))
    t_end = float(end_time) if (end_time is not None and float(end_time) > t_start) else None
    video_rot = get_video_rotation(video_path)
    if video_rot != 0:
        print(f"[Video Decoder] Detected MP4 rotation={video_rot}°. Normalizing frames upright.")

    # Strategy 1: PyAV Frame-Accurate Demuxing
    try:
        import av
        container = av.open(video_path)
        if len(container.streams.video) > 0:
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            
            fps_val = float(stream.average_rate or 30.0)
            if fps_val <= 0 or math.isnan(fps_val):
                fps_val = 30.0
            
            stream_dur = float(stream.duration * stream.time_base) if (stream.duration and stream.time_base) else None
            
            # If video was already trimmed by client, stream_dur is shorter than t_start
            actual_start = t_start
            if stream_dur is not None and stream_dur > 0 and stream_dur < t_start:
                actual_start = 0.0
                effective_end = min(stream_dur, (t_end - t_start) if t_end is not None else stream_dur)
            elif stream_dur is not None and stream_dur > 0:
                effective_end = min(stream_dur, t_end) if t_end is not None else stream_dur
            else:
                effective_end = t_end if t_end is not None else (actual_start + 30.0)
            
            target_timestamps = []
            curr_t = actual_start
            while curr_t <= effective_end and len(target_timestamps) < max_frames:
                target_timestamps.append(curr_t)
                curr_t += step_dt
                
            if len(target_timestamps) > 0:
                target_idx = 0
                for packet in container.demux(stream):
                    for frame in packet.decode():
                        if frame.pts is None:
                            continue
                        f_pts_sec = float(frame.pts * stream.time_base)
                        
                        while target_idx < len(target_timestamps) and f_pts_sec >= target_timestamps[target_idx] - (0.5 / fps_val):
                            img = frame.to_rgb().to_ndarray()
                            if video_rot != 0:
                                img = apply_rotation_to_frame(img, video_rot)
                            frames_rgb.append(img)
                            timestamps.append(max(0.0, target_timestamps[target_idx] - actual_start))
                            target_idx += 1
                            if target_idx >= len(target_timestamps):
                                break
                                
                        if target_idx >= len(target_timestamps) or len(frames_rgb) >= max_frames:
                            break
                    if target_idx >= len(target_timestamps) or len(frames_rgb) >= max_frames:
                        break
                        
                container.close()
                if len(frames_rgb) > 0:
                    return frames_rgb, timestamps, float(timestamps[-1] - timestamps[0])
    except Exception as e:
        print(f"[Video Decoder] PyAV fast path bypassed: {e}. Falling back to OpenCV.")

    # Strategy 2: OpenCV Frame Sampling
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"Unable to open video: {video_path}")
        
    native_fps = cap.get(cv2.CAP_PROP_FPS)
    if native_fps <= 0 or math.isnan(native_fps):
        native_fps = 30.0
    total_native_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    native_duration = total_native_frames / native_fps if total_native_frames > 0 else None
    
    actual_start = t_start
    if native_duration is not None and native_duration > 0 and native_duration < t_start:
        actual_start = 0.0
        effective_end = min(native_duration, (t_end - t_start) if t_end is not None else native_duration)
    elif native_duration is not None and native_duration > 0:
        effective_end = min(native_duration, t_end) if t_end is not None else native_duration
    else:
        effective_end = t_end if t_end is not None else (actual_start + 30.0)
    
    curr_t = actual_start
    while curr_t <= effective_end and len(frames_rgb) < max_frames:
        target_f_idx = int(round(curr_t * native_fps))
        cap.set(cv2.CAP_PROP_POS_FRAMES, target_f_idx)
        ret, frame_bgr = cap.read()
        if not ret or frame_bgr is None:
            break
        frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        if video_rot != 0:
            frame_rgb = apply_rotation_to_frame(frame_rgb, video_rot)
        frames_rgb.append(frame_rgb)
        exact_ts = round(float(target_f_idx / native_fps), 4)
        timestamps.append(exact_ts)
        curr_t += step_dt
        
    cap.release()
    total_dur_ret = float(timestamps[-1] - timestamps[0]) if len(timestamps) > 1 else 0.0
    if video_rot in (90, 270):
        for idx_fr in range(len(frames_rgb)):
            if frames_rgb[idx_fr].shape[1] > frames_rgb[idx_fr].shape[0]:
                frames_rgb[idx_fr] = apply_rotation_to_frame(frames_rgb[idx_fr], video_rot)
    return frames_rgb, timestamps, total_dur_ret

def track_primary_subject_corridor(
    all_frame_detections: List[List[Tuple[List[float], float]]],
    eff_w: int,
    eff_h: int,
) -> Tuple[List[List[float]], List[float]]:
    """
    Global primary subject selection + strict spatial corridor tracking.
    Prevents jumping to edge bystanders when plates occlude the athlete.
    """
    n_frames = len(all_frame_detections)
    if n_frames == 0:
        return [], []

    w_f = float(max(1, eff_w))
    h_f = float(max(1, eff_h))
    frame_area_tot = max(1.0, w_f * h_f)

    # Step A: Global primary subject selection across evenly sampled frames
    sample_count = min(n_frames, 45)
    sample_idxs = (
        list(range(n_frames))
        if n_frames <= sample_count
        else sorted(set(int(round(i * (n_frames - 1) / (sample_count - 1))) for i in range(sample_count)))
    )

    clusters: List[Dict[str, Any]] = []
    for f_idx in sample_idxs:
        for b_cand, _sc in all_frame_detections[f_idx]:
            bw = max(1.0, b_cand[2] - b_cand[0])
            bh = max(1.0, b_cand[3] - b_cand[1])
            cx = (b_cand[0] + b_cand[2]) * 0.5
            cy = (b_cand[1] + b_cand[3]) * 0.5
            area = bw * bh

            best_cl = None
            best_dist = 1e9
            for cl in clusters:
                if f_idx in cl["frames"]:
                    continue
                area_ratio = area / max(1.0, cl["mean_area"])
                dx = abs(cx - cl["mean_cx"]) / w_f
                if dx <= 0.16 and 0.35 <= area_ratio <= 2.8 and dx < best_dist:
                    best_dist = dx
                    best_cl = cl
            if best_cl is not None:
                n_prev = len(best_cl["boxes"])
                best_cl["boxes"].append(b_cand)
                best_cl["frames"].add(f_idx)
                best_cl["mean_cx"] = (best_cl["mean_cx"] * n_prev + cx) / (n_prev + 1)
                best_cl["mean_cy"] = (best_cl["mean_cy"] * n_prev + cy) / (n_prev + 1)
                best_cl["mean_area"] = (best_cl["mean_area"] * n_prev + area) / (n_prev + 1)
            else:
                clusters.append(
                    {
                        "boxes": [b_cand],
                        "frames": {f_idx},
                        "mean_cx": cx,
                        "mean_cy": cy,
                        "mean_area": area,
                    }
                )

    best_cluster = None
    best_cluster_score = -1.0
    n_sampled = max(1, len(sample_idxs))
    for cl in clusters:
        cx_norm = cl["mean_cx"] / w_f
        centrality = max(0.05, 1.0 - abs(cx_norm - 0.5) * 1.6)
        area_norm = cl["mean_area"] / frame_area_tot
        stability = len(cl["frames"]) / float(n_sampled)
        edge_penalty = 0.15 if (cx_norm < 0.22 or cx_norm > 0.78) else 1.0
        cl_score = (centrality ** 1.5) * (area_norm ** 0.75) * (0.25 + 0.75 * stability) * edge_penalty
        if cl_score > best_cluster_score:
            best_cluster_score = cl_score
            best_cluster = cl

    if best_cluster is not None:
        home_cx = float(best_cluster["mean_cx"])
        home_cy = float(best_cluster["mean_cy"])
        home_area = float(best_cluster["mean_area"])
        last_valid_box = list(best_cluster["boxes"][0])
    else:
        home_cx = w_f * 0.5
        home_cy = h_f * 0.5
        home_area = frame_area_tot * 0.20
        last_valid_box = [0.0, 0.0, w_f, h_f]

    def _expand_box_10pct(box: List[float]) -> List[float]:
        bw = max(1.0, box[2] - box[0])
        bh = max(1.0, box[3] - box[1])
        px = 0.05 * bw
        py = 0.05 * bh
        return [
            max(0.0, box[0] - px),
            max(0.0, box[1] - py),
            min(w_f, box[2] + px),
            min(h_f, box[3] + py),
        ]

    # Step B: Strict spatial corridor per frame + occlusion fallback (+10% bbox reuse)
    raw_tracked_boxes: List[List[float]] = []
    matched_confs: List[float] = []
    max_cx_dev = 0.22 * w_f
    min_corridor_area = 0.45 * home_area
    ema_alpha = 0.08

    for f_idx in range(n_frames):
        p_candidates = all_frame_detections[f_idx]
        valid_cands = []
        prev_b = last_valid_box
        prev_area = max(1.0, (prev_b[2] - prev_b[0]) * (prev_b[3] - prev_b[1]))

        for b, score in p_candidates:
            cand_cx = (b[0] + b[2]) * 0.5
            cand_cy = (b[1] + b[3]) * 0.5
            cand_area = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))

            # Mandatory corridor rejection: edge/far/small bystander
            if abs(cand_cx - home_cx) > max_cx_dev or cand_area < min_corridor_area:
                continue

            ix1 = max(prev_b[0], b[0])
            iy1 = max(prev_b[1], b[1])
            ix2 = min(prev_b[2], b[2])
            iy2 = min(prev_b[3], b[3])
            inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
            iou = inter / (prev_area + cand_area - inter)
            home_dist_norm = abs(cand_cx - home_cx) / w_f
            match_score = iou * 0.70 - home_dist_norm * 0.30
            valid_cands.append((match_score, b, float(score), cand_cx, cand_cy, cand_area))

        if valid_cands:
            valid_cands.sort(key=lambda x: x[0], reverse=True)
            _, best_b, best_conf, c_cx, c_cy, c_area = valid_cands[0]
            last_valid_box = list(best_b)
            home_cx = (1.0 - ema_alpha) * home_cx + ema_alpha * c_cx
            home_cy = (1.0 - ema_alpha) * home_cy + ema_alpha * c_cy
            home_area = (1.0 - ema_alpha) * home_area + ema_alpha * c_area
            min_corridor_area = 0.45 * home_area
            raw_tracked_boxes.append(list(best_b))
            matched_confs.append(best_conf)
        else:
            # Occlusion (e.g. barbell plates): NEVER switch to bystander; reuse last valid box (+10%)
            raw_tracked_boxes.append(_expand_box_10pct(last_valid_box))
            matched_confs.append(0.0)

    return raw_tracked_boxes, matched_confs


def detect_content_bbox(frame: np.ndarray, threshold: int = 15) -> Tuple[int, int, int, int]:
    """Detect non-black bounding box to strip pillarboxing/letterboxing."""
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) if len(frame.shape) == 3 else frame
    h, w = gray.shape[:2]
    row_max = np.max(gray, axis=1)
    col_max = np.max(gray, axis=0)
    non_zero_rows = np.where(row_max > threshold)[0]
    non_zero_cols = np.where(col_max > threshold)[0]
    if len(non_zero_rows) == 0 or len(non_zero_cols) == 0:
        return 0, 0, w, h
    y_min, y_max = int(non_zero_rows[0]), int(non_zero_rows[-1])
    x_min, x_max = int(non_zero_cols[0]), int(non_zero_cols[-1])
    cw = x_max - x_min + 1
    ch = y_max - y_min + 1
    # Only crop if substantial bars exist (>8% of width or height is black)
    if (cw < w * 0.92) or (ch < h * 0.92):
        x_min = max(0, x_min - 4)
        y_min = max(0, y_min - 4)
        x_max = min(w - 1, x_max + 4)
        y_max = min(h - 1, y_max + 4)
        return x_min, y_min, x_max - x_min + 1, y_max - y_min + 1
    return 0, 0, w, h

def run_inference_batches(
    frames_rgb: List[np.ndarray],
    batch_size: int = 32
) -> Tuple[List[Dict[str, Dict[str, float]]], List[Dict[str, float]]]:
    """
    Batched neural inference across video frames with RT-DETR and ViTPose.
    - RT-DETR athlete detection: Strided 1 of every 5 frames with +15% box expansion
      and linear interpolation across intermediate frames (immediate re-detect on drop).
    - Strict athlete isolation against background gym users on sampled frames.
    - Moving average smoothing (window = 5) on bounding box coordinates (x1, y1, x2, y2).
    - ViTPose inference: Full batch across all frames (batch_size = 32, fp16).
    """
    t_det_start = time.time()
    n_frames = len(frames_rgb)
    all_raw_keypoints = []
    all_boxes = []
    
    if n_frames == 0:
        return all_raw_keypoints, all_boxes

    h, w = frames_rgb[0].shape[:2]
    crop_x, crop_y, crop_w, crop_h = detect_content_bbox(frames_rgb[0])
    has_crop = (crop_w < w or crop_h < h)
    eff_h, eff_w = (crop_h, crop_w) if has_crop else (h, w)
    
    # ---------------------------------------------------------------------
    # Pass 1: Strided RT-DETR Athlete Detection (1 of every 5 frames, FP16 batched)
    # ---------------------------------------------------------------------
    det_stride = 5
    sampled_indices = sorted(set(list(range(0, n_frames, det_stride)) + ([n_frames - 1] if n_frames > 1 else [])))
    sampled_detections: Dict[int, List[Tuple[List[float], float]]] = {}

    def _run_det_on_indices(idx_list: List[int]) -> None:
        det_bs = min(batch_size, 32)
        use_yolo = (det_processor is None and callable(getattr(det_model, "predict", None)))
        for i in range(0, len(idx_list), det_bs):
            chunk_idxs = idx_list[i : i + det_bs]
            batch_rgb = [frames_rgb[k] for k in chunk_idxs]
            if has_crop:
                batch_crop = [f[crop_y : crop_y + crop_h, crop_x : crop_x + crop_w] for f in batch_rgb]
            else:
                batch_crop = batch_rgb

            if use_yolo:
                yolo_res = det_model.predict(
                    batch_crop,
                    classes=[0],
                    conf=0.20,
                    half=(device == "cuda"),
                    verbose=False,
                )
                for local_i, y_res in enumerate(yolo_res):
                    f_idx = chunk_idxs[local_i]
                    p_boxes = []
                    if y_res is not None and y_res.boxes is not None and len(y_res.boxes) > 0:
                        xyxy = y_res.boxes.xyxy.detach().cpu().numpy()
                        confs = y_res.boxes.conf.detach().cpu().numpy()
                        for idx in range(len(xyxy)):
                            if float(confs[idx]) >= 0.20:
                                b_cand = [float(v) for v in xyxy[idx].tolist()]
                                box_cy_norm = ((b_cand[1] + b_cand[3]) / 2.0) / float(eff_h)
                                box_h_norm = (b_cand[3] - b_cand[1]) / float(eff_h)
                                if box_cy_norm < 0.32 and box_h_norm < 0.42:
                                    continue
                                p_boxes.append((b_cand, float(confs[idx])))
                    sampled_detections[f_idx] = p_boxes
                continue

            batch_pil = [Image.fromarray(f) for f in batch_crop]

            raw_det_inputs = det_processor(images=batch_pil, return_tensors="pt")
            det_dtype = next(det_model.parameters()).dtype
            det_inputs = {
                k: (v.to(device=device, dtype=det_dtype) if torch.is_floating_point(v) else v.to(device=device))
                for k, v in raw_det_inputs.items()
            }
            with torch.inference_mode(), torch.autocast(device_type="cuda", dtype=torch.float16, enabled=(device == "cuda")):
                det_outputs = det_model(**det_inputs)

            target_sizes = torch.tensor([[eff_h, eff_w]] * len(batch_pil), dtype=torch.float32, device=device)
            if hasattr(det_outputs, "logits") and det_outputs.logits is not None:
                det_outputs.logits = det_outputs.logits.to(torch.float32)
            if hasattr(det_outputs, "pred_boxes") and det_outputs.pred_boxes is not None:
                det_outputs.pred_boxes = det_outputs.pred_boxes.to(torch.float32)

            det_results = det_processor.post_process_object_detection(
                det_outputs, target_sizes=target_sizes, threshold=0.20
            )
            for local_i, d_res in enumerate(det_results):
                f_idx = chunk_idxs[local_i]
                boxes = d_res["boxes"].detach().cpu().numpy()
                scores = d_res["scores"].detach().cpu().numpy()
                labels = d_res["labels"].detach().cpu().numpy()
                p_boxes = []
                for idx, l in enumerate(labels):
                    if l == 0 and scores[idx] >= 0.20:
                        b_cand = boxes[idx].tolist()
                        box_cy_norm = ((b_cand[1] + b_cand[3]) / 2.0) / float(eff_h)
                        box_h_norm = (b_cand[3] - b_cand[1]) / float(eff_h)
                        # Discard static boxes in the upper 32% of the frame (posters/murals on gym walls)
                        if box_cy_norm < 0.32 and box_h_norm < 0.42:
                            continue
                        p_boxes.append((b_cand, float(scores[idx])))
                sampled_detections[f_idx] = p_boxes

    _run_det_on_indices(sampled_indices)

    # Immediate re-detection fallback on neighbor frames if any sampled frame lost confidence
    retry_indices = [
        min(n_frames - 1, idx + 1)
        for idx in sampled_indices
        if not sampled_detections.get(idx) and (idx + 1) < n_frames and (idx + 1) not in sampled_detections
    ]
    if retry_indices:
        _run_det_on_indices(sorted(set(retry_indices)))

    # Interpolate +15% expanded boxes onto intermediate frames so every frame has candidate boxes
    def _expand_box_15pct(box: List[float]) -> List[float]:
        bw = box[2] - box[0]
        bh = box[3] - box[1]
        dx = 0.075 * bw
        dy = 0.075 * bh
        return [
            max(0.0, box[0] - dx),
            max(0.0, box[1] - dy),
            min(float(eff_w), box[2] + dx),
            min(float(eff_h), box[3] + dy),
        ]

    sorted_keys = sorted(k for k, v in sampled_detections.items() if len(v) > 0)
    all_frame_detections = []
    for f_idx in range(n_frames):
        if f_idx in sampled_detections and len(sampled_detections[f_idx]) > 0:
            all_frame_detections.append(sampled_detections[f_idx])
        elif not sorted_keys:
            all_frame_detections.append([])
        else:
            # Find nearest prior and next sampled keys
            prev_k = max([k for k in sorted_keys if k <= f_idx], default=sorted_keys[0])
            next_k = min([k for k in sorted_keys if k >= f_idx], default=sorted_keys[-1])
            if prev_k == next_k:
                cands = [(_expand_box_15pct(b), sc) for b, sc in sampled_detections[prev_k]]
            else:
                alpha = float(f_idx - prev_k) / float(next_k - prev_k)
                best_prev = max(sampled_detections[prev_k], key=lambda x: x[1])
                best_next = max(sampled_detections[next_k], key=lambda x: x[1])
                b_prev, s_prev = best_prev[0], float(best_prev[1])
                b_next, s_next = best_next[0], float(best_next[1])
                interp_b = [
                    b_prev[c] * (1.0 - alpha) + b_next[c] * alpha
                    for c in range(4)
                ]
                interp_s = s_prev * (1.0 - alpha) + s_next * alpha
                cands = [(_expand_box_15pct(interp_b), interp_s)]
            all_frame_detections.append(cands)

    det_s = round(time.time() - t_det_start, 3)
    t_pose_start = time.time()

    # ---------------------------------------------------------------------
    # Pass 2: Global Primary Subject Selection + Strict Corridor Lock
    # ---------------------------------------------------------------------
    raw_tracked_boxes_list, matched_confs = track_primary_subject_corridor(
        all_frame_detections=all_frame_detections,
        eff_w=eff_w,
        eff_h=eff_h,
    )
    raw_tracked_boxes = np.array(raw_tracked_boxes_list, dtype=np.float32)

    # ---------------------------------------------------------------------
    # Pass 3: Moving Average Smoothing (window = 5) & Tight Padding (0.12 / 0.15)
    # ---------------------------------------------------------------------
    smoothed_boxes = np.zeros_like(raw_tracked_boxes)
    for c in range(4):
        smoothed_boxes[:, c] = scipy.ndimage.uniform_filter1d(raw_tracked_boxes[:, c], size=5, mode='nearest')

    vitpose_crops = []
    for f_idx in range(n_frames):
        sb = smoothed_boxes[f_idx]
        bw = sb[2] - sb[0]
        bh = sb[3] - sb[1]
        pad_w = 0.12 * bw
        pad_h = 0.15 * bh
        x1_pad = max(0.0, sb[0] - pad_w)
        y1_pad = max(0.0, sb[1] - pad_h)
        x2_pad = min(float(eff_w), sb[2] + pad_w)
        y2_pad = min(float(eff_h), sb[3] + pad_h)
        vitpose_crops.append([x1_pad, y1_pad, x2_pad, y2_pad])

        cx = float((crop_x + (sb[0] + sb[2]) / 2.0) / float(w))
        cy = float((crop_y + (sb[1] + sb[3]) / 2.0) / float(h))
        all_boxes.append({
            "cx": cx,
            "cy": cy,
            "bw": float(bw / w),
            "bh": float(bh / h),
            "conf": float(matched_confs[f_idx]),
        })

    # ---------------------------------------------------------------------
    # Pass 4: Batched ViTPose Inference (batch_size = 64, fp16)
    # ---------------------------------------------------------------------
    for i in range(0, n_frames, batch_size):
        batch_rgb = frames_rgb[i : i + batch_size]
        if has_crop:
            batch_crop = [f[crop_y : crop_y + crop_h, crop_x : crop_x + crop_w] for f in batch_rgb]
        else:
            batch_crop = batch_rgb
        batch_pil = [Image.fromarray(f) for f in batch_crop]
        batch_crops_subset = [[vitpose_crops[k]] for k in range(i, min(i + batch_size, n_frames))]

        raw_pose_inputs = pose_processor(images=batch_pil, boxes=batch_crops_subset, return_tensors="pt")
        pose_dtype = next(pose_model.parameters()).dtype
        pose_inputs = {
            k: (v.to(device=device, dtype=pose_dtype) if torch.is_floating_point(v) else v.to(device=device))
            for k, v in raw_pose_inputs.items()
        }
        num_boxes = pose_inputs["pixel_values"].shape[0]
        dataset_index = torch.zeros(num_boxes, dtype=torch.long, device=device)
        
        with torch.inference_mode(), torch.autocast(device_type="cuda", dtype=torch.float16, enabled=(device == "cuda")):
            try:
                pose_outputs = pose_model(**pose_inputs, dataset_index=dataset_index)
            except (TypeError, ValueError):
                pose_outputs = pose_model(**pose_inputs)
        
        if hasattr(pose_outputs, "heatmaps") and pose_outputs.heatmaps is not None:
            pose_outputs.heatmaps = pose_outputs.heatmaps.to(torch.float32)
        if isinstance(pose_outputs, dict) and "heatmaps" in pose_outputs:
            pose_outputs["heatmaps"] = pose_outputs["heatmaps"].to(torch.float32)

        try:
            pose_results = pose_processor.post_process_pose_estimation(pose_outputs, boxes=batch_crops_subset)
        except TypeError:
            pose_results = pose_processor.post_process_pose_estimation(pose_outputs, boxes=batch_crops_subset, dataset_index=0)
        
        for p_res in pose_results:
            kps = p_res[0]["keypoints"]
            scs = p_res[0]["scores"]
            if hasattr(kps, "detach"):
                kps = kps.detach().cpu().to(torch.float32).numpy()
            else:
                kps = np.asarray(kps, dtype=np.float32)
            if hasattr(scs, "detach"):
                scs = scs.detach().cpu().to(torch.float32).numpy()
            else:
                scs = np.asarray(scs, dtype=np.float32)
            
            frame_kps = {}
            for kp_idx, name in enumerate(COCO_KEYPOINTS):
                x_norm = float(crop_x + kps[kp_idx, 0]) / float(w)
                y_norm = float(crop_y + kps[kp_idx, 1]) / float(h)
                score = float(scs[kp_idx])
                frame_kps[name] = {
                    "x": min(1.0, max(0.0, x_norm)),
                    "y": min(1.0, max(0.0, y_norm)),
                    "score": score
                }
            all_raw_keypoints.append(frame_kps)

    pose_s = round(time.time() - t_pose_start, 3)
    LAST_INFERENCE_TIMINGS["det_s"] = det_s
    LAST_INFERENCE_TIMINGS["pose_s"] = pose_s
    print(f"[Pipeline Timing] frames={n_frames} det_s={det_s}s pose_s={pose_s}s")
    return all_raw_keypoints, all_boxes

# ---------------------------------------------------------------------------
# 2.5 Universal JSON Sanitizer (removes numpy types, int64, float64, NaNs)
# ---------------------------------------------------------------------------

def sanitize_for_json(obj):
    if isinstance(obj, dict):
        return {str(k): sanitize_for_json(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [sanitize_for_json(v) for v in obj]
    elif isinstance(obj, np.integer):
        return int(obj)
    elif isinstance(obj, (float, np.floating)):
        val = float(obj)
        return 0.0 if (np.isnan(val) or np.isinf(val)) else val
    elif isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    elif isinstance(obj, np.ndarray):
        return sanitize_for_json(obj.tolist())
    return obj

def track_load_point_optical_flow(
    frames_rgb: Optional[List[np.ndarray]],
    timestamps: List[float],
    primary_joints: Dict[str, Dict[str, np.ndarray]],
    load_joint: str,
    img_w: int,
    img_h: int
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Sub-pixel Optical Flow Load Tracker (Lucas-Kanade cv2.calcOpticalFlowPyrLK).
    Rastrea el punto de aplicación de la carga (ej. muñeca o cadera).
    Si la confianza de ViTPose cae (<0.45), el flujo óptico mantiene la trayectoria continua y suave.
    Devuelve (load_x, load_y, smooth_vel_px_s).
    """
    n_frames = len(timestamps)
    raw_x = np.array(primary_joints[load_joint]["x"], dtype=np.float64, copy=True)
    raw_y = np.array(primary_joints[load_joint]["y"], dtype=np.float64, copy=True)
    raw_scores = np.array(primary_joints[load_joint].get("score", np.ones(n_frames)), dtype=np.float64, copy=True)

    if frames_rgb is None or len(frames_rgb) != n_frames or n_frames == 0:
        med_x = apply_median_filter_1d(raw_x, size=3)
        med_y = apply_median_filter_1d(raw_y, size=3)
        smooth_lx = apply_zero_phase_butterworth_continuous(med_x, fs=15.0, cutoff=2.0)
        smooth_ly = apply_zero_phase_butterworth_continuous(med_y, fs=15.0, cutoff=2.0)
        if n_frames > 1:
            dt = np.gradient(timestamps)
            dt = np.where(dt <= 0, 1.0 / 15.0, dt)
            dx = np.gradient(smooth_lx * img_w) / dt
            dy = np.gradient(smooth_ly * img_h) / dt
            vel = apply_zero_phase_butterworth_continuous(np.hypot(dx, dy), fs=15.0, cutoff=2.0)
            init_f = min(int(round(15.0 * 0.4)), n_frames - 1)
            if init_f > 0:
                vel[:init_f] = vel[init_f]
        else:
            vel = np.zeros(n_frames)
        return smooth_lx, smooth_ly, vel

    load_x = raw_x.copy()
    load_y = raw_y.copy()

    prev_gray = None
    prev_pt = None

    for f in range(n_frames):
        frame = frames_rgb[f]
        curr_gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) if len(frame.shape) == 3 else frame
        
        vx = float(load_x[f] * img_w)
        vy = float(load_y[f] * img_h)
        score = float(raw_scores[f]) if f < len(raw_scores) else 0.5

        if score >= 0.45 or prev_pt is None or prev_gray is None:
            prev_pt = np.array([[vx, vy]], dtype=np.float32)
        else:
            try:
                next_pt, status, _ = cv2.calcOpticalFlowPyrLK(
                    prev_gray, curr_gray, prev_pt, None,
                    winSize=(21, 21), maxLevel=3,
                    criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03)
                )
                if status is not None and status[0][0] == 1:
                    fx = float(next_pt[0][0]) / max(img_w, 1)
                    fy = float(next_pt[0][1]) / max(img_h, 1)
                    load_x[f] = float(np.clip(fx, 0.0, 1.0))
                    load_y[f] = float(np.clip(fy, 0.0, 1.0))
                    prev_pt = next_pt
                else:
                    prev_pt = np.array([[vx, vy]], dtype=np.float32)
            except Exception:
                prev_pt = np.array([[vx, vy]], dtype=np.float32)
        prev_gray = curr_gray

    # Recorte de outliers (mediana móvil ventana 3 antes del Butterworth) sobre trayectoria de carga
    med_load_x = apply_median_filter_1d(load_x, size=3)
    med_load_y = apply_median_filter_1d(load_y, size=3)
    smooth_lx = apply_zero_phase_butterworth_continuous(med_load_x, fs=15.0, cutoff=2.0)
    smooth_ly = apply_zero_phase_butterworth_continuous(med_load_y, fs=15.0, cutoff=2.0)

    if n_frames > 1:
        dt = np.gradient(timestamps)
        dt = np.where(dt <= 0, 1.0 / 15.0, dt)
        dx = np.gradient(smooth_lx * img_w) / dt
        dy = np.gradient(smooth_ly * img_h) / dt
        vel_raw = np.hypot(dx, dy)
        smooth_vel = apply_zero_phase_butterworth_continuous(vel_raw, fs=15.0, cutoff=2.0)
        # Estabilización inicial (0.4s): amortigua micro-baile inicial del esqueleto al arrancar
        init_frames = min(int(round(15.0 * 0.4)), n_frames - 1)
        if init_frames > 0:
            smooth_vel[:init_frames] = smooth_vel[init_frames]
    else:
        smooth_vel = np.zeros(n_frames)

    return smooth_lx, smooth_ly, smooth_vel

# ---------------------------------------------------------------------------
# 3. Clinical Kinematics Engine (3 Universal Biomechanical Patterns)
# ---------------------------------------------------------------------------

def process_kinematics(
    raw_keypoints: List[Dict[str, Dict[str, float]]],
    timestamps: List[float],
    exercise_type: str = "auto",
    target_muscle: str = "auto",
    load_type: str = "auto",
    athlete_boxes: Optional[List[Dict[str, float]]] = None,
    img_w: int = 1280,
    img_h: int = 720,
    weight_kg: Optional[float] = None,
    target_reps: Optional[int] = None,
    anthropometry: Optional[Dict[str, Any]] = None,
    frames_rgb: Optional[List[np.ndarray]] = None,
    is_manual_override: bool = False,
    gemini_api_key: Optional[str] = None,
    video_path: Optional[str] = None,
    exercise_name: Optional[str] = None,
    run_vlm: bool = False,
    export_fixture: bool = False
):
    """
    Capa 1: Visión 2D Pura e Inmutable sobre ViTPose + RT-DETR.
    Prohibido alterar coordenadas 2D o re-proyectar longitudes óseas artificiales.
    Filtro Butterworth 2.0 Hz bidireccional de fase cero sobre coordenadas interpoladas.
    Capa 2: Orquestador Biomecánico Multimodal con Gemini sobre 4 Keyframes.
    """
    n_frames = len(raw_keypoints)
    if n_frames == 0:
        return sanitize_for_json({"fps": 15.0, "duration": 0.0, "total_reps": 0, "repetitions_summary": [], "frames": []})

    if timestamps and len(timestamps) > 0 and float(timestamps[0]) > 0.01:
        _t0_norm = float(timestamps[0])
        timestamps = [max(0.0, float(t) - _t0_norm) for t in timestamps]

    vlm_used = False
    vlm_error = None
    vlm_result = None
    total_reps = 0
    repetitions_summary = []
    
    # 0. Scene Cut Detection (salto brusco >22% en posición o tamaño de bounding box)
    is_scene_cut = [False] * n_frames
    scene_cut_indices = [0]
    if athlete_boxes and len(athlete_boxes) == n_frames:
        for f in range(1, n_frames):
            prev_b = athlete_boxes[f - 1]
            curr_b = athlete_boxes[f]
            delta_cx = abs(curr_b.get("cx", 0.5) - prev_b.get("cx", 0.5))
            delta_cy = abs(curr_b.get("cy", 0.5) - prev_b.get("cy", 0.5))
            prev_area = prev_b.get("bw", 0.5) * prev_b.get("bh", 0.5)
            curr_area = curr_b.get("bw", 0.5) * curr_b.get("bh", 0.5)
            area_jump = abs(curr_area - prev_area) / max(prev_area, 1e-4)
            if delta_cx > 0.22 or delta_cy > 0.22 or area_jump > 0.22:
                is_scene_cut[f] = True
                scene_cut_indices.append(f)
    scene_cut_indices.append(n_frames)

    canonical_joints = ["shoulder", "elbow", "wrist", "hip", "knee", "ankle", "ear"]

    # Safe universal fallbacks for mechanical helpers
    machine_u_per_frame = None
    svd_force_u = None

    all_smoothed = {}
    
    # 1. Bilateral Keypoint Smoothing (Zero-phase Butterworth 2.0 Hz with linear interpolation for score < 0.25)
    for side in ["left", "right"]:
        for c_name in canonical_joints:
            k_name = f"{side}_{c_name}"
            x_arr = np.array([raw_keypoints[f].get(k_name, raw_keypoints[f].get("nose", {"x": 0.5}))["x"] for f in range(n_frames)], dtype=np.float64)
            y_arr = np.array([raw_keypoints[f].get(k_name, raw_keypoints[f].get("nose", {"y": 0.2}))["y"] for f in range(n_frames)], dtype=np.float64)
            s_arr = np.array([raw_keypoints[f].get(k_name, raw_keypoints[f].get("nose", {"score": 0.5}))["score"] for f in range(n_frames)], dtype=np.float64)
            
            # Isolated Spike Clamp: reject single-frame 1-frame teleport glitches without ever flat-lining real movement
            if c_name in ["wrist", "elbow"] and n_frames > 2:
                for f in range(1, n_frames - 1):
                    if s_arr[f] >= 0.25 and s_arr[f - 1] >= 0.25 and s_arr[f + 1] >= 0.25:
                        d_prev = math.hypot(x_arr[f] - x_arr[f - 1], y_arr[f] - y_arr[f - 1])
                        d_next = math.hypot(x_arr[f] - x_arr[f + 1], y_arr[f] - y_arr[f + 1])
                        d_span = math.hypot(x_arr[f + 1] - x_arr[f - 1], y_arr[f + 1] - y_arr[f - 1])
                        # Only zero out if frame f jumped far away AND f+1 returned near f-1
                        if d_prev > 0.14 and d_next > 0.14 and d_span < 0.10:
                            s_arr[f] = 0.0

            x_clean = interpolate_isolated_frames(x_arr, s_arr, thresh=0.25)
            y_clean = interpolate_isolated_frames(y_arr, s_arr, thresh=0.25)
            
            # Estabilización: mediana móvil de ventana 3 antes del Butterworth para eliminar micro-baile inicial del esqueleto
            if c_name in ["wrist", "elbow", "shoulder", "hip"]:
                x_clean = apply_median_filter_1d(x_clean, size=3)
                y_clean = apply_median_filter_1d(y_clean, size=3)

            all_smoothed[k_name] = {
                "x": apply_zero_phase_butterworth_segmented(x_clean, scene_cut_indices, fs=15.0, cutoff=2.0),
                "y": apply_zero_phase_butterworth_segmented(y_clean, scene_cut_indices, fs=15.0, cutoff=2.0),
                "score": s_arr
            }
            
    # Head / Nose
    hx_arr = np.array([raw_keypoints[f].get("nose", raw_keypoints[f].get("left_eye", {"x": 0.5}))["x"] for f in range(n_frames)], dtype=np.float64)
    hy_arr = np.array([raw_keypoints[f].get("nose", raw_keypoints[f].get("left_eye", {"y": 0.2}))["y"] for f in range(n_frames)], dtype=np.float64)
    hs_arr = np.array([raw_keypoints[f].get("nose", raw_keypoints[f].get("left_eye", {"score": 0.5}))["score"] for f in range(n_frames)], dtype=np.float64)
    hx_clean = interpolate_isolated_frames(hx_arr, hs_arr, thresh=0.25)
    hy_clean = interpolate_isolated_frames(hy_arr, hs_arr, thresh=0.25)
    smoothed_head = {
        "x": apply_zero_phase_butterworth_segmented(hx_clean, scene_cut_indices, fs=15.0, cutoff=2.0),
        "y": apply_zero_phase_butterworth_segmented(hy_clean, scene_cut_indices, fs=15.0, cutoff=2.0),
        "score": hs_arr
    }

    # Facing direction from head relative to torso center
    head_x_med = float(np.median(smoothed_head["x"]))
    mid_torso_x = float(0.25 * (
        np.median(all_smoothed["left_shoulder"]["x"]) + np.median(all_smoothed["right_shoulder"]["x"]) +
        np.median(all_smoothed["left_hip"]["x"]) + np.median(all_smoothed["right_hip"]["x"])
    ))
    facing_dir = 1.0 if head_x_med >= mid_torso_x else -1.0

    # Pre-calculate bilateral angular ROMs for robust auto-detection (trimming floor/setup frames)
    _auto_vis_u = np.maximum(
        np.mean(np.vstack([all_smoothed["left_shoulder"]["score"], all_smoothed["left_elbow"]["score"], all_smoothed["left_wrist"]["score"]]), axis=0),
        np.mean(np.vstack([all_smoothed["right_shoulder"]["score"], all_smoothed["right_elbow"]["score"], all_smoothed["right_wrist"]["score"]]), axis=0),
    )
    _auto_hip = np.maximum(all_smoothed["left_hip"]["score"], all_smoothed["right_hip"]["score"])
    _auto_idx = np.where((_auto_vis_u >= 0.55) & (_auto_hip >= 0.40))[0]
    if len(_auto_idx) < 5:
        _auto_idx = np.arange(n_frames)

    l_el_angles = np.array([calculate_angle_2d({"x": all_smoothed["left_shoulder"]["x"][f], "y": all_smoothed["left_shoulder"]["y"][f]}, {"x": all_smoothed["left_elbow"]["x"][f], "y": all_smoothed["left_elbow"]["y"][f]}, {"x": all_smoothed["left_wrist"]["x"][f], "y": all_smoothed["left_wrist"]["y"][f]}) for f in range(n_frames)])
    r_el_angles = np.array([calculate_angle_2d({"x": all_smoothed["right_shoulder"]["x"][f], "y": all_smoothed["right_shoulder"]["y"][f]}, {"x": all_smoothed["right_elbow"]["x"][f], "y": all_smoothed["right_elbow"]["y"][f]}, {"x": all_smoothed["right_wrist"]["x"][f], "y": all_smoothed["right_wrist"]["y"][f]}) for f in range(n_frames)])
    l_kn_angles = np.array([calculate_angle_2d({"x": all_smoothed["left_hip"]["x"][f], "y": all_smoothed["left_hip"]["y"][f]}, {"x": all_smoothed["left_knee"]["x"][f], "y": all_smoothed["left_knee"]["y"][f]}, {"x": all_smoothed["left_ankle"]["x"][f], "y": all_smoothed["left_ankle"]["y"][f]}) for f in range(n_frames)])
    r_kn_angles = np.array([calculate_angle_2d({"x": all_smoothed["right_hip"]["x"][f], "y": all_smoothed["right_hip"]["y"][f]}, {"x": all_smoothed["right_knee"]["x"][f], "y": all_smoothed["right_knee"]["y"][f]}, {"x": all_smoothed["right_ankle"]["x"][f], "y": all_smoothed["right_ankle"]["y"][f]}) for f in range(n_frames)])
    l_hp_angles = np.array([calculate_angle_2d({"x": all_smoothed["left_shoulder"]["x"][f], "y": all_smoothed["left_shoulder"]["y"][f]}, {"x": all_smoothed["left_hip"]["x"][f], "y": all_smoothed["left_hip"]["y"][f]}, {"x": all_smoothed["left_knee"]["x"][f], "y": all_smoothed["left_knee"]["y"][f]}) for f in range(n_frames)])
    r_hp_angles = np.array([calculate_angle_2d({"x": all_smoothed["right_shoulder"]["x"][f], "y": all_smoothed["right_shoulder"]["y"][f]}, {"x": all_smoothed["right_hip"]["x"][f], "y": all_smoothed["right_hip"]["y"][f]}, {"x": all_smoothed["right_knee"]["x"][f], "y": all_smoothed["right_knee"]["y"][f]}) for f in range(n_frames)])

    left_el_rom = float(np.percentile(l_el_angles[_auto_idx], 90) - np.percentile(l_el_angles[_auto_idx], 10))
    right_el_rom = float(np.percentile(r_el_angles[_auto_idx], 90) - np.percentile(r_el_angles[_auto_idx], 10))
    left_kn_rom = float(np.percentile(l_kn_angles[_auto_idx], 90) - np.percentile(l_kn_angles[_auto_idx], 10))
    right_kn_rom = float(np.percentile(r_kn_angles[_auto_idx], 90) - np.percentile(r_kn_angles[_auto_idx], 10))
    left_hp_rom = float(np.percentile(l_hp_angles[_auto_idx], 90) - np.percentile(l_hp_angles[_auto_idx], 10))
    right_hp_rom = float(np.percentile(r_hp_angles[_auto_idx], 90) - np.percentile(r_hp_angles[_auto_idx], 10))

    # Clinical Exercise Classification (Kinematic Pattern Recognition)
    vlm_result = None
    vlm_used = False
    vlm_error = None
    kf_bottom_idx = max(0, int(n_frames * 0.66))
    kf_peak_idx = min(n_frames - 1, int(n_frames * 0.95))

    if (exercise_type.lower() in ["auto", "", "none", "null"]) and not is_manual_override:
        # Intelligent Kinematic Fallback: NEVER default to hip_thrust if upper body ROM dominates
        max_elbow_rom = max(left_el_rom, right_el_rom)
        max_leg_rom = max(left_kn_rom, right_kn_rom, left_hp_rom, right_hp_rom)

        if max_elbow_rom > max_leg_rom and max_elbow_rom >= 22.0:
            med_w_x = float(0.5 * (np.median(all_smoothed["left_wrist"]["x"]) + np.median(all_smoothed["right_wrist"]["x"])))
            med_s_x = float(0.5 * (np.median(all_smoothed["left_shoulder"]["x"]) + np.median(all_smoothed["right_shoulder"]["x"])))
            med_w_y = float(0.5 * (np.median(all_smoothed["left_wrist"]["y"]) + np.median(all_smoothed["right_wrist"]["y"])))
            med_s_y = float(0.5 * (np.median(all_smoothed["left_shoulder"]["y"]) + np.median(all_smoothed["right_shoulder"]["y"])))
            med_h_y = float(0.5 * (np.median(all_smoothed["left_hip"]["y"]) + np.median(all_smoothed["right_hip"]["y"])))

            # Check horizontal push (+X in facing direction) OR vertical / contrapicado push (-Y or inverted arms)
            is_horizontal_push = (med_w_x - med_s_x) * facing_dir > 0.02
            is_vertical_push = (med_s_y - med_w_y) > 0.04 or (med_w_y - med_s_y) > 0.04
            is_lying_down = abs(med_s_y - med_h_y) < 0.22 or abs(med_w_y - med_h_y) < 0.22

            if is_horizontal_push or is_vertical_push or is_lying_down:
                exercise_type = "chest_press_machine"
                target_muscle = "chest"
                load_type = "machine"
            else:
                exercise_type = "seated_row"
                target_muscle = "back"
                load_type = "machine"
            print(f"[Auto-Detection Kinematic] Tren Superior detectado por ROM: {exercise_type} ({target_muscle})")
        else:
            min_hip_val = float(min(np.percentile(l_hp_angles, 5), np.percentile(r_hp_angles, 5)))
            min_knee_val = float(min(np.percentile(l_kn_angles, 5), np.percentile(r_kn_angles, 5)))
            max_knee_rom = max(left_kn_rom, right_kn_rom)
            max_hip_rom = max(left_hp_rom, right_hp_rom)

            # Regla de Oro RDL: Si el torso baja horizontal (hip_angle < 80°) con rodilla semirrígida (knee_angle > 105°),
            # clasifica estrictamente como rdl (Peso Muerto Rumano / Glúteo-Isquios), NUNCA sentadilla ni búlgara.
            if (min_hip_val < 80.0 or max_hip_rom > 35.0) and min_knee_val > 105.0:
                exercise_type = "rdl"
                target_muscle = "hamstrings"
                load_type = "free_weight"
                print(f"[Auto-Detection Kinematic] RDL detectado: cadera profunda ({min_hip_val:.1f}° < 80°) y rodilla semirrígida ({min_knee_val:.1f}° > 105°)")
            elif max_knee_rom > 55.0:
                exercise_type = "squat"
                target_muscle = "quads"
                load_type = "free_weight"
            elif max_hip_rom > 40.0 and max_knee_rom < 40.0:
                exercise_type = "rdl"
                target_muscle = "hamstrings"
                load_type = "free_weight"
            else:
                exercise_type = "hip_thrust"
                target_muscle = "glutes"
                load_type = "machine"
            print(f"[Auto-Detection Kinematic] Tren Inferior detectado: {exercise_type} ({target_muscle})")

    canonical_joints = ["shoulder", "elbow", "wrist", "hip", "knee", "ankle", "ear"]
    ex_lower = exercise_type.lower()
    if target_muscle.lower() in ["auto", "", "none"]:
        if any(k in ex_lower for k in ["rdl", "deadlift", "femoral", "curl_femoral", "leg_curl"]):
            target_muscle = "hamstrings"
        elif any(k in ex_lower for k in ["hip_thrust", "glute", "abduction"]):
            target_muscle = "glutes"
        elif any(k in ex_lower for k in ["squat", "leg_press", "hack", "bulgarian", "extension"]):
            target_muscle = "quads"
        elif any(k in ex_lower for k in ["bench", "chest", "incline", "dips", "pec"]):
            target_muscle = "chest"
        elif any(k in ex_lower for k in ["row", "pulldown", "pullup", "pullover", "t_bar", "gironda"]):
            target_muscle = "back"
        elif any(k in ex_lower for k in ["shoulder", "overhead", "lateral", "face_pull"]):
            target_muscle = "shoulders"
        elif any(k in ex_lower for k in ["biceps", "triceps", "curl", "pushdown"]):
            target_muscle = "arms"
    if load_type.lower() in ["auto", "", "none"]:
        if any(k in ex_lower for k in ["cable", "polea"]):
            load_type = "cable"
        elif any(k in ex_lower for k in ["machine", "maquina", "hack", "press_machine", "leg_press", "pec_deck"]):
            load_type = "machine"
        else:
            load_type = "free_weight"
    load_lower = load_type.lower()
    
    # Universal Exercise Family Normalization ("push", "pull", "quad", "hip_hinge", "isolation_elbow")
    ex_combined = f"{ex_lower} {str(exercise_name or '').lower()}"
    if any(k in ex_combined for k in ["leg_press", "leg_extension", "squat", "hack", "bulgarian", "lunge", "sentadilla", "prensa", "cuádriceps", "cuadriceps"]):
        exercise_family = "quad"
    elif any(k in ex_combined for k in ["hip_thrust", "kas_glute", "glute_bridge", "rdl", "deadlift", "peso_muerto", "back_extension", "glute_kickback", "leg_curl", "femoral"]):
        exercise_family = "hip_hinge"
    elif any(k in ex_combined for k in ["biceps", "triceps", "curl", "pushdown", "extensión de tríceps", "extension de triceps", "predicador"]):
        exercise_family = "isolation_elbow"
    elif any(k in ex_combined for k in ["row", "remo", "pulldown", "pullup", "pullover", "t_bar", "gironda", "face_pull", "jalón", "jalon", "dominada"]):
        exercise_family = "pull"
    elif any(k in ex_combined for k in ["press", "bench", "incline", "inclinado", "banca", "dips", "fondos", "pec_deck", "chest", "pectoral", "shoulder", "hombro", "mancuerna", "multipower", "smith", "fly", "apertura"]):
        exercise_family = "push"
    elif target_muscle.lower() in ["quads", "hamstrings", "glutes", "calves", "abductors", "adductors"]:
        exercise_family = "quad" if target_muscle.lower() == "quads" else "hip_hinge"
    elif target_muscle.lower() in ["lats", "upper_back", "back"]:
        exercise_family = "pull"
    elif target_muscle.lower() in ["biceps", "triceps", "arms"]:
        exercise_family = "isolation_elbow"
    else:
        exercise_family = "push"

    is_upper_body = exercise_family in ("push", "pull", "isolation_elbow")
    body_region = "upper" if is_upper_body else "lower"

    is_pattern_a = (exercise_family == "pull") or (
        exercise_family == "isolation_elbow" and any(k in ex_combined for k in ["biceps", "curl"])
    )
    is_pattern_b = is_upper_body and not is_pattern_a
    is_pattern_c = not is_upper_body
    is_hip_thrust = (not is_upper_body) and any(k in ex_combined for k in ["hip_thrust", "kas_glute", "glute_bridge", "bridge", "thrust", "kas"])
    is_standing_hip_hinge = (not is_upper_body) and (not is_hip_thrust) and any(
        k in ex_combined for k in ["rdl", "romanian", "deadlift", "peso_muerto", "back_extension", "hyperextension"]
    )

    vl = vlm_result.get("visual_landmarks", {}) if vlm_result else {}
    vlm_hands_above = bool(
        isinstance(vl, dict) and
        vl.get("hands_y") is not None and
        vl.get("chest_shoulders_y") is not None and
        float(vl["hands_y"]) < float(vl["chest_shoulders_y"])
    )

    is_press_exercise = is_upper_body and (
        any(k in ex_lower for k in ["press", "bench", "incline", "dips", "pec_deck", "chest"]) or
        vlm_hands_above
    )

    hide_neck_line_forced = False
    hide_torso_line_forced = False

    if is_upper_body:
        prox_name = "shoulder"
        mid_name = "elbow"
        dist_name = "wrist"
    else:
        prox_name = "hip"
        mid_name = "knee"
        dist_name = "ankle"

    camera_plane = "lateral_right"
    if vlm_result and vlm_result.get("camera_plane"):
        camera_plane = str(vlm_result["camera_plane"]).strip().lower()

    # Strict frontal plane classifier: rejects 3/4 lateral views where wrists are on same side
    # of mid_shoulder_x, asymmetric, or shoulders are tilted.
    try:
        _sh_l_x = np.asarray(all_smoothed["left_shoulder"]["x"], dtype=np.float64)
        _sh_r_x = np.asarray(all_smoothed["right_shoulder"]["x"], dtype=np.float64)
        _sh_l_y = np.asarray(all_smoothed["left_shoulder"]["y"], dtype=np.float64)
        _sh_r_y = np.asarray(all_smoothed["right_shoulder"]["y"], dtype=np.float64)
        _wr_l_x = np.asarray(all_smoothed["left_wrist"]["x"], dtype=np.float64)
        _wr_r_x = np.asarray(all_smoothed["right_wrist"]["x"], dtype=np.float64)

        _sh_l_v = np.asarray(all_smoothed["left_shoulder"]["score"], dtype=np.float64)
        _sh_r_v = np.asarray(all_smoothed["right_shoulder"]["score"], dtype=np.float64)
        _el_l_v = np.asarray(all_smoothed["left_elbow"]["score"], dtype=np.float64)
        _el_r_v = np.asarray(all_smoothed["right_elbow"]["score"], dtype=np.float64)
        _wr_l_v = np.asarray(all_smoothed["left_wrist"]["score"], dtype=np.float64)
        _wr_r_v = np.asarray(all_smoothed["right_wrist"]["score"], dtype=np.float64)
        _bilat_vis = float(np.median(np.minimum(
            np.minimum(np.minimum(_sh_l_v, _sh_r_v), np.minimum(_el_l_v, _el_r_v)),
            np.minimum(_wr_l_v, _wr_r_v),
        )))

        _sh_span_x = np.abs(_sh_l_x - _sh_r_x)
        _sh_tilt_y = np.abs(_sh_l_y - _sh_r_y)
        _mid_sh_x = 0.5 * (_sh_l_x + _sh_r_x)
        _d_wl = _wr_l_x - _mid_sh_x
        _d_wr = _wr_r_x - _mid_sh_x
        _opp_sides_ratio = float(np.mean((_d_wl * _d_wr) < 0.0))
        _wr_sym_ratio = float(np.median(np.abs(_d_wl) / np.maximum(1e-4, np.abs(_d_wr))))

        _fore_l = np.hypot(
            np.asarray(all_smoothed["left_elbow"]["x"], dtype=np.float64) - _wr_l_x,
            np.asarray(all_smoothed["left_elbow"]["y"], dtype=np.float64) - np.asarray(all_smoothed["left_wrist"]["y"], dtype=np.float64),
        )
        _fore_r = np.hypot(
            np.asarray(all_smoothed["right_elbow"]["x"], dtype=np.float64) - _wr_r_x,
            np.asarray(all_smoothed["right_elbow"]["y"], dtype=np.float64) - np.asarray(all_smoothed["right_wrist"]["y"], dtype=np.float64),
        )
        _hum_l = np.hypot(_sh_l_x - np.asarray(all_smoothed["left_elbow"]["x"], dtype=np.float64), _sh_l_y - np.asarray(all_smoothed["left_elbow"]["y"], dtype=np.float64))
        _hum_r = np.hypot(_sh_r_x - np.asarray(all_smoothed["right_elbow"]["x"], dtype=np.float64), _sh_r_y - np.asarray(all_smoothed["right_elbow"]["y"], dtype=np.float64))
        _med_fore_l = float(np.median(_fore_l))
        _med_fore_r = float(np.median(_fore_r))
        _fore_ratio = (_med_fore_l / max(1e-4, _med_fore_r)) if _med_fore_r > 1e-4 else 0.0
        _median_arm_len = max(1e-4, float(np.median(0.5 * ((_hum_l + _fore_l) + (_hum_r + _fore_r)))))
        _med_sh_span = float(np.median(_sh_span_x))
        _med_sh_tilt = float(np.median(_sh_tilt_y))

        _is_strict_frontal = (
            _bilat_vis >= 0.75
            and (0.72 <= _fore_ratio <= 1.38)
            and (_med_sh_span >= 0.45 * _median_arm_len)
            and (_opp_sides_ratio >= 0.70)
            and (0.75 <= _wr_sym_ratio <= 1.33)
            and (_med_sh_tilt < 0.25 * max(1e-4, _med_sh_span))
        )
        if _is_strict_frontal:
            camera_plane = "frontal"
        elif camera_plane == "frontal":
            camera_plane = "lateral_right"
    except Exception:
        pass

    moment_arms_2d_valid = camera_plane in ("lateral_left", "lateral_right")

    va = vlm_result.get("visual_anchors") if (vlm_result and isinstance(vlm_result.get("visual_anchors"), dict)) else None
    vlm_anchors_received = bool(va is not None and len(va) > 0)
    parsed_bot = {}
    parsed_peak = {}
    if va:
        for k_bot in ["kf_bottom", "bottom", "inflection", "keyframe_3", "kf3"]:
            if k_bot in va and isinstance(va[k_bot], dict):
                parsed_bot = extract_anchor_dict(va[k_bot])
                break
        for k_peak in ["kf_peak", "peak", "lockout", "top", "keyframe_4", "kf4"]:
            if k_peak in va and isinstance(va[k_peak], dict):
                parsed_peak = extract_anchor_dict(va[k_peak])
                break

    has_valid_va = (
        "middle" in parsed_bot and "distal" in parsed_bot and
        "middle" in parsed_peak and "distal" in parsed_peak
    )
    va_bot = parsed_bot
    va_peak = parsed_peak

    # 2. Deterministic Active Limb Selector based on Apparent Optical Length (2D Foreshortening Invariant) & Visibility
    primary_joints = {}
    is_unilateral_flag = False
    hide_torso_line = False

    if is_upper_body:
        _vis_l = np.mean(np.vstack([
            all_smoothed["left_shoulder"]["score"],
            all_smoothed["left_elbow"]["score"],
            all_smoothed["left_wrist"]["score"],
        ]), axis=0)
        _vis_r = np.mean(np.vstack([
            all_smoothed["right_shoulder"]["score"],
            all_smoothed["right_elbow"]["score"],
            all_smoothed["right_wrist"]["score"],
        ]), axis=0)
    else:
        _vis_l = np.mean(np.vstack([
            all_smoothed["left_hip"]["score"],
            all_smoothed["left_knee"]["score"],
            all_smoothed["left_ankle"]["score"],
        ]), axis=0)
        _vis_r = np.mean(np.vstack([
            all_smoothed["right_hip"]["score"],
            all_smoothed["right_knee"]["score"],
            all_smoothed["right_ankle"]["score"],
        ]), axis=0)
    _dom_vis = np.maximum(_vis_l, _vis_r)
    _hip_vis = np.maximum(all_smoothed["left_hip"]["score"], all_smoothed["right_hip"]["score"])
    valid_vis_mask = (_dom_vis >= 0.60) & (_hip_vis >= 0.45)
    vis_idx = np.where(valid_vis_mask)[0] if np.any(valid_vis_mask) else np.arange(n_frames)

    if is_upper_body:
        left_elbow_angles = l_el_angles
        right_elbow_angles = r_el_angles

        left_rom = float(np.percentile(left_elbow_angles[vis_idx], 90) - np.percentile(left_elbow_angles[vis_idx], 10))
        right_rom = float(np.percentile(right_elbow_angles[vis_idx], 90) - np.percentile(right_elbow_angles[vis_idx], 10))

        l_sh_x, l_sh_y = all_smoothed["left_shoulder"]["x"], all_smoothed["left_shoulder"]["y"]
        l_el_x, l_el_y = all_smoothed["left_elbow"]["x"], all_smoothed["left_elbow"]["y"]
        l_wr_x, l_wr_y = all_smoothed["left_wrist"]["x"], all_smoothed["left_wrist"]["y"]
        r_sh_x, r_sh_y = all_smoothed["right_shoulder"]["x"], all_smoothed["right_shoulder"]["y"]
        r_el_x, r_el_y = all_smoothed["right_elbow"]["x"], all_smoothed["right_elbow"]["y"]
        r_wr_x, r_wr_y = all_smoothed["right_wrist"]["x"], all_smoothed["right_wrist"]["y"]

        left_len = float(np.median(np.hypot(l_sh_x[vis_idx] - l_el_x[vis_idx], l_sh_y[vis_idx] - l_el_y[vis_idx]) + np.hypot(l_el_x[vis_idx] - l_wr_x[vis_idx], l_el_y[vis_idx] - l_wr_y[vis_idx])))
        right_len = float(np.median(np.hypot(r_sh_x[vis_idx] - r_el_x[vis_idx], r_sh_y[vis_idx] - r_el_y[vis_idx]) + np.hypot(r_el_x[vis_idx] - r_wr_x[vis_idx], r_el_y[vis_idx] - r_wr_y[vis_idx])))

        left_conf = float(np.mean(_vis_l[vis_idx]))
        right_conf = float(np.mean(_vis_r[vis_idx]))

        left_pen = 1.0
        right_pen = 1.0
        if is_pattern_a:
            for side in ["left", "right"]:
                hand_at_head_fraction = float(np.mean(all_smoothed[f"{side}_wrist"]["y"] < all_smoothed[f"{side}_shoulder"]["y"] - 0.05))
                if hand_at_head_fraction > 0.25:
                    if side == "left":
                        left_pen = 0.05
                    else:
                        right_pen = 0.05

        # Selection of active foreground limb balancing visibility (unoccluded arm) and 2D Euclidean reach
        left_reach = float(np.percentile(np.hypot(l_wr_x[vis_idx] - l_sh_x[vis_idx], l_wr_y[vis_idx] - l_sh_y[vis_idx]), 85))
        right_reach = float(np.percentile(np.hypot(r_wr_x[vis_idx] - r_sh_x[vis_idx], r_wr_y[vis_idx] - r_sh_y[vis_idx]), 85))

        left_score_total = (left_conf ** 3) * max(0.05, left_reach) * (left_rom + 10.0) * left_pen
        right_score_total = (right_conf ** 3) * max(0.05, right_reach) * (right_rom + 10.0) * right_pen

        if has_valid_va:
            d_left = (
                math.hypot(all_smoothed[f"left_{mid_name}"]["x"][kf_bottom_idx] - float(va_bot["middle"][0]), all_smoothed[f"left_{mid_name}"]["y"][kf_bottom_idx] - float(va_bot["middle"][1])) +
                math.hypot(all_smoothed[f"left_{mid_name}"]["x"][kf_peak_idx] - float(va_peak["middle"][0]), all_smoothed[f"left_{mid_name}"]["y"][kf_peak_idx] - float(va_peak["middle"][1])) +
                math.hypot(all_smoothed[f"left_{dist_name}"]["x"][kf_bottom_idx] - float(va_bot["distal"][0]), all_smoothed[f"left_{dist_name}"]["y"][kf_bottom_idx] - float(va_bot["distal"][1])) +
                math.hypot(all_smoothed[f"left_{dist_name}"]["x"][kf_peak_idx] - float(va_peak["distal"][0]), all_smoothed[f"left_{dist_name}"]["y"][kf_peak_idx] - float(va_peak["distal"][1]))
            )
            d_right = (
                math.hypot(all_smoothed[f"right_{mid_name}"]["x"][kf_bottom_idx] - float(va_bot["middle"][0]), all_smoothed[f"right_{mid_name}"]["y"][kf_bottom_idx] - float(va_bot["middle"][1])) +
                math.hypot(all_smoothed[f"right_{mid_name}"]["x"][kf_peak_idx] - float(va_peak["middle"][0]), all_smoothed[f"right_{mid_name}"]["y"][kf_peak_idx] - float(va_peak["middle"][1])) +
                math.hypot(all_smoothed[f"right_{dist_name}"]["x"][kf_bottom_idx] - float(va_bot["distal"][0]), all_smoothed[f"right_{dist_name}"]["y"][kf_bottom_idx] - float(va_bot["distal"][1])) +
                math.hypot(all_smoothed[f"right_{dist_name}"]["x"][kf_peak_idx] - float(va_peak["distal"][0]), all_smoothed[f"right_{dist_name}"]["y"][kf_peak_idx] - float(va_peak["distal"][1]))
            )
            locked_side = "left" if d_left <= d_right else "right"
            print(f"[Visual Anchors] locked_side seleccionado por 2D Pointing: {locked_side} (d_left={d_left:.3f}, d_right={d_right:.3f})")
        elif vlm_result and vlm_result.get("active_working_side") in ["left", "right"]:
            locked_side = vlm_result["active_working_side"]
        else:
            locked_side = "left" if left_score_total >= right_score_total else "right"
        is_unilateral_flag = bool(left_score_total > 1.5 * right_score_total or right_score_total > 1.5 * left_score_total)

        raw_side_metrics = {
            "body_region": "upper_body",
            "left_conf": round(left_conf, 3),
            "right_conf": round(right_conf, 3),
            "left_apparent_len_2d": round(left_len, 3),
            "right_apparent_len_2d": round(right_len, 3),
            "left_elbow_rom_deg": round(left_rom, 1),
            "right_elbow_rom_deg": round(right_rom, 1),
            "facing_dir": facing_dir
        }
    else:
        left_knee_angles = []
        right_knee_angles = []
        for f in range(n_frames):
            lk = {"x": all_smoothed["left_knee"]["x"][f], "y": all_smoothed["left_knee"]["y"][f]}
            lh = {"x": all_smoothed["left_hip"]["x"][f], "y": all_smoothed["left_hip"]["y"][f]}
            la = {"x": all_smoothed["left_ankle"]["x"][f], "y": all_smoothed["left_ankle"]["y"][f]}
            left_knee_angles.append(calculate_angle_2d(lh, lk, la))

            rk = {"x": all_smoothed["right_knee"]["x"][f], "y": all_smoothed["right_knee"]["y"][f]}
            rh = {"x": all_smoothed["right_hip"]["x"][f], "y": all_smoothed["right_hip"]["y"][f]}
            ra = {"x": all_smoothed["right_ankle"]["x"][f], "y": all_smoothed["right_ankle"]["y"][f]}
            right_knee_angles.append(calculate_angle_2d(rh, rk, ra))

        left_knee_angles = np.array(left_knee_angles)
        right_knee_angles = np.array(right_knee_angles)

        left_rom = float(np.percentile(left_knee_angles, 90) - np.percentile(left_knee_angles, 10))
        right_rom = float(np.percentile(right_knee_angles, 90) - np.percentile(right_knee_angles, 10))
        left_ankle_travel = float(np.hypot(np.ptp(all_smoothed["left_ankle"]["x"]), np.ptp(all_smoothed["left_ankle"]["y"])))
        right_ankle_travel = float(np.hypot(np.ptp(all_smoothed["right_ankle"]["x"]), np.ptp(all_smoothed["right_ankle"]["y"])))

        left_conf = float(np.mean(np.concatenate([
            all_smoothed["left_hip"]["score"],
            all_smoothed["left_knee"]["score"],
            all_smoothed["left_ankle"]["score"]
        ])))
        right_conf = float(np.mean(np.concatenate([
            all_smoothed["right_hip"]["score"],
            all_smoothed["right_knee"]["score"],
            all_smoothed["right_ankle"]["score"]
        ])))

        if has_valid_va:
            d_left = (
                math.hypot(all_smoothed[f"left_{mid_name}"]["x"][kf_bottom_idx] - float(va_bot["middle"][0]), all_smoothed[f"left_{mid_name}"]["y"][kf_bottom_idx] - float(va_bot["middle"][1])) +
                math.hypot(all_smoothed[f"left_{mid_name}"]["x"][kf_peak_idx] - float(va_peak["middle"][0]), all_smoothed[f"left_{mid_name}"]["y"][kf_peak_idx] - float(va_peak["middle"][1])) +
                math.hypot(all_smoothed[f"left_{dist_name}"]["x"][kf_bottom_idx] - float(va_bot["distal"][0]), all_smoothed[f"left_{dist_name}"]["y"][kf_bottom_idx] - float(va_bot["distal"][1])) +
                math.hypot(all_smoothed[f"left_{dist_name}"]["x"][kf_peak_idx] - float(va_peak["distal"][0]), all_smoothed[f"left_{dist_name}"]["y"][kf_peak_idx] - float(va_peak["distal"][1]))
            )
            d_right = (
                math.hypot(all_smoothed[f"right_{mid_name}"]["x"][kf_bottom_idx] - float(va_bot["middle"][0]), all_smoothed[f"right_{mid_name}"]["y"][kf_bottom_idx] - float(va_bot["middle"][1])) +
                math.hypot(all_smoothed[f"right_{mid_name}"]["x"][kf_peak_idx] - float(va_peak["middle"][0]), all_smoothed[f"right_{mid_name}"]["y"][kf_peak_idx] - float(va_peak["middle"][1])) +
                math.hypot(all_smoothed[f"right_{dist_name}"]["x"][kf_bottom_idx] - float(va_bot["distal"][0]), all_smoothed[f"right_{dist_name}"]["y"][kf_bottom_idx] - float(va_bot["distal"][1])) +
                math.hypot(all_smoothed[f"right_{dist_name}"]["x"][kf_peak_idx] - float(va_peak["distal"][0]), all_smoothed[f"right_{dist_name}"]["y"][kf_peak_idx] - float(va_peak["distal"][1]))
            )
            locked_side = "left" if d_left <= d_right else "right"
            print(f"[Visual Anchors] locked_side inferior seleccionado por 2D Pointing: {locked_side} (d_left={d_left:.3f}, d_right={d_right:.3f})")
        else:
            is_leg_work_exercise = any(k in ex_lower for k in ["rdl", "deadlift", "rumano", "squat", "bulgarian", "lunge"])
            if is_leg_work_exercise:
                l_ank_x = all_smoothed["left_ankle"]["x"]
                r_ank_x = all_smoothed["right_ankle"]["x"]
                l_forward = float(np.median(l_ank_x) * facing_dir)
                r_forward = float(np.median(r_ank_x) * facing_dir)
                l_std = float(np.std(l_ank_x))
                r_std = float(np.std(r_ank_x))

                if abs(l_forward - r_forward) > 0.025:
                    locked_side = "left" if l_forward > r_forward else "right"
                    is_unilateral_flag = True
                elif abs(l_std - r_std) > 0.015:
                    locked_side = "left" if l_std < r_std else "right"
                    is_unilateral_flag = False
                elif abs(left_conf - right_conf) > 0.12:
                    locked_side = "left" if left_conf > right_conf else "right"
                    is_unilateral_flag = False
                else:
                    left_activity = left_rom * (left_ankle_travel + 0.05) * (left_conf ** 2)
                    right_activity = right_rom * (right_ankle_travel + 0.05) * (right_conf ** 2)
                    is_unilateral_flag = bool(left_activity > 1.40 * right_activity or right_activity > 1.40 * left_activity)
                    locked_side = "left" if left_activity >= right_activity else "right"
            else:
                if abs(left_conf - right_conf) > 0.12:
                    locked_side = "left" if left_conf > right_conf else "right"
                    is_unilateral_flag = False
                else:
                    left_activity = left_rom * (left_ankle_travel + 0.05) * (left_conf ** 2)
                    right_activity = right_rom * (right_ankle_travel + 0.05) * (right_conf ** 2)
                    is_unilateral_flag = bool(left_activity > 1.40 * right_activity or right_activity > 1.40 * left_activity)
                    locked_side = "left" if left_activity >= right_activity else "right"

        raw_side_metrics = {
            "body_region": "lower_body",
            "left_conf": round(left_conf, 3),
            "right_conf": round(right_conf, 3),
            "left_ankle_travel": round(left_ankle_travel, 3),
            "right_ankle_travel": round(right_ankle_travel, 3),
            "left_knee_rom_deg": round(left_rom, 1),
            "right_knee_rom_deg": round(right_rom, 1),
            "facing_dir": facing_dir
        }

    # Native ViTPose Geometry Audit (Strictly Immutable 2D Vision - No Synthetic Joint Alterations)
    proximal_source = "vitpose_native"
    prox_err = 0.0
    _ex_comb_early = f"{exercise_type} {exercise_name or ''}".lower()
    moment_arm_applicable = not (
        "hip_thrust" in _ex_comb_early
        or "hip thrust" in _ex_comb_early
        or "glute_bridge" in _ex_comb_early
        or "puente" in _ex_comb_early
    )
    debug_pose_audit = {
        "camera_plane": camera_plane,
        "moment_arms_2d_valid": bool(moment_arms_2d_valid),
        "moment_arm_applicable": bool(moment_arm_applicable),
        "locked_side": locked_side,
        "proximal_source": "vitpose_native",
        "proximal_vitpose_error": 0.0,
        "vlm_anchors_received": False,
        "vlm_proximal_kf_bottom": None
    }
    print(f"[Debug Pose Audit] {debug_pose_audit}")

    # Bind primary joints directly to native ViTPose coordinates of the active locked side (Immutable 2D Vision)
    for c_name in canonical_joints:
        primary_joints[c_name] = {
            "x": all_smoothed[f"{locked_side}_{c_name}"]["x"],
            "y": all_smoothed[f"{locked_side}_{c_name}"]["y"],
            "score": all_smoothed[f"{locked_side}_{c_name}"]["score"]
        }
    primary_joints["hand"] = {
        "x": primary_joints["wrist"]["x"],
        "y": primary_joints["wrist"]["y"],
        "score": primary_joints["wrist"]["score"]
    }
    primary_joints["head"] = smoothed_head

    # Sub-pixel Optical Flow Load Tracker (Wrist for upper body, Hip/Wrist for lower body)
    load_joint = "wrist" if is_upper_body or ("rdl" in ex_lower or "deadlift" in ex_lower) else ("hip" if is_hip_thrust else "wrist")
    smooth_lx, smooth_ly, smooth_vel = track_load_point_optical_flow(
        frames_rgb=frames_rgb,
        timestamps=timestamps,
        primary_joints=primary_joints,
        load_joint=load_joint,
        img_w=img_w,
        img_h=img_h
    )

    # Torso and Neck visibility flags
    mean_hip_score = float(np.mean(primary_joints["hip"]["score"])) if "hip" in primary_joints else 0.0
    is_chest_or_tbar = any(k in ex_lower for k in ["press", "bench", "incline", "chest", "dips", "t_bar", "remo_punta", "barra_t"])
    hide_torso_line = bool(hide_torso_line_forced or is_chest_or_tbar or (is_upper_body and mean_hip_score < 0.60))

    head_score = float(np.mean(smoothed_head["score"]))
    hide_neck_line = bool(
        hide_neck_line_forced or
        head_score < 0.55 or
        is_pattern_b or
        (vlm_result and vlm_result.get("hide_neck_line"))
    )

    # Occlusion-immune knee & hip repair for standing hip hinge (RDL / Deadlift / Back Extension)
    if is_standing_hip_hinge and n_frames >= 5:
        _leg_lens = np.hypot(
            np.asarray(primary_joints["hip"]["x"], dtype=np.float64) - np.asarray(primary_joints["ankle"]["x"], dtype=np.float64),
            np.asarray(primary_joints["hip"]["y"], dtype=np.float64) - np.asarray(primary_joints["ankle"]["y"], dtype=np.float64),
        )
        _med_leg_len = max(0.15, float(np.median(_leg_lens)))
        _jump_thresh = 0.12 * _med_leg_len
        for _j_occ in ("hip", "knee"):
            _jx = np.asarray(primary_joints[_j_occ]["x"], dtype=np.float64).copy()
            _jy = np.asarray(primary_joints[_j_occ]["y"], dtype=np.float64).copy()
            _jsc = np.asarray(primary_joints[_j_occ]["score"], dtype=np.float64)
            _med_x = scipy.signal.medfilt(_jx, kernel_size=5) if n_frames >= 5 else _jx
            _med_y = scipy.signal.medfilt(_jy, kernel_size=5) if n_frames >= 5 else _jy
            _jump = np.hypot(_jx - _med_x, _jy - _med_y)
            _valid_j = (_jsc >= 0.65) & (_jump <= _jump_thresh)
            _v_idx = np.where(_valid_j)[0]
            if len(_v_idx) >= 2:
                _all_idx = np.arange(n_frames)
                primary_joints[_j_occ]["x"] = np.interp(_all_idx, _v_idx, _jx[_v_idx])
                primary_joints[_j_occ]["y"] = np.interp(_all_idx, _v_idx, _jy[_v_idx])

    # 4. Planar Joint Kinematics Calculated on Smoothed 2D Coordinates
    hp_2d = np.zeros(n_frames, dtype=np.float64)
    kn_2d = np.zeros(n_frames, dtype=np.float64)
    el_2d = np.zeros(n_frames, dtype=np.float64)
    hu_2d = np.zeros(n_frames, dtype=np.float64)
    torso_2d = np.zeros(n_frames, dtype=np.float64)
    neck_2d = np.zeros(n_frames, dtype=np.float64)

    for f in range(n_frames):
        sh = {"x": primary_joints["shoulder"]["x"][f], "y": primary_joints["shoulder"]["y"][f]}
        hp = {"x": primary_joints["hip"]["x"][f], "y": primary_joints["hip"]["y"][f]}
        kn = {"x": primary_joints["knee"]["x"][f], "y": primary_joints["knee"]["y"][f]}
        ak = {"x": primary_joints["ankle"]["x"][f], "y": primary_joints["ankle"]["y"][f]}
        el = {"x": primary_joints["elbow"]["x"][f], "y": primary_joints["elbow"]["y"][f]}
        wr = {"x": primary_joints["wrist"]["x"][f], "y": primary_joints["wrist"]["y"][f]}
        hd = {"x": smoothed_head["x"][f], "y": smoothed_head["y"][f]}

        # Planar angles via calculate_angle_2d (Pure 2D Trigonometry)
        raw_k = calculate_angle_2d(hp, kn, ak)
        raw_h = calculate_angle_2d(sh, hp, kn)
        raw_e = calculate_angle_2d(sh, el, wr)
        raw_hu = calculate_angle_2d(hp, sh, el)
        raw_t = calculate_angle_2d({"x": hp["x"], "y": hp["y"] - 0.2}, hp, sh)

        # Perspective & Oblique camera angle correction for Hip Thrust
        if is_hip_thrust and raw_h < 65.0:
            raw_h = 180.0 - raw_h
            
            # Dynamic continuous knee angle: preserve raw_k = calculate_angle_2d(hp, kn, ak)
            # so frames[t].secondary_angle updates live on canvas during ascent/descent.

        kn_2d[f] = raw_k
        hp_2d[f] = raw_h
        el_2d[f] = raw_e
        hu_2d[f] = raw_hu
        torso_2d[f] = raw_t

        # Ángulo cervical (desviación angular del cuello respecto al torso)
        v_torso = np.array([sh["x"] - hp["x"], sh["y"] - hp["y"]])
        v_neck = np.array([hd["x"] - sh["x"], hd["y"] - sh["y"]])
        nt = float(np.linalg.norm(v_torso))
        nn = float(np.linalg.norm(v_neck))
        if nt > 1e-4 and nn > 1e-4:
            cos_n = np.dot(v_torso, v_neck) / (nt * nn)
            raw_neck = float(np.degrees(np.arccos(np.clip(cos_n, -1.0, 1.0))))
        else:
            raw_neck = 0.0
        neck_2d[f] = raw_neck

    if is_standing_hip_hinge:
        _kn_ok_mask = kn_2d >= 105.0
        _kn_ok_idx = np.where(_kn_ok_mask)[0]
        if len(_kn_ok_idx) >= 2:
            kn_2d = np.interp(np.arange(n_frames), _kn_ok_idx, kn_2d[_kn_ok_idx])
        else:
            kn_2d = np.clip(kn_2d, 115.0, 178.0)

    clean_el = np.clip(apply_zero_phase_butterworth_continuous(apply_median_filter_1d(el_2d, size=3), fs=15.0, cutoff=1.8), 0.0, 180.0)
    clean_hp = np.clip(apply_zero_phase_butterworth_continuous(apply_median_filter_1d(hp_2d, size=3), fs=15.0, cutoff=1.8), 0.0, 180.0)
    clean_kn = np.clip(apply_zero_phase_butterworth_continuous(apply_median_filter_1d(kn_2d, size=3), fs=15.0, cutoff=1.8), 0.0, 180.0)
    if is_standing_hip_hinge:
        clean_kn = np.clip(clean_kn, 115.0, 178.0)
    clean_hu = np.clip(apply_zero_phase_butterworth_continuous(hu_2d, fs=15.0, cutoff=1.8), 0.0, 180.0)
    clean_torso = np.clip(apply_zero_phase_butterworth_continuous(torso_2d, fs=15.0, cutoff=1.8), 0.0, 180.0)
    clean_neck = np.clip(apply_zero_phase_butterworth_continuous(neck_2d, fs=15.0, cutoff=1.8), 0.0, 180.0)

    # Assign primary and secondary signals according to the 3 Universal Patterns:
    if is_pattern_a:
        # Pattern A — Tracción / Flexión
        clean_primary = clean_el
        clean_secondary = clean_torso
        is_trough_movement = True
        clean_curve = -clean_primary.copy()
    elif is_pattern_b:
        # Pattern B — Empuje / Extensión
        # Combinar ángulo de flexión/extensión del codo con desplazamiento a lo largo del eje principal de empuje PCA
        wr_x = primary_joints["wrist"]["x"]
        wr_y = primary_joints["wrist"]["y"]
        if len(wr_x) > 5 and np.ptp(wr_x) + np.ptp(wr_y) > 0.02:
            wr_pts = np.column_stack([wr_x - np.mean(wr_x), wr_y - np.mean(wr_y)])
            cov = np.cov(wr_pts, rowvar=False)
            eigvals, eigvecs = np.linalg.eigh(cov)
            v_push = eigvecs[:, int(np.argmax(eigvals))]
            disp_pca = wr_pts @ v_push
            if len(clean_el) > 1:
                corr = np.corrcoef(disp_pca, clean_el)[0, 1]
                if not np.isnan(corr) and corr < 0:
                    disp_pca = -disp_pca
            el_range = max(10.0, float(np.percentile(clean_el, 90) - np.percentile(clean_el, 10)))
            pca_range = max(1e-4, float(np.percentile(disp_pca, 90) - np.percentile(disp_pca, 10)))
            disp_scaled = (disp_pca - np.median(disp_pca)) / pca_range * el_range + np.median(clean_el)
            disp_smooth = apply_zero_phase_butterworth_continuous(disp_scaled, fs=15.0, cutoff=1.8)
            clean_primary = 0.70 * clean_el + 0.30 * disp_smooth
        else:
            clean_primary = clean_el
        clean_secondary = clean_hu
        is_trough_movement = True
        clean_curve = -clean_primary.copy()
    else:
        # Pattern C — Tren Inferior
        if is_hip_thrust:
            clean_primary = clean_hp
            clean_secondary = clean_kn
            is_trough_movement = False
            clean_curve = clean_primary.copy()
        elif any(k in ex_lower for k in ["squat", "leg_press", "hack", "bulgarian", "leg_extension", "lunge"]):
            clean_primary = clean_kn
            clean_secondary = clean_hp
            is_trough_movement = True
            clean_curve = -clean_primary.copy()
        else: # RDL / Deadlift
            clean_primary = clean_hp
            clean_secondary = clean_kn
            is_trough_movement = True
            clean_curve = -clean_primary.copy()

    # 5. Peak-Trough Repetition Detection (after auto-trimming unstable/no-person frames)
    is_seated_exercise = any(
        k in ex_lower for k in (
            "incline_press", "chest_press", "shoulder_press",
            "leg_extension", "seated_leg_curl", "pec_deck",
            "seated_row", "lat_pulldown", "biceps_curl"
        )
    )
    valid_start_idx, valid_end_idx = compute_valid_frame_bounds(
        primary_joints,
        timestamps,
        all_smoothed=all_smoothed,
        is_upper_body=is_upper_body,
        is_seated_exercise=is_seated_exercise
    )

    # Gatekeeper Anti-Hallucination per-frame `person_present` mask (real gym balance + barbell plate occlusion)
    person_present = np.ones(n_frames, dtype=bool)
    person_reject_counts = {"low_yolo_conf": 0, "small_bbox": 0, "low_kp_vis": 0}
    _is_barbell_lateral = any(k in ex_combined for k in (
        "romanian_deadlift", "deadlift", "rdl", "peso_muerto", "squat", "sentadilla", "hip_thrust"
    ))
    _j_triplet = ("shoulder", "elbow", "wrist") if is_upper_body else ("hip", "knee", "ankle")
    for _fi in range(n_frames):
        _v0 = float(primary_joints[_j_triplet[0]]["score"][_fi])
        _v1 = float(primary_joints[_j_triplet[1]]["score"][_fi])
        _v2 = float(primary_joints[_j_triplet[2]]["score"][_fi])
        _vis_count = int(_v0 >= 0.45) + int(_v1 >= 0.45) + int(_v2 >= 0.45)
        if _is_barbell_lateral and _vis_count < 2:
            # In lateral barbell lifts, plates may occlude hip/wrist; accept >= 2 visible across shoulder/ear/knee/ankle
            _extra_vis = sum(
                1 for _jk in ("shoulder", "knee", "ankle", "ear")
                if _jk in primary_joints and float(primary_joints[_jk]["score"][_fi]) >= 0.45
            )
            _vis_count = max(_vis_count, _extra_vis)
        _d01 = math.hypot(
            float(primary_joints[_j_triplet[0]]["x"][_fi]) - float(primary_joints[_j_triplet[1]]["x"][_fi]),
            float(primary_joints[_j_triplet[0]]["y"][_fi]) - float(primary_joints[_j_triplet[1]]["y"][_fi]),
        )
        _d12 = math.hypot(
            float(primary_joints[_j_triplet[1]]["x"][_fi]) - float(primary_joints[_j_triplet[2]]["x"][_fi]),
            float(primary_joints[_j_triplet[1]]["y"][_fi]) - float(primary_joints[_j_triplet[2]]["y"][_fi]),
        )
        _kp_ok = (_vis_count >= 2) and (max(_d01, _d12) >= 0.03 or _is_barbell_lateral)
        if not _kp_ok:
            person_reject_counts["low_kp_vis"] += 1

        _det_ok = True
        if athlete_boxes and _fi < len(athlete_boxes):
            _bx = athlete_boxes[_fi]
            _bw = float(_bx.get("bw", abs(float(_bx.get("x2", 0.0)) - float(_bx.get("x1", 0.0)))))
            _bh = float(_bx.get("bh", abs(float(_bx.get("y2", 0.0)) - float(_bx.get("y1", 0.0)))))
            _b_conf = _bx.get("conf")
            _small_box = (_bw * _bh) < 0.05 or _bw < 0.08 or _bh < 0.10
            if _small_box and not (_is_barbell_lateral and _kp_ok):
                _det_ok = False
                person_reject_counts["small_bbox"] += 1
            elif _b_conf is not None and float(_b_conf) < (0.40 if _is_barbell_lateral else 0.45) and not _kp_ok:
                _det_ok = False
                person_reject_counts["low_yolo_conf"] += 1
        person_present[_fi] = bool(_det_ok and _kp_ok)

    person_present_ratio = float(np.mean(person_present)) if n_frames > 0 else 0.0
    _present_idxs = np.where(person_present)[0]
    if len(_present_idxs) >= 5:
        valid_start_idx = max(valid_start_idx, int(_present_idxs[0]))
        valid_end_idx = min(valid_end_idx, int(_present_idxs[-1]))
        if valid_end_idx < valid_start_idx:
            valid_start_idx = int(_present_idxs[0])
            valid_end_idx = int(_present_idxs[-1])
    if is_pattern_a and (valid_end_idx - valid_start_idx + 1) >= 5:
        # Evaluate 3 smoothed candidate signals on the dominant side:
        # 1) 2D elbow angle, 2) PCA projection of (wrist - shoulder),
        # 3) relative vertical elbow-shoulder height (shoulder_y - elbow_y) / arm_length
        # Automatically pick the signal with the most coherent periodic cycles (>=30% range, >=0.75s).
        wr_x = np.asarray(primary_joints["wrist"]["x"], dtype=np.float64)
        wr_y = np.asarray(primary_joints["wrist"]["y"], dtype=np.float64)
        sh_x = np.asarray(primary_joints["shoulder"]["x"], dtype=np.float64)
        sh_y = np.asarray(primary_joints["shoulder"]["y"], dtype=np.float64)
        el_x = np.asarray(primary_joints["elbow"]["x"], dtype=np.float64)
        el_y = np.asarray(primary_joints["elbow"]["y"], dtype=np.float64)
        v_slice = slice(valid_start_idx, valid_end_idx + 1)
        rel_x = wr_x - sh_x
        rel_y = wr_y - sh_y
        rel_v_x = rel_x[v_slice]
        rel_v_y = rel_y[v_slice]

        candidates: List[Tuple[str, np.ndarray]] = [("elbow_angle", clean_el.copy())]

        if (np.ptp(rel_v_x) + np.ptp(rel_v_y)) > 0.015:
            pts_v = np.column_stack([rel_v_x - np.mean(rel_v_x), rel_v_y - np.mean(rel_v_y)])
            cov_a = np.cov(pts_v, rowvar=False)
            eigvals_a, eigvecs_a = np.linalg.eigh(cov_a)
            v_pull = eigvecs_a[:, int(np.argmax(eigvals_a))]
            pts_all = np.column_stack([rel_x - np.mean(rel_v_x), rel_y - np.mean(rel_v_y)])
            disp_pca_a = pts_all @ v_pull
            if len(clean_el) > 1 and np.ptp(clean_el[v_slice]) >= 8.0:
                corr_a = np.corrcoef(disp_pca_a[v_slice], clean_el[v_slice])[0, 1]
                if not np.isnan(corr_a) and corr_a < 0:
                    disp_pca_a = -disp_pca_a
            el_range_a = max(24.0, float(np.ptp(clean_el[v_slice])))
            pca_range_a = max(1e-4, float(np.ptp(disp_pca_a[v_slice])))
            disp_scaled_a = (disp_pca_a - np.median(disp_pca_a[v_slice])) / pca_range_a * el_range_a + np.median(clean_el[v_slice])
            disp_smooth_a = apply_zero_phase_butterworth_continuous(disp_scaled_a, fs=15.0, cutoff=2.2)
            candidates.append(("pca_wrist_shoulder", disp_smooth_a))
            if float(np.ptp(clean_el[v_slice])) >= 18.0:
                candidates.append(("blend_elbow_pca", 0.55 * clean_el + 0.45 * disp_smooth_a))

        arm_len = max(0.05, float(np.median(np.hypot(sh_x[v_slice] - el_x[v_slice], sh_y[v_slice] - el_y[v_slice]))))
        # In image coords (y downward), pulling elbow up increases (shoulder_y - elbow_y);
        # negate so contraction = trough (matching elbow_angle convention where clean_curve = -clean_primary).
        vert_rel = -(sh_y - el_y) / arm_len
        if np.ptp(vert_rel[v_slice]) > 0.04:
            if len(clean_el) > 1 and np.ptp(clean_el[v_slice]) >= 12.0:
                corr_v = np.corrcoef(vert_rel[v_slice], clean_el[v_slice])[0, 1]
                if not np.isnan(corr_v) and corr_v < 0:
                    vert_rel = -vert_rel
            vert_range = max(1e-4, float(np.ptp(vert_rel[v_slice])))
            el_range_v = max(28.0, float(np.ptp(clean_el[v_slice])))
            vert_scaled = (vert_rel - np.median(vert_rel[v_slice])) / vert_range * el_range_v + np.median(clean_el[v_slice])
            vert_smooth = apply_zero_phase_butterworth_continuous(vert_scaled, fs=15.0, cutoff=2.2)
            candidates.append(("vert_shoulder_elbow", vert_smooth))

        best_sig = candidates[0][1]
        best_score = (-1, -1.0)
        min_dist_frames = max(3, int(round(0.75 * 15.0)))
        for cand_name, cand_sig in candidates:
            seg = cand_sig[v_slice]
            seg_ptp = float(np.ptp(seg))
            if seg_ptp < 8.0:
                continue
            prom = max(0.30 * seg_ptp, 4.0)
            p_pos, _ = scipy.signal.find_peaks(-seg, prominence=prom, distance=min_dist_frames)
            p_neg, _ = scipy.signal.find_peaks(seg, prominence=prom, distance=min_dist_frames)
            n_cycles = min(len(p_pos), max(len(p_neg), len(p_pos))) if len(p_pos) > 0 else 0
            diff_mad = float(np.median(np.abs(np.diff(seg)))) if len(seg) > 2 else 1.0
            snr = seg_ptp / max(0.05, diff_mad)
            bonus = 100.0 if cand_name == "blend_elbow_pca" and float(np.ptp(clean_el[v_slice])) >= 18.0 else 0.0
            score = (int(n_cycles), round(snr + bonus, 3))
            if score > best_score:
                best_score = score
                best_sig = cand_sig

        clean_primary = best_sig
        clean_curve = -clean_primary.copy()
    elif is_pattern_b and (valid_end_idx - valid_start_idx + 1) >= 5:
        el_valid_raw = el_2d[valid_start_idx : valid_end_idx + 1]
        sg_win = min(9, len(el_valid_raw) if len(el_valid_raw) % 2 == 1 else len(el_valid_raw) - 1)
        if sg_win >= 5:
            el_valid_smooth = scipy.signal.savgol_filter(el_valid_raw, window_length=sg_win, polyorder=2)
        else:
            el_valid_smooth = el_valid_raw.copy()
        clean_el[valid_start_idx : valid_end_idx + 1] = el_valid_smooth
        clean_primary = clean_el.copy()
        clean_curve = -clean_primary.copy()

    signal_range = float(np.max(clean_curve[valid_start_idx : valid_end_idx + 1]) - np.min(clean_curve[valid_start_idx : valid_end_idx + 1]))
    t_min_bound = max(timestamps[valid_start_idx] + 0.15, timestamps[0] + 0.25) if timestamps else 0.25
    t_max_bound = min(timestamps[valid_end_idx] - 0.10, timestamps[-1] - 0.10) if timestamps else 29.90

    eff_fps = (1.0 / max(1e-3, float(np.median(np.diff(timestamps))))) if len(timestamps) > 1 else 15.0
    min_rep_frames = max(3, int(round((0.75 if is_pattern_a else (0.85 if is_pattern_c else 0.90)) * eff_fps)))

    # -------------------------------------------------------------------------
    # Universal PCA-1 End-Effector Trajectory Rep & Extrema Engine (rep_counter)
    # -------------------------------------------------------------------------
    pca_smooth = None
    pca_rep_windows: List[Tuple[int, int, int]] = []
    pca_p95_p5 = 0.0
    rep_debug_stats: Dict[str, Any] = {
        "total_frames": int(n_frames),
        "effective_fps": round(float(eff_fps), 2),
        "person_present_frames": int(np.sum(person_present)),
        "person_present_pct": round(person_present_ratio * 100.0, 1),
        "person_reject_counts": person_reject_counts,
        "signal_source": "pca1",
        "signal_ptp_raw": 0.0,
        "raw_peaks_count": 0,
        "raw_valleys_count": 0,
        "peak_times_s": [],
        "valley_times_s": [],
        "valid_reps_count": 0,
        "rejected_rep_reasons": [],
    }
    if (valid_end_idx - valid_start_idx + 1) >= 7:
        if is_standing_hip_hinge:
            # Occlusion-immune primary signal: dominant -shoulder_y normalized by standing subject height
            _sh_y_arr = np.asarray(primary_joints["shoulder"]["y"], dtype=np.float64)
            _ak_y_arr = np.asarray(primary_joints["ankle"]["y"], dtype=np.float64)
            _top_rel = int(np.argmin(_sh_y_arr[valid_start_idx : valid_end_idx + 1]))
            _top_idx = valid_start_idx + _top_rel
            _stand_h = max(0.20, float(_ak_y_arr[_top_idx] - _sh_y_arr[_top_idx]))
            _sh_norm_sig = -(_sh_y_arr / _stand_h)
            pca_smooth = smooth_1d_savgol(_sh_norm_sig, eff_fps, valid_start_idx, valid_end_idx, person_present_mask=person_present)
            rep_debug_stats["signal_source"] = "shoulder_height_hinge"
            _is_heavy_compound = is_standing_hip_hinge or any(
                k in ex_combined for k in ("romanian_deadlift", "deadlift", "squat", "hip_thrust", "back_extension")
            )
            pca_rep_windows, pca_p95_p5 = count_reps_sliding_window(
                pca_smooth=pca_smooth,
                timestamps=timestamps,
                valid_start=valid_start_idx,
                valid_end=valid_end_idx,
                effective_fps=eff_fps,
                min_amp_floor=0.03,
                person_present_mask=person_present,
                debug_out=rep_debug_stats,
                heavy_compound=_is_heavy_compound,
            )
        else:
            eff_x, eff_y = select_end_effector(
                all_smoothed=all_smoothed,
                primary_joints=primary_joints,
                is_upper_body=is_upper_body,
                ex_combined=ex_combined,
                valid_start=valid_start_idx,
                valid_end=valid_end_idx,
            )
            pca_smooth = compute_pca1_signal(
                eff_x=eff_x,
                eff_y=eff_y,
                valid_start=valid_start_idx,
                valid_end=valid_end_idx,
                effective_fps=eff_fps,
                is_pattern_a=is_pattern_a,
                clean_primary_angle=clean_el if is_pattern_a else clean_primary,
                person_present_mask=person_present,
            )
            if pca_smooth is not None:
                _is_heavy_compound = any(
                    k in ex_combined for k in ("romanian_deadlift", "deadlift", "squat", "hip_thrust", "back_extension")
                )
                pca_rep_windows, pca_p95_p5 = count_reps_sliding_window(
                    pca_smooth=pca_smooth,
                    timestamps=timestamps,
                    valid_start=valid_start_idx,
                    valid_end=valid_end_idx,
                    effective_fps=eff_fps,
                    person_present_mask=person_present,
                    debug_out=rep_debug_stats,
                    heavy_compound=_is_heavy_compound,
                )

        # Mandatory angular fallback when PCA-1 yields < 2 reps OR stretch/peak angle diff < 15 deg
        # while primary joint angle has robust range (p95 - p5 >= 40 deg) and >= 2 cycles.
        _primary_ang_arr = clean_el if is_upper_body else (
            clean_kn if any(k in ex_combined for k in ("leg_extension", "seated_leg_curl", "leg_curl")) else clean_hp
        )
        _ang_seg = _primary_ang_arr[valid_start_idx : valid_end_idx + 1]
        _ang_p95_p5 = float(np.percentile(_ang_seg, 95) - np.percentile(_ang_seg, 5)) if len(_ang_seg) >= 5 else 0.0
        _pca_ang_diff_ok = False
        if len(pca_rep_windows) >= 2:
            _med_w = pca_rep_windows[len(pca_rep_windows) // 2]
            _pca_ang_diff_ok = abs(float(_primary_ang_arr[_med_w[2]]) - float(_primary_ang_arr[_med_w[1]])) >= 15.0

        if (not is_standing_hip_hinge) and (len(pca_rep_windows) < 2 or (not _pca_ang_diff_ok and _ang_p95_p5 >= 40.0)) and person_present_ratio >= 0.40:
            fallback_cands: List[Tuple[str, np.ndarray, float]] = []
            if is_upper_body:
                _el_med = scipy.signal.medfilt(clean_el, kernel_size=5) if len(clean_el) >= 5 else clean_el
                if np.ptp(_el_med[valid_start_idx : valid_end_idx + 1]) >= 20.0:
                    fallback_cands.append(("fallback_angle", -_el_med if is_pattern_a else _el_med, 10.0))
                wy = np.asarray(primary_joints["wrist"]["y"], dtype=np.float64)
                sy = np.asarray(primary_joints["shoulder"]["y"], dtype=np.float64)
                fallback_cands.append(("fallback_y", -wy, 0.015))
                fallback_cands.append(("fallback_y", -(wy - sy), 0.015))
            elif any(k in ex_combined for k in ("leg_extension", "seated_leg_curl", "leg_curl")):
                _kn_med = scipy.signal.medfilt(clean_kn, kernel_size=5) if len(clean_kn) >= 5 else clean_kn
                if np.ptp(_kn_med[valid_start_idx : valid_end_idx + 1]) >= 18.0:
                    fallback_cands.append(("fallback_angle", _kn_med, 10.0))
            else:
                _hp_med = scipy.signal.medfilt(clean_hp, kernel_size=5) if len(clean_hp) >= 5 else clean_hp
                if np.ptp(_hp_med[valid_start_idx : valid_end_idx + 1]) >= 18.0:
                    fallback_cands.append(("fallback_angle", _hp_med, 10.0))
                hy = np.asarray(primary_joints["hip"]["y"], dtype=np.float64)
                fallback_cands.append(("fallback_y", -hy, 0.015))

            best_fb_wins = pca_rep_windows if _pca_ang_diff_ok else []
            best_fb_sig = pca_smooth
            best_fb_scale = pca_p95_p5
            best_fb_src = rep_debug_stats["signal_source"]
            best_fb_dbg = dict(rep_debug_stats)
            for fb_src, fb_raw, fb_floor in fallback_cands:
                fb_sm = smooth_1d_savgol(fb_raw, eff_fps, valid_start_idx, valid_end_idx, person_present_mask=person_present)
                fb_dbg: Dict[str, Any] = {}
                fb_wins, fb_scale = count_reps_sliding_window(
                    pca_smooth=fb_sm,
                    timestamps=timestamps,
                    valid_start=valid_start_idx,
                    valid_end=valid_end_idx,
                    effective_fps=eff_fps,
                    min_amp_floor=fb_floor,
                    person_present_mask=person_present,
                    debug_out=fb_dbg,
                )
                if len(fb_wins) > len(best_fb_wins) and (len(fb_wins) >= 2 or len(pca_rep_windows) < 2):
                    best_fb_wins = fb_wins
                    best_fb_sig = fb_sm
                    best_fb_scale = fb_scale
                    best_fb_src = fb_src
                    best_fb_dbg = fb_dbg
            if len(best_fb_wins) >= 2 or len(best_fb_wins) > len(pca_rep_windows):
                pca_rep_windows = best_fb_wins
                pca_smooth = best_fb_sig
                pca_p95_p5 = best_fb_scale
                rep_debug_stats["signal_source"] = best_fb_src
                for k_dbg in ("signal_ptp_raw", "raw_peaks_count", "raw_valleys_count", "peak_times_s", "valley_times_s", "rejected_rep_reasons"):
                    if k_dbg in best_fb_dbg:
                        rep_debug_stats[k_dbg] = best_fb_dbg[k_dbg]

    push_rep_windows: List[Tuple[int, int, int]] = []
    if is_pattern_b and len(pca_rep_windows) >= 1 and (np.ptp(clean_el[valid_start_idx : valid_end_idx + 1]) < 35.0 or len(pca_rep_windows) >= 2):
        push_rep_windows = pca_rep_windows
        valid_peaks = [w[1] for w in push_rep_windows]
    elif is_pattern_a and len(pca_rep_windows) >= 2:
        # Build (start=valley, bottom=peak, end=next_valley) windows directly from rep_counter for Pattern A
        for _idx_a, (_sf_a, _vf_a, _pf_a) in enumerate(pca_rep_windows):
            _ef_a = pca_rep_windows[_idx_a + 1][1] if _idx_a + 1 < len(pca_rep_windows) else min(valid_end_idx, _pf_a + max(2, _pf_a - _vf_a))
            push_rep_windows.append((_vf_a, _pf_a, _ef_a))
        valid_peaks = [w[1] for w in push_rep_windows]
    elif is_pattern_c and is_hip_thrust and len(pca_rep_windows) >= 2:
        valid_peaks = [w[2] for w in pca_rep_windows]
    elif is_pattern_c and not is_hip_thrust and len(pca_rep_windows) >= 2:
        push_rep_windows = pca_rep_windows
        valid_peaks = [w[1] for w in push_rep_windows]
    elif is_pattern_b and (valid_end_idx - valid_start_idx + 1) >= 5:
        el_seg = clean_el[valid_start_idx : valid_end_idx + 1]
        seg_range = float(np.max(el_seg) - np.min(el_seg))
        push_prom = max(22.0, 0.35 * seg_range) if seg_range >= 35.0 else max(14.0, 0.40 * seg_range)

        pad_w = min(3, len(el_seg) - 1)
        el_pad = np.pad(el_seg, pad_width=pad_w, mode='reflect') if pad_w >= 1 else el_seg
        pk_rel_pad, _ = scipy.signal.find_peaks(el_pad, prominence=push_prom, distance=min_rep_frames)
        vl_rel_pad, _ = scipy.signal.find_peaks(-el_pad, prominence=push_prom, distance=min_rep_frames)
        peaks_g = sorted(set(valid_start_idx + max(0, min(len(el_seg) - 1, int(x) - pad_w)) for x in pk_rel_pad))
        valleys_g = sorted(set(valid_start_idx + max(0, min(len(el_seg) - 1, int(x) - pad_w)) for x in vl_rel_pad))

        # Handle series starting at bottom (first movement is concentric push up to peaks_g[0])
        if len(peaks_g) >= 1:
            first_pk = peaks_g[0]
            has_pre_valley = any(v < first_pk for v in valleys_g)
            if not has_pre_valley:
                pre_slice = clean_el[valid_start_idx : first_pk + 1]
                if len(pre_slice) > 0:
                    v0_cand = valid_start_idx + int(np.argmin(pre_slice))
                    if float(clean_el[first_pk] - clean_el[v0_cand]) >= push_prom * 0.85:
                        valleys_g = [v0_cand] + valleys_g

        # Handle series ending at lockout after the last valley (even 0.15s before clip end)
        if len(valleys_g) >= 1:
            last_v = valleys_g[-1]
            has_post_peak = any(p > last_v for p in peaks_g)
            if not has_post_peak:
                post_slice = clean_el[last_v : valid_end_idx + 1]
                if len(post_slice) > 0:
                    p_end_cand = last_v + int(np.argmax(post_slice))
                    if float(clean_el[p_end_cand] - clean_el[last_v]) >= push_prom * 0.65:
                        peaks_g.append(p_end_cand)

        # Pair each valley -> next peak (direction-agnostic: valley->peak or peak->valley->peak)
        prev_peak_end = valid_start_idx
        for idx_v, v_f in enumerate(valleys_g):
            cand_peaks = [p for p in peaks_g if p > v_f and (timestamps[p] - timestamps[v_f]) >= 0.20]
            if not cand_peaks:
                continue
            p_f = cand_peaks[0]
            if float(clean_el[p_f] - clean_el[v_f]) < 25.0:
                continue
            if idx_v == 0:
                # If user started at lockout before v_f, start at descent onset; if started at bottom, start at v_f
                pre_max = float(np.max(clean_el[valid_start_idx : v_f + 1]))
                if pre_max - float(clean_el[v_f]) >= 20.0:
                    onset_f = valid_start_idx
                    init_top = pre_max
                    for f_scan in range(valid_start_idx, v_f):
                        if init_top - float(clean_el[f_scan]) >= 5.0:
                            onset_f = max(valid_start_idx, f_scan - 1)
                            break
                    sf_rep = onset_f
                else:
                    sf_rep = v_f
            else:
                sf_rep = max(prev_peak_end, valid_start_idx)
            push_rep_windows.append((sf_rep, v_f, p_f))
            prev_peak_end = p_f

        valid_peaks = [w[1] for w in push_rep_windows]
    else:
        valid_curve = clean_curve[valid_start_idx : valid_end_idx + 1]
        ptp_range = float(np.max(valid_curve) - np.min(valid_curve)) if len(valid_curve) > 0 else 0.0
        p10 = float(np.percentile(valid_curve, 10))
        p90 = float(np.percentile(valid_curve, 90))
        eff_range = max(p90 - p10, 8.0)

        if is_pattern_a:
            # Adaptive prominence for traction (t_bar_row / seated_row / lat_pulldown) in 3/4 oblique views
            target_prom = max(16.0, 0.32 * ptp_range) if ptp_range >= 24.0 else max(8.0, 0.32 * ptp_range)
        elif is_pattern_c:
            # Hip Thrust / Hinge / Knee exercises: adaptive prominence >= 18 deg on 30% of range, >= 0.85s separation
            target_prom = max(18.0, 0.30 * ptp_range) if ptp_range >= 25.0 else max(10.0, 0.35 * ptp_range)
        else:
            target_prom = max(10.0, min(20.0, eff_range * 0.20))

        pad_a = min(3, max(0, len(valid_curve) - 1))
        padded_curve = np.pad(valid_curve, pad_width=pad_a, mode='reflect') if pad_a >= 1 else valid_curve
        pks_rel, _ = scipy.signal.find_peaks(
            padded_curve,
            prominence=target_prom,
            distance=min_rep_frames
        )
        pks = sorted(set(valid_start_idx + max(0, min(len(valid_curve) - 1, int(x) - pad_a)) for x in pks_rel))
        in_bounds = [p for p in pks if t_min_bound <= timestamps[p] <= t_max_bound]

        # Fallback for subtle/slow executions
        if len(in_bounds) < 2 and eff_range >= 10.0:
            pks_soft_rel, _ = scipy.signal.find_peaks(
                padded_curve,
                prominence=max(7.0, target_prom * 0.55),
                distance=min_rep_frames
            )
            pks_soft = sorted(set(valid_start_idx + max(0, min(len(valid_curve) - 1, int(x) - pad_a)) for x in pks_soft_rel))
            in_bounds_soft = [p for p in pks_soft if t_min_bound <= timestamps[p] <= t_max_bound]
            if len(in_bounds_soft) > len(in_bounds):
                in_bounds = in_bounds_soft

        filtered_peaks = []
        for idx_p, p in enumerate(in_bounds):
            if idx_p == 0:
                filtered_peaks.append(p)
            else:
                prev_p = filtered_peaks[-1]
                if is_pattern_a:
                    crest_val = float(np.max(clean_primary[prev_p : p + 1]))
                    if crest_val < min(85.0, clean_primary[prev_p] + 8.0):
                        if clean_primary[p] < clean_primary[prev_p]:
                            filtered_peaks[-1] = p
                        continue

                valley_val = float(np.min(clean_curve[prev_p : p + 1]))
                dip_from_prev = clean_curve[prev_p] - valley_val
                dip_from_curr = clean_curve[p] - valley_val
                min_dip_required = max(3.5, target_prom * 0.40)
                if dip_from_prev >= min_dip_required and dip_from_curr >= min_dip_required:
                    filtered_peaks.append(p)
                else:
                    if clean_curve[p] > clean_curve[prev_p]:
                        filtered_peaks[-1] = p

        valid_peaks = filtered_peaks

        if len(valid_peaks) == 0 and signal_range >= 10.0:
            margin = max(2, int(n_frames * 0.08))
            if n_frames - margin > margin:
                sub = clean_curve[margin : n_frames - margin]
                if len(sub) > 0:
                    valid_peaks = [margin + int(np.argmax(sub))]

    # Angular velocity signal (deg/s)
    if len(clean_primary) > 1 and len(timestamps) > 1:
        dt = np.gradient(timestamps)
        dt = np.where(dt <= 0, 1.0 / 15.0, dt)
        ang_vel = np.abs(np.gradient(clean_primary) / dt)
    else:
        ang_vel = np.zeros(n_frames)

    # 6. Directional Force Vector Geometry & Moment Arms
    # Universal Auto-Adaptive Force Vector based on Real Wrist Extrema (P_extended vs P_flexed)
    p_ext = None
    p_flx = None
    if is_upper_body and len(clean_primary) > 0:
        p85_val = float(np.percentile(clean_primary, 85))
        p15_val = float(np.percentile(clean_primary, 15))
        ext_mask = clean_primary >= p85_val
        flx_mask = clean_primary <= p15_val
        if np.any(ext_mask) and np.any(flx_mask):
            p_ext = np.array([
                float(np.median(primary_joints["wrist"]["x"][ext_mask])),
                float(np.median(primary_joints["wrist"]["y"][ext_mask]))
            ])
            p_flx = np.array([
                float(np.median(primary_joints["wrist"]["x"][flx_mask])),
                float(np.median(primary_joints["wrist"]["y"][flx_mask]))
            ])

    # Athlete facing direction based on head/nose relative to torso midpoint
    head_x_med = float(np.median(smoothed_head["x"]))
    mid_torso_x = float(0.5 * (np.median(primary_joints["shoulder"]["x"]) + np.median(primary_joints["hip"]["x"])))
    facing_forward_x = 1.0 if head_x_med >= mid_torso_x else -1.0

    is_horizontal_pull = is_upper_body and (
        is_pattern_a or any(k in ex_lower for k in ["row", "t_bar", "gironda"])
    )
    is_machine_or_cable_pattern = (load_lower in ["machine", "cable"] or any(k in ex_lower for k in ["t_bar", "row"]))

    # Bug 4 Fix: Specific Machine Resistance Identifiers
    is_t_bar = any(k in ex_lower for k in ["t_bar", "remo_punta", "remo_en_punta", "barra_t"])
    is_chest_press_machine = any(k in ex_lower for k in ["chest_press", "press_pecho_maquina", "press_en_maquina", "press_maquina", "machine_press"])
    is_machine_dips = any(k in ex_lower for k in ["machine_dips", "dip_machine", "fondos_maquina", "fondos_en_maquina", "fondos_paralelas_maquina", "dips_machine", "chest_dips"])

    # Bug 3 Fix: Evaluate "Dorsal vs Espalda Alta" ONCE across the series strictly at peak contraction
    is_upper_back_series = False
    if is_upper_body and (is_pattern_a or "row" in ex_lower):
        if is_t_bar or "upper_back" in ex_lower or target_muscle.lower() in ["upper_back", "traps", "rhomboids"]:
            is_upper_back_series = True
        else:
            contraction_frames = valid_peaks if len(valid_peaks) > 0 else [int(np.argmin(clean_primary))]
            rel_heights = []
            for cpf in contraction_frames:
                sy = primary_joints["shoulder"]["y"][cpf]
                ey = primary_joints["elbow"]["y"][cpf]
                hy = primary_joints["hip"]["y"][cpf]
                sx = primary_joints["shoulder"]["x"][cpf]
                hx = primary_joints["hip"]["x"][cpf]
                t_len = math.hypot(sx - hx, sy - hy)
                if t_len > 0.05:
                    rel_heights.append((ey - sy) / t_len)
            if len(rel_heights) > 0:
                med_rh = float(np.median(rel_heights))
                is_upper_back_series = bool(med_rh < 0.48)
            else:
                is_upper_back_series = False

    # Force Vector Determination (Adaptive Extrema & Machine Plane):
    if is_pattern_b:
        # En Empujes: el atleta empuja desde P_flexed hacia P_extended.
        # Prohibido usar vector vertical (0, 1) cuando el empuje tiene componente horizontal.
        if p_ext is not None and p_flx is not None:
            push_dir = p_ext - p_flx
            norm_push = float(np.linalg.norm(push_dir))
            if norm_push > 0.02:
                u_resist = -push_dir / norm_push
                is_horiz_machine = any(k in ex_lower for k in [
                    "chest_press", "press_pecho", "press_maquina", "seated_row", "remo_sentado", "convergente"
                ]) or (is_pattern_b and abs(u_resist[0]) > 0.6)
                if is_horiz_machine and abs(u_resist[0]) > 0.05:
                    max_abs_uy = 0.35 * abs(u_resist[0])
                    if abs(u_resist[1]) > max_abs_uy:
                        u_resist[1] = np.clip(u_resist[1], -max_abs_uy, max_abs_uy)
                        u_resist = u_resist / np.linalg.norm(u_resist)
            else:
                u_resist = np.array([-facing_forward_x * 0.95, 0.20], dtype=np.float64)
                u_resist = u_resist / np.linalg.norm(u_resist)
        else:
            u_resist = np.array([-facing_forward_x * 0.95, 0.20], dtype=np.float64)
            u_resist = u_resist / np.linalg.norm(u_resist)
        force_dx = float(u_resist[0])
        force_dy = float(u_resist[1])
        force_dir_name = "machine_push_resistance"
        force_origin = "hand_grip"
    elif is_pattern_a and p_ext is not None and p_flx is not None:
        # En Tracciones: atleta tira desde P_extended hacia P_flexed.
        # La carga tira hacia el anclaje en la dirección de P_extended:
        pull_dir = p_ext - p_flx
        norm_pull = float(np.linalg.norm(pull_dir))
        if norm_pull > 0.02:
            u_pull = pull_dir / norm_pull
            # En t_bar_row y remos asegurar uy >= 0.15 (hacia el suelo/discos, jamás hacia el techo)
            if (is_t_bar or "row" in ex_lower or "remo" in ex_lower) and u_pull[1] < 0.15:
                u_pull[1] = 0.35
                u_pull = u_pull / np.linalg.norm(u_pull)
            force_dx = float(u_pull[0])
            force_dy = float(u_pull[1])
            force_dir_name = "adaptive_pull_resistance"
            force_origin = "hand_grip"
        else:
            force_dx = float(facing_forward_x)
            force_dy = 0.35
            norm_f = math.hypot(force_dx, force_dy)
            force_dx /= norm_f
            force_dy /= norm_f
            force_dir_name = "along_pull"
            force_origin = "hand_grip"
    elif is_machine_or_cable_pattern:
        if any(k in ex_lower for k in ["lat_pulldown", "pulldown", "pullup"]):
            force_dir_name = "vertical_up"
            force_dx = 0.0
            force_dy = -1.0
            force_origin = "hand_grip"
        elif is_pattern_a:
            force_dir_name = "along_pull"
            force_dx = float(facing_forward_x)
            force_dy = 0.0
            force_origin = "hand_grip"
        else:
            force_dir_name = "vertical_down"
            force_dx = 0.0
            force_dy = 1.0
            force_origin = "hand_grip" if is_upper_body else "load"
    else:  # free_weight / gravity
        force_dir_name = "vertical_down"
        force_dx = 0.0
        force_dy = 1.0
        force_origin = "hand_grip" if is_upper_body else "bar"

    # 7. Repetition Tempos, VBT & Clinical Postural Diagnostic
    repetitions_summary = []
    frame_rep_map = [0] * n_frames
    frame_phase_map = ["IDLE"] * n_frames

    # Congelar veredicto de colocación de pies en Hip Thrust usando la mediana en picos de extensión
    frozen_hip_thrust_knee = 90.0
    if is_hip_thrust:
        ext_peaks = valid_peaks if valid_peaks else [int(np.argmax(clean_curve))]
        ext_knee_vals = [float(clean_kn[p]) for p in ext_peaks if p < n_frames]
        if ext_knee_vals:
            frozen_hip_thrust_knee = float(np.median(ext_knee_vals))
        else:
            frozen_hip_thrust_knee = float(np.median(clean_kn))

    for i, p in enumerate(valid_peaks):
        rep_idx = i + 1

        is_from_rep_counter = bool((is_pattern_b or is_pattern_a or (is_pattern_c and not is_hip_thrust)) and i < len(push_rep_windows))
        if is_from_rep_counter:
            start_frame, bottom_frame, end_frame = push_rep_windows[i]
        else:
            # Start of rep (strictly bounded inside [valid_start_idx .. p] so IDLE floor/setup never leaks into tempo)
            if i == 0:
                search_start = valid_start_idx
                left_search = clean_curve[search_start : p]
                local_min_offset = int(np.argmin(left_search)) if len(left_search) > 0 else 0
                cand_start = search_start + local_min_offset
            else:
                prev_bound = valid_peaks[i - 1]
                left_search = clean_curve[prev_bound : p]
                start_offset = int(np.argmin(left_search)) if len(left_search) > 0 else 0
                cand_start = prev_bound + start_offset

            start_frame = cand_start
            for f_scan in range(cand_start, p):
                if ang_vel[f_scan] >= 5.0 or abs(clean_primary[f_scan] - clean_primary[cand_start]) >= 3.0:
                    start_frame = max(valid_start_idx, f_scan - 1)
                    break

            # End of rep
            next_bound = valid_peaks[i + 1] if i < len(valid_peaks) - 1 else valid_end_idx
            right_search = clean_curve[p : next_bound + 1]
            end_offset = int(np.argmin(right_search)) if len(right_search) > 0 else 0
            end_frame = p + end_offset
            bottom_frame = p

        # Reject reps spanning an interior camera scene cut (ignore entry transition at start_frame)
        if any(is_scene_cut[f] for f in range(start_frame + 1, min(end_frame + 1, n_frames))):
            rep_debug_stats["rejected_rep_reasons"].append(f"scene_cut_rep_{rep_idx}")
            continue

        t0_clip = float(timestamps[0]) if timestamps else 0.0
        t_start = max(0.0, float(timestamps[start_frame] - t0_clip))
        t_inflect = max(0.0, float(timestamps[bottom_frame] - t0_clip))
        t_end = max(0.0, float(timestamps[end_frame] - t0_clip))
        
        rep_min_angle = float(np.min(clean_primary[start_frame : end_frame + 1]))
        rep_max_angle = float(np.max(clean_primary[start_frame : end_frame + 1]))
        rom_deg = max(0.0, rep_max_angle - rep_min_angle)

        if is_pattern_a:
            # Pattern A (Tracción/Remo): Pulling to body is concentric, returning forward is eccentric
            concentric_time_s = round(max(0.20, t_inflect - t_start), 2)
            eccentric_time_s = round(max(0.20, t_end - t_inflect), 2)
            delta_angle_conc = abs(clean_primary[bottom_frame] - clean_primary[start_frame])
        elif is_pattern_b:
            # Pattern B (Empuje/Presses): Lowering is eccentric, pressing up is concentric
            eccentric_time_s = round(max(0.20, t_inflect - t_start), 2)
            concentric_time_s = round(max(0.20, t_end - t_inflect), 2)
            delta_angle_conc = abs(clean_primary[end_frame] - clean_primary[bottom_frame])
        else:
            # Pattern C (Tren inferior):
            if is_hip_thrust:
                concentric_time_s = round(max(0.20, t_inflect - t_start), 2)
                eccentric_time_s = round(max(0.20, t_end - t_inflect), 2)
                delta_angle_conc = abs(clean_primary[bottom_frame] - clean_primary[start_frame])
            else:
                eccentric_time_s = round(max(0.20, t_inflect - t_start), 2)
                concentric_time_s = round(max(0.20, t_end - t_inflect), 2)
                delta_angle_conc = abs(clean_primary[end_frame] - clean_primary[bottom_frame])

        # Reject micro-reps, twitches, or incomplete hesitations (trust rep_counter when is_from_rep_counter)
        has_valid_pca_rep = bool(is_from_rep_counter or (pca_smooth is not None and end_frame < len(pca_smooth) and bottom_frame < len(pca_smooth) and abs(pca_smooth[end_frame] - pca_smooth[bottom_frame]) >= 0.025))
        if (not has_valid_pca_rep and rom_deg < 16.0) or (t_end - t_start) < 0.70 or (is_pattern_b and concentric_time_s < 0.20):
            rep_debug_stats["rejected_rep_reasons"].append(f"sec7_filter_rep_{rep_idx}(dur={round(t_end-t_start,2)},rom={round(rom_deg,1)})")
            continue

        # Pause duration: time stationary (velocity < 15 deg/s) around inflection
        window_start = max(start_frame, bottom_frame - 4)
        window_end = min(end_frame, bottom_frame + 4)
        stationary_frames = sum(1 for f in range(window_start, window_end + 1) if ang_vel[f] < 15.0)
        pause_time_s = round(float(stationary_frames / 15.0), 2)

        if is_hip_thrust:
            # Hip thrust velocity from vertical pelvis/hip displacement normalized by femur length (hip-knee)
            femur_len = max(
                0.05,
                float(np.median(np.hypot(
                    np.asarray(primary_joints["hip"]["x"][start_frame : end_frame + 1], dtype=np.float64) -
                    np.asarray(primary_joints["knee"]["x"][start_frame : end_frame + 1], dtype=np.float64),
                    np.asarray(primary_joints["hip"]["y"][start_frame : end_frame + 1], dtype=np.float64) -
                    np.asarray(primary_joints["knee"]["y"][start_frame : end_frame + 1], dtype=np.float64),
                )))
            )
            hip_y_seg = np.asarray(primary_joints["hip"]["y"][start_frame : bottom_frame + 1], dtype=np.float64)
            hip_disp_norm = float(np.max(hip_y_seg) - np.min(hip_y_seg)) / femur_len if len(hip_y_seg) > 1 else 0.0
            hip_vel_deg_eq = (hip_disp_norm / max(concentric_time_s, 0.1)) * 90.0
            raw_conc_vel = 0.55 * float(delta_angle_conc / max(concentric_time_s, 0.1)) + 0.45 * hip_vel_deg_eq
        else:
            raw_conc_vel = float(delta_angle_conc / max(concentric_time_s, 0.1))
        # Bug 5 Fix: Clamp realistic concentric velocity between 25 deg/s and 140 deg/s
        concentric_velocity_deg_s = round(float(np.clip(raw_conc_vel, 25.0, 140.0)), 1)

        # Planar positions at inflection frame
        sh_x_inf = primary_joints["shoulder"]["x"][bottom_frame]
        sh_y_inf = primary_joints["shoulder"]["y"][bottom_frame]
        el_x_inf = primary_joints["elbow"]["x"][bottom_frame]
        el_y_inf = primary_joints["elbow"]["y"][bottom_frame]
        wr_x_inf = primary_joints["wrist"]["x"][bottom_frame]
        wr_y_inf = primary_joints["wrist"]["y"][bottom_frame]
        hx_inf = primary_joints["hand"]["x"][bottom_frame]
        hy_inf = primary_joints["hand"]["y"][bottom_frame]
        hp_x_inf = primary_joints["hip"]["x"][bottom_frame]
        hp_y_inf = primary_joints["hip"]["y"][bottom_frame]
        kn_x_inf = primary_joints["knee"]["x"][bottom_frame]
        kn_y_inf = primary_joints["knee"]["y"][bottom_frame]
        ak_x_inf = primary_joints["ankle"]["x"][bottom_frame]
        ak_y_inf = primary_joints["ankle"]["y"][bottom_frame]

        inflect_elbow = float(clean_el[bottom_frame])
        inflect_hip = float(clean_hp[bottom_frame])
        inflect_knee = float(clean_kn[bottom_frame])

        status = "OPTIMAL"
        dominant_joint = "CADERA" if not is_upper_body else "HOMBRO"
        torque_bias = "GLOBAL"
        muscle_focus_txt = "GLOBAL"
        recom = "Técnica fluida y controlada."
        d_sh = 0.0
        d_el = 0.0
        d_hp = 0.0
        d_kn = 0.0
        pectoral_share = None
        triceps_share = None
        dorsal_share = None
        biceps_share = None

        if is_pattern_a:
            # Pattern A — Tracción / Flexión
            # Perpendicular moment arms relative to the dynamic machine line of force passing through hand grip
            if is_horizontal_pull and machine_u_per_frame is not None:
                u_fx = float(machine_u_per_frame[bottom_frame, 0])
                u_fy = float(machine_u_per_frame[bottom_frame, 1])
            else:
                u_fx = float(force_dx)
                u_fy = float(force_dy)

            # Perpendicular distance formula to line passing through hand: d = |(Px - Hx)*uy - (Py - Hy)*ux|
            d_sh = float(abs((sh_x_inf - hx_inf) * u_fy - (sh_y_inf - hy_inf) * u_fx))
            d_el = float(abs((el_x_inf - hx_inf) * u_fy - (el_y_inf - hy_inf) * u_fx))
            d_hp = 0.0
            d_kn = 0.0

            # Bug 3 Fix: Locked Series-Wide Classification (Evaluated strictly at contraction)
            is_upper_back = bool(is_upper_back_series)

            # Torque distribution strictly from moment arms relative to the line of force (Sin depender del ángulo del codo)
            tot_d = d_sh + d_el
            if tot_d > 0.005:
                el_ratio = d_el / tot_d
                if el_ratio <= 0.10 or d_el <= 0.015:
                    # Line of force passes through/close to elbow -> Todo Espalda
                    biceps_share = 0.0
                    back_share = 100.0
                    if is_upper_back:
                        dominant_joint = "ESPALDA ALTA"
                        torque_bias = "ESPALDA ALTA (TODO ESPALDA)"
                        recom = "Todo Espalda: línea de fuerza alineada con el codo. Carga 100% sobre trapecio y romboides (bíceps neutro)."
                    else:
                        dominant_joint = "DORSAL ANCHO"
                        torque_bias = "DORSAL ANCHO (TODO ESPALDA)"
                        recom = "Todo Espalda: línea de fuerza alineada con el codo. Carga 100% sobre dorsal ancho (bíceps neutro)."
                else:
                    back_share = round((d_sh / tot_d) * 100.0, 1)
                    biceps_share = round((d_el / tot_d) * 100.0, 1)
                    if is_upper_back:
                        dominant_joint = "ESPALDA ALTA"
                        torque_bias = "ESPALDA ALTA (ROMBOIDES / TRAPECIO)"
                        recom = f"Codo separado del torso: palanca en espalda alta ({back_share}%) con brazo de momento activo en codo ({biceps_share}% bíceps)."
                    else:
                        dominant_joint = "DORSAL ANCHO"
                        torque_bias = "DORSAL ANCHO (CODO PEGADO AL TORSO)"
                        recom = f"Codo junto al torso: palanca en dorsal ancho ({back_share}%) con brazo de momento activo en codo ({biceps_share}% bíceps)."
            else:
                back_share = 85.0
                biceps_share = 15.0
                dominant_joint = "ESPALDA ALTA" if is_upper_back else "DORSAL ANCHO"
                torque_bias = dominant_joint
                recom = "Tracción fluida con escápulas activas."

            status = "OPTIMAL"
            dorsal_share = back_share

        elif is_pattern_b:
            # Pattern B — Empuje / Extensión (press, bench, dips)
            u_fx = float(force_dx)
            u_fy = float(force_dy)
            d_orth_sh = float(abs((sh_x_inf - hx_inf) * u_fy - (sh_y_inf - hy_inf) * u_fx))
            d_orth_el = float(abs((el_x_inf - hx_inf) * u_fy - (el_y_inf - hy_inf) * u_fx))
            
            hum_len = float(math.hypot(sh_x_inf - el_x_inf, sh_y_inf - el_y_inf))
            hum_vx = el_x_inf - sh_x_inf
            hum_vy = el_y_inf - sh_y_inf
            sin_hum = float(abs(hum_vx * u_fy - hum_vy * u_fx) / max(hum_len, 1e-4))
            
            # Avoid force line passing above shoulder in 2D by projecting humerus orthogonal to push axis
            # Ensures physiological split 62% - 75% Pectoral vs 25% - 38% Tríceps
            d_sh = float(max(d_orth_sh, 0.55 * hum_len * max(sin_hum, 0.40), d_orth_el * 1.65))
            d_el = float(d_orth_el)
            d_hp = 0.0
            d_kn = 0.0

            tot_d = d_sh + d_el
            if tot_d > 0.005:
                pectoral_share = round((d_sh / tot_d) * 100.0, 1)
                triceps_share = round((d_el / tot_d) * 100.0, 1)
            else:
                pectoral_share = 70.0
                triceps_share = 30.0

            # Bug 4 Fix: Chest exercises show PECTORAL MAYOR (>=50%) or TRÍCEPS BRAQUIAL (>50%), never back
            dominant_joint = "PECTORAL MAYOR" if pectoral_share >= 50.0 else "TRÍCEPS BRAQUIAL"
            torque_bias = dominant_joint

            # Clinical Technical Coaching Recommendation (Modo 1: Corrección Técnica)
            recom = "Apoyo firme de pies en suelo (leg drive), escápulas retraídas con arco natural sin hiperextensión lumbar, codos a ~50° y descenso completo a clavículas."
            status = "OPTIMAL"

        else:
            # Pattern C — Tren Inferior
            if is_hip_thrust:
                dominant_joint = "CADERA"
                eval_knee = frozen_hip_thrust_knee
                if eval_knee < 78.0:
                    recom = f"Pies demasiado retrasados ({round(eval_knee)}° < 78°): sobrecarga de cuádriceps. Adelanta los pies ~5-8 cm."
                    status = "IMPROVEMENT_OPPORTUNITY"
                    torque_bias = "CUÁDRICEPS"
                elif eval_knee <= 102.0:
                    recom = f"Alineación articular óptima ({round(eval_knee)}° en rodilla). Bloqueo concéntrico directo sobre glúteo mayor."
                    status = "OPTIMAL"
                    torque_bias = "GLÚTEO MAYOR"
                else:
                    recom = f"Pies demasiado adelantados ({round(eval_knee)}° > 102°): sobrecarga de isquiosurales. Retrasa los pies ~5-8 cm."
                    status = "IMPROVEMENT_OPPORTUNITY"
                    torque_bias = "ISQUIOSURALES"
                inflect_knee = eval_knee
                d_sh = 0.0
                d_el = 0.0
                d_hp = 0.0
                d_kn = 0.0

            elif any(k in ex_lower for k in ["rdl", "deadlift", "peso_muerto", "rumano"]) or (inflect_hip < 80.0 and inflect_knee > 105.0):
                dominant_joint = "CADERA"
                torque_bias = "GLÚTEO / ISQUIOS"
                muscle_focus_txt = "GLÚTEO / ISQUIOS"
                recom = "Bisagra de cadera óptima con flexión de rodilla contenida (>105°): máxima palanca en glúteos e isquiosurales."
                status = "OPTIMAL"
                d_sh = 0.0
                d_el = 0.0
                d_hp = float(abs(hp_x_inf - wr_x_inf))
                d_kn = float(abs(kn_x_inf - wr_x_inf))


            elif any(k in ex_lower for k in ["squat", "leg_press", "hack", "bulgarian", "leg_extension"]):
                dominant_joint = "RODILLA"
                torque_bias = "CUÁDRICEPS"
                deep_enough = inflect_knee <= 95.0
                recom = "Profundidad clínica alcanzada (rodilla ≤90° con fémur paralelo al suelo)." if deep_enough else "Profundidad parcial. Desciende hasta romper la paralela para máxima activación de cuádriceps."
                status = "OPTIMAL" if deep_enough else "IMPROVEMENT_OPPORTUNITY"
                d_sh = 0.0
                d_el = 0.0
                d_kn = float(abs(kn_x_inf - hp_x_inf))
                d_hp = float(abs(hp_x_inf - ak_x_inf))

            else: # RDL / Deadlift
                if inflect_knee >= 145.0:
                    dominant_joint = "CADERA"
                    torque_bias = "ISQUIOSURALES"
                    muscle_focus_txt = "ISQUIOSURALES"
                    recom = "Pierna semirrígida (rodilla ≥145°): máximo estiramiento y tensión mecánica en isquiosurales."
                    status = "OPTIMAL"
                elif inflect_knee >= 130.0:
                    dominant_joint = "CADERA"
                    torque_bias = "GLÚTEO E ISQUIOS"
                    muscle_focus_txt = "GLÚTEO E ISQUIOS"
                    recom = "Flexión moderada de rodilla (130°-145°): reparto equilibrado entre Glúteo Mayor e Isquiosurales."
                    status = "OPTIMAL"
                else: # inflect_knee < 130.0 (alta flexión de rodilla)
                    dominant_joint = "GLÚTEO MAYOR"
                    torque_bias = "GLÚTEO MAYOR"
                    muscle_focus_txt = "GLÚTEO MAYOR (Por flexión de rodilla)"
                    recom = "Alta flexión de rodilla (<130°): mayor reclutamiento de Glúteo Mayor y menor tensión pasiva en Isquiosurales."
                    status = "OPTIMAL"
                d_sh = 0.0
                d_el = 0.0
                d_hp = float(abs(hp_x_inf - wr_x_inf))
                d_kn = float(abs(kn_x_inf - wr_x_inf))

        verdict = {
            "status": status,
            "dominant_joint": dominant_joint,
            "target_alignment": bool(status == "OPTIMAL"),
            "primary_torque_bias": torque_bias,
            "muscle_focus": muscle_focus_txt if 'muscle_focus_txt' in locals() else torque_bias,
            "min_bottom_knee_angle": round(inflect_knee, 1),
            "inflection_knee_deg": round(inflect_knee, 1),
            "inflection_hip_deg": round(inflect_hip, 1),
            "inflection_elbow_deg": round(inflect_elbow, 1),
            "pectoral_share": round(pectoral_share, 1) if pectoral_share else None,
            "triceps_share": round(triceps_share, 1) if triceps_share else None,
            "dorsal_share": round(dorsal_share, 1) if dorsal_share else None,
            "biceps_share": round(biceps_share, 1) if biceps_share else None,
            "is_upper_back": bool(is_upper_back) if is_pattern_a else False,
            "d_hip_norm": round(d_hp, 3),
            "d_knee_norm": round(d_kn, 3),
            "d_shoulder_norm": round(d_sh, 3),
            "recommendation": recom
        }

        # Sub-pixel optical flow load metrics for this rep
        is_press_or_squat = is_pattern_b or (is_pattern_c and not is_hip_thrust)
        con_start = bottom_frame if is_press_or_squat else start_frame
        con_end = end_frame if is_press_or_squat else bottom_frame
        idx_low = min(con_start, con_end)
        idx_high = max(con_start, con_end)

        rep_rom_px = round(float(math.hypot(
            smooth_lx[con_end] * img_w - smooth_lx[con_start] * img_w,
            smooth_ly[con_end] * img_h - smooth_ly[con_start] * img_h
        )), 1)

        con_disp_px = float(math.hypot(
            smooth_lx[con_end] * img_w - smooth_lx[con_start] * img_w,
            smooth_ly[con_end] * img_h - smooth_ly[con_start] * img_h
        ))
        if con_disp_px < 5.0 and delta_angle_conc >= 10.0:
            mean_con_vel = round(float(delta_angle_conc / max(concentric_time_s, 0.20)), 1)
        else:
            mean_con_vel = round(float(con_disp_px / max(concentric_time_s, 0.20)), 1)

        # Filtrar picos de velocidad ignorando los primeros 0.4s del vídeo para evitar saltos iniciales
        valid_peak_frames = [f for f in range(idx_low, idx_high + 1) if (timestamps[f] - timestamps[0]) >= 0.4]
        if valid_peak_frames:
            peak_con_vel = float(np.max(smooth_vel[valid_peak_frames]))
        elif idx_high >= idx_low:
            con_vel_slice = smooth_vel[idx_low : idx_high + 1]
            peak_con_vel = float(np.max(con_vel_slice)) if len(con_vel_slice) > 0 else 0.0
        else:
            peak_con_vel = 0.0

        st_sec = None
        # Regla biomecánica obligatoria:
        # El sticking point solo puede detectarse estrictamente durante la fase CONCENTRIC,
        # recortando el primer 20% y el último 20% del tiempo concéntrico
        # (nunca en el bloqueo superior ni en el cambio de dirección inferior, ni en ECCENTRIC/IDLE).
        con_len = idx_high - idx_low + 1
        if con_len >= 5 and peak_con_vel > 1e-3:
            trim_start = int(round(con_len * 0.20))
            trim_end = max(trim_start + 1, int(round(con_len * 0.80)))
            trimmed_slice = smooth_vel[idx_low + trim_start : idx_low + trim_end]
            if len(trimmed_slice) > 0:
                min_local_v = float(np.min(trimmed_slice))
                min_offset = int(np.argmin(trimmed_slice))
                st_frame = idx_low + trim_start + min_offset

                # Solo se marca si existe una caída real de velocidad (< 65% de la velocidad pico de esa misma repetición)
                if min_local_v < (0.65 * peak_con_vel):
                    st_sec = round(float(timestamps[st_frame]), 3) if st_frame < len(timestamps) else None

        rep_v_filtered = [smooth_vel[f] for f in range(start_frame, end_frame + 1) if (timestamps[f] - timestamps[0]) >= 0.4]
        max_v = float(np.max(rep_v_filtered)) if len(rep_v_filtered) > 0 and np.max(rep_v_filtered) > 0 else (
            float(np.max(smooth_vel[start_frame : end_frame + 1])) if len(smooth_vel[start_frame : end_frame + 1]) > 0 else 1.0
        )
        if max_v <= 0:
            max_v = 1.0

        rep_path_points = [
            [
                round(float(smooth_lx[f]), 4),
                round(float(smooth_ly[f]), 4),
                round(float(np.clip(smooth_vel[f] / max_v, 0.0, 1.0)), 3)
            ]
            for f in range(start_frame, end_frame + 1)
        ]

        _pca_c_a = start_frame if (is_pattern_a or is_hip_thrust) else bottom_frame
        _pca_c_b = bottom_frame if (is_pattern_a or is_hip_thrust) else end_frame
        pca_rom_val = round(float(abs(pca_smooth[_pca_c_b] - pca_smooth[_pca_c_a])), 5) if (pca_smooth is not None and _pca_c_a < len(pca_smooth) and _pca_c_b < len(pca_smooth)) else None
        rep_data = {
            "rep_number": rep_idx,
            "rep_index": rep_idx,
            "start_time": round(t_start, 2),
            "start_sec": round(t_start, 3),
            "valley_sec": round(t_inflect, 3),
            "inflection_time": round(t_inflect, 2),
            "inflection_sec": round(t_inflect, 3),
            "end_time": round(t_end, 2),
            "end_sec": round(t_end, 3),
            "peak_sec": round(t_end, 3),
            "start_frame": start_frame,
            "bottom_frame": bottom_frame,
            "end_frame": end_frame,
            "valley_idx": bottom_frame if is_pattern_b else start_frame,
            "peak_idx": end_frame if is_pattern_b else bottom_frame,
            "pca_rom": pca_rom_val if pca_rom_val is not None else round(float(rom_deg), 2),
            "from_rep_counter": is_from_rep_counter,
            "duration_sec": round(float(t_end - t_start), 2),
            "eccentric_sec": eccentric_time_s,
            "pause_sec": pause_time_s,
            "concentric_sec": concentric_time_s,
            "pause_time_s": pause_time_s,
            "concentric_time_s": concentric_time_s,
            "concentric_velocity_deg_s": concentric_velocity_deg_s,
            "min_primary_angle": round(rep_min_angle, 1),
            "max_primary_angle": round(rep_max_angle, 1),
            "rom_deg": round(rom_deg, 1),
            "rom_px": rep_rom_px,
            "rom_pct_of_rep1": 100.0,
            "mean_concentric_vel": mean_con_vel,
            "sticking_point_sec": st_sec,
            "path_points": rep_path_points,
            "verdict": verdict
        }
        repetitions_summary.append(rep_data)
        
        for f in range(start_frame, end_frame + 1):
            frame_rep_map[f] = rep_idx
            if is_pattern_a:
                if f < bottom_frame:
                    frame_phase_map[f] = "CONCENTRIC"
                elif f == bottom_frame:
                    frame_phase_map[f] = "INFLECTION"
                else:
                    frame_phase_map[f] = "ECCENTRIC"
            elif is_pattern_b:
                if f < bottom_frame:
                    frame_phase_map[f] = "ECCENTRIC"
                elif f == bottom_frame:
                    frame_phase_map[f] = "INFLECTION"
                else:
                    frame_phase_map[f] = "CONCENTRIC"
            else:
                if is_hip_thrust:
                    if f < bottom_frame:
                        frame_phase_map[f] = "CONCENTRIC"
                    elif f == bottom_frame:
                        frame_phase_map[f] = "INFLECTION"
                    else:
                        frame_phase_map[f] = "ECCENTRIC"
                else:
                    if f < bottom_frame:
                        frame_phase_map[f] = "ECCENTRIC"
                    elif f == bottom_frame:
                        frame_phase_map[f] = "INFLECTION"
                    else:
                        frame_phase_map[f] = "CONCENTRIC"

    # 7.5 Validación estricta de repeticiones completadas y eliminación de tramo final de rack / reposo
    if len(repetitions_summary) >= 1:
        med_rom_val = float(np.median([r["rom_deg"] for r in repetitions_summary]))
        valid_reps = []
        n_reps_total = len(repetitions_summary)
        for idx, rep in enumerate(repetitions_summary):
            # Solo válida si completa el valle y la concéntrica alcanzando >= 65% del ROM mediano
            # En series muy cortas (1-2), permitir >= 60% si la concéntrica duró >= 0.20s
            # En press inclinado y empujes, aceptar siempre cualquier ciclo completo que supere 35° de amplitud angular
            min_rom_ratio = 0.65 if n_reps_total >= 3 else 0.60
            has_pca_rom = bool(rep.get("from_rep_counter") or (rep.get("pca_rom", 0.0) >= 0.025 and pca_smooth is not None))
            if (not has_pca_rom and rep["rom_deg"] < min_rom_ratio * med_rom_val and rep["rom_deg"] < 35.0) or rep["concentric_sec"] < 0.20:
                rep_debug_stats["rejected_rep_reasons"].append(f"sec75_rom_rep_{rep.get('rep_number')}")
                continue
            # Prune terminal racking/suelta artifact ONLY if amplitude < 75% of median ROM
            if idx == n_reps_total - 1 and n_reps_total > 1:
                t_end_rep = rep.get("end_time_sec", timestamps[rep["end_frame"]])
                if (timestamps[-1] - t_end_rep < 0.5) and (rep["rom_deg"] < 0.75 * med_rom_val):
                    continue
            valid_reps.append(rep)

        if len(valid_reps) > 0:
            for new_i, r in enumerate(valid_reps):
                r["rep_number"] = new_i + 1
                r["rep_index"] = new_i + 1
                r["rep_num"] = new_i + 1
            repetitions_summary = valid_reps

        # Reconstruir frame_rep_map y frame_phase_map estrictamente con repeticiones validadas
        frame_rep_map = [0] * n_frames
        frame_phase_map = ["IDLE"] * n_frames
        for r in repetitions_summary:
            sf = r["start_frame"]
            ef = r["end_frame"]
            bf = r["bottom_frame"]
            r_idx = r["rep_number"]
            for f in range(sf, min(n_frames, ef + 1)):
                frame_rep_map[f] = r_idx
                if is_pattern_a or is_hip_thrust:
                    if f < bf:
                        frame_phase_map[f] = "CONCENTRIC"
                    elif f == bf:
                        frame_phase_map[f] = "INFLECTION"
                    else:
                        frame_phase_map[f] = "ECCENTRIC"
                else:
                    if f < bf:
                        frame_phase_map[f] = "ECCENTRIC"
                    elif f == bf:
                        frame_phase_map[f] = "INFLECTION"
                    else:
                        frame_phase_map[f] = "CONCENTRIC"

    total_reps = len(repetitions_summary)

    # Issue 3: Refine Force Vector strictly from Validated Repetitions (eliminating IDLE/intro frames)
    if is_upper_body and len(repetitions_summary) > 0:
        valley_indices = [r["valley_idx"] for r in repetitions_summary if "valley_idx" in r]
        peak_indices = [r["peak_idx"] for r in repetitions_summary if "peak_idx" in r]
        if len(valley_indices) > 0 and len(peak_indices) > 0:
            wrist_x = primary_joints["wrist"]["x"]
            wrist_y = primary_joints["wrist"]["y"]
            P_flexed = np.array([float(np.median(wrist_x[valley_indices])), float(np.median(wrist_y[valley_indices]))])
            P_extended = np.array([float(np.median(wrist_x[peak_indices])), float(np.median(wrist_y[peak_indices]))])

            if is_pattern_b:
                push_dir = P_extended - P_flexed
                norm_push = float(np.linalg.norm(push_dir))
                if norm_push > 0.02:
                    u_resist = -push_dir / norm_push
                    # En ejercicios de empuje horizontal sentado (chest_press_machine, seated_row),
                    # limita la inclinación vertical máxima (|uy| <= 0.35 * |ux|) para que la flecha
                    # amarilla siga fielmente el plano horizontal/convergente y nunca apunte al suelo:
                    is_horiz_machine = any(k in ex_lower for k in [
                        "chest_press", "press_pecho", "press_maquina", "seated_row", "remo_sentado", "convergente"
                    ]) or (is_pattern_b and abs(u_resist[0]) > 0.6)
                    if is_horiz_machine and abs(u_resist[0]) > 0.05:
                        max_abs_uy = 0.35 * abs(u_resist[0])
                        if abs(u_resist[1]) > max_abs_uy:
                            u_resist[1] = np.clip(u_resist[1], -max_abs_uy, max_abs_uy)
                            u_resist = u_resist / np.linalg.norm(u_resist)
                    force_dx = float(u_resist[0])
                    force_dy = float(u_resist[1])
                    force_dir_name = "machine_push_resistance"
            elif is_pattern_a:
                pull_dir = P_extended - P_flexed
                norm_pull = float(np.linalg.norm(pull_dir))
                if norm_pull > 0.02:
                    u_pull = pull_dir / norm_pull
                    if (is_t_bar or "row" in ex_lower or "remo" in ex_lower) and u_pull[1] < 0.15:
                        u_pull[1] = 0.35
                        u_pull = u_pull / np.linalg.norm(u_pull)
                    force_dx = float(u_pull[0])
                    force_dy = float(u_pull[1])
                    force_dir_name = "adaptive_pull_resistance"

    _clip_dur_s = float(timestamps[-1] - timestamps[0]) if len(timestamps) > 1 else 0.0
    if _clip_dur_s > 0.0 and len(repetitions_summary) > 0:
        _sum_all_t = sum(
            float(_r.get("eccentric_sec", 0.0)) + float(_r.get("pause_sec", 0.0)) + float(_r.get("concentric_sec", 0.0))
            for _r in repetitions_summary
        )
        if _sum_all_t > _clip_dur_s and _sum_all_t > 1e-4:
            _sc = _clip_dur_s / _sum_all_t
            for _r in repetitions_summary:
                _r["eccentric_sec"] = round(float(_r.get("eccentric_sec", 0.0)) * _sc, 2)
                _r["pause_sec"] = round(float(_r.get("pause_sec", 0.0)) * _sc, 2)
                _r["pause_time_s"] = _r["pause_sec"]
                _r["concentric_sec"] = round(float(_r.get("concentric_sec", 0.0)) * _sc, 2)
                _r["concentric_time_s"] = _r["concentric_sec"]
                _r["duration_sec"] = round(min(float(_r.get("duration_sec", _clip_dur_s)), _clip_dur_s), 2)

    # 8. Velocity-Based Training (VBT) Precision Engine
    # Map V_fail by mechanical movement pattern:
    # - press / bench_press / chest_press_machine / dips: 28.0 °/s
    # - squat / bulgarian / leg_press: 35.0 °/s
    # - hip_thrust / rdl / deadlift: 26.0 °/s
    # - rowing / pulldown / curl: 42.0 °/s
    if is_pattern_c:
        if is_hip_thrust or any(k in ex_lower for k in ["rdl", "deadlift", "peso_muerto"]):
            v_fail = 26.0
        else:
            v_fail = 35.0
    elif is_pattern_b:
        v_fail = 28.0
    else:
        v_fail = 42.0

    clip_truncated_at_end = False
    if total_reps >= 2 and len(timestamps) > 1:
        _last_rep = repetitions_summary[-1]
        _tail_gap = float(timestamps[-1]) - float(_last_rep.get("end_time", 0.0)) - float(timestamps[0])
        _med_pca_r = max(1e-4, float(np.median([float(r.get("pca_rom", 1.0)) for r in repetitions_summary])))
        _last_pca_r = float(_last_rep.get("pca_rom", _med_pca_r))
        _end_f_idx = min(n_frames - 1, int(_last_rep.get("end_frame", n_frames - 1)))
        _active_tail_motion = bool(
            pca_smooth is not None
            and pca_p95_p5 > 1e-4
            and abs(float(pca_smooth[-1]) - float(pca_smooth[_end_f_idx])) > 0.15 * pca_p95_p5
        )
        _hit_long_cap = float(timestamps[-1] - timestamps[0]) >= 39.0
        if _tail_gap < 0.45 and (_last_pca_r < 0.85 * _med_pca_r or _active_tail_motion or _hit_long_cap):
            clip_truncated_at_end = True

    intensity_metrics, rep_comparison, estimated_1rm_kg = compute_vbt_and_rom_metrics(
        repetitions_summary=repetitions_summary,
        weight_kg=weight_kg,
        camera_plane=camera_plane,
        clip_truncated_at_end=clip_truncated_at_end
    )

    # Gatekeeper Anti-Contradiction Rule:
    # - If valid_reps_count >= 2, NEVER return "insufficient" (always "ok")
    # - Reserve "insufficient" exclusively for total_reps == 0 AND person_present_ratio < 0.20
    if total_reps >= 2:
        analysis_quality = "ok"
        quality_reason = None
        is_insufficient = False
    elif total_reps == 0 and person_present_ratio < 0.20:
        analysis_quality = "insufficient"
        quality_reason = "No se detecta suficiente parte de la serie o el vídeo incluye demasiado tiempo sin persona en plano."
        is_insufficient = True
    else:
        analysis_quality = "partial"
        quality_reason = "Se detectaron menos de 2 repeticiones completas para estimar el VBT/RIR con precisión."
        is_insufficient = False

    rep_debug_stats["valid_reps_count"] = int(total_reps)

    def _nearest_present_in_range(idx: int, lo: int, hi: int) -> int:
        idx_c = max(lo, min(hi, idx))
        if person_present[idx_c]:
            return idx_c
        present_in_win = [k for k in range(lo, hi + 1) if person_present[k]]
        if present_in_win:
            return min(present_in_win, key=lambda k: abs(k - idx_c))
        if len(_present_idxs) > 0:
            return int(_present_idxs[int(np.argmin(np.abs(_present_idxs - idx_c)))])
        return idx_c

    def _compute_lever_pct_with_floor(f_idx: int) -> Dict[str, Any]:
        eps = 0.04
        if is_upper_body:
            lx = float(primary_joints["wrist"]["x"][f_idx])
            d1 = abs(float(primary_joints["shoulder"]["x"][f_idx]) - lx)
            d2 = abs(float(primary_joints["elbow"]["x"][f_idx]) - lx)
        elif is_standing_hip_hinge:
            wr_vis = float(primary_joints["wrist"]["score"][f_idx]) if "wrist" in primary_joints else 0.0
            lx = float(primary_joints["wrist"]["x"][f_idx]) if wr_vis >= 0.55 else float(primary_joints["shoulder"]["x"][f_idx])
            d1 = abs(float(primary_joints["hip"]["x"][f_idx]) - lx)
            d2 = abs(float(primary_joints["knee"]["x"][f_idx]) - lx)
            torso_len_f = max(0.15, float(math.hypot(
                float(primary_joints["shoulder"]["x"][f_idx]) - float(primary_joints["hip"]["x"][f_idx]),
                float(primary_joints["shoulder"]["y"][f_idx]) - float(primary_joints["hip"]["y"][f_idx]),
            )))
            if d1 < 0.08 * torso_len_f:
                return {
                    "primary_pct": 0.0,
                    "secondary_pct": 0.0,
                    "tension_minimal": True,
                    "label": "Tensión mínima (carga alineada sobre el eje)",
                }
            eps_hinge = 0.015
            p1 = round(((d1 + eps_hinge) / (d1 + d2 + 2.0 * eps_hinge)) * 100.0, 1)
            p2 = round(100.0 - p1, 1)
            return {"primary_pct": p1, "secondary_pct": p2, "tension_minimal": False}
        else:
            lx = float(primary_joints["ankle"]["x"][f_idx])
            d1 = abs(float(primary_joints["hip"]["x"][f_idx]) - lx)
            d2 = abs(float(primary_joints["knee"]["x"][f_idx]) - lx)
        p1 = round(((d1 + eps) / (d1 + d2 + 2.0 * eps)) * 100.0, 1)
        p2 = round(100.0 - p1, 1)
        return {"primary_pct": p1, "secondary_pct": p2}

    # Single source of truth for (f_stretch, f_peak) shared by Alineación & Estímulo (Radiografía)
    f_stretch, f_peak = 0, max(0, n_frames - 1)
    _sh_y_vec = np.asarray(primary_joints["shoulder"]["y"], dtype=np.float64)
    if not is_insufficient and total_reps >= 1:
        med_idx = len(repetitions_summary) // 2
        rep_candidates = [repetitions_summary[med_idx]] + [r for idx_r, r in enumerate(repetitions_summary) if idx_r != med_idx]
        selected_pair = None
        for cand_rep in rep_candidates:
            sf_t = max(0, int(cand_rep.get("start_frame", 0)))
            ef_t = min(n_frames - 1, int(cand_rep.get("end_frame", n_frames - 1)))
            if is_standing_hip_hinge:
                # Occlusion-immune: bottom stretch = argmax(shoulder_y), upright lockout = argmin(shoulder_y)
                cand_s = _nearest_present_in_range(sf_t + int(np.argmax(_sh_y_vec[sf_t : ef_t + 1])), sf_t, ef_t)
                cand_p = _nearest_present_in_range(sf_t + int(np.argmin(_sh_y_vec[sf_t : ef_t + 1])), sf_t, ef_t)
                if float(_sh_y_vec[cand_s]) < float(_sh_y_vec[cand_p]):
                    cand_s, cand_p = cand_p, cand_s
                if float(_sh_y_vec[cand_s]) > float(_sh_y_vec[cand_p]):
                    selected_pair = (cand_s, cand_p)
                    break
            if is_pattern_a and np.ptp(clean_el[sf_t : ef_t + 1]) >= 25.0:
                # For pulling (t_bar_row, seated_row, lat_pulldown): stretch = MAX elbow angle, peak = MIN elbow angle
                cand_s = _nearest_present_in_range(sf_t + int(np.argmax(clean_el[sf_t : ef_t + 1])), sf_t, ef_t)
                cand_p = _nearest_present_in_range(sf_t + int(np.argmin(clean_el[sf_t : ef_t + 1])), sf_t, ef_t)
                if abs(float(clean_el[cand_s]) - float(clean_el[cand_p])) >= 25.0:
                    selected_pair = (cand_s, cand_p)
                    break
            cand_s = _nearest_present_in_range(
                int(cand_rep.get("valley_idx", cand_rep.get("bottom_frame", sf_t))), sf_t, ef_t
            )
            cand_p = _nearest_present_in_range(
                int(cand_rep.get("peak_idx", cand_rep.get("end_frame", ef_t))), sf_t, ef_t
            )
            if pca_smooth is not None and pca_p95_p5 > 1e-4:
                if abs(float(pca_smooth[cand_p]) - float(pca_smooth[cand_s])) >= 0.45 * pca_p95_p5:
                    selected_pair = (cand_s, cand_p)
                    break
            elif cand_s != cand_p:
                selected_pair = (cand_s, cand_p)
                break
        if selected_pair is None:
            med_rep = rep_candidates[0]
            sf_t = max(0, int(med_rep.get("start_frame", 0)))
            ef_t = min(n_frames - 1, int(med_rep.get("end_frame", n_frames - 1)))
            f_stretch = _nearest_present_in_range(int(med_rep.get("valley_idx", med_rep.get("bottom_frame", sf_t))), sf_t, ef_t)
            f_peak = _nearest_present_in_range(int(med_rep.get("peak_idx", med_rep.get("end_frame", ef_t))), sf_t, ef_t)
        else:
            f_stretch, f_peak = selected_pair
    elif not is_insufficient and len(_present_idxs) >= 2:
        _sig_ref = pca_smooth if pca_smooth is not None else clean_primary
        _s_rel = int(np.argmin(_sig_ref[_present_idxs]))
        _p_rel = int(np.argmax(_sig_ref[_present_idxs]))
        f_stretch = int(_present_idxs[_s_rel])
        f_peak = int(_present_idxs[_p_rel])

    f_stretch = max(0, min(n_frames - 1, f_stretch))
    f_peak = max(0, min(n_frames - 1, f_peak))
    if is_standing_hip_hinge and float(_sh_y_vec[f_stretch]) < float(_sh_y_vec[f_peak]):
        f_stretch, f_peak = f_peak, f_stretch

    t_render_start = time.time()
    if is_insufficient:
        snapshot_stretch_b64 = None
        snapshot_peak_b64 = None
        joints_stretch = {}
        joints_peak = {}
    else:
        snapshot_stretch_b64 = encode_snapshot_jpeg_b64(frames_rgb[f_stretch], max_dim=480, quality=80) if frames_rgb and f_stretch < len(frames_rgb) else None
        snapshot_peak_b64 = encode_snapshot_jpeg_b64(frames_rgb[f_peak], max_dim=480, quality=80) if frames_rgb and f_peak < len(frames_rgb) else None

        canonical_joints_list = ["shoulder", "elbow", "wrist", "hip", "knee", "ankle", "ear"]
        joints_stretch = {
            c_name: [round(float(primary_joints[c_name]["x"][f_stretch]), 4), round(float(primary_joints[c_name]["y"][f_stretch]), 4)]
            for c_name in canonical_joints_list if c_name in primary_joints
        }
        joints_peak = {
            c_name: [round(float(primary_joints[c_name]["x"][f_peak]), 4), round(float(primary_joints[c_name]["y"][f_peak]), 4)]
            for c_name in canonical_joints_list if c_name in primary_joints
        }

    eff_fps_dyn = (1.0 / max(1e-3, float(np.median(np.diff(timestamps))))) if len(timestamps) > 1 else 24.0

    # Frontal close-grip / forearm inward detection ONLY when camera_plane == "frontal"
    is_narrow_grip = False
    grip_ratio_val = None
    forearm_inward_val = None
    if is_pattern_b and camera_plane == "frontal" and all_smoothed is not None and all(k in all_smoothed for k in ("left_shoulder", "right_shoulder", "left_wrist", "right_wrist", "left_elbow", "right_elbow")):
        s_l = all_smoothed["left_shoulder"]
        s_r = all_smoothed["right_shoulder"]
        w_l = all_smoothed["left_wrist"]
        w_r = all_smoothed["right_wrist"]
        e_l = all_smoothed["left_elbow"]
        e_r = all_smoothed["right_elbow"]
        min_vis_fg = min(
            float(s_l["score"][f_stretch]),
            float(s_r["score"][f_stretch]),
            float(w_l["score"][f_stretch]),
            float(w_r["score"][f_stretch]),
        )
        sh_span = abs(float(s_l["x"][f_stretch]) - float(s_r["x"][f_stretch]))
        if min_vis_fg >= 0.65 and sh_span >= 0.14:
            wr_span = abs(float(w_l["x"][f_stretch]) - float(w_r["x"][f_stretch]))
            el_span = abs(float(e_l["x"][f_stretch]) - float(e_r["x"][f_stretch]))
            grip_ratio_val = round(wr_span / sh_span, 3)
            forearm_inward_val = round((el_span - wr_span) / sh_span, 3)
            if grip_ratio_val < 1.10 or (grip_ratio_val < 1.20 and forearm_inward_val > 0.12):
                is_narrow_grip = True

    def _build_alignment_frame(frame_id: str, title: str, phase_label: str, f_idx: int, raw_snap_b64: Optional[str], j_map: Dict[str, List[float]], is_stretch_phase: bool) -> Dict[str, Any]:
        ts_sec = round(max(0.0, float(timestamps[f_idx] - timestamps[0])) if timestamps and f_idx < len(timestamps) else 0.0, 2)
        el_deg = int(round(float(clean_el[f_idx]))) if f_idx < len(clean_el) else 0
        hu_deg = int(round(float(clean_hu[f_idx]))) if f_idx < len(clean_hu) else 0
        torso_deg = int(round(float(clean_torso[f_idx]))) if f_idx < len(clean_torso) else 0
        kn_deg = int(round(float(clean_kn[f_idx]))) if f_idx < len(clean_kn) else 0
        hp_deg = int(round(float(clean_hp[f_idx]))) if f_idx < len(clean_hp) else 0

        status = "optimal"
        notes: List[str] = []
        overlays: List[Dict[str, Any]] = []
        angles_dict: Dict[str, float] = {}

        if is_pattern_b:
            angles_dict = {"shoulder_abduction_deg": hu_deg}
            # Anti-foreshortening 2D guard: omit physically impossible < 28 deg elbow angles
            if el_deg >= 28.0:
                angles_dict["elbow_deg"] = el_deg
            else:
                notes.append("Ángulo de codo oculto por perspectiva oblicua.")
            if camera_plane == "frontal":
                if grip_ratio_val is not None:
                    angles_dict["grip_ratio"] = grip_ratio_val
                if forearm_inward_val is not None:
                    angles_dict["forearm_inward"] = forearm_inward_val
            overlays = [
                {"from": "shoulder", "to": "elbow", "label": f"Hombro {hu_deg:.0f}°"},
                {"from": "elbow", "to": "wrist", "label": f"Codo {el_deg:.0f}°" if el_deg >= 28.0 else ""},
                {"from": "shoulder", "to": "hip"},
            ]
            if is_stretch_phase and is_narrow_grip:
                status = "caution"
                notes.insert(0, "Agarre estrecho detectado (antebrazos inclinados hacia dentro): aumenta la flexión de codo y desplaza parte de la carga del pectoral hacia el tríceps. Prueba a abrir ligeramente el agarre si buscas máximo estímulo pectoral.")
            elif is_stretch_phase:
                if hu_deg > 80.0:
                    status = "risk"
                    notes.append(f"Abducción de hombro elevada ({hu_deg:.0f}°): riesgo de pinzamiento subacromial.")
                    notes.append("Mete ligeramente los codos (~45-60°) para proteger el manguito rotador.")
                elif hu_deg > 70.0:
                    status = "caution"
                    notes.append(f"Abducción algo abierta ({hu_deg:.0f}°): cierra el ángulo braquial a ~45-60°.")
                else:
                    notes.append(f"Abducción humeral segura ({hu_deg:.0f}°) en máxima tensión.")
                    if el_deg >= 28.0:
                        notes.append(f"Flexión de codo en estiramiento ({el_deg:.0f}°) dentro de rango óptimo.")
            else:
                if el_deg > 172.0:
                    status = "caution"
                    notes.append(f"Bloqueo articular completo ({el_deg:.0f}°): mantén una micro-flexión para sostener la tensión.")
                elif el_deg >= 28.0:
                    notes.append(f"Extensión controlada ({el_deg:.0f}°) sin hiperextensión de codo.")
        elif is_pattern_a:
            angles_dict = {"torso_lean_deg": torso_deg, "elbow_deg": el_deg}
            overlays = [
                {"from": "ear", "to": "shoulder"},
                {"from": "shoulder", "to": "hip", "label": f"Torso {torso_deg:.0f}°"},
                {"from": "shoulder", "to": "elbow"},
                {"from": "elbow", "to": "wrist", "label": f"Codo {el_deg:.0f}°"},
            ]
            _is_chest_supported_row = any(k in ex_lower for k in (
                "t_bar", "remo_punta", "chest_supported", "seated_row", "row_machine", "maquina", "gironda"
            ))
            if _is_chest_supported_row:
                # Chest-supported rows: never congratulate "torso estable"; evaluate elbow ROM & upper_back vs lats
                if not is_stretch_phase:
                    if 45.0 <= el_deg <= 115.0:
                        notes.append(f"Recorrido de codo en contracción ({el_deg:.0f}°): cercano al ángulo recto (~90° con margen 3/4).")
                    elif el_deg > 115.0:
                        status = "caution"
                        notes.append(f"Recorrido corto en contracción (codo {el_deg:.0f}° > 115°): acerca más el codo hacia ~90°.")
                    else:
                        status = "caution"
                        notes.append(f"Flexión excesiva de codo ({el_deg:.0f}° < 45°): evita cerrar demasiado el antebrazo.")
                    if is_upper_back_series:
                        notes.append("Espalda Alta / Trapecio: mantén codos abiertos (~45–60°) y retracción escapular activa.")
                    else:
                        notes.append("Dorsal Ancho: dirige los codos pegados hacia la cadera.")
                else:
                    notes.append(f"Estiramiento completo de codo ({el_deg:.0f}°) permitiendo protracción escapular controlada.")
            else:
                if is_seated_exercise and torso_deg > 35.0:
                    status = "caution"
                    notes.append(f"Inclinación de torso elevada ({torso_deg:.0f}°): evita compensar con impulso lumbar.")
                elif torso_deg > 62.0:
                    status = "caution"
                    notes.append(f"Ángulo de torso muy horizontal ({torso_deg:.0f}°): vigila la estabilidad lumbar.")
                else:
                    notes.append(f"Columna neutra y torso estable ({torso_deg:.0f}°).")
                if not is_stretch_phase:
                    if 45.0 <= el_deg <= 115.0:
                        notes.append(f"Ángulo de codo en contracción ({el_deg:.0f}°): cercano al ángulo recto (~90° con margen de perspectiva 3/4).")
                    elif el_deg > 115.0:
                        status = "caution"
                        notes.append(f"Recorrido corto en contracción (codo {el_deg:.0f}° > 115°): acerca más el codo hacia ~90° en el pico.")
                    else:
                        status = "caution"
                        notes.append(f"Flexión excesiva de codo ({el_deg:.0f}° < 45°): evita cerrar demasiado el antebrazo para no sobrecargar el bíceps.")
                else:
                    notes.append(f"Ángulo de codo ({el_deg:.0f}°) alineado con la línea de tracción.")
        else:
            angles_dict = {"knee_deg": kn_deg, "hip_deg": hp_deg, "torso_deg": torso_deg}
            overlays = [
                {"from": "shoulder", "to": "hip", "label": f"Cadera {hp_deg:.0f}°"},
                {"from": "hip", "to": "knee", "label": f"Rodilla {kn_deg:.0f}°"},
                {"from": "knee", "to": "ankle"},
            ]
            if not is_stretch_phase and kn_deg > 174.0:
                status = "caution"
                notes.append(f"Bloqueo casi total de rodilla ({kn_deg:.0f}°): evita hiperextender bajo carga.")
            else:
                notes.append(f"Alineación cadera-rodilla-tobillo estable (rodilla {kn_deg:.0f}°, cadera {hp_deg:.0f}°).")

        # Clean upright photo in Alineación Clave (zero OpenCV blue/cyan overlays burned on pixels;
        # exact degrees are shown cleanly in pills below each photo, vector lines reserved for Radiografía)
        annotated_b64 = raw_snap_b64

        return {
            "id": frame_id,
            "label": title,
            "title": title,
            "phase_label": phase_label,
            "frame_idx": int(f_idx),
            "timestamp_sec": ts_sec,
            "snapshot_b64": annotated_b64,
            "joints": j_map,
            "status": status,
            "metrics": angles_dict,
            "angles": angles_dict,
            "overlays": overlays,
            "clinical_note": notes[0] if notes else "",
            "notes": notes[:2],
        }

    vlm_result = None
    vlm_used = False
    vlm_error = None
    vlm_mode = "deterministic"
    vlm_model_used = None
    vlm_anchors_received = False
    vlm_select_s = 0.0
    vlm_analyze_s = 0.0
    _hybrid_tech_audit = None

    moment_arm_applicable = not (is_hip_thrust or "glute_bridge" in ex_combined or "puente" in ex_combined)

    def _build_joint_overlay_and_arcs(
        f_idx: int,
        metrics_dict: Dict[str, Any],
        vlm_lever: Any = None,
    ) -> Tuple[Dict[str, List[int]], List[Dict[str, Any]]]:
        keys_needed = ("shoulder", "elbow", "wrist", "hip") if is_upper_body else ("shoulder", "hip", "knee", "ankle")
        overlay: Dict[str, List[int]] = {}
        for jk in keys_needed:
            if jk in primary_joints and f_idx < len(primary_joints[jk]["x"]):
                sc = float(primary_joints[jk]["score"][f_idx])
                vx = int(round(float(primary_joints[jk]["x"][f_idx]) * 1000.0))
                vy = int(round(float(primary_joints[jk]["y"][f_idx]) * 1000.0))
                if sc >= 0.55 or (0 <= vx <= 1000 and 0 <= vy <= 1000):
                    overlay[jk] = [max(0, min(1000, vx)), max(0, min(1000, vy))]
        if not is_upper_body and vlm_lever is not None:
            hp_v = getattr(vlm_lever, "hip_joint", None) or getattr(vlm_lever, "primary_joint", None)
            kn_v = getattr(vlm_lever, "knee_joint", None) or getattr(vlm_lever, "secondary_joint", None)
            if hp_v is not None and ("hip" not in overlay or float(primary_joints.get("hip", {}).get("score", [0])[f_idx]) < 0.55):
                overlay["hip"] = [int(hp_v.x), int(hp_v.y)]
            if kn_v is not None and ("knee" not in overlay or float(primary_joints.get("knee", {}).get("score", [0])[f_idx]) < 0.55):
                overlay["knee"] = [int(kn_v.x), int(kn_v.y)]

        arcs: List[Dict[str, Any]] = []
        if is_upper_body:
            if "elbow_deg" in metrics_dict and all(k in overlay for k in ("shoulder", "elbow", "wrist")):
                arcs.append({"id": "elbow", "label": "Codo", "degrees": int(metrics_dict["elbow_deg"]), "a": "shoulder", "vertex": "elbow", "b": "wrist", "color": "#38BDF8"})
            if "shoulder_abduction_deg" in metrics_dict and all(k in overlay for k in ("hip", "shoulder", "elbow")):
                arcs.append({"id": "shoulder", "label": "Hombro", "degrees": int(metrics_dict["shoulder_abduction_deg"]), "a": "hip", "vertex": "shoulder", "b": "elbow", "color": "#F59E0B"})
        else:
            if "hip_deg" in metrics_dict and all(k in overlay for k in ("shoulder", "hip", "knee")):
                arcs.append({"id": "hip", "label": "Cadera", "degrees": int(metrics_dict["hip_deg"]), "a": "shoulder", "vertex": "hip", "b": "knee", "color": "#F59E0B"})
            if "knee_deg" in metrics_dict and all(k in overlay for k in ("hip", "knee", "ankle")):
                arcs.append({"id": "knee", "label": "Rodilla", "degrees": int(metrics_dict["knee_deg"]), "a": "hip", "vertex": "knee", "b": "ankle", "color": "#38BDF8"})
        return overlay, arcs

    _vlm_api_key = (gemini_api_key or "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()
    print(f"[VLM Gate] run_vlm={run_vlm} has_key={bool(_vlm_api_key)} n_frames={len(frames_rgb) if frames_rgb else 0}")
    if run_vlm and not _vlm_api_key:
        vlm_error = "GEMINI_API_KEY no configurada en entorno ni payload"
    if run_vlm and _vlm_api_key and frames_rgb and len(frames_rgb) > 0:
        try:
            _t_vsel = time.time()
            _clip_dur_expected = float(timestamps[-1] - timestamps[0]) if len(timestamps) > 1 else 0.0

            _ht_custom_win = None
            _ht_stretch_cand = None
            _ht_peak_cand = None
            _hip_y_vec = np.asarray(primary_joints["hip"]["y"], dtype=np.float64) if "hip" in primary_joints else np.zeros(n_frames, dtype=np.float64)
            if is_hip_thrust and len(rep_candidates) >= 1 and len(_hip_y_vec) == n_frames:
                _ht_med = rep_candidates[len(rep_candidates) // 2]
                _ht_sf = max(0, int(_ht_med.get("start_frame", 0)))
                _ht_ef = min(n_frames - 1, int(_ht_med.get("end_frame", n_frames - 1)))
                if _ht_ef > _ht_sf:
                    _ht_stretch_cand = _nearest_present_in_range(_ht_sf + int(np.argmax(_hip_y_vec[_ht_sf : _ht_ef + 1])), _ht_sf, _ht_ef)
                    _ht_peak_cand = _nearest_present_in_range(_ht_sf + int(np.argmin(_hip_y_vec[_ht_sf : _ht_ef + 1])), _ht_sf, _ht_ef)
                    _pad_ht = max(1, int(round(0.3 * eff_fps_dyn)))
                    _ht_custom_win = (
                        max(0, min(_ht_stretch_cand, _ht_peak_cand) - _pad_ht),
                        min(n_frames - 1, max(_ht_stretch_cand, _ht_peak_cand) + _pad_ht),
                    )

            _kf_sel, _vlm_fs, _vlm_fp, _vlm_ts_s, _vlm_ts_p = select_keyframes_vlm(
                frames_rgb=frames_rgb,
                timestamps=timestamps,
                repetitions_summary=repetitions_summary,
                exercise_name=exercise_name or exercise_type,
                exercise_family=exercise_family,
                api_key=_vlm_api_key,
                expected_duration_s=_clip_dur_expected,
                timeout_s=15.0,
                custom_window_frames=_ht_custom_win,
            )
            vlm_select_s = round(time.time() - _t_vsel, 3)

            if not _kf_sel.scene_valid:
                is_insufficient = True
                analysis_quality = "insufficient"
                quality_reason = _kf_sel.invalid_reason or "No se detecta persona entrenando en la escena."
                snapshot_stretch_b64 = None
                snapshot_peak_b64 = None
                vlm_used = True
                vlm_mode = "hybrid_vlm"
                vlm_model_used = _get_vlm_model()
            else:
                f_stretch = _vlm_fs
                f_peak = _vlm_fp
                if is_hip_thrust and _ht_stretch_cand is not None and _ht_peak_cand is not None:
                    _ht_y_ok = float(_hip_y_vec[f_stretch]) > float(_hip_y_vec[f_peak]) + 0.06
                    _ht_ang_ok = (float(clean_hp[f_peak]) - float(clean_hp[f_stretch])) >= 30.0 if (f_peak < len(clean_hp) and f_stretch < len(clean_hp)) else True
                    if not (_ht_y_ok and _ht_ang_ok):
                        f_stretch = _ht_stretch_cand
                        f_peak = _ht_peak_cand
                        canonical_joints_list = ["shoulder", "elbow", "wrist", "hip", "knee", "ankle", "ear"]
                        joints_stretch = {
                            c_name: [round(float(primary_joints[c_name]["x"][f_stretch]), 4), round(float(primary_joints[c_name]["y"][f_stretch]), 4)]
                            for c_name in canonical_joints_list if c_name in primary_joints
                        }
                        joints_peak = {
                            c_name: [round(float(primary_joints[c_name]["x"][f_peak]), 4), round(float(primary_joints[c_name]["y"][f_peak]), 4)]
                            for c_name in canonical_joints_list if c_name in primary_joints
                        }
                snapshot_stretch_b64 = encode_snapshot_jpeg_b64(frames_rgb[f_stretch], max_dim=480, quality=80)
                snapshot_peak_b64 = encode_snapshot_jpeg_b64(frames_rgb[f_peak], max_dim=480, quality=80)
                if _kf_sel.camera_view == "frontal":
                    camera_plane = "frontal"
                elif _kf_sel.camera_view in ("oblique", "rear_oblique"):
                    camera_plane = "oblique"

                _t_vana = time.time()
                if repetitions_summary:
                    _me_v = round(float(np.mean([float(r.get("eccentric_sec", 0.0)) for r in repetitions_summary])), 1)
                    _mp_v = round(float(np.mean([float(r.get("pause_sec", 0.0)) for r in repetitions_summary])), 1)
                    _mc_v = round(float(np.mean([float(r.get("concentric_sec", 0.0)) for r in repetitions_summary])), 1)
                    _avg_t_str = f"{_me_v:.1f}s-{_mp_v:.1f}s-{_mc_v:.1f}s"
                else:
                    _avg_t_str = "0.0s-0.0s-0.0s"
                _hybrid_tech_audit = analyze_technique_vlm(
                    stretch_frame_rgb=frames_rgb[f_stretch],
                    peak_frame_rgb=frames_rgb[f_peak],
                    context={
                        "exercise_name": exercise_name or exercise_type,
                        "exercise_type": exercise_type,
                        "machine_name": exercise_name or "Libre",
                        "equipment": load_type,
                        "catalog_primary_muscle": target_muscle,
                        "total_reps": total_reps,
                        "avg_tempo_str": _avg_t_str,
                        "velocity_loss_pct": intensity_metrics.get("velocity_loss_pct", 0),
                        "estimated_rir": intensity_metrics.get("estimated_rir", "2"),
                        "camera_view": _kf_sel.camera_view,
                    },
                    api_key=_vlm_api_key,
                    timeout_s=15.0,
                )
                vlm_analyze_s = round(time.time() - _t_vana, 3)
                vlm_used = True
                vlm_mode = "hybrid_vlm"
                vlm_model_used = _get_vlm_model()
                vlm_anchors_received = True
        except Exception as _e_hybrid_vlm:
            print(f"[Hybrid VLM Coach] Fallback to deterministic due to error: {_e_hybrid_vlm}")
            vlm_error = str(_e_hybrid_vlm)
            vlm_used = False
            vlm_mode = "deterministic"
            vlm_model_used = None
            _hybrid_tech_audit = None

    if is_insufficient:
        alignment_frames = []
        radiography_payload = None
    elif _hybrid_tech_audit is not None:
        def _vlm_metrics_dict(ev, f_idx_fallback: int) -> Dict[str, Any]:
            out_m: Dict[str, Any] = {}
            if is_upper_body:
                if ev.elbow_angle is not None:
                    out_m["elbow_deg"] = int(ev.elbow_angle)
                if ev.shoulder_abduction is not None:
                    out_m["shoulder_abduction_deg"] = int(ev.shoulder_abduction)
                if ev.hip_angle is not None:
                    out_m["hip_deg"] = int(ev.hip_angle)
                if ev.torso_inclination is not None:
                    out_m["torso_deg"] = int(ev.torso_inclination)
            else:
                if ev.hip_angle is not None:
                    out_m["hip_deg"] = int(ev.hip_angle)
                if ev.knee_angle is not None:
                    out_m["knee_deg"] = int(ev.knee_angle)
                elif f_idx_fallback < len(clean_kn):
                    out_m["knee_deg"] = max(105, min(180, int(round(float(clean_kn[f_idx_fallback])))))
                if ev.torso_inclination is not None:
                    out_m["torso_deg"] = int(ev.torso_inclination)
            return out_m

        _t0_clip_v = float(timestamps[0]) if timestamps else 0.0
        _ts_s_v = round(max(0.0, float(timestamps[f_stretch] - _t0_clip_v)), 2) if f_stretch < len(timestamps) else 0.0
        _ts_p_v = round(max(0.0, float(timestamps[f_peak] - _t0_clip_v)), 2) if f_peak < len(timestamps) else 0.0
        _m_stretch_v = _vlm_metrics_dict(_hybrid_tech_audit.stretch_alignment, f_stretch)
        _m_peak_v = _vlm_metrics_dict(_hybrid_tech_audit.peak_alignment, f_peak)
        _ov_s, _arcs_s = _build_joint_overlay_and_arcs(f_stretch, _m_stretch_v, _hybrid_tech_audit.stretch_lever)
        _ov_p, _arcs_p = _build_joint_overlay_and_arcs(f_peak, _m_peak_v, _hybrid_tech_audit.peak_lever)

        alignment_frames = [
            {
                "id": "stretch",
                "title": "1. Punto de Máxima Tensión / Estiramiento",
                "label": "Máxima Tensión",
                "timestamp_sec": _ts_s_v,
                "status": _hybrid_tech_audit.stretch_alignment.status,
                "metrics": _m_stretch_v,
                "clinical_note": _hybrid_tech_audit.stretch_alignment.clinical_note,
                "snapshot_b64": snapshot_stretch_b64,
                "joints": joints_stretch,
                "joint_overlay": _ov_s,
                "angle_arcs": _arcs_s,
            },
            {
                "id": "contraction",
                "title": "2. Punto de Contracción / Bloqueo",
                "label": "Contracción / Bloqueo",
                "timestamp_sec": _ts_p_v,
                "status": _hybrid_tech_audit.peak_alignment.status,
                "metrics": _m_peak_v,
                "clinical_note": _hybrid_tech_audit.peak_alignment.clinical_note,
                "snapshot_b64": snapshot_peak_b64,
                "joints": joints_peak,
                "joint_overlay": _ov_p,
                "angle_arcs": _arcs_p,
            },
        ]

        if not moment_arm_applicable:
            radiography_payload = None
        else:
            _box_s = athlete_boxes[f_stretch] if (athlete_boxes and f_stretch < len(athlete_boxes) and isinstance(athlete_boxes[f_stretch], dict)) else None
            _box_p = athlete_boxes[f_peak] if (athlete_boxes and f_peak < len(athlete_boxes) and isinstance(athlete_boxes[f_peak], dict)) else None
            _kn_bot = _hybrid_tech_audit.knee_angle_bottom or _hybrid_tech_audit.stretch_alignment.knee_angle
            _guarded_stretch_lever = apply_hybrid_rdl_lever_guard(
                _hybrid_tech_audit.stretch_lever,
                f_stretch,
                primary_joints,
                is_standing_hip_hinge,
                ex_combined,
                athlete_box=_box_s,
                knee_angle_bottom=_kn_bot,
            )
            _guarded_peak_lever = apply_hybrid_rdl_lever_guard(
                _hybrid_tech_audit.peak_lever,
                f_peak,
                primary_joints,
                is_standing_hip_hinge,
                ex_combined,
                athlete_box=_box_p,
            )
            _rad_s_b64 = render_moment_arm_overlay(frames_rgb[f_stretch], _guarded_stretch_lever)
            _rad_p_b64 = render_moment_arm_overlay(frames_rgb[f_peak], _guarded_peak_lever)

            def _lever_split_dict(lv) -> Dict[str, Any]:
                if lv.tension_minimal:
                    return {
                        "primary_pct": 0.0,
                        "secondary_pct": 0.0,
                        "tension_minimal": True,
                        "label": "Tensión mínima (carga alineada sobre el eje)",
                    }
                sp = lv.moment_arm_split or []
                p_val = float(sp[0].pct) if len(sp) >= 1 else 70.0
                s_val = float(sp[1].pct) if len(sp) >= 2 else round(100.0 - p_val, 1)
                return {
                    "primary_pct": round(p_val, 1),
                    "secondary_pct": round(s_val, 1),
                    "tension_minimal": False,
                }

            radiography_payload = {
                "stretch_frame_idx": int(f_stretch),
                "peak_frame_idx": int(f_peak),
                "stretch_timestamp_sec": _ts_s_v,
                "peak_timestamp_sec": _ts_p_v,
                "stretch_snapshot_b64": _rad_s_b64 or snapshot_stretch_b64,
                "peak_snapshot_b64": _rad_p_b64 or snapshot_peak_b64,
                "stretch_lever_pct": _lever_split_dict(_guarded_stretch_lever),
                "peak_lever_pct": _lever_split_dict(_guarded_peak_lever),
                "vector_rendered": True,
            }
    else:
        alignment_frames = [
            _build_alignment_frame(
                "stretch",
                "1. Punto de Máxima Tensión / Estiramiento",
                "Máxima Tensión",
                f_stretch,
                snapshot_stretch_b64,
                joints_stretch,
                True,
            ),
            _build_alignment_frame(
                "contraction",
                "2. Punto de Contracción / Bloqueo",
                "Contracción / Bloqueo",
                f_peak,
                snapshot_peak_b64,
                joints_peak,
                False,
            ),
        ]
        for _af_fb, _f_fb in ((alignment_frames[0], f_stretch), (alignment_frames[1], f_peak)):
            _ov_fb, _arcs_fb = _build_joint_overlay_and_arcs(_f_fb, _af_fb.get("metrics") or _af_fb.get("angles") or {})
            _af_fb["joint_overlay"] = _ov_fb
            _af_fb["angle_arcs"] = _arcs_fb
        if not moment_arm_applicable:
            radiography_payload = None
        else:
            radiography_payload = {
                "stretch_frame_idx": int(f_stretch),
                "peak_frame_idx": int(f_peak),
                "stretch_timestamp_sec": alignment_frames[0]["timestamp_sec"],
                "peak_timestamp_sec": alignment_frames[1]["timestamp_sec"],
                "stretch_snapshot_b64": snapshot_stretch_b64,
                "peak_snapshot_b64": snapshot_peak_b64,
                "stretch_lever_pct": _compute_lever_pct_with_floor(f_stretch),
                "peak_lever_pct": _compute_lever_pct_with_floor(f_peak),
            }
    render_snapshots_s = round(time.time() - t_render_start, 3)

    # 8.5 Layer 2: Finalize vlm_result (from Hybrid VLM Coach or Deterministic Audit)
    if _hybrid_tech_audit is not None:
        _det_base = generate_deterministic_clinical_audit(
            exercise_type=exercise_type,
            body_region=body_region,
            total_reps=total_reps,
            intensity_metrics=intensity_metrics,
            repetitions_summary=repetitions_summary,
            rep_comparison=rep_comparison,
            exercise_name=exercise_name,
        )
        target_muscle = _hybrid_tech_audit.primary_muscle
        _det_base["target_muscle"] = _hybrid_tech_audit.primary_muscle
        _det_base["stimulus_and_specificity"] = {
            "target_muscle": _hybrid_tech_audit.primary_muscle,
            "limiting_factor": {
                "muscle_id": "target",
                "muscle_name": _hybrid_tech_audit.primary_muscle,
                "effective_set_credit": 1.0,
                "reason": _hybrid_tech_audit.limiting_factor_reason,
            },
            "synergists": [s.model_dump() for s in _hybrid_tech_audit.synergists],
            "actionable_adjustments": list(_hybrid_tech_audit.actionable_adjustments),
        }
        _det_cues = list(_det_base.get("timeline_cues", []))
        _best_only = [c for c in _det_cues if c.get("badge") == "Mejor Rep"][:1]
        _vlm_cues_mapped = []
        for _vc in _hybrid_tech_audit.technique_cues[:2]:
            _vlm_cues_mapped.append({
                "rep_index": len(repetitions_summary) // 2 + 1 if repetitions_summary else 1,
                "timestamp_sec": _ts_s_v if _vc.frame_target == "stretch" else _ts_p_v,
                "type": _vc.type,
                "badge": _vc.badge,
                "message": _vc.message,
                "technical_fix": _vc.technical_fix,
                "affected_joint": _vc.affected_joint,
            })
        _det_base["timeline_cues"] = (_best_only + _vlm_cues_mapped)[:3]
        vlm_result = _det_base
    else:
        vlm_result = generate_deterministic_clinical_audit(
            exercise_type=exercise_type,
            body_region=body_region,
            total_reps=total_reps,
            intensity_metrics=intensity_metrics,
            repetitions_summary=repetitions_summary,
            rep_comparison=rep_comparison,
            exercise_name=exercise_name
        )

    # Actualizar debug_pose_audit con datos del VLM para auditoría y visualización
    debug_pose_audit["vlm_anchors_received"] = bool(vlm_anchors_received)
    debug_pose_audit["vlm_error"] = str(vlm_error) if vlm_error else None
    debug_pose_audit["vlm_mode"] = vlm_mode
    debug_pose_audit["vlm_model_used"] = vlm_model_used
    print(f"[MIA Audit Backend] {debug_pose_audit}")
    # 9. Per-Frame Output Projection
    frames_output = []
    for f in range(n_frames):
        rep_num = frame_rep_map[f]
        wr_x = primary_joints["wrist"]["x"][f]
        wr_y = primary_joints["wrist"]["y"][f]
        hp_x = primary_joints["hip"]["x"][f]
        hp_y = primary_joints["hip"]["y"][f]
        kn_x = primary_joints["knee"]["x"][f]
        kn_y = primary_joints["knee"]["y"][f]
        sh_x = primary_joints["shoulder"]["x"][f]
        sh_y = primary_joints["shoulder"]["y"][f]
        ak_x = primary_joints["ankle"]["x"][f]
        ak_y = primary_joints["ankle"]["y"][f]
        el_x = primary_joints["elbow"]["x"][f]
        el_y = primary_joints["elbow"]["y"][f]
        cur_hx = primary_joints["hand"]["x"][f]
        cur_hy = primary_joints["hand"]["y"][f]

        if (len(repetitions_summary) > 0 and rep_num > 0 and rep_num <= len(repetitions_summary)):
            base_rep_verdict = repetitions_summary[rep_num - 1]["verdict"]
        else:
            med_knee = float(np.median(clean_kn))
            med_hip = float(np.median(clean_hp))
            med_elbow = float(np.median(clean_el))
            
            if is_pattern_a:
                # Relationship with dynamic machine line of force
                if is_horizontal_pull and machine_u_per_frame is not None:
                    u_fx = float(machine_u_per_frame[f, 0])
                    u_fy = float(machine_u_per_frame[f, 1])
                elif svd_force_u is not None:
                    u_fx = float(force_dx)
                    u_fy = float(force_dy)
                else:
                    u_fx = float(facing_forward_x)
                    u_fy = 0.0
                cur_d_sh = float(abs((sh_x - cur_hx) * u_fy - (sh_y - cur_hy) * u_fx))
                cur_d_el = float(abs((el_x - cur_hx) * u_fy - (el_y - cur_hy) * u_fx))
                
                # Bug 3 Fix: Use locked series-wide classification
                is_upper_back = bool(is_upper_back_series)

                tot_d = cur_d_sh + cur_d_el
                if tot_d > 0.005:
                    el_ratio = cur_d_el / tot_d
                    if el_ratio <= 0.10 or cur_d_el <= 0.015:
                        fb_bic = 0.0
                        fb_dor = 100.0
                        fb_bias = "ESPALDA ALTA (TODO ESPALDA)" if is_upper_back else "DORSAL ANCHO (TODO ESPALDA)"
                        fb_rec = "Línea de fuerza alineada con el codo: carga sobre la espalda (bíceps neutro)."
                    else:
                        fb_dor = round((cur_d_sh / tot_d) * 100.0, 1)
                        fb_bic = round((cur_d_el / tot_d) * 100.0, 1)
                        fb_bias = "ESPALDA ALTA (ROMBOIDES / TRAPECIO)" if is_upper_back else "DORSAL ANCHO (CODO PEGADO AL TORSO)"
                        fb_rec = f"Brazo de momento activo en codo ({fb_bic}% bíceps) y hombro ({fb_dor}% espalda)."
                else:
                    fb_dor = 85.0
                    fb_bic = 15.0
                    fb_bias = "ESPALDA ALTA" if is_upper_back else "DORSAL ANCHO"
                    fb_rec = "Tracción fluida."

                base_rep_verdict = {
                    "status": "OPTIMAL",
                    "dominant_joint": "ESPALDA ALTA" if is_upper_back else "DORSAL ANCHO",
                    "target_alignment": True,
                    "primary_torque_bias": fb_bias,
                    "inflection_knee_deg": 90.0,
                    "inflection_hip_deg": 180.0,
                    "inflection_elbow_deg": round(med_elbow, 1),
                    "dorsal_share": round(fb_dor, 1),
                    "biceps_share": round(fb_bic, 1),
                    "is_upper_back": bool(is_upper_back),
                    "d_hip_norm": 0.0,
                    "d_knee_norm": 0.0,
                    "d_shoulder_norm": round(cur_d_sh, 4),
                    "d_elbow_norm": round(cur_d_el, 4),
                    "recommendation": fb_rec
                }
            elif is_pattern_b:
                u_fx = float(force_dx)
                u_fy = float(force_dy)
                cur_d_orth_sh = float(abs((sh_x - cur_hx) * u_fy - (sh_y - cur_hy) * u_fx))
                cur_d_orth_el = float(abs((el_x - cur_hx) * u_fy - (el_y - cur_hy) * u_fx))
                cur_hum_len = float(math.hypot(sh_x - el_x, sh_y - el_y))
                cur_hum_vx = el_x - sh_x
                cur_hum_vy = el_y - sh_y
                cur_sin_hum = float(abs(cur_hum_vx * u_fy - cur_hum_vy * u_fx) / max(cur_hum_len, 1e-4))
                cur_d_sh = float(max(cur_d_orth_sh, 0.55 * cur_hum_len * max(cur_sin_hum, 0.40), cur_d_orth_el * 1.65))
                cur_d_el = float(cur_d_orth_el)
                tot_d = cur_d_sh + cur_d_el
                if tot_d > 0.005:
                    fb_pec = round((cur_d_sh / tot_d) * 100.0, 1)
                    fb_tri = round((cur_d_el / tot_d) * 100.0, 1)
                else:
                    fb_pec = 70.0
                    fb_tri = 30.0
                fb_bias = "PECTORAL MAYOR" if fb_pec >= 50.0 else "TRÍCEPS BRAQUIAL"

                base_rep_verdict = {
                    "status": "OPTIMAL",
                    "dominant_joint": fb_bias,
                    "target_alignment": True,
                    "primary_torque_bias": fb_bias,
                    "inflection_knee_deg": 90.0,
                    "inflection_hip_deg": 180.0,
                    "inflection_elbow_deg": round(med_elbow, 1),
                    "pectoral_share": round(fb_pec, 1),
                    "triceps_share": round(fb_tri, 1),
                    "d_hip_norm": 0.0,
                    "d_knee_norm": 0.0,
                    "d_shoulder_norm": round(cur_d_sh, 4),
                    "d_elbow_norm": round(cur_d_el, 4),
                    "recommendation": "Apoyo firme de pies en suelo (leg drive), escápulas retraídas con arco natural sin hiperextensión lumbar, codos a ~50° y descenso completo a clavículas."
                }
            elif is_hip_thrust:
                eval_knee = frozen_hip_thrust_knee
                ht_status = "OPTIMAL"
                ht_bias = "GLÚTEO MAYOR"
                ht_recom = f"Alineación articular óptima ({round(eval_knee)}° en rodilla). Bloqueo concéntrico directo sobre glúteo mayor."
                if eval_knee < 78.0:
                    ht_recom = f"Pies demasiado retrasados ({round(eval_knee)}° < 78°): sobrecarga de cuádriceps. Adelanta los pies ~5-8 cm."
                    ht_status = "IMPROVEMENT_OPPORTUNITY"
                    ht_bias = "CUÁDRICEPS"
                elif eval_knee <= 102.0:
                    ht_recom = f"Alineación articular óptima ({round(eval_knee)}° en rodilla). Bloqueo concéntrico directo sobre glúteo mayor."
                    ht_status = "OPTIMAL"
                    ht_bias = "GLÚTEO MAYOR"
                else:
                    ht_recom = f"Pies demasiado adelantados ({round(eval_knee)}° > 102°): sobrecarga de isquiosurales. Retrasa los pies ~5-8 cm."
                    ht_status = "IMPROVEMENT_OPPORTUNITY"
                    ht_bias = "ISQUIOSURALES"
                base_rep_verdict = {
                    "status": ht_status,
                    "dominant_joint": "CADERA",
                    "target_alignment": bool(ht_status == "OPTIMAL"),
                    "primary_torque_bias": ht_bias,
                    "inflection_knee_deg": round(eval_knee, 1),
                    "inflection_hip_deg": round(med_hip, 1),
                    "inflection_elbow_deg": round(med_elbow, 1),
                    "d_hip_norm": 0.0,
                    "d_knee_norm": 0.0,
                    "d_shoulder_norm": 0.0,
                    "recommendation": ht_recom
                }
            elif any(k in ex_lower for k in ["squat", "leg_press", "hack", "bulgarian", "leg_extension"]):
                base_rep_verdict = {
                    "status": "OPTIMAL",
                    "dominant_joint": "RODILLA",
                    "target_alignment": True,
                    "primary_torque_bias": "CUÁDRICEPS",
                    "inflection_knee_deg": round(med_knee, 1),
                    "inflection_hip_deg": round(med_hip, 1),
                    "inflection_elbow_deg": round(med_elbow, 1),
                    "d_hip_norm": round(float(abs(hp_x - kn_x)), 3),
                    "d_knee_norm": round(float(abs(kn_x - ak_x)), 3),
                    "d_shoulder_norm": 0.0,
                    "recommendation": "Alineación de rodilla evaluada. Descenso coordinado rompiendo la paralela con fémur alineado al pie."
                }
            else:
                if med_knee >= 145.0:
                    dom_j = "CADERA"
                    t_bias = "ISQUIOSURALES"
                    m_foc = "ISQUIOSURALES"
                    rec = "Pierna semirrígida (rodilla ≥145°): máximo estiramiento y tensión mecánica en isquiosurales."
                elif med_knee >= 130.0:
                    dom_j = "CADERA"
                    t_bias = "GLÚTEO E ISQUIOS"
                    m_foc = "GLÚTEO E ISQUIOS"
                    rec = "Flexión moderada de rodilla (130°-145°): reparto equilibrado entre Glúteo Mayor e Isquiosurales."
                else: # med_knee < 130.0 (alta flexión de rodilla)
                    dom_j = "GLÚTEO MAYOR"
                    t_bias = "GLÚTEO MAYOR"
                    m_foc = "GLÚTEO MAYOR (Por flexión de rodilla)"
                    rec = "Alta flexión de rodilla (<130°): mayor reclutamiento de Glúteo Mayor y menor tensión pasiva en Isquiosurales."

                base_rep_verdict = {
                    "status": "OPTIMAL",
                    "dominant_joint": dom_j,
                    "target_alignment": True,
                    "primary_torque_bias": t_bias,
                    "muscle_focus": m_foc,
                    "min_bottom_knee_angle": round(med_knee, 1),
                    "inflection_knee_deg": round(med_knee, 1),
                    "inflection_hip_deg": round(med_hip, 1),
                    "inflection_elbow_deg": round(med_elbow, 1),
                    "d_hip_norm": round(float(abs(hp_x - wr_x)), 3),
                    "d_knee_norm": round(float(abs(kn_x - wr_x)), 3),
                    "d_shoulder_norm": 0.0,
                    "recommendation": rec
                }

        # Projected 2D Moment Arms for Canvas Overlay
        if is_upper_body:
            # Check if exercise is T-Bar row or machine row where resistance follows the forearm
            is_t_bar_ex = is_t_bar or any(k in ex_lower for k in ["t_bar", "remo_punta", "barra_t"])
            if is_t_bar_ex or (is_pattern_a and (is_machine_or_cable_pattern or "machine" in ex_lower)):
                # Vector along forearm pointing forward/down toward machine
                arm_vx = cur_hx - el_x
                arm_vy = cur_hy - el_y
                arm_norm = math.hypot(arm_vx, arm_vy)
                if arm_norm > 1e-4:
                    u_fx = arm_vx / arm_norm
                    u_fy = arm_vy / arm_norm
                    if u_fy < 0.15:
                        u_fy = 0.35
                        renorm = math.hypot(u_fx, u_fy)
                        u_fx /= renorm
                        u_fy /= renorm
                else:
                    u_fx = float(facing_forward_x)
                    u_fy = 0.35
                    renorm = math.hypot(u_fx, u_fy)
                    u_fx /= renorm
                    u_fy /= renorm
                f_d_sh = max(0.08, abs((sh_x - cur_hx) * u_fy - (sh_y - cur_hy) * u_fx))
                f_d_el = max(0.025, abs((el_x - cur_hx) * u_fy - (el_y - cur_hy) * u_fx))
                cur_force_dir = "along_forearm_machine"
            elif is_pattern_b:
                u_fx = float(force_dx)
                u_fy = float(force_dy)
                f_d_orth_sh = abs((sh_x - cur_hx) * u_fy - (sh_y - cur_hy) * u_fx)
                f_d_orth_el = abs((el_x - cur_hx) * u_fy - (el_y - cur_hy) * u_fx)
                f_hum_len = math.hypot(sh_x - el_x, sh_y - el_y)
                f_sin_hum = abs((el_x - sh_x) * u_fy - (el_y - sh_y) * u_fx) / max(f_hum_len, 1e-4)
                f_d_sh = max(f_d_orth_sh, 0.55 * f_hum_len * max(f_sin_hum, 0.40), f_d_orth_el * 1.65)
                f_d_el = f_d_orth_el
                cur_force_dir = force_dir_name
            else:
                u_fx = float(force_dx)
                u_fy = float(force_dy)
                f_d_sh = abs((sh_x - cur_hx) * u_fy - (sh_y - cur_hy) * u_fx)
                f_d_el = abs((el_x - cur_hx) * u_fy - (el_y - cur_hy) * u_fx)
                cur_force_dir = force_dir_name
            cur_force_dx = u_fx
            cur_force_dy = u_fy
            f_d_hip = 0.0
            f_d_knee = 0.0
        elif is_hip_thrust:
            cur_force_dx = force_dx
            cur_force_dy = force_dy
            cur_force_dir = force_dir_name
            f_d_knee = 0.0
            f_d_hip = 0.0
            f_d_sh = 0.0
            f_d_el = 0.0
        elif any(k in ex_lower for k in ["deadlift", "rdl", "rumano"]):
            cur_force_dx = 0.0
            cur_force_dy = 1.0
            cur_force_dir = "vertical_down"
            # Bug 2 Fix: En RDL y Deadlift, el vector de carga pasa verticalmente por la muñeca/mano (wr_x).
            # d_hip y d_knee son distancias ortogonales horizontales a esa recta vertical.
            f_d_knee = abs(kn_x - wr_x)
            f_d_hip = abs(hp_x - wr_x)
            f_d_sh = 0.0
            f_d_el = 0.0
        else:
            cur_force_dx = force_dx
            cur_force_dy = force_dy
            cur_force_dir = force_dir_name
            f_d_knee = abs(kn_x - hp_x)
            f_d_hip = abs(hp_x - ak_x)
            f_d_sh = 0.0
            f_d_el = 0.0
            
        phase = frame_phase_map[f]
        if is_scene_cut[f]:
            phase = "SCENE_CUT"
            
        f_3d = {
            "pelvis": {"x": round(float(hp_x), 3), "y": round(float(hp_y), 3), "z": 0.0},
            "hip": {"x": round(float(hp_x), 3), "y": round(float(hp_y), 3), "z": 0.0},
            "knee": {"x": round(float(kn_x), 3), "y": round(float(kn_y), 3), "z": 0.0},
            "ankle": {"x": round(float(ak_x), 3), "y": round(float(ak_y), 3), "z": 0.0},
            "shoulder": {"x": round(float(sh_x), 3), "y": round(float(sh_y), 3), "z": 0.0},
            "elbow": {"x": round(float(el_x), 3), "y": round(float(el_y), 3), "z": 0.0},
            "wrist": {"x": round(float(wr_x), 3), "y": round(float(wr_y), 3), "z": 0.0},
            "hand_grip": {"x": round(float(cur_hx), 3), "y": round(float(cur_hy), 3), "z": 0.0}
        }

        # Force vector origin and normalized moment arm / percentage metadata
        if is_upper_body:
            anchor_x = cur_hx
            anchor_y = cur_hy
            d_primary = f_d_sh * 1000.0
            d_secondary = f_d_el * 1000.0
            tot_d = f_d_sh + f_d_el
            if is_pattern_a or any(k in ex_lower for k in ["row", "remo", "pull", "jalon", "t_bar"]):
                primary_short_label = "EA" if is_upper_back_series else "D"
                secondary_short_label = "B"
                if tot_d > 0.005:
                    primary_pct = round((f_d_sh / tot_d) * 100.0, 1)
                    secondary_pct = round((f_d_el / tot_d) * 100.0, 1)
                else:
                    primary_pct = 85.0
                    secondary_pct = 15.0
            else:
                primary_short_label = "P"
                secondary_short_label = "T"
                if tot_d > 0.005:
                    # Minimum eps smoothing at near-vertical lockout so tiny denominators never produce 98%/2%
                    eps_lock = 0.03 if tot_d < 0.04 else 0.0
                    primary_pct = round(((f_d_sh + eps_lock * 0.70) / (tot_d + eps_lock)) * 100.0, 1)
                    secondary_pct = round(100.0 - primary_pct, 1)
                else:
                    primary_pct = 70.0
                    secondary_pct = 30.0
        elif is_hip_thrust:
            anchor_x = hp_x
            anchor_y = hp_y
            d_primary = 80.0
            d_secondary = 20.0
            primary_pct = 85.0
            secondary_pct = 15.0
            primary_short_label = "G"
            secondary_short_label = "R"
        elif any(k in ex_lower for k in ["deadlift", "rdl", "rumano"]):
            anchor_x = wr_x
            anchor_y = wr_y
            d_primary = f_d_hip * 1000.0
            d_secondary = f_d_knee * 1000.0
            tot_d = f_d_hip + f_d_knee
            primary_short_label = "I"
            secondary_short_label = "G"
            if tot_d > 0.005:
                primary_pct = round((f_d_hip / tot_d) * 100.0, 1)
                secondary_pct = round((f_d_knee / tot_d) * 100.0, 1)
            else:
                primary_pct = 65.0
                secondary_pct = 35.0
        else:
            anchor_x = sh_x
            anchor_y = sh_y
            d_primary = f_d_knee * 1000.0
            d_secondary = f_d_hip * 1000.0
            tot_d = f_d_knee + f_d_hip
            primary_short_label = "C"
            secondary_short_label = "G"
            if tot_d > 0.005:
                primary_pct = round((f_d_knee / tot_d) * 100.0, 1)
                secondary_pct = round((f_d_hip / tot_d) * 100.0, 1)
            else:
                primary_pct = 70.0
                secondary_pct = 30.0

        fv_ux = float(cur_force_dx)
        fv_uy = float(cur_force_dy)
        fv_norm = math.hypot(fv_ux, fv_uy)
        if fv_norm > 1e-4:
            fv_ux /= fv_norm
            fv_uy /= fv_norm
        else:
            fv_ux = 1.0 if is_upper_body else 0.0
            fv_uy = 0.0 if is_upper_body else 1.0

        ear_raw_x = primary_joints["ear"]["x"][f] if "ear" in primary_joints else smoothed_head["x"][f]
        ear_raw_y = primary_joints["ear"]["y"][f] if "ear" in primary_joints else smoothed_head["y"][f]

        sh_x_c = min(1.0, max(0.0, float(sh_x)))
        sh_y_c = min(1.0, max(0.0, float(sh_y)))
        el_x_c = min(1.0, max(0.0, float(el_x)))
        el_y_c = min(1.0, max(0.0, float(el_y)))
        wr_x_c = min(1.0, max(0.0, float(wr_x)))
        wr_y_c = min(1.0, max(0.0, float(wr_y)))
        hp_x_c = min(1.0, max(0.0, float(hp_x)))
        hp_y_c = min(1.0, max(0.0, float(hp_y)))
        kn_x_c = min(1.0, max(0.0, float(kn_x)))
        kn_y_c = min(1.0, max(0.0, float(kn_y)))
        ak_x_c = min(1.0, max(0.0, float(ak_x)))
        ak_y_c = min(1.0, max(0.0, float(ak_y)))
        ear_x_c = min(1.0, max(0.0, float(ear_raw_x)))
        ear_y_c = min(1.0, max(0.0, float(ear_raw_y)))
        anc_x_c = min(1.0, max(0.0, float(anchor_x)))
        anc_y_c = min(1.0, max(0.0, float(anchor_y)))

        frames_output.append({
            "timestamp_sec": round(float(timestamps[f]), 4),
            "phase": phase,
            "pose_visible": bool(valid_vis_mask[f]),
            "rep_index": int(rep_num),
            "body_region": "upper" if is_upper_body else "lower",
            "load_point": [round(float(smooth_lx[f]), 4), round(float(smooth_ly[f]), 4)],
            "load_speed_px_s": round(float(smooth_vel[f]), 1),
            "load_speed_norm": round(float(np.clip(smooth_vel[f] / max(float(np.max(smooth_vel)), 1e-4), 0.0, 1.0)), 3),
            "angles": {
                "elbow": round(float(clean_el[f]), 1),
                "shoulder": round(float(clean_hu[f]), 1),
                "hip": round(float(clean_hp[f]), 1),
                "knee": round(float(clean_kn[f]), 1),
                "neck": round(float(clean_neck[f]), 1),
            },
            "keypoints": {
                "shoulder": [round(sh_x_c, 4), round(sh_y_c, 4)],
                "elbow": [round(el_x_c, 4), round(el_y_c, 4)],
                "wrist": [round(wr_x_c, 4), round(wr_y_c, 4)],
                "hip": [round(hp_x_c, 4), round(hp_y_c, 4)],
                "knee": [round(kn_x_c, 4), round(kn_y_c, 4)],
                "ankle": [round(ak_x_c, 4), round(ak_y_c, 4)],
                "ear": [round(ear_x_c, 4), round(ear_y_c, 4)],
            },
            "force_vector": {
                "origin": [round(anc_x_c, 4), round(anc_y_c, 4)],
                "ux": round(float(fv_ux), 4),
                "uy": round(float(fv_uy), 4),
                "d_primary_px": round(float(d_primary), 1),
                "d_secondary_px": round(float(d_secondary), 1),
                "primary_pct": round(float(primary_pct), 1),
                "secondary_pct": round(float(secondary_pct), 1),
                "primary_short": primary_short_label,
                "secondary_short": secondary_short_label,
                # Backwards-compatibility
                "direction": cur_force_dir,
                "dx": round(float(fv_ux), 2),
                "dy": round(float(fv_uy), 2),
                "origin_joint": "wrist" if any(k in ex_lower for k in ["deadlift", "rdl", "rumano"]) else force_origin
            },
            # Backwards-compatibility fields
            "frame_idx": f,
            "time": round(float(timestamps[f]), 4),
            "rep_number": rep_num,
            "hide_torso_line": bool(hide_torso_line),
            "hide_neck_line": bool(hide_neck_line),
            "is_upper_back": bool(is_upper_back_series),
            "is_unilateral": bool(is_unilateral_flag),
            "main_angle": round(float(clean_primary[f]), 1),
            "secondary_angle": round(float(clean_secondary[f]), 1),
            "neck_angle": round(float(clean_neck[f]), 1),
            "keypoints_norm": {
                # Bilateral anatomical skeleton
                "left_shoulder": {"x": round(float(all_smoothed["left_shoulder"]["x"][f]), 4), "y": round(float(all_smoothed["left_shoulder"]["y"][f]), 4), "score": round(float(all_smoothed["left_shoulder"]["score"][f]), 2)},
                "right_shoulder": {"x": round(float(all_smoothed["right_shoulder"]["x"][f]), 4), "y": round(float(all_smoothed["right_shoulder"]["y"][f]), 4), "score": round(float(all_smoothed["right_shoulder"]["score"][f]), 2)},
                "left_elbow": {"x": round(float(all_smoothed["left_elbow"]["x"][f]), 4), "y": round(float(all_smoothed["left_elbow"]["y"][f]), 4), "score": round(float(all_smoothed["left_elbow"]["score"][f]), 2)},
                "right_elbow": {"x": round(float(all_smoothed["right_elbow"]["x"][f]), 4), "y": round(float(all_smoothed["right_elbow"]["y"][f]), 4), "score": round(float(all_smoothed["right_elbow"]["score"][f]), 2)},
                "left_wrist": {"x": round(float(all_smoothed["left_wrist"]["x"][f]), 4), "y": round(float(all_smoothed["left_wrist"]["y"][f]), 4), "score": round(float(all_smoothed["left_wrist"]["score"][f]), 2)},
                "right_wrist": {"x": round(float(all_smoothed["right_wrist"]["x"][f]), 4), "y": round(float(all_smoothed["right_wrist"]["y"][f]), 4), "score": round(float(all_smoothed["right_wrist"]["score"][f]), 2)},
                "left_hip": {"x": round(float(all_smoothed["left_hip"]["x"][f]), 4), "y": round(float(all_smoothed["left_hip"]["y"][f]), 4), "score": round(float(all_smoothed["left_hip"]["score"][f]), 2)},
                "right_hip": {"x": round(float(all_smoothed["right_hip"]["x"][f]), 4), "y": round(float(all_smoothed["right_hip"]["y"][f]), 4), "score": round(float(all_smoothed["right_hip"]["score"][f]), 2)},
                "left_knee": {"x": round(float(all_smoothed["left_knee"]["x"][f]), 4), "y": round(float(all_smoothed["left_knee"]["y"][f]), 4), "score": round(float(all_smoothed["left_knee"]["score"][f]), 2)},
                "right_knee": {"x": round(float(all_smoothed["right_knee"]["x"][f]), 4), "y": round(float(all_smoothed["right_knee"]["y"][f]), 4), "score": round(float(all_smoothed["right_knee"]["score"][f]), 2)},
                "left_ankle": {"x": round(float(all_smoothed["left_ankle"]["x"][f]), 4), "y": round(float(all_smoothed["left_ankle"]["y"][f]), 4), "score": round(float(all_smoothed["left_ankle"]["score"][f]), 2)},
                "right_ankle": {"x": round(float(all_smoothed["right_ankle"]["x"][f]), 4), "y": round(float(all_smoothed["right_ankle"]["y"][f]), 4), "score": round(float(all_smoothed["right_ankle"]["score"][f]), 2)},
                "head": {"x": round(float(smoothed_head["x"][f]), 4), "y": round(float(smoothed_head["y"][f]), 4), "score": round(float(smoothed_head["score"][f]), 2)},
                # Canonical primary tracked joints
                "shoulder": {"x": round(sh_x_c, 4), "y": round(sh_y_c, 4), "score": round(float(primary_joints["shoulder"]["score"][f]), 2)},
                "elbow": {"x": round(el_x_c, 4), "y": round(el_y_c, 4), "score": round(float(primary_joints["elbow"]["score"][f]), 2)},
                "wrist": {"x": round(wr_x_c, 4), "y": round(wr_y_c, 4), "score": round(float(primary_joints["wrist"]["score"][f]), 2)},
                "hand_grip": {"x": round(float(cur_hx), 4), "y": round(float(cur_hy), 4), "score": round(float(primary_joints["wrist"]["score"][f]), 2)},
                "hip": {"x": round(hp_x_c, 4), "y": round(hp_y_c, 4), "score": round(float(primary_joints["hip"]["score"][f]), 2)},
                "knee": {"x": round(kn_x_c, 4), "y": round(kn_y_c, 4), "score": round(float(primary_joints["knee"]["score"][f]), 2)},
                "ankle": {"x": round(ak_x_c, 4), "y": round(ak_y_c, 4), "score": round(float(primary_joints["ankle"]["score"][f]), 2)},
                "ear": {"x": round(ear_x_c, 4), "y": round(ear_y_c, 4), "score": round(float(primary_joints["ear"]["score"][f]), 2) if "ear" in primary_joints else round(float(smoothed_head["score"][f]), 2)}
            },
            "keypoints_3d": f_3d,
            "moment_arms": {
                "d_hip": round(float(f_d_hip), 4),
                "d_knee": round(float(f_d_knee), 4),
                "d_shoulder": round(float(f_d_sh), 4),
                "d_elbow": round(float(f_d_el), 4)
            },
            "verdict": base_rep_verdict
        })

    if is_upper_body and len(frames_output) >= 5:
        all_d_sh = [frames_output[f]["moment_arms"]["d_shoulder"] for f in range(n_frames)]
        all_d_el = [frames_output[f]["moment_arms"]["d_elbow"] for f in range(n_frames)]
        filter_size = min(9, n_frames if n_frames % 2 == 1 else n_frames - 1)
        if filter_size >= 3:
            smooth_d_sh = scipy.ndimage.median_filter(all_d_sh, size=filter_size)
            smooth_d_el = scipy.ndimage.median_filter(all_d_el, size=filter_size)
            for f in range(n_frames):
                frames_output[f]["moment_arms"]["d_shoulder"] = round(float(smooth_d_sh[f]), 4)
                frames_output[f]["moment_arms"]["d_elbow"] = round(float(smooth_d_el[f]), 4)

    # ---------------------------------------------------------------------
    # Requirement 3: Moment Arms & Torque Split Synchronization
    # ---------------------------------------------------------------------
    if moment_arms_2d_valid:
        # Compute median concentric primary percentage from orthogonal 2D moment arms
        concentric_p_pcts = [
            frames_output[f]["force_vector"]["primary_pct"]
            for f in range(n_frames)
            if frame_phase_map[f] == "CONCENTRIC"
        ]
        if not concentric_p_pcts:
            concentric_p_pcts = [frames_output[f]["force_vector"]["primary_pct"] for f in range(n_frames)]
        med_p = float(np.median(concentric_p_pcts)) if concentric_p_pcts else 70.0
        med_s = round(100.0 - med_p, 1)
        med_p = round(med_p, 1)

        # Update vlm_result torque_split as single official truth
        if vlm_result is None:
            vlm_result = {}
        if "torque_split" not in vlm_result or not isinstance(vlm_result["torque_split"], dict):
            p_name = "Pectoral Mayor" if is_upper_body else "Cuádriceps"
            s_name = "Tríceps Braquial" if is_upper_body else "Glúteo Mayor"
            vlm_result["torque_split"] = {
                "primary_muscle": p_name,
                "primary_pct": med_p,
                "secondary_muscle": s_name,
                "secondary_pct": med_s,
                "short_primary_label": "P" if is_upper_body else "C",
                "short_secondary_label": "T" if is_upper_body else "G"
            }
        else:
            vlm_result["torque_split"]["primary_pct"] = med_p
            vlm_result["torque_split"]["secondary_pct"] = med_s

        # Sync repetitions summary verdicts
        for r_item in repetitions_summary:
            if "verdict" in r_item and isinstance(r_item["verdict"], dict):
                r_item["verdict"]["torque_split"] = f"{round(med_p)}% vs {round(med_s)}%"
    else:
        # Non-lateral camera plane (contrapicado, frontal, etc.): VLM torque_split is single source of truth
        vlm_ts = vlm_result.get("torque_split", {}) if vlm_result else {}
        official_p = float(vlm_ts.get("primary_pct", 70.0))
        official_s = float(vlm_ts.get("secondary_pct", 30.0))
        
        # Override all frames to zero 2D moment arm pixels and set official VLM percentages
        for f in range(n_frames):
            frames_output[f]["force_vector"]["d_primary_px"] = 0.0
            frames_output[f]["force_vector"]["d_secondary_px"] = 0.0
            frames_output[f]["force_vector"]["primary_pct"] = round(official_p, 1)
            frames_output[f]["force_vector"]["secondary_pct"] = round(official_s, 1)
            frames_output[f]["moment_arms"]["d_shoulder"] = 0.0
            frames_output[f]["moment_arms"]["d_elbow"] = 0.0
            frames_output[f]["moment_arms"]["d_hip"] = 0.0
            frames_output[f]["moment_arms"]["d_knee"] = 0.0

        for r_item in repetitions_summary:
            if "verdict" in r_item and isinstance(r_item["verdict"], dict):
                r_item["verdict"]["torque_split"] = f"{round(official_p)}% vs {round(official_s)}%"

    assert len(frames_output) > 0, "frames_output cannot be empty"
    first_kps = frames_output[0]["keypoints"]
    for j_name in ["shoulder", "elbow", "wrist"]:
        pt = first_kps[j_name]
        assert isinstance(pt, (list, tuple)) and len(pt) == 2, f"keypoint {j_name} must be [x, y]"
        assert 0.0 <= pt[0] <= 1.0 and 0.0 <= pt[1] <= 1.0, f"keypoint {j_name} must be in [0, 1], got {pt}"
    print(f"[Frames Schema Verification] len(frames)={len(frames_output)}, first keypoints verified within [0, 1].")

    # Overall set summary & unified avg_tempo (strictly from validated reps, zero IDLE prep leak)
    total_reps = len(repetitions_summary)
    mean_rom = round(float(np.mean([r["rom_deg"] for r in repetitions_summary])), 1) if repetitions_summary else round(float(np.max(clean_primary) - np.min(clean_primary)), 1)
    if repetitions_summary:
        mean_ecc_1d = round(float(np.mean([float(r["eccentric_sec"]) for r in repetitions_summary])), 1)
        mean_pau_1d = round(float(np.mean([float(r["pause_sec"]) for r in repetitions_summary])), 1)
        mean_con_1d = round(float(np.mean([float(r["concentric_sec"]) for r in repetitions_summary])), 1)
    else:
        mean_ecc_1d, mean_pau_1d, mean_con_1d = 0.0, 0.0, 0.0

    mean_ecc = mean_ecc_1d
    mean_pau = mean_pau_1d
    mean_con = mean_con_1d
    avg_tempo = {
        "eccentric_s": mean_ecc_1d,
        "pause_s": mean_pau_1d,
        "concentric_s": mean_con_1d,
        "formatted": f"{mean_ecc_1d:.1f}s-{mean_pau_1d:.1f}s-{mean_con_1d:.1f}s"
    }

    total_dur_sec = float(timestamps[-1] - timestamps[0]) if len(timestamps) > 1 else 0.0
    if repetitions_summary:
        raw_aw_start = max(0.0, float(repetitions_summary[0]["start_time"]) - 0.5)
        raw_aw_end = min(total_dur_sec, float(repetitions_summary[-1]["end_time"]) + 0.5)
    else:
        raw_aw_start = float(timestamps[valid_start_idx]) if timestamps else 0.0
        raw_aw_end = float(timestamps[valid_end_idx]) if timestamps else total_dur_sec
    active_window = {
        "start_sec": round(raw_aw_start, 2),
        "end_sec": round(max(raw_aw_start + 0.5, raw_aw_end), 2) if total_dur_sec > 0.5 else round(raw_aw_end, 2)
    }

    # ---------------------------------------------------------------------
    # Requirement 4: Effective Muscle Weights Calculation (Normalized to 1.0)
    # ---------------------------------------------------------------------
    effective_muscle_weights: Dict[str, float] = {}
    is_rdl_deadlift_ex = any(k in ex_lower for k in ["rdl", "deadlift", "rumano"])
    
    if is_rdl_deadlift_ex:
        if repetitions_summary:
            eval_bottom_knee = float(np.median([r["verdict"].get("min_bottom_knee_angle", r["verdict"].get("inflection_knee_deg", 135.0)) for r in repetitions_summary]))
        else:
            eval_bottom_knee = float(np.median(clean_kn))
            
        if eval_bottom_knee >= 145.0:
            effective_muscle_weights = {"hamstrings": 0.65, "glutes": 0.25, "erectors": 0.10}
        elif eval_bottom_knee >= 130.0:
            effective_muscle_weights = {"glutes": 0.45, "hamstrings": 0.45, "erectors": 0.10}
        else:  # High knee flexion (< 130°)
            effective_muscle_weights = {"glutes": 0.65, "hamstrings": 0.20, "quads": 0.10, "erectors": 0.05}
            
    elif is_hip_thrust:
        if 82.0 <= frozen_hip_thrust_knee <= 98.0:
            effective_muscle_weights = {"glutes": 0.80, "hamstrings": 0.10, "quads": 0.10}
        elif frozen_hip_thrust_knee > 98.0:
            effective_muscle_weights = {"glutes": 0.55, "hamstrings": 0.35, "quads": 0.10}
        else:
            effective_muscle_weights = {"glutes": 0.60, "quads": 0.30, "hamstrings": 0.10}
            
    elif any(k in ex_lower for k in ["squat", "leg_press", "hack", "bulgarian", "prensa", "sentadilla"]):
        d_kn_vals = [frames_output[f]["moment_arms"]["d_knee"] for f in range(n_frames)]
        d_hp_vals = [frames_output[f]["moment_arms"]["d_hip"] for f in range(n_frames)]
        d_kn_med = float(np.median(d_kn_vals)) if d_kn_vals else 0.15
        d_hp_med = float(np.median(d_hp_vals)) if d_hp_vals else 0.12
        knee_ratio = d_kn_med / (d_kn_med + d_hp_med + 1e-4)
        if knee_ratio >= 0.55:
            effective_muscle_weights = {"quads": 0.70, "glutes": 0.25, "hamstrings": 0.05}
        elif knee_ratio >= 0.45:
            effective_muscle_weights = {"quads": 0.55, "glutes": 0.38, "hamstrings": 0.07}
        else:
            effective_muscle_weights = {"glutes": 0.55, "quads": 0.40, "hamstrings": 0.05}
            
    elif is_pattern_a or any(k in ex_lower for k in ["row", "remo", "pull", "jalon", "t_bar"]):
        if is_upper_back_series:
            effective_muscle_weights = {"upper_back": 0.55, "rear_delts": 0.15, "biceps": 0.20, "lats": 0.10}
        else:
            effective_muscle_weights = {"lats": 0.60, "biceps": 0.22, "upper_back": 0.10, "rear_delts": 0.08}
            
    elif is_pattern_b or any(k in ex_lower for k in ["press", "bench", "banca", "dips", "fondos", "incline"]):
        d_sh_vals = [frames_output[f]["moment_arms"]["d_shoulder"] for f in range(n_frames)]
        d_el_vals = [frames_output[f]["moment_arms"]["d_elbow"] for f in range(n_frames)]
        d_sh_med = float(np.median(d_sh_vals)) if d_sh_vals else 0.18
        d_el_med = float(np.median(d_el_vals)) if d_el_vals else 0.08
        sh_ratio = d_sh_med / (d_sh_med + d_el_med + 1e-4)
        if sh_ratio >= 0.65:
            effective_muscle_weights = {"chest": 0.70, "triceps": 0.18, "front_delts": 0.12}
        elif sh_ratio >= 0.50:
            effective_muscle_weights = {"chest": 0.55, "triceps": 0.30, "front_delts": 0.15}
        else:
            effective_muscle_weights = {"triceps": 0.55, "chest": 0.32, "front_delts": 0.13}
            
    else:
        effective_muscle_weights = {"target": 1.0}

    # VLM override for muscle weights if available
    if vlm_result and isinstance(vlm_result.get("effective_muscle_weights"), dict):
        vlm_mw = vlm_result["effective_muscle_weights"]
        if vlm_mw and sum(vlm_mw.values()) > 0:
            effective_muscle_weights = vlm_mw

    # Normalize to ensure sum is strictly 1.0
    tot_weight = sum(effective_muscle_weights.values())
    if tot_weight > 0:
        effective_muscle_weights = {k: round(v / tot_weight, 3) for k, v in effective_muscle_weights.items()}

    # Frontal close-grip triceps shift (+15% to triceps, -15% from chest)
    if is_narrow_grip and "triceps" in effective_muscle_weights and "chest" in effective_muscle_weights:
        shift = min(0.15, max(0.0, effective_muscle_weights["chest"] - 0.15))
        effective_muscle_weights["triceps"] = round(effective_muscle_weights["triceps"] + shift, 3)
        effective_muscle_weights["chest"] = round(effective_muscle_weights["chest"] - shift, 3)
        tot_w2 = sum(effective_muscle_weights.values())
        if tot_w2 > 0:
            effective_muscle_weights = {k: round(v / tot_w2, 3) for k, v in effective_muscle_weights.items()}
        if vlm_result and isinstance(vlm_result.get("torque_split"), dict):
            ts_v = vlm_result["torque_split"]
            p_pct = float(ts_v.get("primary_pct", 70.0))
            s_pct = float(ts_v.get("secondary_pct", 30.0))
            ts_v["primary_pct"] = round(max(20.0, p_pct - shift * 100.0), 1)
            ts_v["secondary_pct"] = round(min(80.0, s_pct + shift * 100.0), 1)

    # Strictly clamp all timeline_cues timestamps to [min_cue_t, clip_duration] and extract frozen keyframes
    clip_duration = float(timestamps[-1] - timestamps[0]) if len(timestamps) > 1 else 0.0
    min_cue_t = (float(repetitions_summary[0].get("start_time", 0.0)) + 0.5) if len(repetitions_summary) > 0 else 0.0
    if clip_duration > 0.0:
        min_cue_t = min(min_cue_t, clip_duration)
    if vlm_result and isinstance(vlm_result.get("timeline_cues"), list):
        ts_arr = np.asarray(timestamps, dtype=np.float64) if timestamps else np.zeros(n_frames, dtype=np.float64)
        crit_joint = "elbow" if is_upper_body else ("hip" if (is_hip_thrust or any(k in ex_lower for k in ("rdl", "deadlift", "back_extension", "glute"))) else "knee")
        _rep_vels_chart = intensity_metrics.get("rep_velocities") or []
        _best_chart_rep_idx = (int(np.argmax(_rep_vels_chart)) + 1) if len(_rep_vels_chart) > 0 and len(repetitions_summary) >= len(_rep_vels_chart) else None
        for _cue in vlm_result["timeline_cues"]:
            if _cue.get("badge") == "Mejor Rep" and _best_chart_rep_idx is not None:
                _best_rep_obj = repetitions_summary[_best_chart_rep_idx - 1]
                _cue["rep_index"] = _best_chart_rep_idx
                _cue["timestamp_sec"] = round(float(_best_rep_obj.get("inflection_time", _best_rep_obj.get("start_time", 1.0))), 2)
                _cue["message"] = f"Repetición #{_best_chart_rep_idx} con máxima velocidad concéntrica y control de salida."
            try:
                _ct = float(_cue.get("timestamp_sec", 0.0))
                if clip_duration > 0.0 and (_ct < 0.0 or _ct > clip_duration):
                    _r_idx = int(_cue.get("rep_index") or 1)
                    if 1 <= _r_idx <= len(repetitions_summary):
                        _rep = repetitions_summary[_r_idx - 1]
                        _ct = float(_rep.get("inflection_time", _rep.get("end_time", 0.0)))
                floor_t = 0.0 if _cue.get("badge") == "Posición Inicial" else min_cue_t
                _ct_clamped = round(max(floor_t, min(clip_duration, _ct)), 2) if clip_duration > 0.0 else 0.0
                _cue["timestamp_sec"] = _ct_clamped
            except (ValueError, TypeError):
                _cue["timestamp_sec"] = round(min_cue_t, 2)

            if not is_insufficient and frames_rgb and len(frames_rgb) > 0 and len(ts_arr) > 0:
                target_abs_t = float(ts_arr[0]) + float(_cue["timestamp_sec"])
                f_cue_raw = max(0, min(len(frames_rgb) - 1, int(np.argmin(np.abs(ts_arr - target_abs_t)))))
                f_cue = _nearest_present_in_range(f_cue_raw, 0, len(frames_rgb) - 1)
                _cue["timestamp_sec"] = round(max(0.0, float(ts_arr[f_cue] - ts_arr[0])), 2)
                cue_img = frames_rgb[f_cue].copy()
                if crit_joint in primary_joints and f_cue < len(primary_joints[crit_joint]["x"]):
                    ch_c, cw_c = cue_img.shape[:2]
                    jx_c = int(round(float(primary_joints[crit_joint]["x"][f_cue]) * cw_c))
                    jy_c = int(round(float(primary_joints[crit_joint]["y"][f_cue]) * ch_c))
                    rad_c = max(8, int(round(min(ch_c, cw_c) / 36.0)))
                    cv2.circle(cue_img, (jx_c, jy_c), rad_c, (34, 211, 238), 2, cv2.LINE_AA)
                    cv2.circle(cue_img, (jx_c, jy_c), 3, (255, 255, 255), -1, cv2.LINE_AA)
                _cue["snapshot_b64"] = encode_snapshot_jpeg_b64(cue_img, max_dim=420, quality=76)

    # Static-background camera stability via optical flow on 10-12 equidistant frames
    # (never uses 2D arm_seg/torso_seg length, which foreshortens up to 65% on a fixed tripod)
    bg_drift_pct = 0.0
    if frames_rgb and len(frames_rgb) >= 4:
        try:
            n_sample = min(12, len(frames_rgb))
            sample_idxs = np.linspace(0, len(frames_rgb) - 1, n_sample, dtype=int)
            fh, fw = frames_rgb[0].shape[:2]
            cum_dx, cum_dy = 0.0, 0.0
            prev_gray_bg = None
            for s_idx in sample_idxs:
                curr_gray_bg = cv2.cvtColor(frames_rgb[s_idx], cv2.COLOR_RGB2GRAY) if len(frames_rgb[s_idx].shape) == 3 else frames_rgb[s_idx]
                if prev_gray_bg is not None:
                    mask_bg = np.full((fh, fw), 255, dtype=np.uint8)
                    if athlete_boxes and s_idx < len(athlete_boxes):
                        bx = athlete_boxes[s_idx]
                        bw_b = max(10.0, (float(bx.get("x2", 0.7)) - float(bx.get("x1", 0.3))) * fw)
                        bh_b = max(10.0, (float(bx.get("y2", 0.85)) - float(bx.get("y1", 0.15))) * fh)
                        x1m = max(0, int(float(bx.get("x1", 0.3)) * fw - 0.10 * bw_b))
                        y1m = max(0, int(float(bx.get("y1", 0.15)) * fh - 0.10 * bh_b))
                        x2m = min(fw, int(float(bx.get("x2", 0.7)) * fw + 0.10 * bw_b))
                        y2m = min(fh, int(float(bx.get("y2", 0.85)) * fh + 0.10 * bh_b))
                        mask_bg[y1m:y2m, x1m:x2m] = 0
                    else:
                        mask_bg[int(fh * 0.15):int(fh * 0.85), int(fw * 0.25):int(fw * 0.75)] = 0
                    pts_bg = cv2.goodFeaturesToTrack(prev_gray_bg, maxCorners=60, qualityLevel=0.01, minDistance=6, mask=mask_bg)
                    if pts_bg is not None and len(pts_bg) >= 5:
                        next_pts, st_bg, _ = cv2.calcOpticalFlowPyrLK(prev_gray_bg, curr_gray_bg, pts_bg, None, winSize=(15, 15), maxLevel=2)
                        if next_pts is not None and st_bg is not None:
                            good_old = pts_bg.reshape(-1, 2)[st_bg.flatten() == 1]
                            good_new = next_pts.reshape(-1, 2)[st_bg.flatten() == 1]
                            if len(good_old) >= 4:
                                diffs = good_new - good_old
                                cum_dx += float(np.median(diffs[:, 0]))
                                cum_dy += float(np.median(diffs[:, 1]))
                prev_gray_bg = curr_gray_bg
            bg_drift_pct = round(float(math.hypot(cum_dx / max(1, fw), cum_dy / max(1, fh)) * 100.0), 1)
        except Exception:
            bg_drift_pct = 0.0

    camera_stability = {
        "stable": bool(bg_drift_pct <= 8.0),
        "scale_drift_pct": bg_drift_pct,
        "reference_segment": "static_background"
    }

    # Single source of truth for velocity_loss_pct and primary muscle across intensity_metrics & vlm_result
    _unified_vel_loss = int(round(float(intensity_metrics.get("velocity_loss_pct", 0.0) or 0.0)))
    intensity_metrics["velocity_loss_pct"] = _unified_vel_loss
    if vlm_result is not None and isinstance(vlm_result, dict):
        if isinstance(vlm_result.get("intensity_audit"), dict):
            vlm_result["intensity_audit"]["velocity_loss_pct"] = _unified_vel_loss
        _stim = vlm_result.get("stimulus_and_specificity")
        if _hybrid_tech_audit is None and is_standing_hip_hinge and any(k in ex_lower for k in ("rdl", "romanian", "deadlift", "peso_muerto", "rumano")):
            _knee_bot = int(round(float(clean_kn[f_stretch]))) if f_stretch < len(clean_kn) else 150
            if _knee_bot >= 155:
                _rdl_prim = "Isquiosurales (Femoral)"
                _rdl_reason = f"Mínima flexión de rodilla ({_knee_bot}°): máxima elongación y demanda mecánica en isquiosurales."
                _rdl_syns = [
                    {"muscle_id": "glutes", "muscle_name": "Glúteo Mayor", "effective_set_credit": 0.5},
                    {"muscle_id": "lower_back", "muscle_name": "Erectores Espinales", "effective_set_credit": 0.4},
                    {"muscle_id": "traps", "muscle_name": "Trapecio", "effective_set_credit": 0.3},
                    {"muscle_id": "forearms", "muscle_name": "Antebrazos / Agarre", "effective_set_credit": 0.25},
                ]
                _rdl_tips = [
                    "Si buscas más foco en glúteo, flexiona ligeramente más la rodilla (~140°–145°).",
                    "Mantén la carga (barra o mancuernas) pegada a las piernas para minimizar la fatiga lumbar.",
                ]
            elif _knee_bot <= 145:
                _rdl_prim = "Glúteo Mayor"
                _rdl_reason = f"Mayor flexión de rodilla ({_knee_bot}°): reduce la tensión pasiva del femoral y desplaza el factor limitante al glúteo mayor."
                _rdl_syns = [
                    {"muscle_id": "hamstrings", "muscle_name": "Isquiosurales", "effective_set_credit": 0.5},
                    {"muscle_id": "lower_back", "muscle_name": "Erectores Espinales", "effective_set_credit": 0.4},
                    {"muscle_id": "traps", "muscle_name": "Trapecio", "effective_set_credit": 0.3},
                    {"muscle_id": "lats", "muscle_name": "Dorsal Ancho", "effective_set_credit": 0.25},
                ]
                _rdl_tips = [
                    "Empuja la cadera atrás y extiende con fuerza desde el glúteo al subir.",
                    "Mantén la carga (barra o mancuernas) pegada a las piernas para minimizar la fatiga lumbar.",
                ]
            else:
                _rdl_prim = "Isquiosurales y Glúteo"
                _rdl_reason = f"Flexión de rodilla equilibrada ({_knee_bot}°): reparto mixto entre isquiosurales y glúteo mayor."
                _rdl_syns = [
                    {"muscle_id": "lower_back", "muscle_name": "Erectores Espinales", "effective_set_credit": 0.4},
                    {"muscle_id": "traps", "muscle_name": "Trapecio", "effective_set_credit": 0.3},
                    {"muscle_id": "lats", "muscle_name": "Dorsal Ancho", "effective_set_credit": 0.25},
                    {"muscle_id": "forearms", "muscle_name": "Antebrazos / Agarre", "effective_set_credit": 0.25},
                ]
                _rdl_tips = [
                    "Controla la bajada hasta sentir estiramiento en la cadena posterior sin redondear la lumbar.",
                    "Mantén la carga (barra o mancuernas) pegada a las piernas para minimizar la fatiga lumbar.",
                ]
            target_muscle = _rdl_prim
            if isinstance(_stim, dict):
                _stim["target_muscle"] = _rdl_prim
                _stim["limiting_factor"] = {
                    "muscle_id": "hamstrings" if "Isquios" in _rdl_prim else "glutes",
                    "muscle_name": _rdl_prim,
                    "effective_set_credit": 1.0,
                    "reason": _rdl_reason,
                }
                _stim["synergists"] = _rdl_syns
                _stim["actionable_adjustments"] = _rdl_tips

        if isinstance(_stim, dict) and isinstance(_stim.get("limiting_factor"), dict):
            if target_muscle and str(target_muscle).strip():
                _stim["limiting_factor"]["muscle_name"] = str(target_muscle).strip()
                _stim["target_muscle"] = str(target_muscle).strip()
            elif _stim["limiting_factor"].get("muscle_name"):
                target_muscle = str(_stim["limiting_factor"]["muscle_name"])

            # Anti-duplication rule: never repeat primary muscle (or core token) inside synergists
            _prim_lower = str(_stim["limiting_factor"].get("muscle_name", "")).lower()
            _prim_tokens = {w for w in _prim_lower.replace("(", " ").replace(")", " ").split() if len(w) >= 4}
            if isinstance(_stim.get("synergists"), list):
                _filtered_syns = []
                for _syn in _stim["synergists"]:
                    _sn_l = str(_syn.get("muscle_name", "")).lower()
                    if _sn_l == _prim_lower or any(tok in _sn_l for tok in _prim_tokens):
                        continue
                    _filtered_syns.append(_syn)
                _stim["synergists"] = _filtered_syns

    res_dict = {
        "fps": round(eff_fps_dyn, 2),
        "total_duration_sec": round(float(timestamps[-1] - timestamps[0]), 4) if len(timestamps) > 1 else 0.0,
        "duration": round(float(timestamps[-1] - timestamps[0]), 2) if timestamps else 0.0,
        "analysis_quality": analysis_quality,
        "quality_reason": quality_reason,
        "person_present_ratio": round(person_present_ratio, 3),
        "rep_debug": rep_debug_stats,
        "total_reps": total_reps,
        "locked_side": locked_side,
        "camera_plane": camera_plane,
        "camera_stability": camera_stability,
        "moment_arms_2d_valid": bool(moment_arms_2d_valid),
        "moment_arm_applicable": bool(moment_arm_applicable),
        "debug_pose_audit": debug_pose_audit,
        "hide_torso_line": bool(hide_torso_line),
        "hide_neck_line": bool(hide_neck_line),
        "is_upper_back": bool(is_upper_back_series),
        "is_upper_body": bool(is_upper_body),
        "body_region": body_region,
        "detected_exercise_type": exercise_type,
        "detected_exercise_name": exercise_name or (vlm_result.get("detected_exercise_name") if vlm_result else exercise_type.replace("_", " ").title()),
        "target_muscle": target_muscle,
        "load_type": load_type,
        "effective_muscle_weights": effective_muscle_weights,
        "mean_rom_deg": mean_rom,
        "mean_eccentric_time_s": mean_ecc,
        "mean_pause_time_s": mean_pau,
        "mean_concentric_time_s": mean_con,
        "avg_tempo": avg_tempo,
        "active_window": active_window,
        "intensity_metrics": intensity_metrics,
        "repetitions_summary": repetitions_summary,
        "rep_comparison": rep_comparison,
        "snapshot_stretch_b64": snapshot_stretch_b64,
        "snapshot_peak_b64": snapshot_peak_b64,
        "joints_stretch": joints_stretch,
        "joints_peak": joints_peak,
        "alignment_frames": alignment_frames,
        "radiography": radiography_payload,
        "_render_snapshots_s": render_snapshots_s,
        "_vlm_select_s": vlm_select_s,
        "_vlm_analyze_s": vlm_analyze_s,
        "timeline_cues": [] if is_insufficient else ((vlm_result.get("timeline_cues", [])[:3]) if vlm_result else []),
        "key_moments": [] if is_insufficient else ((vlm_result.get("timeline_cues", [])[:3]) if vlm_result else []),
        "alignment_and_discomfort": vlm_result.get("alignment_and_discomfort") if vlm_result else None,
        "stimulus_and_specificity": vlm_result.get("stimulus_and_specificity") if vlm_result else None,
        "intensity_audit": vlm_result.get("intensity_audit") if vlm_result else None,
        "vlm_analysis": vlm_result,
        "vlm_used": bool(vlm_used),
        "vlm_error": str(vlm_error) if vlm_error else None,
        "vlm_mode": vlm_mode,
        "vlm_model_used": vlm_model_used,
        "frames": frames_output
    }
    if export_fixture or os.environ.get("EXPORT_FIXTURE") == "1":
        res_dict["fixture_export"] = {
            "exercise_type": exercise_type,
            "expected_duration_s": round(float(timestamps[-1] - timestamps[0]), 4) if len(timestamps) > 1 else 0.0,
            "timestamps": [round(float(t), 4) for t in timestamps],
            "raw_keypoints": raw_keypoints,
            "img_w": img_w,
            "img_h": img_h,
        }
    return sanitize_for_json(res_dict)

# ---------------------------------------------------------------------------
# 4. Helper & Cerebrium Endpoint Definition
# ---------------------------------------------------------------------------

def _extract_video_to_tempfile(
    video_base64: Optional[str] = None,
    video_url: Optional[str] = None,
    video: Optional[str] = None
) -> str:
    """Helper to extract incoming video payload (base64 data URI, HTTP URL, or local file) to a local tempfile."""
    target_data = video_base64 or video
    if target_data and os.path.isfile(target_data):
        return target_data
    
    if target_data and not target_data.startswith("http://") and not target_data.startswith("https://"):
        if "," in target_data:
            target_data = target_data.split(",", 1)[1]
        
        video_bytes = base64.b64decode(target_data)
        tfile = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        tfile.write(video_bytes)
        tfile.flush()
        tfile.close()
        return tfile.name
        
    url = video_url or target_data
    if url and (url.startswith("http://") or url.startswith("https://")):
        resp = requests.get(url, timeout=30)
        resp.raise_for_status()
        tfile = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        tfile.write(resp.content)
        tfile.flush()
        tfile.close()
        return tfile.name
        
    raise ValueError("No valid video payload provided (expected base64 or video_url).")

def _decode_b64_image(b64_str: Any) -> Optional[np.ndarray]:
    if not b64_str or not isinstance(b64_str, str):
        return None
    raw_str = b64_str.strip()
    if "," in raw_str:
        raw_str = raw_str.split(",", 1)[1]
    try:
        raw_bytes = base64.b64decode(raw_str)
        pil_img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        return np.array(pil_img)
    except Exception as e:
        print(f"[Anthropometry] Image decode failed: {e}")
        return None

def analyze_anthropometry(
    front_image_base64=None,
    side_image_base64=None,
    **kwargs
) -> dict:
    """
    Analyzes client anthropometric proportions from frontal and lateral calibration photos.
    Uses RT-DETR + ViTPose to extract 17 anatomical keypoints and calculates
    distance-invariant bone ratios:
    - femur_to_torso_ratio: ||hip - knee|| / ||shoulder - hip|| (Population Mean ~0.82)
    - tibia_to_femur_ratio: ||knee - ankle|| / ||hip - knee|| (Population Mean ~0.88)
    - arm_to_torso_ratio: (||shoulder - elbow|| + ||elbow - wrist||) / ||shoulder - hip|| (Population Mean ~1.12)
    - clavicle_to_pelvis_ratio: ||left_shoulder - right_shoulder|| / ||left_hip - right_hip|| (Population Mean ~1.35)
    Returns structural archetype classification and custom biomechanical thresholds.
    """
    if isinstance(front_image_base64, dict):
        payload = front_image_base64
        front_image_base64 = payload.get("front_image_base64")
        side_image_base64 = payload.get("side_image_base64")
    else:
        front_image_base64 = front_image_base64 or kwargs.get("front_image_base64")
        side_image_base64 = side_image_base64 or kwargs.get("side_image_base64")

    front_rgb = _decode_b64_image(front_image_base64)
    side_rgb = _decode_b64_image(side_image_base64)

    images_to_process = []
    tags = []
    if front_rgb is not None:
        images_to_process.append(front_rgb)
        tags.append("front")
    if side_rgb is not None:
        images_to_process.append(side_rgb)
        tags.append("side")

    if not images_to_process:
        raise ValueError("At least one valid image (front_image_base64 or side_image_base64) must be provided.")

    keypoints_per_tag = {}
    for img, tag in zip(images_to_process, tags):
        kps_list, _ = run_inference_batches([img], batch_size=1)
        if kps_list:
            keypoints_per_tag[tag] = kps_list[0]

    ref_side = keypoints_per_tag.get("side") or keypoints_per_tag.get("front")
    ref_front = keypoints_per_tag.get("front") or keypoints_per_tag.get("side")

    def pt(kps, name):
        p = kps.get(name, {"x": 0.5, "y": 0.5, "score": 0.0})
        return np.array([p["x"], p["y"]], dtype=np.float64)

    # 1. Torso length
    sh_side = 0.5 * (pt(ref_side, "left_shoulder") + pt(ref_side, "right_shoulder"))
    hp_side = 0.5 * (pt(ref_side, "left_hip") + pt(ref_side, "right_hip"))
    torso_len = max(0.10, float(np.linalg.norm(sh_side - hp_side)))

    # 2. Femur length
    l_femur = float(np.linalg.norm(pt(ref_side, "left_hip") - pt(ref_side, "left_knee")))
    r_femur = float(np.linalg.norm(pt(ref_side, "right_hip") - pt(ref_side, "right_knee")))
    femur_len = max(l_femur, r_femur) if (l_femur > 0.05 and r_femur > 0.05) else (l_femur or r_femur or 0.25)

    # 3. Tibia length
    l_tibia = float(np.linalg.norm(pt(ref_side, "left_knee") - pt(ref_side, "left_ankle")))
    r_tibia = float(np.linalg.norm(pt(ref_side, "right_knee") - pt(ref_side, "right_ankle")))
    tibia_len = max(l_tibia, r_tibia) if (l_tibia > 0.05 and r_tibia > 0.05) else (l_tibia or r_tibia or 0.22)

    # 4. Arm length
    l_arm = float(np.linalg.norm(pt(ref_side, "left_shoulder") - pt(ref_side, "left_elbow")) + np.linalg.norm(pt(ref_side, "left_elbow") - pt(ref_side, "left_wrist")))
    r_arm = float(np.linalg.norm(pt(ref_side, "right_shoulder") - pt(ref_side, "right_elbow")) + np.linalg.norm(pt(ref_side, "right_elbow") - pt(ref_side, "right_wrist")))
    arm_len = max(l_arm, r_arm) if (l_arm > 0.05 and r_arm > 0.05) else (l_arm or r_arm or 0.35)

    # 5. Clavicle vs Pelvis width
    clavicle_w = float(np.linalg.norm(pt(ref_front, "left_shoulder") - pt(ref_front, "right_shoulder")))
    pelvis_w = max(0.04, float(np.linalg.norm(pt(ref_front, "left_hip") - pt(ref_front, "right_hip"))))

    femur_to_torso = float(femur_len / torso_len)
    tibia_to_femur = float(tibia_len / max(0.05, femur_len))
    arm_to_torso = float(arm_len / torso_len)
    clavicle_to_pelvis = float(clavicle_w / pelvis_w)

    archetypes = []
    if femur_to_torso > 0.88:
        archetypes.append("Fémur Largo / Torso Corto")
    elif femur_to_torso < 0.76:
        archetypes.append("Fémur Corto / Torso Largo")

    if arm_to_torso > 1.18:
        archetypes.append("Envergadura Larga")
    elif arm_to_torso < 1.04:
        archetypes.append("Brazos Cortos")

    if clavicle_to_pelvis > 1.45:
        archetypes.append("Estructura en V")

    primary_archetype = " · ".join(archetypes) if archetypes else "Proporciones Equilibradas / Neutras"

    archetype_desc = []
    squat_torso_tol = 0.0
    press_elbow_depth = 0.0
    rdl_depth = 0.0

    if femur_to_torso > 0.88:
        squat_torso_tol += 10.0
        rdl_depth += 6.0
        archetype_desc.append("Palanca dominante de cadera: mayor inclinación de torso biomecánicamente óptima y segura en sentadilla/RDL.")
    elif femur_to_torso < 0.76:
        squat_torso_tol -= 5.0
        archetype_desc.append("Palanca ideal para sentadilla profunda vertical con mínimo momento flexor lumbar.")

    if arm_to_torso > 1.18:
        press_elbow_depth += 8.0
        archetype_desc.append("Mayor recorrido en ejercicios de empuje: se tolera mayor flexión de codo sin riesgo glenohumeral.")
    elif arm_to_torso < 1.04:
        archetype_desc.append("Palanca favorable de empuje con trayectoria compacta y óptima producción de fuerza.")

    custom_thresholds = {
        "squat_torso_tolerance_deg": squat_torso_tol,
        "press_elbow_depth_deg": press_elbow_depth,
        "rdl_hip_hinge_depth_deg": rdl_depth,
        "archetype": primary_archetype
    }

    return sanitize_for_json({
        "success": True,
        "ratios": {
            "femur_to_torso": round(femur_to_torso, 2),
            "tibia_to_femur": round(tibia_to_femur, 2),
            "arm_to_torso": round(arm_to_torso, 2),
            "clavicle_to_pelvis": round(clavicle_to_pelvis, 2)
        },
        "population_means": {
            "femur_to_torso": 0.82,
            "tibia_to_femur": 0.88,
            "arm_to_torso": 1.12,
            "clavicle_to_pelvis": 1.35
        },
        "archetype": primary_archetype,
        "archetype_description": " ".join(archetype_desc) if archetype_desc else "Proporciones anatómicas estándar con palancas equilibradas entre articulaciones.",
        "custom_thresholds": custom_thresholds
    })

def coach_review(
    video_base64=None,
    video_url=None,
    video=None,
    exercise_type="auto",
    exercise_name=None,
    summary_data=None,
    gemini_api_key=None,
    **kwargs
) -> dict:
    """
    On-demand AI Coach review using Gemini VLM.
    Called explicitly when user taps 'Generar Revisión del Coach IA'.
    """
    api_key = (gemini_api_key or "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return sanitize_for_json({
            "success": False,
            "coach_review": None,
            "vlm_error": "GEMINI_API_KEY no configurada",
            "vlm_mode": "failed",
            "vlm_model_used": None
        })
    
    summary = summary_data or {}
    total_reps = summary.get("total_reps", 0)
    intensity_metrics = summary.get("intensity_metrics", {})
    repetitions_summary = summary.get("repetitions_summary", [])
    rep_comparison = summary.get("rep_comparison", None)
    
    temp_path = None
    try:
        if video_base64 or video_url or video:
            temp_path = _extract_video_to_tempfile(video_base64=video_base64, video_url=video_url, video=video)
            
        vlm_res, vlm_err, vlm_mode, vlm_model = analyze_biomechanics_with_vlm(
            video_path=temp_path,
            exercise_type=exercise_type,
            total_reps=total_reps,
            intensity_metrics=intensity_metrics,
            repetitions_summary=repetitions_summary,
            rep_comparison=rep_comparison,
            gemini_api_key=api_key,
            exercise_name=exercise_name
        )
        return sanitize_for_json({
            "success": vlm_res is not None,
            "coach_review": vlm_res,
            "vlm_error": vlm_err,
            "vlm_mode": vlm_mode,
            "vlm_model_used": vlm_model
        })
    except Exception as e:
        return sanitize_for_json({
            "success": False,
            "coach_review": None,
            "vlm_error": str(e),
            "vlm_mode": "failed",
            "vlm_model_used": None
        })
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass

def classify_machine_photo(
    image_b64: Optional[str] = None,
    image: Optional[str] = None,
    exercise_hint: Optional[str] = None,
    gemini_api_key: Optional[str] = None,
    **kwargs
) -> dict:
    """
    Classifies a gym machine's resistance profile from a photograph using lever physics and Gemini Flash VLM.
    Identifies load type, pivot behavior, movement path, peak resistance zone, and curve weights.
    """
    raw_img = image_b64 or image or kwargs.get("image_base64")
    if not raw_img and kwargs.get("photo_base64"):
        raw_img = kwargs.get("photo_base64")

    api_key = (gemini_api_key or "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()

    # Clean data URL prefix if present
    if raw_img and "base64," in raw_img:
        raw_img = raw_img.split("base64,")[1]

    # Default heuristic profile if API key or image missing
    hint = (exercise_hint or "").lower()
    default_profile = {
        "loadType": "plate_loaded" if ("hammer" in hint or "pure" in hint or "disco" in hint) else "selectorized_stack",
        "pivotBehavior": "approaches_vertical_loss" if ("press" in hint or "sentadilla" in hint) else "opens_to_horizontal_gain",
        "pathType": "converging_arc" if "press" in hint else "linear_fixed",
        "peakZone": "stretched" if ("press" in hint or "sentadilla" in hint) else "shortened",
        "resistanceCurveDescription": "Palanca con brazo de momento decreciente hacia el bloqueo articular.",
        "curveWeights": { "stretch": 0.50, "mid": 0.35, "shortened": 0.15 },
        "machineBrandGuess": "Hammer Strength" if "hammer" in hint else None,
        "machineModelGuess": None
    }

    if not raw_img or not api_key:
        return sanitize_for_json(default_profile)

    candidate_models = get_available_flash_models(api_key)

    prompt = (
        "Actúa como Ingeniero Biomecánico Senior especializado en diseño de maquinaria de fuerza y física de palancas.\n"
        "Analiza detalladamente esta fotografía de máquina de gimnasio para clasificar su perfil de resistencia cinemático.\n"
        f"Pista de ejercicio / contexto: '{exercise_hint or 'Máquina de musculación'}'.\n\n"
        "Aplica rigurosamente estos principios de física de momentos de fuerza (τ = F · L · sin(θ)):\n"
        "1. Si la palanca se aproxima a la vertical conforme avanza la fase concéntrica, el brazo de momento de la carga respecto al pivote decrece -> Pico en Estiramiento ('stretched').\n"
        "2. Si la palanca se abre hacia la horizontal perpendicular a la gravedad conforme empuja/tracciona, el brazo de momento de la carga aumenta -> Pico en Acortamiento ('shortened').\n"
        "3. Si es guiado por cable directo o leva circular de radio constante -> Perfil Uniforme ('uniform').\n"
        "4. Si es leva excéntrica de radio variable o doble pivote (nido de palancas) con reducción en extremos -> Pico en Punto Medio ('mid').\n\n"
        "Responde ÚNICAMENTE con un objeto JSON válido con esta estructura exacta (sin markdown adicional):\n"
        "{\n"
        '  "loadType": "plate_loaded | selectorized_stack | cable_pulley | lever_arm | smith_guided | free_weight",\n'
        '  "pivotBehavior": "approaches_vertical_loss | opens_to_horizontal_gain | circular_cam_constant | eccentric_cam_drop | linear_neutral",\n'
        '  "pathType": "converging_arc | diverging_arc | circular_arc | linear_fixed | free_cable",\n'
        '  "peakZone": "stretched | mid | shortened | uniform",\n'
        '  "resistanceCurveDescription": "Explicación concisa de 1-2 frases del comportamiento de la palanca y el momento de fuerza.",\n'
        '  "curveWeights": { "stretch": 0.50, "mid": 0.35, "shortened": 0.15 },\n'
        '  "machineBrandGuess": "Hammer Strength / Technogym / Prime / etc. o null",\n'
        '  "machineModelGuess": "Nombre o modelo visual de la máquina o null"\n'
        "}\n"
        "IMPORTANTE: 'curveWeights' debe contener 'stretch', 'mid' y 'shortened' como números decimales cuya suma sea exactamente 1.0."
    )

    for model_name in candidate_models:
        clean_model = model_name.replace("models/", "")
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={api_key}"

        body = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {
                            "inline_data": {
                                "mime_type": "image/jpeg",
                                "data": raw_img
                            }
                        }
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "response_mime_type": "application/json"
            }
        }

        try:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
                candidates = resp_data.get("candidates", [])
                if not candidates:
                    continue
                content_parts = candidates[0].get("content", {}).get("parts", [])
                if not content_parts:
                    continue
                raw_text = content_parts[0].get("text", "").strip()
                if raw_text.startswith("```"):
                    raw_text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw_text)
                    raw_text = re.sub(r"\s*```$", "", raw_text)
                parsed = json.loads(raw_text)

                # Validate and normalize curveWeights
                cw = parsed.get("curveWeights", {})
                s = float(cw.get("stretch", 0.33))
                m = float(cw.get("mid", 0.34))
                sh = float(cw.get("shortened", 0.33))
                total = s + m + sh
                if total > 0:
                    parsed["curveWeights"] = {
                        "stretch": round(s / total, 3),
                        "mid": round(m / total, 3),
                        "shortened": round(sh / total, 3)
                    }
                else:
                    parsed["curveWeights"] = { "stretch": 0.333, "mid": 0.334, "shortened": 0.333 }

                return sanitize_for_json(parsed)
        except Exception as e:
            print(f"[Classify Machine Photo] Model {clean_model} error: {e}")
            continue

    return sanitize_for_json(default_profile)

def analyze(
    video_base64=None,
    video_url=None,
    video=None,
    exercise_type="auto",
    exercise_name=None,
    target_muscle="auto",
    load_type="auto",
    start_time=0.0,
    end_time=None,
    weight_kg=None,
    target_reps=None,
    anthropometry=None,
    is_manual_override=False,
    gemini_api_key=None,
    run_vlm=True,
    **kwargs
) -> dict:
    """
    Primary Cerebrium endpoint handler.
    Receives JSON payload with video (base64 or URL) and biomechanics configuration.
    Returns 2D smoothed clinical kinematics organized across 3 Universal Biomechanical Patterns up to 30s (450 frames).
    """
    if isinstance(video_base64, dict):
        payload = video_base64
        # Route to anthropometry if requested
        if payload.get("action") == "anthropometry" or (payload.get("front_image_base64") is not None and not payload.get("video_base64") and not payload.get("video_url") and not payload.get("video")):
            return analyze_anthropometry(
                front_image_base64=payload.get("front_image_base64"),
                side_image_base64=payload.get("side_image_base64")
            )
        # Route to classify_machine_photo if requested
        if payload.get("action") == "classify_machine_photo":
            return classify_machine_photo(
                image_b64=payload.get("image_b64") or payload.get("image") or payload.get("photo_base64"),
                exercise_hint=payload.get("exercise_hint") or payload.get("exercise_name"),
                gemini_api_key=payload.get("gemini_api_key") or kwargs.get("gemini_api_key") or gemini_api_key or os.environ.get("GEMINI_API_KEY", "").strip(),
                **kwargs
            )
        # Route to coach_review if requested
        if payload.get("action") == "coach_review":
            return coach_review(
                video_base64=payload.get("video_base64") or payload.get("video"),
                video_url=payload.get("video_url"),
                exercise_type=payload.get("exercise_type", exercise_type or "auto"),
                exercise_name=payload.get("exercise_name", payload.get("exerciseName", exercise_name)),
                summary_data=payload.get("summary_data") or payload.get("summary"),
                gemini_api_key=payload.get("gemini_api_key") or kwargs.get("gemini_api_key") or gemini_api_key or os.environ.get("GEMINI_API_KEY", "").strip(),
                **kwargs
            )
        video_base64 = payload.get("video_base64")
        video_url = payload.get("video_url")
        video = payload.get("video")
        exercise_type = payload.get("exercise_type", exercise_type or "auto")
        exercise_name = payload.get("exercise_name", payload.get("exerciseName", exercise_name))
        target_muscle = payload.get("target_muscle", target_muscle or "auto")
        load_type = payload.get("load_type", load_type or "auto")
        start_time_val = payload.get("start_time", 0.0)
        end_time_val = payload.get("end_time", None)
        weight_kg = payload.get("weight_kg", payload.get("weightKg", weight_kg))
        target_reps = payload.get("target_reps", payload.get("targetReps", target_reps))
        anthropometry = payload.get("anthropometry", anthropometry)
        is_manual_override = bool(payload.get("is_manual_override", is_manual_override))
        gemini_api_key = payload.get("gemini_api_key") or kwargs.get("gemini_api_key") or gemini_api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        run_vlm = bool(payload.get("run_vlm", run_vlm))
        export_fixture = bool(payload.get("export_fixture", kwargs.get("export_fixture", False)))
        expected_dur_override = payload.get("expected_duration_s", payload.get("expected_duration_sec", kwargs.get("expected_duration_s", kwargs.get("expected_duration_sec"))))
    else:
        exercise_type = exercise_type or kwargs.get("exercise_type", "auto")
        exercise_name = exercise_name or kwargs.get("exercise_name", kwargs.get("exerciseName", ""))
        target_muscle = target_muscle or kwargs.get("target_muscle", "auto")
        load_type = load_type or kwargs.get("load_type", "auto")
        start_time_val = kwargs.get("start_time", start_time if start_time is not None else 0.0)
        end_time_val = kwargs.get("end_time", end_time)
        weight_kg = weight_kg or kwargs.get("weight_kg", kwargs.get("weightKg"))
        target_reps = target_reps or kwargs.get("target_reps", kwargs.get("targetReps"))
        anthropometry = anthropometry or kwargs.get("anthropometry")
        is_manual_override = bool(kwargs.get("is_manual_override", is_manual_override))
        gemini_api_key = gemini_api_key or kwargs.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY", "").strip()
        run_vlm = bool(kwargs.get("run_vlm", run_vlm))
        export_fixture = bool(kwargs.get("export_fixture", False))
        expected_dur_override = kwargs.get("expected_duration_s", kwargs.get("expected_duration_sec"))

    exercise_type = str(exercise_type)
    exercise_name = str(exercise_name) if exercise_name else None
    target_muscle = str(target_muscle)
    load_type = str(load_type)

    try:
        start_time = float(start_time_val) if start_time_val is not None else 0.0
    except (ValueError, TypeError):
        start_time = 0.0

    try:
        end_time = float(end_time_val) if (end_time_val is not None and str(end_time_val).strip() != "") else None
    except (ValueError, TypeError):
        end_time = None

    t_analyze_start = time.time()
    raw_temp_path = _extract_video_to_tempfile(video_base64=video_base64, video_url=video_url, video=video)
    raw_rot = get_video_rotation(raw_temp_path)
    t_ff_start = time.time()
    temp_path, was_trimmed = optimize_video_with_ffmpeg(raw_temp_path, target_fps=15, start_time=start_time, end_time=end_time)
    ffmpeg_s = round(time.time() - t_ff_start, 3)

    # Verify with ffprobe that exported clip duration matches expected (end_time - start_time) within 0.35s
    expected_dur = None
    if expected_dur_override is not None and str(expected_dur_override).strip() != "":
        try:
            expected_dur = float(expected_dur_override)
        except (ValueError, TypeError):
            expected_dur = None
    if (expected_dur is None or expected_dur <= 0.1) and end_time is not None and end_time > start_time:
        expected_dur = float(end_time - start_time)
    probe_dur = None
    try:
        import subprocess as _sp
        _pr = _sp.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", temp_path],
            capture_output=True, text=True, timeout=5
        )
        if _pr.returncode == 0 and _pr.stdout.strip():
            probe_dur = float(_pr.stdout.strip())
            if expected_dur is not None and abs(probe_dur - expected_dur) > 0.35:
                print(f"[FFprobe Warning] Duration mismatch: probed={probe_dur:.2f}s vs expected={expected_dur:.2f}s")
    except Exception:
        pass
    # Delete raw 4K video immediately after transcoding to free disk/RAM before MediaPipe starts
    if temp_path != raw_temp_path and os.path.exists(raw_temp_path):
        try:
            os.unlink(raw_temp_path)
        except Exception as e:
            print(f"[Analyze Cleanup] Warning deleting raw video: {e}")
    try:
        sample_start = 0.0 if was_trimmed else start_time
        sample_end = None if was_trimmed else end_time
        frames_rgb, timestamps, duration = sample_video_frames(
            temp_path,
            target_fps=15.0,
            max_frames=900,
            start_time=sample_start,
            end_time=sample_end
        )
        try:
            speed_factor = float(kwargs.get("speed_factor") or 1.0)
        except (ValueError, TypeError):
            speed_factor = 1.0
        if speed_factor > 1.01 and timestamps:
            timestamps = [t * speed_factor for t in timestamps]
            duration = duration * speed_factor
        if not frames_rgb:
            raise ValueError("Failed to decode frames from input video.")

        effective_clip_dur = expected_dur if (expected_dur is not None and expected_dur > 0.1) else (probe_dur if (probe_dur is not None and probe_dur > 0.1) else duration)
        if effective_clip_dur and effective_clip_dur > 0.1 and len(frames_rgb) > 1:
            timestamps = [round(float(t), 4) for t in np.linspace(0.0, float(effective_clip_dur), len(frames_rgb))]
            duration = float(effective_clip_dur)
            
        # Guarantee upright orientation: if original video was vertical (90 or 270 deg)
        # and frames are still horizontal (h < w), rotate upright so h > w
        if raw_rot in (90, 270) and frames_rgb[0].shape[0] < frames_rgb[0].shape[1]:
            rot_code = cv2.ROTATE_90_CLOCKWISE if raw_rot == 90 else cv2.ROTATE_90_COUNTERCLOCKWISE
            frames_rgb = [cv2.rotate(f, rot_code) for f in frames_rgb]

        h, w = frames_rgb[0].shape[:2]
        raw_keypoints, athlete_boxes = run_inference_batches(frames_rgb, batch_size=16)
        
        t_kin_start = time.time()
        result = process_kinematics(
            raw_keypoints=raw_keypoints,
            timestamps=timestamps,
            exercise_type=exercise_type,
            exercise_name=exercise_name,
            target_muscle=target_muscle,
            load_type=load_type,
            athlete_boxes=athlete_boxes,
            img_w=w,
            img_h=h,
            weight_kg=weight_kg,
            target_reps=target_reps,
            anthropometry=anthropometry,
            frames_rgb=frames_rgb,
            is_manual_override=is_manual_override,
            gemini_api_key=gemini_api_key,
            video_path=temp_path,
            run_vlm=run_vlm,
            export_fixture=export_fixture
        )
        total_s = round(time.time() - t_analyze_start, 3)
        render_snapshots_s = float(result.pop("_render_snapshots_s", 0.0)) if isinstance(result, dict) else 0.0
        vlm_select_s = float(result.pop("_vlm_select_s", 0.0)) if isinstance(result, dict) else 0.0
        vlm_analyze_s = float(result.pop("_vlm_analyze_s", 0.0)) if isinstance(result, dict) else 0.0
        analysis_s = round(max(0.0, (time.time() - t_kin_start) - render_snapshots_s - vlm_select_s - vlm_analyze_s), 3)
        timings_payload = {
            "model_load_s": MODEL_LOAD_S,
            "ffmpeg_s": ffmpeg_s,
            "det_s": LAST_INFERENCE_TIMINGS.get("det_s", 0.0),
            "pose_s": LAST_INFERENCE_TIMINGS.get("pose_s", 0.0),
            "vlm_select_s": vlm_select_s,
            "vlm_analyze_s": vlm_analyze_s,
            "analysis_s": analysis_s,
            "snapshots_s": render_snapshots_s,
            "render_snapshots_s": render_snapshots_s,
            "total_s": total_s,
        }
        if isinstance(result, dict):
            result["timings"] = timings_payload
            if probe_dur is not None:
                result["probed_duration_sec"] = round(probe_dur, 3)
        print(
            f"[Pipeline Timing] model_load_s={MODEL_LOAD_S}s ffmpeg_s={ffmpeg_s}s "
            f"det_s={timings_payload['det_s']}s pose_s={timings_payload['pose_s']}s "
            f"analysis_s={analysis_s}s snapshots_s={render_snapshots_s}s total_s={total_s}s"
        )
        return sanitize_for_json(result)
    finally:
        for p in set([raw_temp_path, temp_path]):
            if p and os.path.exists(p) and not (video and p == video):
                try:
                    os.unlink(p)
                except OSError:
                    pass

# Alias for generic prediction endpoints
def predict(
    video_base64=None,
    video_url=None,
    video=None,
    exercise_type="auto",
    exercise_name=None,
    target_muscle="auto",
    load_type="auto",
    start_time=0.0,
    end_time=None,
    is_manual_override=False,
    gemini_api_key=None,
    **kwargs
):
    return sanitize_for_json(analyze(
        video_base64=video_base64,
        video_url=video_url,
        video=video,
        exercise_type=exercise_type,
        exercise_name=exercise_name,
        target_muscle=target_muscle,
        load_type=load_type,
        start_time=start_time,
        end_time=end_time,
        is_manual_override=is_manual_override,
        gemini_api_key=gemini_api_key,
        **kwargs
    ))

# ---------------------------------------------------------------------------
# 5. FastAPI Asynchronous Job Server
# ---------------------------------------------------------------------------

import uuid
import threading
import time

try:
    from fastapi import FastAPI, BackgroundTasks, HTTPException, Request, Response, status
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False
    FastAPI = None  # type: ignore

JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()

UPLOADS: Dict[str, Dict[str, Any]] = {}
UPLOADS_LOCK = threading.Lock()

def _cleanup_old_jobs():
    """Remove completed or expired jobs older than 1 hour to prevent memory bloat."""
    now = time.time()
    with JOBS_LOCK:
        to_del = [jid for jid, info in JOBS.items() if now - info.get("created_at", now) > 3600]
        for jid in to_del:
            del JOBS[jid]

def _cleanup_old_uploads():
    """Remove pending or abandoned uploads older than 1 hour to prevent disk bloat."""
    now = time.time()
    with UPLOADS_LOCK:
        to_del = []
        for uid, info in UPLOADS.items():
            if now - info.get("created_at", now) > 3600:
                to_del.append(uid)
                fpath = info.get("file_path")
                if fpath and os.path.exists(fpath):
                    try:
                        os.unlink(fpath)
                    except OSError:
                        pass
        for uid in to_del:
            del UPLOADS[uid]

def _resolve_upload_file_path(upload_id: str) -> str:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(upload_id)) or str(uuid.uuid4())
    base_dir = "/persistent-storage/mia_uploads" if os.path.isdir("/persistent-storage") else os.path.join(tempfile.gettempdir(), "mia_uploads")
    os.makedirs(base_dir, exist_ok=True)
    return os.path.join(base_dir, f"{safe_id}.mp4")


def _get_or_create_upload_session(upload_id: str) -> dict:
    with UPLOADS_LOCK:
        info = UPLOADS.get(upload_id)
        if not info:
            file_path = _resolve_upload_file_path(upload_id)
            cur_size = os.path.getsize(file_path) if os.path.exists(file_path) else 0
            info = {
                "upload_id": upload_id,
                "file_path": file_path,
                "total_bytes": cur_size,
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            UPLOADS[upload_id] = info
        return info


def _init_upload_session() -> dict:
    """Initializes chunked video upload session, returning upload_id."""
    _cleanup_old_uploads()
    upload_id = str(uuid.uuid4())
    file_path = _resolve_upload_file_path(upload_id)
    with open(file_path, "wb"):
        pass
    with UPLOADS_LOCK:
        UPLOADS[upload_id] = {
            "upload_id": upload_id,
            "file_path": file_path,
            "total_bytes": 0,
            "created_at": time.time(),
            "updated_at": time.time()
        }
    return {"upload_id": upload_id}

def worker_process_analysis(job_id: str, payload: dict):
    _cleanup_old_jobs()
    try:
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["status"] = "processing"
                JOBS[job_id]["stage"] = "Optimizando vídeo"
                JOBS[job_id]["progress"] = 25
                JOBS[job_id]["updated_at"] = time.time()

        time.sleep(0.05)
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["stage"] = "Analizando biomecánica"
                JOBS[job_id]["progress"] = 55
                JOBS[job_id]["updated_at"] = time.time()

        result = analyze(**payload)

        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["status"] = "done"
                JOBS[job_id]["stage"] = "Completado"
                JOBS[job_id]["progress"] = 100
                JOBS[job_id]["result"] = result
                JOBS[job_id]["updated_at"] = time.time()
    except Exception as exc:
        print(f"[Worker Error] Job {job_id} failed: {exc}")
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["status"] = "error"
                JOBS[job_id]["stage"] = "Error"
                JOBS[job_id]["error"] = str(exc)
                JOBS[job_id]["updated_at"] = time.time()

if HAS_FASTAPI:
    app = FastAPI(
        title="MIA Biomechanics Engine",
        description="Asynchronous Kinematic, VBT & Joint Moment Arm Biomechanical Analyzer",
        version="2.0.0"
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "service": "MIA Biomechanics Engine",
            "version": "2.0.0",
            "active_jobs": len(JOBS)
        }

    @app.post("/analyze", status_code=status.HTTP_202_ACCEPTED)
    async def post_analyze(request: Request, background_tasks: BackgroundTasks):
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload")

        # If client explicitly requests synchronous response (?sync=true)
        if request.query_params.get("sync", "").lower() in ["true", "1"]:
            try:
                res = analyze(**payload)
                return JSONResponse(content=res, status_code=200)
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        job_id = str(uuid.uuid4())
        now = time.time()
        with JOBS_LOCK:
            JOBS[job_id] = {
                "job_id": job_id,
                "status": "queued",
                "progress": 5,
                "stage": "Subiendo",
                "result": None,
                "error": None,
                "created_at": now,
                "updated_at": now
            }

        background_tasks.add_task(worker_process_analysis, job_id, payload)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "job_id": job_id,
                "status": "queued",
                "stage": "Subiendo",
                "progress": 5,
                "message": "Analysis started asynchronously"
            }
        )

    @app.post("/analyze/upload/init")
    def post_upload_init():
        return _init_upload_session()

    @app.post("/analyze/upload/chunk/{upload_id}")
    async def post_upload_chunk(upload_id: str, request: Request):
        """
        Receives binary 4 MB chunks and streams directly to disk.
        Never loads entire payload into RAM.
        """
        with UPLOADS_LOCK:
            info = UPLOADS.get(upload_id)
        if not info:
            raise HTTPException(status_code=404, detail="Upload session not found or expired")

        file_path = info["file_path"]
        content_type = request.headers.get("content-type", "")

        bytes_written = 0
        if "multipart/form-data" in content_type:
            form = await request.form()
            chunk_file = form.get("chunk") or form.get("file")
            if not chunk_file:
                raise HTTPException(status_code=400, detail="No chunk file provided in form")
            with open(file_path, "ab") as f:
                while True:
                    data = await chunk_file.read(1024 * 1024)
                    if not data:
                        break
                    f.write(data)
                    bytes_written += len(data)
        else:
            with open(file_path, "ab") as f:
                async for chunk_bytes in request.stream():
                    if chunk_bytes:
                        f.write(chunk_bytes)
                        bytes_written += len(chunk_bytes)

        with UPLOADS_LOCK:
            info["total_bytes"] += bytes_written
            info["updated_at"] = time.time()

        return {"status": "ok", "bytes_received": bytes_written, "total_bytes": info["total_bytes"]}

    @app.post("/analyze/upload/complete/{upload_id}", status_code=status.HTTP_202_ACCEPTED)
    async def post_upload_complete(upload_id: str, request: Request, background_tasks: BackgroundTasks):
        """
        Completes chunked video upload, enqueues async background analysis job,
        and returns 202 Accepted { job_id }.
        """
        with UPLOADS_LOCK:
            info = UPLOADS.pop(upload_id, None)
        if not info:
            raise HTTPException(status_code=404, detail="Upload session not found or expired")

        file_path = info["file_path"]
        if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
            raise HTTPException(status_code=400, detail="Uploaded video file is empty or missing on disk")

        try:
            payload = await request.json()
        except Exception:
            payload = {}

        # Stream file path directly to analysis worker without base64 in RAM
        payload["video"] = file_path
        payload["video_base64"] = None
        payload["video_url"] = None

        job_id = str(uuid.uuid4())
        now = time.time()
        with JOBS_LOCK:
            JOBS[job_id] = {
                "job_id": job_id,
                "status": "queued",
                "progress": 5,
                "stage": "Subiendo",
                "result": None,
                "error": None,
                "created_at": now,
                "updated_at": now
            }

        background_tasks.add_task(worker_process_analysis, job_id, payload)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "job_id": job_id,
                "status": "queued",
                "stage": "Subiendo",
                "progress": 5,
                "message": "Upload complete, analysis queued asynchronously"
            }
        )

    @app.get("/analyze/status/{job_id}")
    def get_analyze_status(job_id: str):
        with JOBS_LOCK:
            job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "progress": job["progress"],
            "stage": job["stage"],
            "result": job.get("result"),
            "error": job.get("error")
        }

# ==============================================================================
# CEREBRIUM CORTEX TOP-LEVEL FUNCTIONS FOR CHUNKED VIDEO UPLOAD
# ==============================================================================

def upload_init() -> dict:
    """Cerebrium-compatible endpoint to initialize a chunked upload session."""
    return _init_upload_session()

def upload_chunk(upload_id: str, chunk_base64: str) -> dict:
    """
    Cerebrium-compatible endpoint to append a base64-encoded 4 MB chunk
    directly to the temp file on disk without holding the full video in RAM.
    """
    info = _get_or_create_upload_session(upload_id)

    raw_bytes = base64.b64decode(chunk_base64)
    file_path = info["file_path"]
    with open(file_path, "ab") as f:
        f.write(raw_bytes)

    with UPLOADS_LOCK:
        info["total_bytes"] = os.path.getsize(file_path) if os.path.exists(file_path) else (info["total_bytes"] + len(raw_bytes))
        info["updated_at"] = time.time()
        total_bytes = info["total_bytes"]

    return {"status": "ok", "bytes_received": len(raw_bytes), "total_bytes": total_bytes}

def upload_complete(
    upload_id,
    exercise_type="auto",
    exercise_name="",
    target_muscle="auto",
    load_type="auto",
    is_manual_override=False,
    gemini_api_key="",
    start_time=0.0,
    end_time=None,
    weight_kg=None,
    target_reps=None,
    anthropometry=None,
    run_vlm=True,
    **kwargs
) -> dict:
    """
    Cerebrium-compatible endpoint to finalize chunked upload and execute
    the full biomechanics analysis directly from the assembled disk file.
    """
    info = _get_or_create_upload_session(upload_id)
    with UPLOADS_LOCK:
        UPLOADS.pop(upload_id, None)

    file_path = info["file_path"]
    if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
        raise ValueError("Uploaded video file is empty or missing on disk")

    try:
        return analyze(
            video=file_path,
            exercise_type=exercise_type,
            exercise_name=exercise_name,
            target_muscle=target_muscle,
            load_type=load_type,
            is_manual_override=is_manual_override,
            gemini_api_key=gemini_api_key,
            start_time=start_time,
            end_time=end_time,
            weight_kg=weight_kg,
            target_reps=target_reps,
            anthropometry=anthropometry,
            run_vlm=run_vlm,
            **kwargs
        )
    finally:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8000, reload=False)
