export function buildKeyframeSelectionPrompt(
  exerciseName: string,
  exerciseFamily: string,
  tileTimestamps: number[]
): string {
  const tilesDesc = tileTimestamps
    .map((t, idx) => `#${idx} (${t.toFixed(1)}s)`)
    .join(', ');

  return `Eres un experto en biomecánica deportiva y visión por computador.
Analizas una imagen Contact Sheet (rejilla 4x3) con 12 fotogramas etiquetados #0..#11: ${tilesDesc}.
Ejercicio: "${exerciseName}" (familia: "${exerciseFamily}").

TAREA 1 — VALIDACIÓN DE ESCENA:
- Marca "scene_valid": false ÚNICAMENTE si la escena está completamente vacía (banco o máquina sin persona) o no hay nadie entrenando.
- Si los discos o la máquina tapan parcialmente las piernas pero el atleta es visible entrenando, marca "scene_valid": true.

TAREA 2 — SELECCIÓN DE FOTOGRAMAS CLAVE:
- "stretch_tile_idx" (0..11): Fotograma de MÁXIMO ESTIRAMIENTO / FONDO:
  * RDL / Peso Muerto / Sentadilla: torso más inclinado / cadera más baja.
  * Hip Thrust: pelvis en el punto MÁS BAJO (cerca del suelo).
  * Empujes: agarres/barra en el punto más profundo junto al pecho.
  * Tracciones / Remos: brazos COMPLETAMENTE EXTENDIDOS adelante.
- "peak_tile_idx" (0..11): Fotograma de MÁXIMA CONTRACCIÓN / BLOQUEO (siempre DISTINTO de stretch_tile_idx):
  * RDL / Sentadilla: atleta erguido de pie.
  * Hip Thrust: pelvis en el punto MÁS ALTO con fémur horizontal.
  * Empujes: codos extendidos arriba/adelante.
  * Tracciones / Remos: codos atrás / agarre pegado al torso.
- "camera_view": ["lateral", "oblique", "frontal", "rear_oblique"].

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO:
{
  "scene_valid": true,
  "invalid_reason": null,
  "stretch_tile_idx": 3,
  "peak_tile_idx": 7,
  "camera_view": "lateral",
  "audit": "Repetición clara en plano lateral."
}`;
}

