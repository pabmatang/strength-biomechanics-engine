export function buildKeyframeSelectionPrompt(
  exerciseName: string,
  exerciseType: string,
  tileTimestampsSec: number[]
): string {
  const tilesDesc = tileTimestampsSec
    .map((t, idx) => `#${idx} (${t.toFixed(1)}s)`)
    .join(', ');

  return `Eres un experto en biomecánica deportiva y visión por computador.
Analizas una imagen Contact Sheet (rejilla 4x3) con 12 fotogramas etiquetados #0..#11 en su esquina superior izquierda: ${tilesDesc}.
Ejercicio reportado: "${exerciseName}" (familia/tipo: "${exerciseType}").

TAREA 1 — VALIDACIÓN DE ESCENA:
- Marca "scene_valid": false ÚNICAMENTE si la escena está completamente vacía (banco o máquina sin persona), si no hay nadie entrenando o si es imposible identificar movimiento alguno.
- Si los discos olímpicos, la barra o la máquina tapan parcialmente la cadera o piernas pero el atleta es visible entrenando, marca "scene_valid": true.

TAREA 2 — SELECCIÓN EXACTA DE FOTOGRAMAS CLAVE:
- "stretch_tile_idx" (0..11): Fotograma de MÁXIMO ESTIRAMIENTO / FONDO de la repetición:
  * En Peso Muerto Rumano / Peso Muerto / Sentadilla: torso más inclinado o cadera más baja (máxima flexión de cadera / bajada).
  * En Hip Thrust / Puente de Glúteo: pelvis / cadera en el punto MÁS BAJO (cerca del suelo, nunca arriba).
  * En Empujes (press banca/inclinado/hombro): mancuernas/barra/agarres en el punto más bajo/profundo pegado al pecho u hombros.
  * En Tracciones / Remos / Jalones: brazos COMPLETAMENTE EXTENDIDOS (máximo estiramiento dorsal/escapular).
- "peak_tile_idx" (0..11): Fotograma de MÁXIMA CONTRACCIÓN / BLOQUEO de la repetición:
  * En Peso Muerto Rumano / Sentadilla: atleta completamente erguido de pie.
  * En Hip Thrust: pelvis / cadera en el punto MÁS ALTO con extensión completa de cadera y fémur horizontal.
  * En Empujes: codos extendidos arriba/adelante en bloqueo.
  * En Tracciones / Remos / Jalones: codos atrás / barra o agarre pegado al torso/pecho.
- IMPORTANTE: "stretch_tile_idx" y "peak_tile_idx" deben ser fotogramas DISTINTOS de la misma repetición o ciclo cercano.
- "camera_view": elige uno de ["lateral", "oblique", "frontal", "rear_oblique"].

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO (sin markdown ni texto extra) con esta estructura exacta:
{
  "scene_valid": true,
  "invalid_reason": null,
  "stretch_tile_idx": 3,
  "peak_tile_idx": 7,
  "camera_view": "lateral"
}`;
}

