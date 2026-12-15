import { z } from 'zod';

export const AnchorPointSchema = z.object({
  x: z.number().min(0).max(1000).transform((v) => Math.round(v)),
  y: z.number().min(0).max(1000).transform((v) => Math.round(v)),
});

export const KeyframeSelectionSchema = z.object({
  scene_valid: z.preprocess((v) => (typeof v === 'string' ? v.toLowerCase() !== 'false' : Boolean(v)), z.boolean()),
  invalid_reason: z.string().nullable().optional().default(null),
  stretch_tile_idx: z.coerce.number().transform((v) => Math.max(0, Math.min(11, Math.round(v)))),
  peak_tile_idx: z.coerce.number().transform((v) => Math.max(0, Math.min(11, Math.round(v)))),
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
});

export type KeyframeSelection = z.infer<typeof KeyframeSelectionSchema>;

export const FrameAlignmentEvalSchema = z.object({
  status: z.enum(['optimal', 'caution', 'risk']).catch('optimal'),
  elbow_angle: z.number().nullable().optional().default(null),
  shoulder_abduction: z.number().nullable().optional().default(null),
  hip_angle: z.number().nullable().optional().default(null),
  knee_angle: z.number().nullable().optional().default(null),
  torso_inclination: z.number().nullable().optional().default(null),
  narrow_grip_detected: z.boolean().optional().default(false),
  clinical_note: z.string().optional().default('Alineación articular dentro de rango.'),
});

export const MomentArmSplitItemSchema = z.object({
  label: z.string(),
  pct: z.coerce.number().min(0).max(100),
});

export const FrameLeverAnchorsSchema = z.object({
  load_point: AnchorPointSchema.catch({ x: 500, y: 500 }),
  primary_joint: AnchorPointSchema.nullable().optional().default(null),
  secondary_joint: AnchorPointSchema.nullable().optional().default(null),
  hip_joint: AnchorPointSchema.nullable().optional().default(null),
  knee_joint: AnchorPointSchema.nullable().optional().default(null),
  shoulder_joint: AnchorPointSchema.nullable().optional().default(null),
  ankle_joint: AnchorPointSchema.nullable().optional().default(null),
  elbow_joint: AnchorPointSchema.nullable().optional().default(null),
  tension_minimal: z.boolean().optional().default(false),
  moment_arm_split: z.array(MomentArmSplitItemSchema).optional().default([]),
});

export const SynergistItemSchema = z.object({
  muscle_name: z.string(),
  effective_set_credit: z.number().min(0).max(1).optional().default(0.4),
  reason: z.string().nullable().optional(),
});

export const TechniqueCueSchema = z.object({
  badge: z.string(),
  type: z.enum(['positive', 'warning', 'critical']).default('positive'),
  frame_target: z.enum(['stretch', 'peak']).default('stretch'),
  message: z.string(),
  technical_fix: z.string(),
  affected_joint: z.string().optional().default('hip'),
});

export const TechniqueAuditSchema = z.object({
  detected_equipment: z.string().optional().default('libre'),
  knee_angle_bottom: z.number().nullable().optional().default(null),
  knee_angle_lockout: z.number().nullable().optional().default(null),
  stretch_alignment: FrameAlignmentEvalSchema.catch({
    status: 'optimal',
    elbow_angle: null,
    shoulder_abduction: null,
    hip_angle: null,
    knee_angle: null,
    torso_inclination: null,
    narrow_grip_detected: false,
    clinical_note: 'Posición de máximo estiramiento registrada.',
  }),
  peak_alignment: FrameAlignmentEvalSchema.catch({
    status: 'optimal',
    elbow_angle: null,
    shoulder_abduction: null,
    hip_angle: null,
    knee_angle: null,
    torso_inclination: null,
    narrow_grip_detected: false,
    clinical_note: 'Posición de contracción / bloqueo registrada.',
  }),
  stretch_lever: FrameLeverAnchorsSchema.catch({
    load_point: { x: 500, y: 500 },
    primary_joint: null,
    secondary_joint: null,
    hip_joint: null,
    knee_joint: null,
    shoulder_joint: null,
    ankle_joint: null,
    elbow_joint: null,
    tension_minimal: false,
    moment_arm_split: [],
  }),
  peak_lever: FrameLeverAnchorsSchema.catch({
    load_point: { x: 500, y: 500 },
    primary_joint: null,
    secondary_joint: null,
    hip_joint: null,
    knee_joint: null,
    shoulder_joint: null,
    ankle_joint: null,
    elbow_joint: null,
    tension_minimal: false,
    moment_arm_split: [],
  }),
  primary_muscle: z.string().optional().default('Músculo objetivo'),
  limiting_factor_reason: z.string().optional().default('Limitado por tensión mecánica en el rango efectivo.'),
  synergists: z.array(SynergistItemSchema).catch([]),
  actionable_adjustments: z.array(z.string()).catch([]),
  technique_cues: z.array(TechniqueCueSchema).catch([]),
});

