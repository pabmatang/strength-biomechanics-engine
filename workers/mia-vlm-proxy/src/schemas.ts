import { z } from 'zod';

export const AnchorPoint100Schema = z.object({
  x: z.coerce.number().min(0).max(100).transform((v) => Math.round(v * 10) / 10),
  y: z.coerce.number().min(0).max(100).transform((v) => Math.round(v * 10) / 10),
});

export const KeyframeSelectionSchema = z
  .object({
    scene_valid: z.preprocess(
      (v) => (typeof v === 'string' ? v.toLowerCase() !== 'false' : Boolean(v)),
      z.boolean()
    ),
    invalid_reason: z.string().nullable().optional().default(null),
    stretch_tile_idx: z.coerce.number().transform((v) => Math.max(0, Math.min(11, Math.round(v)))),
    peak_tile_idx: z.coerce.number().transform((v) => Math.max(0, Math.min(11, Math.round(v)))),
    stretch_frame_valid: z.boolean().catch(true),
    peak_frame_valid: z.boolean().catch(true),
    alt_stretch_tile_idx: z.coerce
      .number()
      .transform((v) => Math.max(0, Math.min(11, Math.round(v))))
      .nullable()
      .optional()
      .default(null),
    alt_peak_tile_idx: z.coerce
      .number()
      .transform((v) => Math.max(0, Math.min(11, Math.round(v))))
      .nullable()
      .optional()
      .default(null),
    camera_view: z
      .string()
      .optional()
      .default('lateral')
      .transform((val): 'lateral' | 'oblique' | 'frontal' | 'rear_oblique' => {
        const s = val.toLowerCase();
        if (s.includes('rear') || s.includes('back') || s.includes('tras')) return 'rear_oblique';
        if (s.includes('front')) return 'frontal';
        if (s.includes('obliq') || s.includes('diag') || s.includes('3/4')) return 'oblique';
        return 'lateral';
      }),
    audit: z.string().optional().default(''),
  })
  .transform((data) => {
    if (data.scene_valid && data.stretch_tile_idx === data.peak_tile_idx) {
      const altPeak = data.stretch_tile_idx < 11 ? data.stretch_tile_idx + 1 : 10;
      return { ...data, peak_tile_idx: altPeak };
    }
    return data;
  });

export type KeyframeSelection = z.infer<typeof KeyframeSelectionSchema>;

export const FrameAnchors100Schema = z.object({
  force_mode: z.enum(['gravity_vertical', 'directed_axis', 'axial_pad']).catch('gravity_vertical'),
  load_point: AnchorPoint100Schema.catch({ x: 50, y: 50 }),
  force_origin: AnchorPoint100Schema.nullable().optional().default(null),
  hip_joint: AnchorPoint100Schema.nullable().optional().default(null),
  knee_joint: AnchorPoint100Schema.nullable().optional().default(null),
  shoulder_joint: AnchorPoint100Schema.nullable().optional().default(null),
  ankle_joint: AnchorPoint100Schema.nullable().optional().default(null),
  elbow_joint: AnchorPoint100Schema.nullable().optional().default(null),
  wrist_joint: AnchorPoint100Schema.nullable().optional().default(null),
  tension_minimal: z.boolean().optional().default(false),
});

export const FrameAnglesSchema = z.object({
  elbow_angle: z.number().nullable().optional().default(null),
  shoulder_abduction: z.number().nullable().optional().default(null),
  hip_angle: z.number().nullable().optional().default(null),
  knee_angle: z.number().nullable().optional().default(null),
  torso_inclination: z.number().nullable().optional().default(null),
  narrow_grip_detected: z.boolean().optional().default(false),
});

export const SynergistItemSchema = z.object({
  muscle_name: z.string(),
  effective_set_credit: z.number().min(0).max(1).optional().default(0.4),
  reason: z.string().nullable().optional(),
});

export const TechniqueCueSchema = z.object({
  badge: z.string(),
  type: z.enum(['positive', 'warning', 'critical']).catch('positive'),
  frame_target: z.enum(['stretch', 'peak']).catch('stretch'),
  message: z.string(),
  technical_fix: z.string(),
  affected_joint: z.string().optional().default('hip'),
});

