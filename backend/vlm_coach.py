"""
Hybrid Multimodal VLM Coach for MIA Biomechanics Engine.

Two-step strict-JSON Gemini pipeline:
  1. select_keyframes_vlm: 4x3 Contact Sheet (~1024px) -> KeyframeSelectionSchema
     (scene_valid, stretch_tile_idx, peak_tile_idx, camera_view).
  2. analyze_technique_vlm: 2 clean HD frames (<=720px) -> TechniqueAuditSchema
     (alignment angles/notes, [0..1000] lever anchors, dynamic primary muscle & synergists).
"""

from __future__ import annotations

import base64
import concurrent.futures
import os
import time
from typing import Any, Dict, List, Literal, Optional, Tuple

import cv2
import numpy as np
from pydantic import BaseModel, Field

DEFAULT_VLM_MODEL = "gemini-3.5-flash-lite"


# ---------------------------------------------------------------------------
# Strict Pydantic Schemas
# ---------------------------------------------------------------------------

class KeyframeSelectionSchema(BaseModel):
    scene_valid: bool
    invalid_reason: Optional[str] = None
    stretch_tile_idx: int = Field(ge=0, le=11)
    peak_tile_idx: int = Field(ge=0, le=11)
    camera_view: Literal["lateral", "oblique", "frontal", "rear_oblique"] = "lateral"


class AnchorPointSchema(BaseModel):
    x: int = Field(ge=0, le=1000)
    y: int = Field(ge=0, le=1000)


class MomentArmSplitItem(BaseModel):
    label: str
    pct: float = Field(ge=0.0, le=100.0)


class FrameAlignmentEvalSchema(BaseModel):
    status: Literal["optimal", "caution", "risk"] = "optimal"
    elbow_angle: Optional[int] = Field(default=None, ge=0, le=180)
    shoulder_abduction: Optional[int] = Field(default=None, ge=0, le=180)
    hip_angle: Optional[int] = Field(default=None, ge=0, le=180)
    knee_angle: Optional[int] = Field(default=None, ge=0, le=180)
    torso_inclination: Optional[int] = Field(default=None, ge=0, le=180)
    narrow_grip_detected: bool = False
    clinical_note: str


class FrameLeverAnchorsSchema(BaseModel):
    load_point: AnchorPointSchema
    primary_joint: Optional[AnchorPointSchema] = None
    secondary_joint: Optional[AnchorPointSchema] = None
    hip_joint: Optional[AnchorPointSchema] = None
    knee_joint: Optional[AnchorPointSchema] = None
    tension_minimal: bool = False
    moment_arm_split: List[MomentArmSplitItem] = Field(default_factory=list)


class SynergistItemSchema(BaseModel):
    muscle_name: str
    effective_set_credit: float = Field(default=0.4, ge=0.0, le=1.0)
    reason: Optional[str] = None


class TechniqueCueSchema(BaseModel):
    badge: str
    type: Literal["positive", "warning", "critical"] = "positive"
    frame_target: Literal["stretch", "peak"] = "stretch"
    message: str
    technical_fix: str
    affected_joint: str = "hip"


class TechniqueAuditSchema(BaseModel):
    detected_equipment: str = "libre"
    knee_angle_bottom: Optional[int] = Field(default=None, ge=105, le=180)
    knee_angle_lockout: Optional[int] = Field(default=None, ge=40, le=180)
    stretch_alignment: FrameAlignmentEvalSchema
    peak_alignment: FrameAlignmentEvalSchema
    stretch_lever: FrameLeverAnchorsSchema
    peak_lever: FrameLeverAnchorsSchema
    primary_muscle: str
    limiting_factor_reason: str
    synergists: List[SynergistItemSchema] = Field(default_factory=list)
    actionable_adjustments: List[str] = Field(default_factory=list)
    technique_cues: List[TechniqueCueSchema] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Sampling Window & Contact Sheet Helpers
# ---------------------------------------------------------------------------