export type TechniqueAudit = z.infer<typeof TechniqueAuditSchema>;

function clampAngle(val: number | null | undefined, minA = 0, maxA = 180): number | null {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return null;
  return Math.max(minA, Math.min(maxA, Math.round(Number(val))));
}

function sanitizeAlignment(ev: z.infer<typeof FrameAlignmentEvalSchema>) {
  return {
    ...ev,
    elbow_angle: clampAngle(ev.elbow_angle),
    shoulder_abduction: clampAngle(ev.shoulder_abduction),
    hip_angle: clampAngle(ev.hip_angle),
    knee_angle: clampAngle(ev.knee_angle),
    torso_inclination: clampAngle(ev.torso_inclination),
  };
}

function dedupeSynergists(primaryMuscle: string, synergists: Array<z.infer<typeof SynergistItemSchema>>) {
  const primL = (primaryMuscle || '').trim().toLowerCase();
  const tokens = primL
    .replace(/[()]/g, ' ')
    .split(/\s+/)
    .filter((w) => w.length >= 4);
  const out: Array<z.infer<typeof SynergistItemSchema>> = [];
  const seen = new Set<string>();
  for (const syn of synergists) {
    const nameL = syn.muscle_name.trim().toLowerCase();
    if (!nameL || nameL === primL || tokens.some((tok) => nameL.includes(tok))) continue;
    if (seen.has(nameL)) continue;
    seen.add(nameL);
    out.push(syn);
  }
  return out;
}

export function normalizeLowerBodyLever(
  lever: z.infer<typeof FrameLeverAnchorsSchema>,
  isLowerOrHinge: boolean
) {
  let hipPt = lever.hip_joint || lever.primary_joint;
  let kneePt = lever.knee_joint || lever.secondary_joint;
  if (!isLowerOrHinge || !hipPt || !kneePt) return lever;

  if (hipPt.y > kneePt.y) {
    [hipPt, kneePt] = [kneePt, hipPt];
  }

  let splitOut = [...(lever.moment_arm_split || [])];
  if (!lever.tension_minimal) {
    const dHip = Math.abs(lever.load_point.x - hipPt.x);
    const dKnee = Math.abs(lever.load_point.x - kneePt.x);
    const tot = dHip + dKnee;
    if (tot > 0) {
      const hipPct = Math.round((1000 * dHip) / tot) / 10;
      const kneePct = Math.round((100 - hipPct) * 10) / 10;
      splitOut = [
        { label: 'Isquios-Glúteo/Cadera', pct: hipPct },
        { label: 'Rodilla/Flexión', pct: kneePct },
      ];
    }
  }

  return {
    ...lever,
    hip_joint: hipPt,
    knee_joint: kneePt,
    primary_joint: hipPt,
    secondary_joint: kneePt,
    moment_arm_split: splitOut,
  };
}