/**
 * Strict spatial-order TechniqueAuditSchema:
 *  1. facing_direction
 *  2. occluded_parts
 *  3. visual_reasoning
 *  4. stretch_anchors & peak_anchors [0..100]
 *  5. angles, alignment_status, clinical_notes, primary_muscle, synergists, cues, moment_arm_applicable, moment_arm_assessment
 */
export const TechniqueAuditSchema = z.object({
  facing_direction: z
    .string()
    .optional()
    .default('left')
    .transform((v): 'left' | 'right' | 'front' | 'back' => {
      const s = v.toLowerCase();
      if (s.includes('right') || s.includes('der')) return 'right';
      if (s.includes('front')) return 'front';
      if (s.includes('back') || s.includes('tras')) return 'back';
      return 'left';
    }),
  occluded_parts: z.array(z.string()).catch([]),
  stretch_frame_valid: z.boolean().catch(true),
  peak_frame_valid: z.boolean().catch(true),
  phase_order_valid: z.boolean().catch(true),
  visual_reasoning: z.string().optional().default(''),
  stretch_anchors: FrameAnchors100Schema.catch({
    force_mode: 'gravity_vertical',
    load_point: { x: 50, y: 50 },
    force_origin: null,
    hip_joint: null,
    knee_joint: null,
    shoulder_joint: null,
    ankle_joint: null,
    elbow_joint: null,
    wrist_joint: null,
    tension_minimal: false,
  }),
  peak_anchors: FrameAnchors100Schema.catch({
    force_mode: 'gravity_vertical',
    load_point: { x: 50, y: 50 },
    force_origin: null,
    hip_joint: null,
    knee_joint: null,
    shoulder_joint: null,
    ankle_joint: null,
    elbow_joint: null,
    wrist_joint: null,
    tension_minimal: true,
  }),
  angles: z
    .object({
      stretch: FrameAnglesSchema.catch({
        elbow_angle: null,
        shoulder_abduction: null,
        hip_angle: null,
        knee_angle: null,
        torso_inclination: null,
        narrow_grip_detected: false,
      }),
      peak: FrameAnglesSchema.catch({
        elbow_angle: null,
        shoulder_abduction: null,
        hip_angle: null,
        knee_angle: null,
        torso_inclination: null,
        narrow_grip_detected: false,
      }),
    })
    .catch({
      stretch: {
        elbow_angle: null,
        shoulder_abduction: null,
        hip_angle: null,
        knee_angle: null,
        torso_inclination: null,
        narrow_grip_detected: false,
      },
      peak: {
        elbow_angle: null,
        shoulder_abduction: null,
        hip_angle: null,
        knee_angle: null,
        torso_inclination: null,
        narrow_grip_detected: false,
      },
    }),
  alignment_status: z
    .object({
      stretch: z.enum(['optimal', 'caution', 'risk']).catch('optimal'),
      peak: z.enum(['optimal', 'caution', 'risk']).catch('optimal'),
    })
    .catch({ stretch: 'optimal', peak: 'optimal' }),
  clinical_notes: z
    .object({
      stretch: z.string().optional().default('Posición de estiramiento registrada.'),
      peak: z.string().optional().default('Posición de bloqueo registrada.'),
    })
    .catch({
      stretch: 'Posición de estiramiento registrada.',
      peak: 'Posición de bloqueo registrada.',
    }),
  primary_muscle: z.string().optional().default('Músculo objetivo'),
  row_grip_profile: z.enum(['close_lat', 'wide_upper_back']).nullable().optional().default(null),
  t_bar_grip: z.enum(['pronated', 'neutral', 'semi_pronated']).nullable().optional().default(null),
  synergists: z.array(SynergistItemSchema).catch([]),
  cues: z.array(TechniqueCueSchema).catch([]),
  moment_arm_applicable: z.boolean().optional().default(true),
  moment_arm_assessment: z.string().optional().default(''),
  limiting_factor_reason: z
    .string()
    .optional()
    .default('Limitado por tensión mecánica en el rango efectivo.'),
  alignment_stimulus_impact: z.string().optional().default(''),
  actionable_adjustments: z.array(z.string()).catch([]),
});

