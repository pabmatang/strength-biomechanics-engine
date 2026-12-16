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

TAREA 2 — SELECCIÓN DE FOTOGRAMAS CLAVE (DEFINICIÓN INEQUÍVOCA POR PATRÓN):
- "stretch_tile_idx" (0..11): Fotograma de 1. ESTIRAMIENTO / FONDO (máxima elongación del músculo objetivo):
  * Empujes ("bench_press", "incline_press", "chest_press", "shoulder_press", "dips", "tricep_extension"): codos MÁS FLEXIONADOS / agarre o barra más próximo al pecho o hombro.
  * Tracciones / Remos ("row_machine", "seated_row", "t_bar_row", "cable_row", "lat_pulldown", "pull_up"): brazos MÁS EXTENDIDOS / tracción alejada.
  * Curl de Bíceps ("bicep_curl", "preacher_curl", "hammer_curl"): brazo MÁS EXTENDIDO / codo más abierto (~150°–175°).
  * Bisagras / Piernas ("romanian_deadlift", "deadlift", "squat", "leg_press", "hip_thrust", "leg_extension", "leg_curl"): máxima flexión/elongación (torso inclinado en RDL, pelvis abajo en Hip Thrust, rodilla flexionada en sentadilla/prensa).
- "peak_tile_idx" (0..11): Fotograma de 2. CONTRACCIÓN / BLOQUEO (siempre DISTINTO de stretch_tile_idx, máximo acortamiento):
  * Empujes: codos MÁS EXTENDIDOS arriba/adelante.
  * Tracciones / Remos: codos MÁS FLEXIONADOS / tirón completado pegado al torso.
  * Curl de Bíceps: codos MÁS FLEXIONADOS (antebrazo subido al máximo, ~35°–65°, NUNCA brazo estirado).
  * Bisagras / Piernas: extensión/acortamiento completo (en RDL/Peso Muerto elige el instante de llegada arriba/transición de bloqueo, antes de pausas estáticas largas; en Hip Thrust pelvis arriba).
- "camera_view": ["lateral", "oblique", "frontal", "rear_oblique"].
- IDIOMA OBLIGATORIO: redacta "invalid_reason" y "audit" EXCLUSIVAMENTE en ESPAÑOL (prohibido el inglés).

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

REGLAS DE LECTURA ESPACIAL Y SEMILLAS EN LA CUADRÍCULA [0..100] (OBLIGATORIO):
0. IDIOMA OBLIGATORIO (100% ESPAÑOL): redacta TODOS los textos ("visual_reasoning", "clinical_notes", "cues", "moment_arm_assessment", "limiting_factor_reason", "actionable_adjustments") EXCLUSIVAMENTE en ESPAÑOL. Prohibido usar frases o palabras en inglés.
1. Rellena PRIMERO "facing_direction", "occluded_parts" y "visual_reasoning" describiendo dónde cae cada punto en la cuadrícula 0..100.
2. SEMILLAS DE REFERENCIA (letras S, E, W, H, K, A):
   - Las letras S (hombro), E (codo), W (muñeca/mano), H (cadera), K (rodilla), A (tobillo) muestran la estimación inicial de un detector automático. Úsalas como referencia visual en la cuadrícula 0..100: si una letra cae exactamente sobre la articulación real, conserva su posición; si está desplazada por ropa ancha, discos o la máquina, recolócala en las coordenadas exactas de la anatomía real.
3. VECTOR DE FUERZA UNIVERSAL ("force_mode", "load_point", "force_origin"):
   - "force_mode":
     * Usa "gravity_vertical" SOLO cuando la carga sea PESO LIBRE (barra o mancuernas sin polea ni brazo articulado de máquina). En ese caso, "force_origin" = { "x": load_point.x, "y": 100 }.
     * Usa "directed_axis" SIEMPRE en máquinas de palanca, convergentes/divergentes y poleas ("chest_press", "row_machine", "shoulder_press", "leg_press", "lat_pulldown", "cable_*"). Coloca "load_point" exactamente en el agarre/manos y coloca "force_origin" en la dirección REAL en la que actúa la resistencia/palanca (siguiendo el eje o trayectoria de empuje/tracción de la máquina, NUNCA una línea vertical arbitraria si la máquina empuja o tira en diagonal o arco).
     * REGLA FÍSICA CRÍTICA EN MÁQUINAS DE PALANCA CON EJE DE GIRO (row_machine, chest_press, shoulder_press, t_bar_row): la línea de resistencia ("force_line": load_point -> force_origin) NO va a lo largo de la barra metálica estructural de la máquina. La resistencia actúa PERPENDICULAR (90°) al brazo metálico de la palanca, es decir, tangente al arco de movimiento y alineada con la dirección real en la que el agarre empuja o tira.
     * "axial_pad": carga directa sobre cojín/pelvis (hip thrust).
   - Devuelve TODAS las articulaciones visibles del patrón (tren inferior: shoulder_joint, hip_joint, knee_joint, ankle_joint; tren superior: shoulder_joint, elbow_joint, wrist_joint, hip_joint).
   - "hip_joint" es el trocánter mayor / vértice POSTERIOR donde el torso gira hacia el glúteo, NUNCA el codo ni el muslo delantero.
   - "load_point" es el centro exacto de las MANOS / AGARRE / BARRA, NUNCA el borde del disco ni la cabeza.