export function buildTechniqueAuditPrompt(params: {
  exerciseName: string;
  exerciseType: string;
  cameraView: string;
  stretchTimeSec: number;
  peakTimeSec: number;
  kinematicsSummary?: string;
}): string {
  const { exerciseName, exerciseType, cameraView, stretchTimeSec, peakTimeSec, kinematicsSummary } = params;

  return `Eres un Agente Visual de Biomecánica Clínica en MIA.
Recibes 2 imágenes recortadas con CUADRÍCULA 10x10 (ejes X: 0..100 de izquierda a derecha, Y: 0..100 de arriba a abajo):
- IMAGEN 1: Fotograma de ESTIRAMIENTO / FONDO (${stretchTimeSec.toFixed(1)}s).
- IMAGEN 2: Fotograma de CONTRACCIÓN / BLOQUEO (${peakTimeSec.toFixed(1)}s).
Ejercicio: "${exerciseName}" (familia: "${exerciseType}", plano: "${cameraView}").
${kinematicsSummary ? `Resumen cinemático: ${kinematicsSummary}` : ''}

REGLAS DE LECTURA ESPACIAL EN LA CUADRÍCULA [0..100] (OBLIGATORIO):
1. Rellena PRIMERO "facing_direction", "occluded_parts" y "visual_reasoning" describiendo dónde cae cada punto en la cuadrícula 0..100 (ej. "Mira a la izquierda; manos/barra en X=36; glúteo/cadera trasera en X=68, Y=42; rodilla en X=52, Y=64").
2. ANCLAJES EXACTOS [0..100]:
   - "hip_joint": trocánter mayor / vértice POSTERIOR donde el torso gira hacia el glúteo. NUNCA lo pongas sobre el codo, el pecho ni el muslo delantero.
   - "load_point": centro exacto de las MANOS / BARRA (puedes usar la marca sutil W si está visible). NUNCA lo pongas en el borde delantero del disco ni en la cabeza.
   - "knee_joint": centro anatómico de la rodilla (incluso si queda parcialmente detrás del disco).
3. REGLAS BIOMECÁNICAS:
   - Todos los ángulos estrictamente en [0, 180].
   - RDL ("romanian_deadlift"): "knee_angle" en stretch es OBLIGATORIO (105..180, nunca null si se ven muslo y espinilla). Si knee_angle <= 152° -> "primary_muscle": "Glúteo Mayor" (sinergista "Isquiosurales (Femoral)"); si > 152° -> "Isquiosurales (Femoral)" (sinergista "Glúteo Mayor"). Añade sinergistas reales (Erectores Espinales, Trapecio, Antebrazos / Agarre) sin duplicar el principal. En bloqueo erguido, marca "tension_minimal": true.
   - Hip Thrust ("hip_thrust"): "moment_arm_applicable": false, "primary_muscle": "Glúteo Mayor", evalúa "knee_angle" en peak (85–95° óptimo, <85° más Cuádriceps, >95° más Isquiosurales).
   - Remos con apoyo de pecho: NO felicites por "torso estable". Si codos pegados (<=35°) -> "Dorsal Ancho"; si abiertos (>=42°) -> "Espalda Alta (Trapecio y Deltoides Posterior)".
   - Empujes: detecta agarre estrecho / colapso de antebrazos ("narrow_grip_detected": true) y desplaza carga hacia Tríceps.
   - Material visible: habla de "la barra", "mancuernas" o "máquina" según lo que veas en las fotos.

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO EN ESTE ORDEN EXACTO DE CAMPOS:
{
  "facing_direction": "left",
  "occluded_parts": [],
  "visual_reasoning": "Mira a la izquierda; barra/manos en X=42, Y=66; trocánter/cadera trasera en X=66, Y=46; rodilla en X=50, Y=70.",
  "stretch_anchors": {
    "load_point": { "x": 42, "y": 66 },
    "hip_joint": { "x": 66, "y": 46 },
    "knee_joint": { "x": 50, "y": 70 },
    "shoulder_joint": { "x": 38, "y": 40 },
    "ankle_joint": { "x": 52, "y": 89 },
    "elbow_joint": null,
    "tension_minimal": false
  },
  "peak_anchors": {
    "load_point": { "x": 49, "y": 54 },
    "hip_joint": { "x": 51, "y": 48 },
    "knee_joint": { "x": 50, "y": 70 },
    "shoulder_joint": { "x": 49, "y": 26 },
    "ankle_joint": { "x": 51, "y": 89 },
    "elbow_joint": null,
    "tension_minimal": true
  },
  "angles": {
    "stretch": { "elbow_angle": null, "shoulder_abduction": null, "hip_angle": 68, "knee_angle": 158, "torso_inclination": 76, "narrow_grip_detected": false },
    "peak": { "elbow_angle": null, "shoulder_abduction": null, "hip_angle": 176, "knee_angle": 174, "torso_inclination": 4, "narrow_grip_detected": false }
  },
  "alignment_status": { "stretch": "optimal", "peak": "optimal" },
  "clinical_notes": {
    "stretch": "Bisagra de cadera controlada con la barra pegada al centro de gravedad.",
    "peak": "Bloqueo erguido completo sin hiperextensión lumbar."
  },
  "primary_muscle": "Isquiosurales (Femoral)",
  "synergists": [
    { "muscle_name": "Glúteo Mayor", "effective_set_credit": 0.45, "reason": "Asiste en la extensión de cadera." },
    { "muscle_name": "Erectores Espinales", "effective_set_credit": 0.3, "reason": "Estabilizan isométricamente la columna." }
  ],
  "cues": [
    {
      "badge": "Bisagra Limpia",
      "type": "positive",
      "frame_target": "stretch",
      "message": "Cadera desplazada atrás manteniendo tibia estable.",
      "technical_fix": "Mantén la barra rozando los muslos en las últimas repeticiones.",
      "affected_joint": "hip"
    }
  ],
  "moment_arm_applicable": true,
  "moment_arm_assessment": "Brazo de momento elevado sobre la cadera en estiramiento y mínimo en el bloqueo.",
  "limiting_factor_reason": "Máxima elongación y torque sobre la cadera en el fondo.",
  "actionable_adjustments": ["Conserva la barra pegada al muslo durante toda la bajada."]
}`;
}

export function buildVerifyAnchorsPrompt(params: {
  exerciseFamily: string;
  facingDirection: string;
  failedChecks: string[];
  currentAnchorsJson: string;
}): string {
  return `Observa la imagen con los marcadores YA DIBUJADOS sobre la cuadrícula 0–100:
- Línea amarilla discontinua = load_point (barra/manos)
- Círculo naranja etiquetado CADERA = hip_joint
- Círculo cian etiquetado RODILLA = knee_joint

Contexto: ejercicio "${params.exerciseFamily}", orientación "${params.facingDirection}".
Chequeos geométricos fallidos: ${params.failedChecks.join('; ')}.
Coordenadas actuales: ${params.currentAnchorsJson}.

Comprueba visualmente cada marcador: si el círculo naranja CADERA está sobre el codo, torso o muslo delantero, o la línea amarilla está en el borde del disco/cabeza en lugar de las manos/barra, devuelve las coordenadas corregidas exactas { "x": 0..100, "y": 0..100 } leyendo la cuadrícula.

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO:
{
  "needs_correction": true,
  "correction_note": "Movida CADERA al trocánter posterior y barra al centro de las manos.",
  "corrected_anchors": {
    "load_point": { "x": 42, "y": 66 },
    "hip_joint": { "x": 66, "y": 46 },
    "knee_joint": { "x": 50, "y": 70 }
  }
}`;
}