export function applyClinicalRulesPostProcess(
  parsed: TechniqueAudit,
  exerciseType: string,
  exerciseName: string
): TechniqueAudit & { moment_arm_applicable: boolean } {
  let stretchSan = sanitizeAlignment(parsed.stretch_alignment);
  let peakSan = sanitizeAlignment(parsed.peak_alignment);
  let primMuscle = parsed.primary_muscle;
  let limReason = parsed.limiting_factor_reason;
  let syns = [...(parsed.synergists || [])];

  const exIdL = `${exerciseType} ${exerciseName}`.toLowerCase();
  const isHipThrust = /hip_thrust|hip thrust|glute_bridge|puente/.test(exIdL);
  const isRdl = /romanian_deadlift|deadlift|peso muerto|rdl/.test(exIdL);
  const isLowerHinge = isHipThrust || isRdl || /squat|sentadilla|leg_press/.test(exIdL);

  if (isHipThrust) {
    primMuscle = 'Glúteo Mayor';
    limReason =
      'Pico de tensión en extensión completa de cadera (bloqueo superior), donde el fémur queda horizontal y la resistencia alcanza su máximo brazo de palanca.';
    const knLock = clampAngle(parsed.knee_angle_lockout ?? peakSan.knee_angle, 40, 180);
    if (knLock !== null) {
      if (knLock >= 85 && knLock <= 95) {
        peakSan = {
          ...peakSan,
          knee_angle: knLock,
          status: 'optimal',
          clinical_note: `Tibia vertical en bloqueo (~${knLock}°): máximo aislamiento y pico de tensión en Glúteo Mayor.`,
        };
        syns = [
          { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.3 },
          { muscle_name: 'Cuádriceps', effective_set_credit: 0.3 },
        ];
      } else if (knLock < 85) {
        peakSan = {
          ...peakSan,
          knee_angle: knLock,
          status: 'caution',
          clinical_note: `Rodillas cerradas (${knLock}° < 90°): los pies muy atrás desplazan mayor demanda al Cuádriceps. Adelanta los pies ~5–8 cm para buscar tibia vertical.`,
        };
        syns = [
          { muscle_name: 'Cuádriceps', effective_set_credit: 0.5 },
          { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.2 },
        ];
      } else {
        peakSan = {
          ...peakSan,
          knee_angle: knLock,
          status: 'caution',
          clinical_note: `Rodillas abiertas (${knLock}° > 90°): los pies adelantados incrementan la participación de Isquiosurales (Femoral). Acerca los talones ~5–8 cm hacia ti para focalizar el Glúteo.`,
        };
        syns = [
          { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.5 },
          { muscle_name: 'Cuádriceps', effective_set_credit: 0.2 },
        ];
      }
    }
  } else if (isRdl) {
    const knBot = clampAngle(parsed.knee_angle_bottom ?? stretchSan.knee_angle, 105, 180);
    if (knBot !== null) {
      stretchSan = { ...stretchSan, knee_angle: knBot };
      if (knBot <= 152) {
        primMuscle = 'Glúteo Mayor';
        if (!syns.some((s) => /isquio|femoral/i.test(s.muscle_name))) {
          syns.unshift({ muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.55 });
        }
        if (!/gl[uú]teo/i.test(limReason)) {
          limReason = `Flexión notable de rodilla (${knBot}°): acorta distalmente los isquiosurales y desplaza la mayor demanda mecánica al Glúteo Mayor.`;
        }
      } else {
        primMuscle = 'Isquiosurales (Femoral)';
        if (!syns.some((s) => /gl[uú]teo/i.test(s.muscle_name))) {
          syns.unshift({ muscle_name: 'Glúteo Mayor', effective_set_credit: 0.55 });
        }
        if (!/isquio|femoral/i.test(limReason)) {
          limReason = `Piernas semirrígidas (rodilla ${knBot}°): máxima elongación y demanda mecánica sobre Isquiosurales.`;
        }
      }
    }
  }

  const stretchLeverNorm = normalizeLowerBodyLever(parsed.stretch_lever, isLowerHinge);
  let peakLeverNorm = normalizeLowerBodyLever(parsed.peak_lever, isLowerHinge);
  if (isHipThrust && peakLeverNorm.tension_minimal) {
    peakLeverNorm = { ...peakLeverNorm, tension_minimal: false };
  }

  const isPullRow = /row|remo|t_bar|gironda|dorian|pulldown|jal[oó]n/.test(`${exerciseType} ${exerciseName}`.toLowerCase());
  if (isPullRow && !isRdl && !isHipThrust) {
    const abd = peakSan.shoulder_abduction ?? stretchSan.shoulder_abduction;
    if (abd !== null && abd <= 35) {
      primMuscle = 'Dorsal Ancho';
    } else if (abd !== null && abd >= 42) {
      primMuscle = 'Espalda Alta (Trapecio y Deltoides Posterior)';
    }
  }

  return {
    ...parsed,
    stretch_alignment: stretchSan,
    peak_alignment: peakSan,
    stretch_lever: stretchLeverNorm,
    peak_lever: peakLeverNorm,
    primary_muscle: primMuscle,
    limiting_factor_reason: limReason,
    synergists: dedupeSynergists(primMuscle, syns),
    actionable_adjustments: parsed.actionable_adjustments.slice(0, 3),
    technique_cues: parsed.technique_cues.slice(0, 3),
    moment_arm_applicable: !isHipThrust,
  };
}