3. REGLAS BIOMECÁNICAS:
   - Todos los ángulos estrictamente en [0, 180].
   - RDL ("romanian_deadlift") y Peso Muerto: compara explícitamente la flexión de rodilla (ángulo muslo–tibia y adelanto de rodilla) frente a la inclinación del torso. "knee_angle" en stretch es OBLIGATORIO (105..180, nunca null si se ven muslo y espinilla). Si observas flexión notable de rodilla en el fondo ("knee_angle <= 156°" o rodilla claramente doblada hacia delante), NO clasifiques como "Isquiosurales (Femoral)" -> usa "primary_muscle": "Glúteo Mayor" (sinergistas: "Isquiosurales (Femoral)", "Erectores Espinales", "Antebrazos / Agarre"); solo si las piernas están prácticamente rectas ("knee_angle > 156°") usa "Isquiosurales (Femoral)". En bloqueo erguido, marca "tension_minimal": true.
   - Peso Muerto Convencional ("deadlift", desde el suelo): si knee_angle <= 125° -> "primary_muscle": "Cuádriceps" (sinergistas: "Glúteo Mayor", "Isquiosurales (Femoral)", "Erectores Espinales"); si 125° < knee_angle <= 152° -> "Glúteo Mayor"; si > 152° -> "Isquiosurales (Femoral)".
   - Hip Thrust ("hip_thrust"): "moment_arm_applicable": false, "primary_muscle": "Glúteo Mayor", evalúa "knee_angle" en peak (85–95° óptimo, <85° más Cuádriceps, >95° más Isquiosurales). En Hip Thrust, ancla "hip_joint" exactamente en el trocánter mayor (centro lateral de la cadera/pelvis donde apoya el eje de la barra, no en el abdomen ni en el muslo) y "knee_joint" en el centro de la rótula/articulación de la rodilla de la pierna más cercana a cámara.
   - Remo en T ("t_bar_row"): "primary_muscle" SIEMPRE es "Espalda Alta" (nunca "Dorsal Ancho" como principal). Rellena "t_bar_grip": "pronated" | "neutral" | "semi_pronated". Si es prono, prioriza Espalda Alta con aporte secundario menor de Dorsal Ancho; si es neutro/semiprono, mantén Espalda Alta como principal e incrementa el peso/sinergia de Dorsal Ancho junto a Deltoides Posterior y Flexores del Codo.
   - Otros remos ("row_machine", "seated_row", "cable_row", "dumbbell_row"): rellena "row_grip_profile": "close_lat" | "wide_upper_back" evaluando el agarre y la abducción real del húmero en 2. Contracción (con apoyo de pecho NO felicites por "torso estable"):
     * Agarre cerrado/neutro o codos pegados al torso (shoulder_abduction <= 48°, tracción hacia la cadera) -> "row_grip_profile": "close_lat", "primary_muscle": "Dorsal Ancho", synergists: "Espalda Alta (Trapecio y Romboides)", "Deltoides Posterior", "Flexores del Codo (Braquial y Bíceps)" y cues de extensión de hombro (codos hacia atrás y abajo pegados al costado).
     * Agarre abierto/prono o codos separados del torso (shoulder_abduction > 48°, tracción alta hacia el pecho) -> "row_grip_profile": "wide_upper_back", "primary_muscle": "Espalda Alta (Trapecio y Deltoides Posterior)", synergists: "Dorsal Ancho", "Flexores del Codo (Braquial y Bíceps)" y cues de abducción horizontal y retracción escapular.
   - Empujes: detecta agarre estrecho / colapso de antebrazos ("narrow_grip_detected": true) y desplaza carga hacia Tríceps. En press inclinado usa la subregión "Pectoral Mayor (Fibras Claviculares)".
   - Aislamientos de codo ("biceps_curl", "triceps_extension") y hombro ("lateral_raise"): mantén el foco muscular coherente ("Bíceps Braquial", "Tríceps Braquial", "Deltoides Lateral") y en poleas alinea "force_origin" con la dirección real del cable. En elevaciones laterales en máquina, mide "shoulder_abduction" real según la elevación lateral del brazo (~75°–95° arriba, <30° abajo) y "elbow_angle" real.
   - Abductor de cadera ("hip_abduction"): "primary_muscle": "Glúteo Medio" e incluye SIEMPRE "Glúteo Mayor" y "Tensor de la Fascia Lata (TFL)" entre los sinergistas. Si el plano es lateral o lejano y no se ve nítida la pierna activa, indica que el ángulo es orientativo y prioriza el recorrido de la máquina.
   - Material visible: habla de "la barra", "mancuernas" o "máquina" según lo que veas en las fotos.

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO EN ESTE ORDEN EXACTO DE CAMPOS:
{
  "facing_direction": "left",
  "occluded_parts": [],
  "visual_reasoning": "Mira a la izquierda; barra/manos en X=42, Y=66; trocánter/cadera trasera en X=66, Y=46; rodilla en X=50, Y=70.",
  "stretch_anchors": {
    "force_mode": "gravity_vertical",
    "load_point": { "x": 42, "y": 66 },
    "force_origin": { "x": 42, "y": 100 },
    "hip_joint": { "x": 66, "y": 46 },
    "knee_joint": { "x": 50, "y": 70 },
    "shoulder_joint": { "x": 38, "y": 40 },
    "ankle_joint": { "x": 52, "y": 89 },
    "elbow_joint": null,
    "wrist_joint": { "x": 42, "y": 66 },
    "tension_minimal": false
  },
  "peak_anchors": {
    "force_mode": "gravity_vertical",
    "load_point": { "x": 49, "y": 54 },
    "force_origin": { "x": 49, "y": 100 },
    "hip_joint": { "x": 51, "y": 48 },
    "knee_joint": { "x": 50, "y": 70 },
    "shoulder_joint": { "x": 49, "y": 26 },
    "ankle_joint": { "x": 51, "y": 89 },
    "elbow_joint": null,
    "wrist_joint": { "x": 49, "y": 54 },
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
  "row_grip_profile": null,
  "t_bar_grip": null,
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
  stretchAnchorsJson: string;
  peakAnchorsJson: string;
}): string {
  return `Eres un auditor visual de biomecánica. Revisa los marcadores ya dibujados en A: ESTIRAMIENTO (mitad izquierda) y B: BLOQUEO (mitad derecha) sobre sus cuadrículas 0..100 independientes (ejercicio "${params.exerciseFamily}", orientación "${params.facingDirection}"):
1. PRESENCIA Y FASE REAL: ¿Está el sujeto presente y bien encuadrado en ambos fotogramas (A y B)? ¿Corresponde realmente cada imagen a su fase (ej. en curl de bíceps, B debe mostrar el codo flexionado; en elevaciones laterales, B debe mostrar el brazo elevado lateralmente; en peso muerto, A muestra el fondo y B la transición/bloqueo)?
2. PRECISIÓN ANATÓMICA: ¿Cada punto del esqueleto (S=hombro, E=codo, W=muñeca, H=cadera, K=rodilla, A=tobillo) cae exactamente sobre su centro anatómico real y coincide con la postura visible (sin colapsar ni solaparse, ni sobre ropa flotante, el fondo o un disco)? En Hip Thrust, ancla hip_joint (H) exactamente en el trocánter mayor y knee_joint (K) en el centro de la rótula de la pierna cercana. En Peso Muerto, verifica que K refleja la flexión real de la rodilla respecto al fémur y la tibia.
3. VECTOR DE FUERZA: ¿Está "load_point" sobre las manos/agarre y la línea amarilla discontinua ("force_line") sigue la dirección REAL de resistencia de la máquina/polea (perpendicular 90° al brazo metálico de palanca, nunca vertical arbitraria ni siguiendo el poste metálico al suelo) o la gravedad vertical en peso libre?
4. REGLA ESTRICTA: Si detectas CUALQUIER inconsistencia visual evidente en fase, articulación o línea de fuerza, DEBES marcar "all_accurate": false y devolver las coordenadas corregidas en stretch_corrections / peak_corrections (no apruebes por defecto).
5. IDIOMA: escribe "correction_note" exclusivamente en ESPAÑOL.

Coordenadas actuales A (stretch): ${params.stretchAnchorsJson}
Coordenadas actuales B (peak): ${params.peakAnchorsJson}

Devuelve JSON estricto indicando SOLO los puntos a mover en 0..100 (si todo es preciso, deja stretch_corrections y peak_corrections vacíos {} y "all_accurate": true):
{
  "all_accurate": false,
  "correction_note": "Ajustado S al hombro cercano y force_origin hacia la polea.",
  "stretch_corrections": {
    "shoulder_joint": { "x": 58, "y": 32 }
  },
  "peak_corrections": {}
}`;
}