def compute_sampling_window(
    repetitions_summary: List[Dict[str, Any]],
    timestamps: List[float],
    n_frames: int,
    custom_window_frames: Optional[Tuple[int, int]] = None,
) -> List[int]:
    """
    Pick 12 equidistant frame indices:
      - If custom_window_frames is given: span strictly [lo, hi].
      - Else if >= 1 rep detected: median rep expanded +-0.6s (clamped to clip bounds).
      - Else if 0 reps detected: central [15%, 90%] of the clip.
    """
    if n_frames <= 0:
        return [0] * 12

    if custom_window_frames is not None:
        start_idx = max(0, min(n_frames - 1, int(custom_window_frames[0])))
        end_idx = max(start_idx, min(n_frames - 1, int(custom_window_frames[1])))
        if end_idx == start_idx:
            return [start_idx] * 12
        idxs = np.linspace(start_idx, end_idx, 12)
        return [max(0, min(n_frames - 1, int(round(x)))) for x in idxs]

    t0 = float(timestamps[0]) if timestamps else 0.0
    clip_dur = max(0.0, float(timestamps[-1] - t0)) if len(timestamps) > 1 else 0.0

    if repetitions_summary and len(repetitions_summary) >= 1 and clip_dur > 0.0:
        med_rep = repetitions_summary[len(repetitions_summary) // 2]
        rep_start = float(med_rep.get("start_time", 0.0))
        rep_end = float(med_rep.get("end_time", clip_dur))
        win_start_t = max(0.0, rep_start - 0.6)
        win_end_t = min(clip_dur, rep_end + 0.6)
        if win_end_t - win_start_t < 0.8:
            win_start_t = max(0.0, rep_start - 0.8)
            win_end_t = min(clip_dur, rep_end + 0.8)
        ts_arr = np.asarray(timestamps, dtype=np.float64) - t0
        start_idx = int(np.argmin(np.abs(ts_arr - win_start_t)))
        end_idx = int(np.argmin(np.abs(ts_arr - win_end_t)))
        if rep_start > 0.6 and start_idx == 0 and n_frames > 12:
            start_idx = 1
    else:
        start_idx = int(round(0.15 * max(0, n_frames - 1)))
        end_idx = int(round(0.90 * max(0, n_frames - 1)))

    start_idx = max(0, min(n_frames - 1, start_idx))
    end_idx = max(start_idx, min(n_frames - 1, end_idx))
    if end_idx == start_idx:
        return [start_idx] * 12

    idxs = np.linspace(start_idx, end_idx, 12)
    return [max(0, min(n_frames - 1, int(round(x)))) for x in idxs]


def build_contact_sheet_4x3(
    frames_rgb: List[np.ndarray],
    tile_frame_idxs: List[int],
    timestamps: List[float],
    target_width: int = 1024,
    jpeg_quality: int = 80,
) -> bytes:
    """
    Build a 4x3 JPEG contact sheet (~1024px wide) with crisp high-contrast
    top-left labels '#0 04.2s' .. '#11 08.7s'.
    """
    if not frames_rgb:
        raise ValueError("frames_rgb cannot be empty")
    n_frames = len(frames_rgb)
    t0 = float(timestamps[0]) if timestamps else 0.0

    sample_h, sample_w = frames_rgb[0].shape[:2]
    cols, rows = 4, 3
    cell_w = max(120, target_width // cols)
    cell_h = max(90, int(round(cell_w * (sample_h / max(1, sample_w)))))
    grid = np.zeros((rows * cell_h, cols * cell_w, 3), dtype=np.uint8)

    for tile_i in range(12):
        f_idx = tile_frame_idxs[tile_i] if tile_i < len(tile_frame_idxs) else tile_frame_idxs[-1]
        f_idx = max(0, min(n_frames - 1, int(f_idx)))
        frame_rgb = frames_rgb[f_idx]
        resized = cv2.resize(frame_rgb, (cell_w, cell_h), interpolation=cv2.INTER_AREA)

        r = tile_i // cols
        c = tile_i % cols
        y0, x0 = r * cell_h, c * cell_w
        grid[y0 : y0 + cell_h, x0 : x0 + cell_w] = resized

        rel_t = max(0.0, float(timestamps[f_idx] - t0)) if f_idx < len(timestamps) else 0.0
        label = f"#{tile_i} {rel_t:.1f}s"
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = max(0.45, cell_w / 440.0)
        thickness = max(1, int(round(cell_w / 180.0)))
        (tw, th), _ = cv2.getTextSize(label, font, font_scale, thickness)
        pad_x, pad_y = 6, 5
        cv2.rectangle(
            grid,
            (x0 + 3, y0 + 3),
            (x0 + 3 + tw + 2 * pad_x, y0 + 3 + th + 2 * pad_y),
            (10, 14, 24),
            -1,
        )
        cv2.rectangle(
            grid,
            (x0 + 3, y0 + 3),
            (x0 + 3 + tw + 2 * pad_x, y0 + 3 + th + 2 * pad_y),
            (34, 211, 238),
            1,
        )
        cv2.putText(
            grid,
            label,
            (x0 + 3 + pad_x, y0 + 3 + th + pad_y - 1),
            font,
            font_scale,
            (255, 255, 255),
            thickness,
            cv2.LINE_AA,
        )

    grid_bgr = cv2.cvtColor(grid, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", grid_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
    if not ok:
        raise RuntimeError("Failed to encode contact sheet JPEG")
    return buf.tobytes()


def encode_clean_frame_jpeg(
    frame_rgb: np.ndarray,
    max_side: int = 720,
    jpeg_quality: int = 85,
) -> bytes:
    """Encode a clean RGB frame (resized to max_side on long edge, zero drawings) to JPEG bytes."""
    h, w = frame_rgb.shape[:2]
    long_edge = max(h, w)
    if long_edge > max_side:
        scale = float(max_side) / float(long_edge)
        new_w = max(2, int(round(w * scale)))
        new_h = max(2, int(round(h * scale)))
        frame_rgb = cv2.resize(frame_rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
    bgr = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
    if not ok:
        raise RuntimeError("Failed to encode clean frame JPEG")
    return buf.tobytes()


# ---------------------------------------------------------------------------
# Gemini Client & Timeout Runner
# ---------------------------------------------------------------------------

def _get_genai_client(api_key: str):
    from google import genai
    return genai.Client(api_key=api_key)


def _call_with_timeout(fn, timeout_s: float = 15.0):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn)
        return fut.result(timeout=timeout_s)


def _get_vlm_model() -> str:
    return os.environ.get("VLM_MODEL", DEFAULT_VLM_MODEL).strip() or DEFAULT_VLM_MODEL


def _get_vlm_model_candidates() -> List[str]:
    primary = _get_vlm_model()
    cands = [primary, primary, "gemini-3-flash-preview", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
    return [m for m in cands if m]


def _discover_flash_fallback_models(client: Any, exclude: set) -> List[str]:
    """Query client.models.list() for any available Gemini Flash model not yet tried."""
    discovered: List[str] = []
    try:
        for m in client.models.list():
            name = str(getattr(m, "name", "") or "").replace("models/", "")
            methods = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or []
            if "flash" in name.lower() and name not in exclude:
                if not methods or any("generateContent" in str(a) for a in methods):
                    discovered.append(name)
    except Exception:
        pass
    return discovered[:2]


def _generate_with_model_fallback(
    client: Any,
    contents: Any,
    config: Any,
    timeout_s: float = 15.0,
) -> Tuple[Any, str]:
    """Try primary VLM model (with quick retry on 503), falling back to secondary/discovered Flash models."""
    last_exc: Optional[Exception] = None
    models = _get_vlm_model_candidates()
    tried = set()
    for idx, model_name in enumerate(models):
        tried.add(model_name)
        try:
            def _invoke(m=model_name):
                return client.models.generate_content(
                    model=m,
                    contents=contents,
                    config=config,
                )
            resp = _call_with_timeout(_invoke, timeout_s=min(timeout_s, 12.0))
            return resp, model_name
        except Exception as exc:
            last_exc = exc
            msg = str(exc).upper()
            is_transient_or_model = any(k in msg for k in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "404", "NOT_FOUND", "TIMEOUT"))
            if not is_transient_or_model:
                raise
            if idx == 0 and any(k in msg for k in ("503", "UNAVAILABLE", "429")):
                time.sleep(0.8)

    for disc_model in _discover_flash_fallback_models(client, tried):
        try:
            def _invoke_disc(m=disc_model):
                return client.models.generate_content(
                    model=m,
                    contents=contents,
                    config=config,
                )
            resp = _call_with_timeout(_invoke_disc, timeout_s=min(timeout_s, 12.0))
            return resp, disc_model
        except Exception as exc:
            last_exc = exc
    raise last_exc or RuntimeError("All VLM model candidates failed")


# ---------------------------------------------------------------------------
# Step 1: Select Keyframes via 4x3 Contact Sheet
# ---------------------------------------------------------------------------

def select_keyframes_vlm(
    frames_rgb: List[np.ndarray],
    timestamps: List[float],
    repetitions_summary: List[Dict[str, Any]],
    exercise_name: str,
    exercise_family: str,
    api_key: str,
    expected_duration_s: Optional[float] = None,
    timeout_s: float = 15.0,
    client: Any = None,
    custom_window_frames: Optional[Tuple[int, int]] = None,
) -> Tuple[KeyframeSelectionSchema, int, int, float, float]:
    """
    Returns (selection_schema, stretch_frame_idx, peak_frame_idx, stretch_ts_sec, peak_ts_sec).
    """
    from google.genai import types

    n_frames = len(frames_rgb)
    t0 = float(timestamps[0]) if timestamps else 0.0
    max_dur = float(expected_duration_s) if expected_duration_s is not None else (
        max(0.0, float(timestamps[-1] - t0)) if len(timestamps) > 1 else 0.0
    )

    tile_frame_idxs = compute_sampling_window(
        repetitions_summary,
        timestamps,
        n_frames,
        custom_window_frames=custom_window_frames,
    )
    sheet_bytes = build_contact_sheet_4x3(frames_rgb, tile_frame_idxs, timestamps, target_width=1024, jpeg_quality=80)

    is_ht_kf = any(k in f"{exercise_name} {exercise_family}".lower() for k in ("hip_thrust", "hip thrust", "glute_bridge", "puente"))
    stretch_desc = (
        "Fotograma donde los GLÚTEOS Y LA CADERA están en su punto MÁS BAJO cerca del suelo y el torso está claramente inclinado hacia arriba (flexión máxima de cadera)."
        if is_ht_kf
        else "elige el fotograma de MÁXIMA ELONGACIÓN / PUNTO MÁS BAJO (ej. torso más inclinado en RDL/peso muerto, codos más flexionados abajo en press/sentadilla, brazos más estirados en remos/jalones)."
    )
    peak_desc = (
        "Fotograma donde la CADERA está en su punto MÁS ALTO formando una mesa horizontal recta entre hombros, pelvis y rodillas (extensión completa de cadera)."
        if is_ht_kf
        else "elige el fotograma de MÁXIMA CONTRACCIÓN / BLOQUEO (ej. erguido de pie en RDL/sentadilla, brazos extendidos arriba en press, codo más retraído en remos)."
    )

    prompt = (
        f"Eres un especialista en biomecánica deportiva analizando una rejilla 4x3 de 12 fotogramas (#0 a #11).\n"
        f"Ejercicio: {exercise_name} (familia: {exercise_family}).\n"
        "Instrucciones:\n"
        "1. scene_valid = false SOLO si NO hay ninguna persona entrenando en la escena (ej. banco vacío).\n"
        "   Si hay persona entrenando (aunque haya discos tapando cadera/rodilla, ropa ancha o piernas cortadas), scene_valid = true.\n"
        f"2. stretch_tile_idx (0..11): {stretch_desc}\n"
        f"3. peak_tile_idx (0..11): {peak_desc}\n"
        "4. stretch_tile_idx y peak_tile_idx DEBEN ser distintos cuando scene_valid es true.\n"
        "5. camera_view: clasifica el plano real entre 'lateral', 'oblique', 'frontal', 'rear_oblique'."
    )

    c = client or _get_genai_client(api_key)
    resp, _used_m = _generate_with_model_fallback(
        client=c,
        contents=[
            types.Part.from_bytes(data=sheet_bytes, mime_type="image/jpeg"),
            prompt,
        ],
        config=types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json",
            response_schema=KeyframeSelectionSchema,
        ),
        timeout_s=timeout_s,
    )
    raw_text = getattr(resp, "text", None) or ""
    parsed = KeyframeSelectionSchema.model_validate_json(raw_text)

    if parsed.scene_valid and parsed.stretch_tile_idx == parsed.peak_tile_idx:
        alt = parsed.stretch_tile_idx + 1 if parsed.stretch_tile_idx < 11 else parsed.stretch_tile_idx - 1
        parsed = parsed.model_copy(update={"peak_tile_idx": alt})

    stretch_frame_idx = max(0, min(n_frames - 1, int(tile_frame_idxs[parsed.stretch_tile_idx])))
    peak_frame_idx = max(0, min(n_frames - 1, int(tile_frame_idxs[parsed.peak_tile_idx])))
    if parsed.scene_valid and stretch_frame_idx == peak_frame_idx and n_frames >= 2:
        peak_frame_idx = min(n_frames - 1, stretch_frame_idx + 1) if stretch_frame_idx < n_frames - 1 else stretch_frame_idx - 1

    stretch_ts = round(max(0.0, min(max_dur, float(timestamps[stretch_frame_idx] - t0))), 2) if timestamps else 0.0
    peak_ts = round(max(0.0, min(max_dur, float(timestamps[peak_frame_idx] - t0))), 2) if timestamps else 0.0
    return parsed, stretch_frame_idx, peak_frame_idx, stretch_ts, peak_ts


# ---------------------------------------------------------------------------
# Step 2: Analyze 2 Clean HD Frames (Alignment, Levers, Stimulus)
# ---------------------------------------------------------------------------

_TECHNIQUE_SYSTEM_PROMPT = """Eres el Arquitecto de Biomecánica Clínica de MIA. Analiza ÚNICAMENTE las dos fotografías proporcionadas:
- Imagen 1: Punto de Máxima Elongación / Estiramiento (Fondo).
- Imagen 2: Punto de Máxima Contracción / Bloqueo.

REGLAS OBLIGATORIAS:
1. INMUNIDAD A ROPA ANCHA, DISCOS Y PLANOS OBLICUOS:
   - Estima las posturas reales observando la línea global de los segmentos corporales.
   - Si un disco o pantalón ancho tapa parcialmente la rodilla o cadera en RDL, infiere la alineación real muslo-espinilla en lugar de inventar una flexión extrema imposible.
   - Si una articulación queda totalmente fuera del encuadre, devuelve null en su ángulo en vez de inventar un número.
   - Todo ángulo articular interno no nulo debe estar estrictamente entre 0 y 180 grados.
   - El ángulo de cadera (hip_angle) es el ángulo interno entre la línea del torso (hombro–cadera) y el fémur (cadera–rodilla): de pie erguido es ~170°–180° y en el fondo de un RDL con el torso casi paralelo al suelo es ~65°–95° (no ~110°).
2. REGLAS BIOMECÁNICAS POR PATRÓN:
   - PESO MUERTO RUMANO / BISAGRA (romanian_deadlift, deadlift):
     * Aunque el disco cubra la rótula, calcula SIEMPRE el knee_angle_bottom real (y stretch_alignment.knee_angle, campo obligatorio entre 105° y 180°, prohibido null) proyectando la inclinación del muslo (cadera–rodilla) frente a la tibia vertical (rodilla–tobillo).
     * PROHIBIDO usar el comodín "Isquiosurales y Glúteo". Elige UN ÚNICO factor limitante principal según la flexión real de rodilla en Imagen 1 (Fondo):
       - Si las rodillas se doblan claramente hacia delante/abajo al bajar (knee_angle_bottom <= 152°, flexión real >= 28°): primary_muscle = "Glúteo Mayor" (y pon "Isquiosurales (Femoral)" en synergists con ~0.55).
       - Si las piernas van casi rectas / semirrígidas (knee_angle_bottom > 152°, flexión leve < 28°): primary_muscle = "Isquiosurales (Femoral)" (y pon "Glúteo Mayor" en synergists con ~0.55). Nunca recomiendes "reducir flexión de rodilla" en piernas semirrígidas.
     * El texto de limiting_factor_reason debe ser 100% coherente con el primary_muscle elegido (nunca titules Isquiosurales y pongas como explicación fatiga de agarre o erectores espinales).
     * Sinergistas reales: Erectores Espinales, Trapecio, Dorsal Ancho, Antebrazos / Agarre (y el músculo secundario entre Glúteo Mayor / Isquiosurales).
     * En Imagen 2 (Bloqueo de pie erguido): marca peak_lever.tension_minimal = true (la carga cae alineada sobre el eje) en vez de inventar repartos tipo 66%/34%.
   - HIP THRUST / PUENTE DE GLÚTEO (hip_thrust, glute_bridge):
     * El factor limitante principal es SIEMPRE primary_muscle = "Glúteo Mayor".
     * limiting_factor_reason = "Pico de tensión en extensión completa de cadera (bloqueo superior), donde el fémur queda horizontal y la resistencia alcanza su máximo brazo de palanca." (NUNCA menciones "posición inferior").
     * NUNCA marques peak_lever.tension_minimal = true en hip_thrust (en el bloqueo superior es donde hay MÁXIMA tensión). Reserva tension_minimal=true SOLO para bloqueos verticales de pie (RDL, peso muerto, sentadilla).
     * Evalúa knee_angle_lockout (obligatorio, también en peak_alignment.knee_angle) en Imagen 2 (Bloqueo):
       - 85°-95° (tibia vertical): peak_alignment.status = "optimal", sinergistas Isquiosurales (+0.30) y Cuádriceps (+0.30).
       - < 85° (pies demasiado atrás): peak_alignment.status = "caution", sinergista Cuádriceps (+0.50) sobre Isquiosurales (+0.20), indica adelantar pies ~5-8 cm.
       - > 95° (pies demasiado adelantados): peak_alignment.status = "caution", sinergista Isquiosurales (+0.50) sobre Cuádriceps (+0.20), indica acercar talones ~5-8 cm.
   - EMPUJES (bench_press, incline_press, chest_press_machine, shoulder_press):
     * Si el agarre es estrecho o los antebrazos se inclinan hacia dentro, marca stretch_alignment.narrow_grip_detected = true, stretch_alignment.status = "caution", explícalo en clinical_note y desplaza parte del estímulo en moment_arm_split hacia Tríceps Braquial.
   - REMOS CON APOYO DE PECHO (t_bar_row, seated_row, row_machine):
     * NO felicites por "torso estable" cuando hay almohadilla de pecho. Evalúa ROM real, retracción escapular y trayectoria de codos: Espalda Alta (codos 45-60°) vs. Dorsal Ancho (codos pegados a la cadera).
   - MATERIAL AGNÓSTICO:
     * Adapta tu vocabulario al equipamiento visible en las fotos (si ves barra olímpica di "la barra"; si ves mancuernas di "las mancuernas"; si es máquina di "la máquina").
3. ANTI-DUPLICACIÓN EN SINERGISTAS:
   - PROHIBIDO repetir primary_muscle (ni variantes con la misma raíz) dentro de synergists.
4. COORDENADAS [0..1000] (formato estricto {x, y}, donde x=0 izquierda..1000 derecha, y=0 arriba..1000 abajo):
   - load_point: Centro de las manos / eje de la barra o agarre (NO el borde exterior del disco).
   - En tren inferior / bisagra (romanian_deadlift, deadlift, squat, hip_thrust, leg_press): rellena SIEMPRE:
     * hip_joint: Centro de la articulación de la cadera / trocánter mayor, situado en el vértice POSTERIOR donde el torso horizontal gira hacia el muslo/glúteo — NUNCA en el brazo, codo ni abdomen (siempre más arriba con menor y que knee_joint).
     * knee_joint: Centro de la articulación de la rodilla, entre el muslo y la espinilla (siempre más abajo con mayor y que hip_joint).
     * primary_joint=hip_joint y secondary_joint=knee_joint.
   - En tren superior: rellena primary_joint y secondary_joint.
5. CUES BREVES:
   - Devuelve máximo 2-3 cues concretos basados únicamente en lo observable en las 2 imágenes."""


def _sanitize_angle(val: Optional[int]) -> Optional[int]:
    if val is None:
        return None
    return max(0, min(180, int(round(val))))


def _sanitize_alignment(ev: FrameAlignmentEvalSchema) -> FrameAlignmentEvalSchema:
    return ev.model_copy(
        update={
            "elbow_angle": _sanitize_angle(ev.elbow_angle),
            "shoulder_abduction": _sanitize_angle(ev.shoulder_abduction),
            "hip_angle": _sanitize_angle(ev.hip_angle),
            "knee_angle": _sanitize_angle(ev.knee_angle),
            "torso_inclination": _sanitize_angle(ev.torso_inclination),
        }
    )


def _dedupe_synergists(primary_muscle: str, synergists: List[SynergistItemSchema]) -> List[SynergistItemSchema]:
    prim_l = (primary_muscle or "").strip().lower()
    tokens = {w for w in prim_l.replace("(", " ").replace(")", " ").split() if len(w) >= 4}
    out: List[SynergistItemSchema] = []
    seen = set()
    for syn in synergists:
        name_l = syn.muscle_name.strip().lower()
        if not name_l or name_l == prim_l or any(tok in name_l for tok in tokens):
            continue
        if name_l in seen:
            continue
        seen.add(name_l)
        out.append(syn)
    return out


def _normalize_lower_body_lever(
    lever: FrameLeverAnchorsSchema,
    is_lower_or_hinge: bool,
) -> FrameLeverAnchorsSchema:
    """
    Enforce hip_y < knee_y (image coordinates: y grows downward) on lower-body/hinge frames
    and recompute horizontal moment-arm percentages from validated hip/knee anchors.
    """
    hip_pt = lever.hip_joint or lever.primary_joint
    knee_pt = lever.knee_joint or lever.secondary_joint
    if not is_lower_or_hinge or hip_pt is None or knee_pt is None:
        return lever

    if hip_pt.y > knee_pt.y:
        hip_pt, knee_pt = knee_pt, hip_pt

    split_out = list(lever.moment_arm_split or [])
    if not lever.tension_minimal:
        d_hip = abs(int(lever.load_point.x) - int(hip_pt.x))
        d_knee = abs(int(lever.load_point.x) - int(knee_pt.x))
        tot = d_hip + d_knee
        if tot > 0:
            hip_pct = round(100.0 * float(d_hip) / float(tot), 1)
            knee_pct = round(100.0 - hip_pct, 1)
            split_out = [
                MomentArmSplitItem(label="Isquios-Glúteo/Cadera", pct=hip_pct),
                MomentArmSplitItem(label="Rodilla/Flexión", pct=knee_pct),
            ]

    return lever.model_copy(
        update={
            "hip_joint": hip_pt,
            "knee_joint": knee_pt,
            "primary_joint": hip_pt,
            "secondary_joint": knee_pt,
            "moment_arm_split": split_out,
        }
    )


def analyze_technique_vlm(
    stretch_frame_rgb: np.ndarray,
    peak_frame_rgb: np.ndarray,
    context: Dict[str, Any],
    api_key: str,
    timeout_s: float = 15.0,
    client: Any = None,
) -> TechniqueAuditSchema:
    """Send 2 clean HD frames in a single VLM call and return validated TechniqueAuditSchema."""
    from google.genai import types

    img1_bytes = encode_clean_frame_jpeg(stretch_frame_rgb, max_side=720, jpeg_quality=85)
    img2_bytes = encode_clean_frame_jpeg(peak_frame_rgb, max_side=720, jpeg_quality=85)

    ctx_prompt = (
        f"Contexto de la serie:\n"
        f"- Ejercicio: {context.get('exercise_name', '')} ({context.get('exercise_type', '')})\n"
        f"- Máquina/Equipo: {context.get('machine_name', 'Libre')} · {context.get('equipment', 'free_weight')}\n"
        f"- Músculo catálogo: {context.get('catalog_primary_muscle', '')}\n"
        f"- Reps: {context.get('total_reps', 0)} · Tempo: {context.get('avg_tempo_str', '')} · "
        f"Pérdida Vel: {context.get('velocity_loss_pct', 0)}% · RIR: {context.get('estimated_rir', '')}\n"
        f"- Plano cámara: {context.get('camera_view', 'lateral')}\n"
        "Imagen 1 = Estiramiento/Fondo. Imagen 2 = Contracción/Bloqueo."
    )

    c = client or _get_genai_client(api_key)
    resp, _used_m = _generate_with_model_fallback(
        client=c,
        contents=[
            types.Part.from_bytes(data=img1_bytes, mime_type="image/jpeg"),
            types.Part.from_bytes(data=img2_bytes, mime_type="image/jpeg"),
            ctx_prompt,
        ],
        config=types.GenerateContentConfig(
            system_instruction=_TECHNIQUE_SYSTEM_PROMPT,
            temperature=0.1,
            response_mime_type="application/json",
            response_schema=TechniqueAuditSchema,
        ),
        timeout_s=timeout_s,
    )
    raw_text = getattr(resp, "text", None) or ""
    parsed = TechniqueAuditSchema.model_validate_json(raw_text)

    stretch_san = _sanitize_alignment(parsed.stretch_alignment)
    peak_san = _sanitize_alignment(parsed.peak_alignment)
    prim_muscle = parsed.primary_muscle
    lim_reason = parsed.limiting_factor_reason

    ex_id_l = f"{context.get('exercise_type', '')} {context.get('exercise_name', '')}".lower()
    synergists_list = list(parsed.synergists)
    is_hip_thrust_vlm = any(k in ex_id_l for k in ("hip_thrust", "hip thrust", "glute_bridge", "puente"))
    if is_hip_thrust_vlm:
        prim_muscle = "Glúteo Mayor"
        lim_reason = (
            "Pico de tensión en extensión completa de cadera (bloqueo superior), donde el fémur queda "
            "horizontal y la resistencia alcanza su máximo brazo de palanca."
        )
        kn_lock = _sanitize_angle(parsed.knee_angle_lockout) or peak_san.knee_angle
        if kn_lock is not None:
            kn_lock = max(40, min(180, kn_lock))
            if 85 <= kn_lock <= 95:
                peak_san = peak_san.model_copy(
                    update={
                        "knee_angle": kn_lock,
                        "status": "optimal",
                        "clinical_note": (
                            f"Tibia vertical en bloqueo (~{kn_lock}°): máximo aislamiento y pico de tensión en Glúteo Mayor."
                        ),
                    }
                )
                synergists_list = [
                    SynergistItemSchema(muscle_name="Isquiosurales (Femoral)", effective_set_credit=0.30),
                    SynergistItemSchema(muscle_name="Cuádriceps", effective_set_credit=0.30),
                ]
            elif kn_lock < 85:
                peak_san = peak_san.model_copy(
                    update={
                        "knee_angle": kn_lock,
                        "status": "caution",
                        "clinical_note": (
                            f"Rodillas cerradas ({kn_lock}° < 90°): los pies muy atrás desplazan mayor demanda al Cuádriceps. "
                            "Adelanta los pies ~5–8 cm para buscar tibia vertical."
                        ),
                    }
                )
                synergists_list = [
                    SynergistItemSchema(muscle_name="Cuádriceps", effective_set_credit=0.50),
                    SynergistItemSchema(muscle_name="Isquiosurales (Femoral)", effective_set_credit=0.20),
                ]
            else:
                peak_san = peak_san.model_copy(
                    update={
                        "knee_angle": kn_lock,
                        "status": "caution",
                        "clinical_note": (
                            f"Rodillas abiertas ({kn_lock}° > 90°): los pies adelantados incrementan la participación de "
                            "Isquiosurales (Femoral). Acerca los talones ~5–8 cm hacia ti para focalizar el Glúteo."
                        ),
                    }
                )
                synergists_list = [
                    SynergistItemSchema(muscle_name="Isquiosurales (Femoral)", effective_set_credit=0.50),
                    SynergistItemSchema(muscle_name="Cuádriceps", effective_set_credit=0.20),
                ]
    elif any(k in ex_id_l for k in ("romanian_deadlift", "deadlift", "peso muerto")):
        kn_s = _sanitize_angle(parsed.knee_angle_bottom) or stretch_san.knee_angle
        if kn_s is not None:
            kn_s = max(105, min(180, kn_s))
            stretch_san = stretch_san.model_copy(update={"knee_angle": kn_s})
            if kn_s <= 152:
                prim_muscle = "Glúteo Mayor"
                if not any("isquio" in s.muscle_name.lower() or "femoral" in s.muscle_name.lower() for s in synergists_list):
                    synergists_list.insert(0, SynergistItemSchema(muscle_name="Isquiosurales (Femoral)", effective_set_credit=0.55))
                if "glúteo" not in lim_reason.lower() and "gluteo" not in lim_reason.lower():
                    lim_reason = (
                        f"Flexión notable de rodilla ({kn_s}°): acorta distalmente los isquiosurales y "
                        f"desplaza la mayor demanda mecánica al Glúteo Mayor."
                    )
            else:
                prim_muscle = "Isquiosurales (Femoral)"
                if not any("glúteo" in s.muscle_name.lower() or "gluteo" in s.muscle_name.lower() for s in synergists_list):
                    synergists_list.insert(0, SynergistItemSchema(muscle_name="Glúteo Mayor", effective_set_credit=0.55))
                if "isquio" not in lim_reason.lower() and "femoral" not in lim_reason.lower():
                    lim_reason = (
                        f"Piernas semirrígidas (rodilla {kn_s}°): máxima elongación y demanda mecánica sobre Isquiosurales."
                    )

    is_lower_hinge = any(
        k in ex_id_l
        for k in ("romanian_deadlift", "deadlift", "peso muerto", "squat", "sentadilla", "hip_thrust", "leg_press")
    )
    stretch_lever_norm = _normalize_lower_body_lever(parsed.stretch_lever, is_lower_hinge)
    peak_lever_norm = _normalize_lower_body_lever(parsed.peak_lever, is_lower_hinge)
    if is_hip_thrust_vlm and peak_lever_norm.tension_minimal:
        peak_lever_norm = peak_lever_norm.model_copy(update={"tension_minimal": False})

    cleaned_syns = _dedupe_synergists(prim_muscle, synergists_list)
    return parsed.model_copy(
        update={
            "stretch_alignment": stretch_san,
            "peak_alignment": peak_san,
            "stretch_lever": stretch_lever_norm,
            "peak_lever": peak_lever_norm,
            "primary_muscle": prim_muscle,
            "limiting_factor_reason": lim_reason,
            "synergists": cleaned_syns,
            "actionable_adjustments": list(parsed.actionable_adjustments[:3]),
            "technique_cues": list(parsed.technique_cues[:3]),
        }
    )


# ---------------------------------------------------------------------------
# Clean Antialiased Vector Overlay Renderer for Brazo de Momento
# ---------------------------------------------------------------------------

def render_moment_arm_overlay(
    frame_rgb: np.ndarray,
    lever: FrameLeverAnchorsSchema,
    max_dim: int = 480,
    jpeg_quality: int = 82,
) -> str:
    """
    Draw thin antialiased (cv2.LINE_AA) plumb line + horizontal moment-arm segments
    from [0..1000] VLM anchors onto a clean frame and return base64 JPEG.
    """
    img = frame_rgb.copy()
    h, w = img.shape[:2]
    long_edge = max(h, w)
    if long_edge > max_dim:
        scale = float(max_dim) / float(long_edge)
        img = cv2.resize(img, (max(2, int(round(w * scale))), max(2, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]

    def _pt(a: AnchorPointSchema) -> Tuple[int, int]:
        return (
            max(0, min(w - 1, int(round(a.x * w / 1000.0)))),
            max(0, min(h - 1, int(round(a.y * h / 1000.0)))),
        )

    lp = _pt(lever.load_point)
    hip_src = lever.hip_joint or lever.primary_joint
    knee_src = lever.knee_joint or lever.secondary_joint
    pj = _pt(hip_src) if hip_src is not None else lp
    sj = _pt(knee_src) if knee_src is not None else None

    # Dashed vertical plumb line through load_point (#FACC15 yellow in RGB: 250, 204, 21)
    dash_len, gap_len = 8, 6
    y_cur = 0
    while y_cur < h:
        y_end = min(h - 1, y_cur + dash_len)
        cv2.line(img, (lp[0], y_cur), (lp[0], y_end), (250, 204, 21), 2, cv2.LINE_AA)
        y_cur += dash_len + gap_len

    if not lever.tension_minimal:
        # Hip / primary joint: Orange/Amber (#F59E0B -> RGB 245, 158, 11)
        if hip_src is not None:
            cv2.line(img, pj, (lp[0], pj[1]), (245, 158, 11), 2, cv2.LINE_AA)
            cv2.circle(img, pj, 5, (245, 158, 11), -1, cv2.LINE_AA)
            cv2.circle(img, pj, 5, (255, 255, 255), 1, cv2.LINE_AA)
        # Knee / secondary joint: Cyan (#38BDF8 -> RGB 56, 189, 248)
        if sj is not None:
            cv2.line(img, sj, (lp[0], sj[1]), (56, 189, 248), 2, cv2.LINE_AA)
            cv2.circle(img, sj, 5, (56, 189, 248), -1, cv2.LINE_AA)
            cv2.circle(img, sj, 5, (255, 255, 255), 1, cv2.LINE_AA)
    else:
        lbl = "Carga alineada - Tension minima"
        font = cv2.FONT_HERSHEY_SIMPLEX
        (tw, th), _ = cv2.getTextSize(lbl, font, 0.45, 1)
        x_box = max(6, (w - tw) // 2 - 8)
        y_box = max(8, h - th - 18)
        cv2.rectangle(img, (x_box, y_box), (x_box + tw + 16, y_box + th + 12), (10, 14, 24), -1)
        cv2.rectangle(img, (x_box, y_box), (x_box + tw + 16, y_box + th + 12), (56, 189, 248), 1)
        cv2.putText(img, lbl, (x_box + 8, y_box + th + 5), font, 0.45, (186, 230, 253), 1, cv2.LINE_AA)

    cv2.circle(img, lp, 5, (250, 204, 21), -1, cv2.LINE_AA)
    cv2.circle(img, lp, 5, (255, 255, 255), 1, cv2.LINE_AA)

    bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
    if not ok:
        return ""
    return base64.b64encode(buf.tobytes()).decode("ascii")