export type TechniqueAudit = z.infer<typeof TechniqueAuditSchema>;

export const AnchorCorrectionsMapSchema = z
  .object({
    load_point: AnchorPoint100Schema.optional(),
    force_origin: AnchorPoint100Schema.optional(),
    shoulder_joint: AnchorPoint100Schema.optional(),
    elbow_joint: AnchorPoint100Schema.optional(),
    wrist_joint: AnchorPoint100Schema.optional(),
    hip_joint: AnchorPoint100Schema.optional(),
    knee_joint: AnchorPoint100Schema.optional(),
    ankle_joint: AnchorPoint100Schema.optional(),
  })
  .catch({});

export function sanitizeSpanishClinicalText(text: string): string {
  if (!text) return text;
  return text
    .replace(/alcoh[oó]licamente/gi, 'anatómicamente')
    .replace(/retenci[oó]n escapular/gi, 'retracción escapular')
    .replace(/\bGood humeral alignment\b/gi, 'Buena alineación humeral')
    .replace(/\bFull extension achieved\b/gi, 'Extensión completa lograda')
    .replace(/\bGood alignment\b/gi, 'Buena alineación')
    .replace(/\bFull lockout\b/gi, 'Bloqueo completo')
    .trim();
}

export const VerifyChecklistSchema = z
  .object({
    subject_present_both: z.boolean().catch(true),
    phases_distinct_and_correct: z.boolean().catch(true),
    joints_on_anatomy: z.boolean().catch(true),
    force_line_coherent: z.boolean().catch(true),
  })
  .optional();

export const VerifyAnchorsSchema = z.object({
  stretch_literal_scene: z.string().optional().default(''),
  peak_literal_scene: z.string().optional().default(''),
  under_stretch_markers: z.string().optional().default(''),
  under_peak_markers: z.string().optional().default(''),
  athlete_clearly_performing_stretch: z.boolean().catch(true),
  athlete_clearly_performing_peak: z.boolean().catch(true),
  phases_distinct_and_correct: z.boolean().catch(true),
  joints_on_real_anatomy: z.boolean().catch(true),
  checklist: VerifyChecklistSchema,
  stretch_frame_valid: z.boolean().catch(true),
  peak_frame_valid: z.boolean().catch(true),
  phase_order_valid: z.boolean().catch(true),
  all_accurate: z.boolean().catch(true),
  correction_note: z
    .string()
    .optional()
    .default('')
    .transform((s) => sanitizeSpanishClinicalText(s)),
  stretch_corrections: AnchorCorrectionsMapSchema,
  peak_corrections: AnchorCorrectionsMapSchema,
});

export type VerifyAnchorsResult = z.infer<typeof VerifyAnchorsSchema>;

function clampAngle(val: number | null | undefined, minA = 0, maxA = 180): number | null {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return null;
  return Math.max(minA, Math.min(maxA, Math.round(Number(val))));
}

function sanitizeAngles(ev: z.infer<typeof FrameAnglesSchema>) {
  return {
    ...ev,
    elbow_angle: clampAngle(ev.elbow_angle),
    shoulder_abduction: clampAngle(ev.shoulder_abduction),
    hip_angle: clampAngle(ev.hip_angle),
    knee_angle: clampAngle(ev.knee_angle),
    torso_inclination: clampAngle(ev.torso_inclination),
  };
}

function dedupeSynergists(
  primaryMuscle: string,
  synergists: Array<z.infer<typeof SynergistItemSchema>>
) {
  const primL = (primaryMuscle || '').trim().toLowerCase();
  const out: Array<z.infer<typeof SynergistItemSchema>> = [];
  const seen = new Set<string>();
  for (const syn of synergists) {
    const nameL = syn.muscle_name.trim().toLowerCase();
    if (!nameL || nameL === primL || (primL.length >= 5 && (nameL.includes(primL) || primL.includes(nameL)))) continue;
    if (seen.has(nameL)) continue;
    seen.add(nameL);
    out.push({
      ...syn,
      effective_set_credit: Math.min(0.95, Math.max(0.05, syn.effective_set_credit ?? 0.35)),
    });
  }
  return out;
}