export function buildTechniqueAuditPrompt(params: {
  exerciseName: string;
  exerciseType: string;
  cameraView: string;
  stretchTimeSec: number;
  peakTimeSec: number;
  localSummary?: string;
}): string {
  const { exerciseName, exerciseType, cameraView, stretchTimeSec, peakTimeSec, localSummary } = params;

  return `Eres un Arquitecto de Biomecánica Clínica y Entrenador de Fuerza en MIA.
Recibes 2 fotogramas HD limpios de una repetición representativa del ejercicio "${exerciseName}" (tipo: "${exerciseType}", plano: "${cameraView}"):
- IMAGEN 1: Fotograma de ESTIRAMIENTO / FONDO (${stretchTimeSec.toFixed(1)}s).
- IMAGEN 2: Fotograma de CONTRACCIÓN / BLOQUEO (${peakTimeSec.toFixed(1)}s).
${localSummary ? `Contexto cinemático local: ${localSummary}` : ''}

REGLAS BIOMECÁNICAS OBLIGATORIAS:
1. ÁNGULOS ANATÓMICOS INTERNOS [0°, 180°]:
   - Nunca devuelvas ángulos > 180° ni < 0°.
   - En Peso Muerto Rumano / Bisagra de cadera, estima el ángulo real de rodilla y cadera aunque un disco tape parcialmente (rodilla típica en RDL: 140°–175°; nunca inventes 40° con piernas casi rectas).
   - Evalúa estado ("optimal", "caution", "risk") y escribe notas clínicas en español conciso (1–2 frases).
2. PESO MUERTO RUMANO / BISAGRA DE CADERA (si aplica):
   - Observa la flexión real de la rodilla en IMAGEN 1 (Fondo), aunque un disco tape parcialmente:
     * Si la rodilla está claramente flexionada (~125°–150°, tibia inclinada o muslo bajando) -> reporta el ángulo real (< 150°) y "primary_muscle": "Glúteo Mayor" (mayor flexión de rodilla desplaza el brazo de momento al glúteo y acorta/descarga los isquiosurales).
     * Solo si la rodilla está casi completamente extendida (~155°–180°, tibia vertical) -> "primary_muscle": "Isquiosurales (Femoral)" (máximo estiramiento en isquios).
   - En "stretch_lever" y "peak_lever", devuelve coordenadas normalizadas [0..1000] (donde (0,0) es arriba-izquierda y (1000,1000) abajo-derecha):
     * "load_point": centro exacto de las MANOS / BARRA (nunca en la cabeza ni en el borde lejano del disco).
     * "hip_joint": centro anatómico real de la CADERA / TROCANTER (centro del perfil glúteo-cadera; nunca en el codo/pecho).
     * "knee_joint": centro anatómico real de la RODILLA (aunque quede detrás del disco).
     * "shoulder_joint", "ankle_joint", "elbow_joint": opcionales [0..1000].
     * En IMAGEN 2 (Bloqueo erguido de pie): marca "tension_minimal": true si la barra cuelga verticalmente alineada sobre cadera/tobillos.
3. HIP THRUST / PUENTE DE GLÚTEO (si aplica):
   - "primary_muscle": siempre "Glúteo Mayor".
   - Mide con precisión "knee_angle_lockout" en IMAGEN 2 (Bloqueo arriba):
     * 85°–95° (tibia vertical): "optimal" — tibia vertical en bloqueo (~90°): máximo pico de tensión en Glúteo Mayor.
     * < 85° (pies muy atrás): "caution" — rodillas cerradas desplazan carga al Cuádriceps.
     * > 95° (pies muy adelantados): "caution" — rodillas abiertas aumentan participación de Isquiosurales.
   - "limiting_factor_reason": explica el pico de tensión arriba con fémur horizontal (NUNCA digas que la máxima tensión es abajo).
4. REMOS / TRACCIONES CON APOYO DE PECHO (ej. T-Bar Row, Remo en Máquina, Remo Gironda):
   - NO felicites por "torso estable" si hay almohadilla pectoral. Evalúa recorrido del codo, retracción escapular y el ángulo de abducción de hombro ("shoulder_abduction"):
     * Agarre cerrado / neutra con codos pegados al costado hacia la cadera ("shoulder_abduction" <= 35°): "primary_muscle": "Dorsal Ancho" (sinergistas: Trapecio Medio, Bíceps Braquial).
     * Agarre ancho / prono con codos abiertos ("shoulder_abduction" >= 42°): "primary_muscle": "Espalda Alta (Trapecio y Deltoides Posterior)" (sinergistas: Dorsal Ancho, Bíceps Braquial).
5. EMPUJES FRONTALES (press inclinado/banca/máquina):
   - Si en IMAGEN 1 las muñecas caen claramente por dentro de los codos/hombros (agarre estrecho), marca "narrow_grip_detected": true, status "caution" y refleja mayor participación de Tríceps Braquial.
6. SINERGISTAS SIN DUPLICADOS:
   - "synergists" NO debe incluir nunca el músculo puesto en "primary_muscle".

RESPONDE EXCLUSIVAMENTE CON JSON VÁLIDO (sin markdown ni texto extra) siguiendo este esquema exacto:
{
  "detected_equipment": "barra olímpica",
  "knee_angle_bottom": 162,
  "knee_angle_lockout": 174,
  "stretch_alignment": {
    "status": "optimal",
    "elbow_angle": null,
    "shoulder_abduction": null,
    "hip_angle": 68,
    "knee_angle": 162,
    "torso_inclination": 78,
    "narrow_grip_detected": false,
    "clinical_note": "Bisagra de cadera profunda con rodilla estable (~162°) y columna neutra."
  },
  "peak_alignment": {
    "status": "optimal",
    "elbow_angle": null,
    "shoulder_abduction": null,
    "hip_angle": 176,
    "knee_angle": 174,
    "torso_inclination": 4,
    "narrow_grip_detected": false,
    "clinical_note": "Extensión completa de cadera en bloqueo sin hiperextensión lumbar."
  },
  "stretch_lever": {
    "load_point": { "x": 460, "y": 640 },
    "hip_joint": { "x": 620, "y": 510 },
    "knee_joint": { "x": 520, "y": 710 },
    "shoulder_joint": { "x": 455, "y": 420 },
    "ankle_joint": { "x": 540, "y": 890 },
    "elbow_joint": null,
    "tension_minimal": false,
    "moment_arm_split": [
      { "label": "Cadera", "pct": 72 },
      { "label": "Rodilla", "pct": 28 }
    ]
  },
  "peak_lever": {
    "load_point": { "x": 510, "y": 540 },
    "hip_joint": { "x": 530, "y": 500 },
    "knee_joint": { "x": 525, "y": 710 },
    "shoulder_joint": { "x": 510, "y": 290 },
    "ankle_joint": { "x": 530, "y": 890 },
    "elbow_joint": null,
    "tension_minimal": true,
    "moment_arm_split": [
      { "label": "Cadera", "pct": 55 },
      { "label": "Rodilla", "pct": 45 }
    ]
  },
  "primary_muscle": "Isquiosurales (Femoral)",
  "limiting_factor_reason": "Limitado por la máxima flexión de cadera en la posición inferior, donde el brazo de momento sobre la cadera es máximo.",
  "synergists": [
    { "muscle_name": "Glúteo Mayor", "effective_set_credit": 0.45, "reason": "Asiste en la extensión de cadera." },
    { "muscle_name": "Erectores Espinales", "effective_set_credit": 0.3, "reason": "Estabilizan isométricamente la columna." }
  ],
  "actionable_adjustments": [
    "Mantén la barra rozando los muslos durante toda la bajada para minimizar el brazo de momento lumbar."
  ],
  "technique_cues": [
    {
      "badge": "Bisagra Limpia",
      "type": "positive",
      "frame_target": "stretch",
      "message": "Cadera desplazada hacia atrás manteniendo la tibia casi vertical.",
      "technical_fix": "Conserva la misma cadencia controlada en las últimas 2 repeticiones.",
      "affected_joint": "hip"
    }
  ]
}`;
}
