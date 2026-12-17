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
  * Patada de Glúteo en Polea ("glute_kickback", "cable_kickback"): pierna activa adelantada / máxima flexión de cadera.
- "peak_tile_idx" (0..11): Fotograma de 2. CONTRACCIÓN / BLOQUEO (siempre DISTINTO de stretch_tile_idx, máximo acortamiento):
  * Empujes: codos MÁS EXTENDIDOS arriba/adelante.
  * Tracciones / Remos: codos MÁS FLEXIONADOS / tirón completado pegado al torso.
  * Curl de Bíceps: codos MÁS FLEXIONADOS (antebrazo subido al máximo, ~35°–65°, NUNCA brazo estirado).
  * Bisagras / Piernas: extensión/acortamiento completo (en RDL/Peso Muerto elige el instante de llegada arriba/transición de bloqueo, antes de pausas estáticas largas; en Hip Thrust pelvis arriba).
  * Patada de Glúteo en Polea ("glute_kickback", "cable_kickback"): pierna activa extendida atrás / máxima extensión de cadera.
- "camera_view": ["lateral", "oblique", "frontal", "rear_oblique"].
- VALIDACIÓN ESTRICTA DE PRESENCIA Y ENCUADRE POR FOTOGRAMA:
  * Evalúa si en el tile elegido para "stretch_tile_idx" el atleta está claramente presente, centrado y con las articulaciones clave visibles ("stretch_frame_valid": true/false). Haz lo mismo para "peak_tile_idx" ("peak_frame_valid": true/false).
  * Si un tile tiene el asiento vacío, está cortado o es una transición borrosa, busca otro tile más limpio en el Contact Sheet o indica un alternativo en "alt_stretch_tile_idx" / "alt_peak_tile_idx".