export function applyClinicalRulesPostProcess(
  parsed: TechniqueAudit,
  exerciseType: string,
  exerciseName: string
): TechniqueAudit {
  const ex = `${exerciseType} ${exerciseName}`.toLowerCase();
  const isGluteKickback = /glute_kickback|cable_kickback|kickback|patada|extensi[oó]n de cadera en polea/.test(ex);
  const isHipThrust = !isGluteKickback && /hip_thrust|hip thrust|glute_bridge|puente/.test(ex);
  const isHipAbductor = /abduct|abducci[oó]n/.test(ex);
  const isBicepsCurl = (/bicep|b[ií]ceps|curl/.test(ex)) && !/leg_curl|femoral/.test(ex);
  const isTricepsIso = /tricep|tr[ií]ceps|pushdown|skull_crusher|franc[eé]s/.test(ex);
  const isLateralRaise = /lateral_raise|elevaci[oó]n lateral|elevaciones laterales/.test(ex);
  const isConventionalDeadlift =
    (/\bdeadlift\b|peso muerto convencional/.test(ex) && !/romanian|rumano|rdl/.test(ex)) ||
    exerciseType.trim().toLowerCase() === 'deadlift';
  const isRdl = !isConventionalDeadlift && /romanian_deadlift|deadlift|peso muerto|rdl/.test(ex);
  const isTBarRow = /t_bar|t-bar|remo en t/.test(ex);
  const isPullRow = !isTBarRow && /row|remo|gironda|dorian|pulldown|jal[oó]n/.test(ex);

  let stretchAng = sanitizeAngles(parsed.angles.stretch);
  let peakAng = sanitizeAngles(parsed.angles.peak);
  let stretchStatus = parsed.alignment_status.stretch;
  let peakStatus = parsed.alignment_status.peak;
  let stretchNote = parsed.clinical_notes.stretch;
  let peakNote = parsed.clinical_notes.peak;
  let primMuscle = parsed.primary_muscle;
  let rowGripProfile = parsed.row_grip_profile ?? null;
  let tBarGrip = parsed.t_bar_grip ?? null;
  let limReason = parsed.limiting_factor_reason;
  let syns = [...parsed.synergists];
  let momentApplicable = !isHipThrust && parsed.moment_arm_applicable;
  let peakAnchors = { ...parsed.peak_anchors };

  if (isHipThrust) {
    momentApplicable = false;
    primMuscle = 'Glúteo Mayor';
    peakAnchors = { ...peakAnchors, tension_minimal: false };
    limReason =
      'Pico de tensión en extensión completa de cadera (bloqueo superior), donde el fémur queda horizontal y la resistencia alcanza su máximo brazo de palanca.';

    const knLock = clampAngle(peakAng.knee_angle, 40, 175);
    if (knLock !== null) {
      peakAng = { ...peakAng, knee_angle: knLock };
      if (knLock >= 85 && knLock <= 95) {
        peakStatus = 'optimal';
        peakNote = `Tibia vertical en bloqueo (~${knLock}°): máximo aislamiento y pico de tensión en Glúteo Mayor.`;
        syns = [
          { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.3 },
          { muscle_name: 'Cuádriceps', effective_set_credit: 0.3 },
        ];
      } else if (knLock < 85) {
        peakStatus = 'caution';
        peakNote = `Rodillas cerradas (${knLock}° < 90°): los pies muy atrás desplazan mayor demanda al Cuádriceps. Adelanta los pies ~5–8 cm para buscar tibia vertical.`;
        syns = [
          { muscle_name: 'Cuádriceps', effective_set_credit: 0.5 },
          { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.2 },
        ];
      } else {
        peakStatus = 'caution';
        peakNote = `Rodillas abiertas (${knLock}° > 90°): los pies adelantados incrementan la participación de Isquiosurales (Femoral). Acerca los talones ~5–8 cm hacia ti para focalizar el Glúteo.`;
        syns = [
          { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.5 },
          { muscle_name: 'Cuádriceps', effective_set_credit: 0.2 },
        ];
      }
    }
  } else if (isGluteKickback) {
    primMuscle = 'Glúteo Mayor';
    stretchAng = { ...stretchAng, elbow_angle: null, shoulder_abduction: null };
    peakAng = { ...peakAng, elbow_angle: null, shoulder_abduction: null };
    if (syns.length === 0) {
      syns = [
        { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.35 },
        { muscle_name: 'Estabilizadores Lumbares y Core', effective_set_credit: 0.25 },
      ];
    }
  } else if (isConventionalDeadlift) {
    peakAnchors = { ...peakAnchors, tension_minimal: true };
    const knBot = clampAngle(stretchAng.knee_angle, 70, 180) ?? 135;
    stretchAng = { ...stretchAng, knee_angle: knBot };
    if (knBot <= 125) {
      primMuscle = 'Cuádriceps';
      syns = [
        { muscle_name: 'Glúteo Mayor', effective_set_credit: 0.55 },
        { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.45 },
        { muscle_name: 'Erectores Espinales', effective_set_credit: 0.35 },
      ];
      limReason = `Salida profunda desde el suelo (rodilla ${knBot}° <= 125°): cadera baja y mayor demanda de extensión de rodilla en Cuádriceps.`;
    } else if (knBot <= 152) {
      primMuscle = 'Glúteo Mayor';
      syns = [
        { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.55 },
        { muscle_name: 'Cuádriceps', effective_set_credit: 0.4 },
        { muscle_name: 'Erectores Espinales', effective_set_credit: 0.35 },
      ];
      limReason = `Flexión intermedia de rodilla (${knBot}°): máxima demanda extensora de cadera sobre Glúteo Mayor.`;
    } else {
      primMuscle = 'Isquiosurales (Femoral)';
      syns = [
        { muscle_name: 'Glúteo Mayor', effective_set_credit: 0.55 },
        { muscle_name: 'Erectores Espinales', effective_set_credit: 0.35 },
      ];
      limReason = `Cadera alta en salida (rodilla ${knBot}° > 152°): máxima tensión sobre Isquiosurales (Femoral).`;
    }
  } else if (isRdl) {
    peakAnchors = { ...peakAnchors, tension_minimal: true };
    const knBot = clampAngle(stretchAng.knee_angle, 105, 180) ?? 160;
    stretchAng = { ...stretchAng, knee_angle: knBot };
    if (knBot <= 156) {
      primMuscle = 'Glúteo Mayor';
      if (!syns.some((s) => /isquio|femoral/i.test(s.muscle_name))) {
        syns.unshift({ muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.55 });
      }
      if (!syns.some((s) => /erect/i.test(s.muscle_name))) {
        syns.push({ muscle_name: 'Erectores Espinales', effective_set_credit: 0.3 });
      }
      if (!syns.some((s) => /antebrazo|agarre/i.test(s.muscle_name))) {
        syns.push({ muscle_name: 'Antebrazos / Agarre', effective_set_credit: 0.2 });
      }
      if (!/gl[uú]teo/i.test(limReason)) {
        limReason = `Flexión notable de rodilla (${knBot}°): acorta distalmente los isquiosurales y desplaza la mayor demanda mecánica al Glúteo Mayor.`;
      }
    } else {
      primMuscle = 'Isquiosurales (Femoral)';
      if (!syns.some((s) => /gl[uú]teo/i.test(s.muscle_name))) {
        syns.unshift({ muscle_name: 'Glúteo Mayor', effective_set_credit: 0.55 });
      }
      if (!syns.some((s) => /erect/i.test(s.muscle_name))) {
        syns.push({ muscle_name: 'Erectores Espinales', effective_set_credit: 0.3 });
      }
      if (!syns.some((s) => /antebrazo|agarre/i.test(s.muscle_name))) {
        syns.push({ muscle_name: 'Antebrazos / Agarre', effective_set_credit: 0.2 });
      }
      if (!/isquio|femoral/i.test(limReason)) {
        limReason = `Piernas semirrígidas (rodilla ${knBot}°): máxima elongación y demanda mecánica sobre Isquiosurales.`;
      }
    }
  } else if (isTBarRow) {
    primMuscle = 'Espalda Alta';
    const abd = peakAng.shoulder_abduction ?? stretchAng.shoulder_abduction;
    const isNeutralOrSemi =
      tBarGrip === 'neutral' ||
      tBarGrip === 'semi_pronated' ||
      (tBarGrip === null &&
        (rowGripProfile === 'close_lat' ||
          (abd !== null && abd <= 48) ||
          /neutr|semipron|cerrad|estrecho/i.test(parsed.visual_reasoning || '')));

    if (isNeutralOrSemi) {
      tBarGrip = tBarGrip === 'semi_pronated' ? 'semi_pronated' : 'neutral';
      syns = [
        {
          muscle_name: 'Dorsal Ancho',
          effective_set_credit: 0.5,
          reason: 'Mayor participación en extensión de hombro gracias al agarre neutro/semiprono.',
        },
        {
          muscle_name: 'Deltoides Posterior',
          effective_set_credit: 0.35,
          reason: 'Asiste en la tracción y estabilización posterior del hombro.',
        },
        {
          muscle_name: 'Flexores del Codo (Braquial y Bíceps)',
          effective_set_credit: 0.25,
          reason: 'Transmiten la fuerza de tracción desde el agarre.',
        },
      ];
      limReason =
        'Remo en T con agarre neutro/semiprono: mantiene Espalda Alta como factor limitante principal e incrementa el aporte sinérgico de Dorsal Ancho.';
    } else {
      tBarGrip = 'pronated';
      syns = [
        {
          muscle_name: 'Deltoides Posterior',
          effective_set_credit: 0.45,
          reason: 'Alta demanda en abducción horizontal con agarre prono.',
        },
        {
          muscle_name: 'Dorsal Ancho',
          effective_set_credit: 0.25,
          reason: 'Aporte secundario en la fase inicial de extensión de hombro.',
        },
        {
          muscle_name: 'Flexores del Codo (Braquial y Bíceps)',
          effective_set_credit: 0.25,
          reason: 'Transmiten la tracción desde el agarre prono.',
        },
      ];
      limReason =
        'Remo en T con agarre prono: prioriza Espalda Alta (Trapecio Medio/Inferior y Romboides) y Deltoides Posterior con aporte secundario de Dorsal Ancho.';
    }
  } else if (isPullRow && !/pulldown|jal[oó]n/.test(ex)) {
    const abd = peakAng.shoulder_abduction ?? stretchAng.shoulder_abduction;
    const isCloseLat =
      abd !== null ? abd <= 48 : rowGripProfile === 'close_lat' || /dorsal/i.test(primMuscle);
    const isWideUpper =
      abd !== null ? abd > 48 : rowGripProfile === 'wide_upper_back';

    if (isCloseLat) {
      rowGripProfile = 'close_lat';
      primMuscle = 'Dorsal Ancho';
      syns = [
        {
          muscle_name: 'Espalda Alta (Trapecio y Romboides)',
          effective_set_credit: 0.45,
          reason: 'Asiste en la retracción y estabilidad escapular.',
        },
        {
          muscle_name: 'Deltoides Posterior',
          effective_set_credit: 0.35,
          reason: 'Contribuye en la extensión horizontal del hombro.',
        },
        {
          muscle_name: 'Flexores del Codo (Braquial y Bíceps)',
          effective_set_credit: 0.25,
          reason: 'Transmiten la tracción desde el agarre.',
        },
      ];
      if (!/dorsal/i.test(limReason)) {
        limReason =
          'Agarre cerrado/neutro con codos pegados al torso (extensión de hombro): máxima demanda mecánica en Dorsal Ancho.';
      }
    } else if (isWideUpper) {
      rowGripProfile = 'wide_upper_back';
      primMuscle = 'Espalda Alta (Trapecio y Deltoides Posterior)';
      syns = [
        {
          muscle_name: 'Dorsal Ancho',
          effective_set_credit: 0.4,
          reason: 'Asiste en la extensión del hombro durante el inicio de la tracción.',
        },
        {
          muscle_name: 'Flexores del Codo (Braquial y Bíceps)',
          effective_set_credit: 0.25,
          reason: 'Transmiten la tracción desde el agarre.',
        },
      ];
      if (!/espalda alta|trapecio/i.test(limReason)) {
        limReason =
          'Agarre abierto/prono con codos separados del torso (abducción horizontal): máxima demanda mecánica en Espalda Alta (Trapecio y Deltoides Posterior).';
      }
    }
  } else if (isHipAbductor) {
    primMuscle = 'Glúteo Medio';
    if (!syns.some((s) => /gl[uú]teo\s*mayor/i.test(s.muscle_name))) {
      syns.unshift({
        muscle_name: 'Glúteo Mayor',
        effective_set_credit: 0.45,
        reason: 'Contribuye en la abducción y estabilización de la cadera.',
      });
    }
    if (!syns.some((s) => /tensor|tfl/i.test(s.muscle_name))) {
      syns.push({
        muscle_name: 'Tensor de la Fascia Lata (TFL)',
        effective_set_credit: 0.35,
        reason: 'Asiste en la abducción de cadera.',
      });
    }
    if (!/gl[uú]teo/i.test(limReason)) {
      limReason =
        'Abducción de cadera contra resistencia: demanda principal en Glúteo Medio con participación relevante de Glúteo Mayor y TFL.';
    }
  } else if (isBicepsCurl) {
    primMuscle = 'Bíceps Braquial';
    if (!syns.some((s) => /braquial/i.test(s.muscle_name))) {
      syns.unshift({ muscle_name: 'Braquial Anterior', effective_set_credit: 0.45 });
    }
    if (!syns.some((s) => /braquiorradial|antebrazo/i.test(s.muscle_name))) {
      syns.push({ muscle_name: 'Braquiorradial / Antebrazos', effective_set_credit: 0.3 });
    }
  } else if (isTricepsIso) {
    primMuscle = 'Tríceps Braquial';
  } else if (isLateralRaise) {
    primMuscle = 'Deltoides Lateral';
    syns = [
      { muscle_name: 'Trapecio (Fibras Superiores)', effective_set_credit: 0.35 },
      { muscle_name: 'Estabilizadores del Hombro', effective_set_credit: 0.25 },
    ];
    if (!/deltoides lateral/i.test(limReason)) {
      limReason =
        'Abducción lateral del húmero contra resistencia: máxima demanda mecánica en Deltoides Lateral.';
    }
  }

  return {
    ...parsed,
    moment_arm_applicable: momentApplicable,
    angles: { stretch: stretchAng, peak: peakAng },
    alignment_status: { stretch: stretchStatus, peak: peakStatus },
    clinical_notes: {
      stretch: sanitizeSpanishClinicalText(stretchNote),
      peak: sanitizeSpanishClinicalText(peakNote),
    },
    primary_muscle: primMuscle,
    row_grip_profile: rowGripProfile,
    t_bar_grip: tBarGrip,
    limiting_factor_reason: sanitizeSpanishClinicalText(limReason),
    alignment_stimulus_impact: sanitizeSpanishClinicalText(parsed.alignment_stimulus_impact || ''),
    moment_arm_assessment: sanitizeSpanishClinicalText(parsed.moment_arm_assessment || ''),
    actionable_adjustments: (parsed.actionable_adjustments || []).map(sanitizeSpanishClinicalText),
    cues: (parsed.cues || []).map((c) => ({
      ...c,
      message: sanitizeSpanishClinicalText(c.message),
      technical_fix: sanitizeSpanishClinicalText(c.technical_fix),
    })),
    synergists: dedupeSynergists(primMuscle, syns),
    peak_anchors: peakAnchors,
  };
}