- IDIOMA OBLIGATORIO: redacta "invalid_reason" y "audit" EXCLUSIVAMENTE en ESPAÑOL (prohibido el inglés).

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO:
{
  "scene_valid": true,
  "invalid_reason": null,
  "stretch_tile_idx": 3,
  "peak_tile_idx": 7,
  "stretch_frame_valid": true,
  "peak_frame_valid": true,
  "alt_stretch_tile_idx": null,
  "alt_peak_tile_idx": null,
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
0. IDIOMA Y CALIDAD DE FOTOGRAMA (OBLIGATORIO):
   - Redacta TODOS los textos EXCLUSIVAMENTE en ESPAÑOL (prohibido el inglés).
   - Evalúa PRIMERO "stretch_frame_valid" y "peak_frame_valid" (true SOLO si el atleta principal está claramente presente en ese fotograma con sus articulaciones clave visibles; false si es un asiento/máquina vacía, sujeto cortado o fuera de plano) y "phase_order_valid" (true si IMAGEN 1 es realmente mayor estiramiento y IMAGEN 2 mayor contracción/bloqueo; false si están invertidos o repetidos en la misma fase).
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
   - Patada de Glúteo en Polea ("glute_kickback", "cable_kickback"): "primary_muscle": "Glúteo Mayor". Ancla "load_point" exactamente en el tobillo/tobillera del cable, "force_origin" en la polea siguiendo la línea real del cable, "hip_joint" en la cadera/trocánter y "knee_joint" en la rodilla de la pierna activa (PROHIBIDO devolver solo hombro/codo como palanca principal). Evalúa flexión/extensión real de cadera, estabilidad pélvica/lumbar y ángulo cable–fémur. PROHIBIDO aplicar reglas de Hip Thrust (85°–95° de rodilla o "acerca los talones").
   - Remo en T ("t_bar_row"): "primary_muscle" SIEMPRE es "Espalda Alta" (nunca "Dorsal Ancho" como principal). Rellena "t_bar_grip": "pronated" | "neutral" | "semi_pronated". Si es prono, prioriza Espalda Alta con aporte secundario menor de Dorsal Ancho; si es neutro/semiprono, mantén Espalda Alta como principal e incrementa el peso/sinergia de Dorsal Ancho junto a Deltoides Posterior y Flexores del Codo.
   - Otros remos ("row_machine", "seated_row", "cable_row", "dumbbell_row"): rellena "row_grip_profile": "close_lat" | "wide_upper_back" evaluando el agarre y la abducción real del húmero en 2. Contracción (con apoyo de pecho NO felicites por "torso estable"):
     * Agarre cerrado/neutro o codos pegados al torso (shoulder_abduction <= 48°, tracción hacia la cadera) -> "row_grip_profile": "close_lat", "primary_muscle": "Dorsal Ancho", synergists: "Espalda Alta (Trapecio y Romboides)", "Deltoides Posterior", "Flexores del Codo (Braquial y Bíceps)" y cues de extensión de hombro (codos hacia atrás y abajo pegados al costado).
     * Agarre abierto/prono o codos separados del torso (shoulder_abduction > 48°, tracción alta hacia el pecho) -> "row_grip_profile": "wide_upper_back", "primary_muscle": "Espalda Alta (Trapecio y Deltoides Posterior)", synergists: "Dorsal Ancho", "Flexores del Codo (Braquial y Bíceps)" y cues de abducción horizontal y retracción escapular.
   - Empujes: detecta agarre estrecho / colapso de antebrazos ("narrow_grip_detected": true) y desplaza carga hacia Tríceps. En press inclinado usa la subregión "Pectoral Mayor (Fibras Claviculares)".
   - Aislamientos de codo ("biceps_curl", "triceps_extension"): mantén el foco muscular coherente ("Bíceps Braquial", "Tríceps Braquial") y en poleas alinea "force_origin" con la dirección real del cable.
   - Elevaciones laterales / Delts Machine ("lateral_raise", "Delts Machine"): aunque la cámara grabe desde atrás, evalúa estrictamente la abducción lateral para "Deltoides Lateral" (sinergistas válidos: "Trapecio (Fibras Superiores)" y "Estabilizadores del Hombro"). PROHIBIDO diagnosticarlo como pájaros, deltoides posterior, abducción transversal o infraespinoso.
   - "alignment_stimulus_impact" (OBLIGATORIO, 1–2 frases en español): explica concretamente cómo la postura, agarre, trayectoria o dirección del cable observado en el usuario mantiene el estímulo en el músculo objetivo o lo desvía hacia un sinergista. PROHIBIDO repetir la frase de fatiga o del factor limitante principal.
   - Abductor de cadera ("hip_abduction"): "primary_muscle": "Glúteo Medio" e incluye SIEMPRE "Glúteo Mayor" y "Tensor de la Fascia Lata (TFL)" entre los sinergistas. Si el plano es lateral o lejano y no se ve nítida la pierna activa, indica que el ángulo es orientativo y prioriza el recorrido de la máquina.
   - Material visible: habla de "la barra", "mancuernas" o "máquina" según lo que veas en las fotos.

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO EN ESTE ORDEN EXACTO DE CAMPOS:
{
  "facing_direction": "left",
  "occluded_parts": [],
  "stretch_frame_valid": true,
  "peak_frame_valid": true,
  "phase_order_valid": true,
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
  "alignment_stimulus_impact": "Mantener la barra pegada a los muslos evita que el torque lumbar disperse el estímulo fuera de la cadera.",
  "actionable_adjustments": ["Conserva la barra pegada al muslo durante toda la bajada."]
}`;
}

export function buildVerifyAnchorsPrompt(params: {
  exerciseFamily: string;
  facingDirection: string;
  stretchAnchorsJson: string;
  peakAnchorsJson: string;
}): string {
  return `Eres un auditor visual INDEPENDIENTE, CIEGO y CRÍTICO de biomecánica (NO asumas que hay un atleta entrenando ni apruebes por defecto).
Analizas la imagen compuesta A (izquierda: supuesto Estiramiento) y B (derecha: supuesto Bloqueo) sobre cuadrículas 0..100 independientes (ejercicio "${params.exerciseFamily}", orientación "${params.facingDirection}"). Los círculos muestran puntos propuestos SIN etiquetas de texto.

PASO 1 — DESCRIPCIÓN LITERAL DESTRUCTIVA (obligatoria al principio del JSON):
- "stretch_literal_scene": Describe literalmente en 1 frase qué hay en el centro del banco/máquina en A, sin asumir que el ejercicio está ocurriendo (ej. "banco azul vacío con una toalla roja" o "atleta inclinado sujetando mancuernas").
- "peak_literal_scene": Describe literalmente en 1 frase qué hay en el centro del banco/máquina en B.
- "under_stretch_markers": ¿Qué parte del cuerpo u objeto inanimado (respaldo, toalla, aire, disco) tocan exactamente los círculos en A?
- "under_peak_markers": ¿Qué parte del cuerpo u objeto inanimado tocan exactamente los círculos en B?

PASO 2 — EVALUACIÓN RIGUROSA:
- "athlete_clearly_performing_stretch": true SOLO si el atleta está claramente entrenando en A (false si es banco vacío, toalla, aire o sujeto cortado).
- "athlete_clearly_performing_peak": true SOLO si el atleta está claramente entrenando en B.
- "phases_distinct_and_correct": ¿Son A y B fases distintas y coherentes (A mayor estiramiento, B mayor contracción/bloqueo)?
- "joints_on_real_anatomy": ¿Cae cada círculo exactamente sobre anatomía real (nunca sobre aire, respaldo, pesas o ropa suelta)?

Coordenadas actuales A (stretch): ${params.stretchAnchorsJson}
Coordenadas actuales B (peak): ${params.peakAnchorsJson}

Devuelve JSON estricto en ESPAÑOL en este orden exacto:
{
  "stretch_literal_scene": "Atleta en banco inclinado bajando mancuernas hacia el pecho.",
  "peak_literal_scene": "Atleta en banco inclinado con codos extendidos arriba.",
  "under_stretch_markers": "Hombro, codo y mancuerna derecha sobre anatomía real.",
  "under_peak_markers": "Hombro, codo y agarre sobre anatomía real.",
  "athlete_clearly_performing_stretch": true,
  "athlete_clearly_performing_peak": true,
  "phases_distinct_and_correct": true,
  "joints_on_real_anatomy": false,
  "all_accurate": false,
  "correction_note": "Ajustado S al hombro cercano.",
  "stretch_corrections": {
    "shoulder_joint": { "x": 58, "y": 32 }
  },
  "peak_corrections": {}
}`;
}
