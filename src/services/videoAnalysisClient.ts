/**
 * Hybrid Video Analysis Client (Client-side MediaPipe Pose + Draw -> Look -> Fix Visual Agent).
 * Feature flag VITE_ANALYSIS_ENGINE:
 *   - "edge_vlm" (default): Local PoseLandmarker + Schmitt Trigger VBT + Visual Agent Cloudflare Worker
 *   - "cerebrium": Legacy serverless GPU fallback via analyzeVideoWithModal
 */

import {
  analyzeVideoWithModal,
  type AlignmentAngleArc,
  type AlignmentFrame,
  type BiomechanicsAnalysisResponse,
  type BiomechanicsFrame,
  type BiomechanicsAnalysisOptions,
  type ExerciseConfig,
  type LeverAnchorsData,
  type PythonAgentReport,
  type SynergistMuscle,
} from './modalBiomechanicsClient';
import {
  computeAngleDeg,
  computeLocalKinematicsAndVbt,
  resolveExerciseFamily,
  type PoseLandmarkFrame,
} from './localRepCounter';
import {
  detectPersonBBoxInImageBase64,
  detectPersonInImageBase64,
  runLocalPoseExtraction,
  type PersonBBox,
} from './localPoseEngine';
import {
  buildContactSheet,
  extractTightCroppedGridFrame,
  mapCrop100ToOrig1000,
  renderCombinedVerificationSheet,
  type CropRect,
  type Point2D,
} from './visualAgentCanvas';
import {
  computeInternalAngleDegPx,
  computePixelMomentArmMetrics,
} from './geometryMath';

export interface HybridAnalysisOptions extends BiomechanicsAnalysisOptions {
  videoUrl?: string;
  signal?: AbortSignal;
}

export interface KeyframeSelectionApiResponse {
  data: {
    scene_valid: boolean;
    invalid_reason?: string | null;
    stretch_tile_idx: number;
    peak_tile_idx: number;
    stretch_frame_valid?: boolean;
    peak_frame_valid?: boolean;
    alt_stretch_tile_idx?: number | null;
    alt_peak_tile_idx?: number | null;
    camera_view: 'lateral' | 'oblique' | 'frontal' | 'rear_oblique';
    audit?: string;
  };
  providerUsed: string;
  modelUsed: string;
  latencyMs: number;
  fallbackErrors?: string[];
  fallbackChainErrors?: string[];
}

export interface FrameAnchors100 {
  load_point: Point2D;
  force_mode?: 'gravity_vertical' | 'directed_axis' | 'axial_pad';
  force_origin?: Point2D | null;
  hip_joint?: Point2D | null;
  knee_joint?: Point2D | null;
  shoulder_joint?: Point2D | null;
  ankle_joint?: Point2D | null;
  elbow_joint?: Point2D | null;
  wrist_joint?: Point2D | null;
  tension_minimal?: boolean;
}

export interface FrameAnglesEval {
  elbow_angle?: number | null;
  shoulder_abduction?: number | null;
  hip_angle?: number | null;
  knee_angle?: number | null;
  torso_inclination?: number | null;
  narrow_grip_detected?: boolean;
}

export interface TechniqueAuditApiResponse {
  data: {
    facing_direction: 'left' | 'right' | 'front' | 'back';
    occluded_parts: string[];
    stretch_frame_valid?: boolean;
    peak_frame_valid?: boolean;
    phase_order_valid?: boolean;
    visual_reasoning: string;
    stretch_anchors: FrameAnchors100;
    peak_anchors: FrameAnchors100;
    angles: {
      stretch: FrameAnglesEval;
      peak: FrameAnglesEval;
    };
    alignment_status: {
      stretch: 'optimal' | 'caution' | 'risk';
      peak: 'optimal' | 'caution' | 'risk';
    };
    clinical_notes: {
      stretch: string;
      peak: string;
    };
    primary_muscle: string;
    synergists: Array<{
      muscle_name: string;
      effective_set_credit?: number;
      reason?: string | null;
    }>;
    cues: Array<{
      badge: string;
      type: 'positive' | 'warning' | 'critical';
      frame_target: 'stretch' | 'peak';
      message: string;
      technical_fix: string;
      affected_joint?: string;
    }>;
    moment_arm_applicable: boolean;
    moment_arm_assessment?: string;
    alignment_stimulus_impact?: string;
    limiting_factor_reason?: string;
    actionable_adjustments?: string[];
  };
  providerUsed: string;
  modelUsed: string;
  latencyMs: number;
  fallbackErrors?: string[];
  fallbackChainErrors?: string[];
}

export interface AnchorCorrections100 {
  load_point?: Point2D | null;
  force_origin?: Point2D | null;
  shoulder_joint?: Point2D | null;
  elbow_joint?: Point2D | null;
  wrist_joint?: Point2D | null;
  hip_joint?: Point2D | null;
  knee_joint?: Point2D | null;
  ankle_joint?: Point2D | null;
}

export interface VerifyAnchorsApiResponse {
  data: {
    stretch_literal_scene?: string;
    peak_literal_scene?: string;
    under_stretch_markers?: string;
    under_peak_markers?: string;
    athlete_clearly_performing_stretch?: boolean;
    athlete_clearly_performing_peak?: boolean;
    phases_distinct_and_correct?: boolean;
    joints_on_real_anatomy?: boolean;
    checklist?: {
      subject_present_both?: boolean;
      phases_distinct_and_correct?: boolean;
      joints_on_anatomy?: boolean;
      force_line_coherent?: boolean;
    };
    stretch_frame_valid?: boolean;
    peak_frame_valid?: boolean;
    phase_order_valid?: boolean;
    all_accurate: boolean;
    correction_note: string;
    stretch_corrections?: AnchorCorrections100 | null;
    peak_corrections?: AnchorCorrections100 | null;
  };
  audit?: { worker_version?: string };
  providerUsed: string;
  modelUsed: string;
  latencyMs: number;
  fallbackErrors?: string[];
  fallbackChainErrors?: string[];
}

function readEnvVar(name: string): string {
  const metaVal = (import.meta as any)?.env?.[name];
  if (metaVal !== undefined && metaVal !== '') return String(metaVal);
  if (typeof process !== 'undefined' && process?.env?.[name]) {
    return String(process.env[name]);
  }
  return '';
}

export function getAnalysisEngineMode(): 'edge_vlm' | 'cerebrium' {
  const raw = (readEnvVar('VITE_ANALYSIS_ENGINE') || 'edge_vlm').trim().toLowerCase();
  return raw === 'cerebrium' ? 'cerebrium' : 'edge_vlm';
}

const DEFAULT_VLM_WORKER_URL = 'https://mia-vlm-proxy.pablo-mateos.workers.dev';

function getWorkerConfig(): { workerUrl: string; clientToken: string } {
  const workerUrl = (readEnvVar('VITE_VLM_WORKER_URL') || DEFAULT_VLM_WORKER_URL)
    .trim()
    .replace(/\/+$/, '');
  const clientToken = readEnvVar('VITE_VLM_CLIENT_TOKEN').trim();
  return { workerUrl, clientToken };
}

function clamp1000(v: number): number {
  return Math.max(0, Math.min(1000, Math.round(v)));
}

function clamp100(v: number): number {
  return Math.max(0, Math.min(100, Number(v.toFixed(1))));
}

export function isFrameSubjectReliable(
  frame: PoseLandmarkFrame | undefined,
  isUpperBody: boolean
): boolean {
  if (!frame || !frame.personPresent) return false;
  const keys = isUpperBody
    ? (['shoulder', 'elbow', 'wrist'] as const)
    : (['hip', 'knee', 'ankle'] as const);
  let visibleCount = 0;
  for (const k of keys) {
    if ((frame.joints[k]?.score ?? 0) >= 0.40) visibleCount++;
  }
  return visibleCount >= 2;
}

export function findNearestReliableFrameIdx(
  frames: PoseLandmarkFrame[],
  targetIdx: number,
  isUpperBody: boolean,
  maxRadius: number = 8
): number {
  if (isFrameSubjectReliable(frames[targetIdx], isUpperBody)) return targetIdx;
  for (let d = 1; d <= maxRadius; d++) {
    if (targetIdx - d >= 0 && isFrameSubjectReliable(frames[targetIdx - d], isUpperBody)) {
      return targetIdx - d;
    }
    if (targetIdx + d < frames.length && isFrameSubjectReliable(frames[targetIdx + d], isUpperBody)) {
      return targetIdx + d;
    }
  }
  return targetIdx;
}

export type EquipmentCategory = 'guided_machine' | 'free_weight' | 'cable_pulley';

export function classifyEquipmentType(
  exerciseType: string,
  exerciseName?: string,
  loadType?: string
): EquipmentCategory {
  const ex = `${exerciseType} ${exerciseName || ''}`.toLowerCase();
  if (
    loadType === 'cable' ||
    /cable|polea|pulldown|jal[oó]n|face_pull|pushdown|gironda/.test(ex)
  ) {
    return 'cable_pulley';
  }
  if (
    loadType === 'machine' ||
    /_machine|row_machine|chest_press|shoulder_press|t_bar|dorian|leg_press|hack_squat|leg_extension|leg_curl|abduct|adduct|preacher|smith|multipower|pec_deck|m[aá]quina/.test(
      ex
    )
  ) {
    return 'guided_machine';
  }
  return 'free_weight';
}

export function computeMomentArm2dApplicable(
  equipmentType: EquipmentCategory,
  exerciseFamily: string,
  cameraView: 'lateral' | 'oblique' | 'frontal' | 'rear_oblique'
): boolean {
  if (exerciseFamily === 'hip_thrust') return false;
  if (equipmentType === 'guided_machine') return false;
  return cameraView === 'lateral';
}

export function containsEmptySceneKeywords(text: string | null | undefined): boolean {
  if (!text) return false;
  return /\b(asiento\s*vac[ií]o|banco\s*vac[ií]o|m[aá]quina\s*vac[ií]a|sin\s*atleta|sin\s*persona|no\s*hay\s*(persona|atleta|nadie)|nadie\s*(en\s*el|entrenando)|empty\s*bench|empty\s*seat|no\s*athlete)\b/i.test(
    text
  );
}

export function resolveValidTileCandidate(
  candIdx: number,
  isValid: boolean | undefined,
  altTileIdx: number | null | undefined,
  tileFrameIndices: number[],
  frames: PoseLandmarkFrame[],
  isUpperBody: boolean,
  fallbackIdx: number
): number {
  if (isValid !== false && isFrameSubjectReliable(frames[candIdx], isUpperBody)) {
    return candIdx;
  }
  if (altTileIdx !== null && altTileIdx !== undefined) {
    const altFrameIdx = tileFrameIndices[altTileIdx];
    if (altFrameIdx !== undefined && isFrameSubjectReliable(frames[altFrameIdx], isUpperBody)) {
      return altFrameIdx;
    }
  }
  return findNearestReliableFrameIdx(
    frames,
    isValid === false ? fallbackIdx : candIdx,
    isUpperBody,
    frames.length
  );
}

export function resolveFrameValidity(
  frame: PoseLandmarkFrame | undefined,
  overlay1000: Record<string, [number, number]>,
  isUpperBody: boolean,
  vlmUsed: boolean,
  vlmFrameValid: boolean = true
): boolean {
  if (!vlmFrameValid) return false;
  if (!frame || !frame.personPresent) {
    return vlmUsed && Object.keys(overlay1000).length >= 3;
  }
  if (isFrameSubjectReliable(frame, isUpperBody)) return true;
  return vlmUsed && Object.keys(overlay1000).length >= 2;
}

export interface PersonBBoxNorm {
  xMin: number;
  yMin: number;
  xMax: number;
  yMax: number;
}

export function isPointInsidePersonBBox(
  ptNorm1000: Point2D,
  bbox: PersonBBoxNorm,
  tolerance: number = 0.05
): boolean {
  const nx = ptNorm1000.x / 1000;
  const ny = ptNorm1000.y / 1000;
  return (
    nx >= bbox.xMin - tolerance &&
    nx <= bbox.xMax + tolerance &&
    ny >= bbox.yMin - tolerance &&
    ny <= bbox.yMax + tolerance
  );
}

export function clampPointToPersonBBox1000(
  ptNorm1000: Point2D,
  bbox: PersonBBoxNorm,
  tolerance: number = 0.05
): Point2D {
  const minX = Math.max(0, (bbox.xMin - tolerance) * 1000);
  const maxX = Math.min(1000, (bbox.xMax + tolerance) * 1000);
  const minY = Math.max(0, (bbox.yMin - tolerance) * 1000);
  const maxY = Math.min(1000, (bbox.yMax + tolerance) * 1000);
  return {
    x: Number(Math.max(minX, Math.min(maxX, ptNorm1000.x)).toFixed(2)),
    y: Number(Math.max(minY, Math.min(maxY, ptNorm1000.y)).toFixed(2)),
  };
}

export function mergeVerifiedVlmOverlay1000(
  frame: PoseLandmarkFrame | undefined,
  leverAnchors: LeverAnchorsData | null,
  isUpperBody: boolean,
  personBBox?: PersonBBoxNorm | null
): Record<string, [number, number]> {
  const out: Record<string, [number, number]> = {};
  const j = frame?.joints;
  const effectiveBBox: PersonBBoxNorm | null =
    personBBox ??
    (frame?.bbox
      ? {
          xMin: frame.bbox.minX,
          yMin: frame.bbox.minY,
          xMax: frame.bbox.maxX,
          yMax: frame.bbox.maxY,
        }
      : null);

  const vlmMap: Record<string, Point2D | null | undefined> = {
    shoulder: leverAnchors?.shoulder_joint,
    elbow: leverAnchors?.elbow_joint,
    wrist: leverAnchors?.wrist_joint || (isUpperBody ? leverAnchors?.load_point : null),
    hip: leverAnchors?.hip_joint,
    knee: leverAnchors?.knee_joint,
    ankle: leverAnchors?.ankle_joint,
  };
  const keys = isUpperBody
    ? (['shoulder', 'elbow', 'wrist', 'hip'] as const)
    : (['shoulder', 'hip', 'knee', 'ankle'] as const);

  for (const k of keys) {
    const mp = j?.[k];
    const mpPt: Point2D | null = mp ? { x: clamp1000(mp.x * 1000), y: clamp1000(mp.y * 1000) } : null;
    const mpInBBox =
      mpPt && (!effectiveBBox || isPointInsidePersonBBox(mpPt, effectiveBBox, 0.05));
    const vlmPt = vlmMap[k]
      ? { x: clamp1000(vlmMap[k]!.x), y: clamp1000(vlmMap[k]!.y) }
      : null;
    const vlmInBBox =
      vlmPt && (!effectiveBBox || isPointInsidePersonBBox(vlmPt, effectiveBBox, 0.05));

    let chosen: Point2D | null = null;
    if (mpPt && (mp?.score ?? 0) >= 0.45 && mpInBBox) {
      chosen = mpPt;
    } else if (vlmPt && vlmInBBox) {
      chosen = vlmPt;
    } else if (vlmPt) {
      chosen = effectiveBBox ? clampPointToPersonBBox1000(vlmPt, effectiveBBox, 0.05) : vlmPt;
    } else if (mpPt && (mp?.score ?? 0) >= 0.25) {
      chosen = effectiveBBox ? clampPointToPersonBBox1000(mpPt, effectiveBBox, 0.05) : mpPt;
    }
    if (chosen) {
      out[k] = [chosen.x, chosen.y];
    }
  }

  if (leverAnchors) {
    const syncKey = (k: 'shoulder' | 'elbow' | 'wrist' | 'hip' | 'knee' | 'ankle', target: keyof LeverAnchorsData) => {
      if (out[k]) {
        (leverAnchors as unknown as Record<string, unknown>)[target] = {
          x: out[k][0],
          y: out[k][1],
        };
      }
    };
    syncKey('shoulder', 'shoulder_joint');
    syncKey('elbow', 'elbow_joint');
    syncKey('wrist', 'wrist_joint');
    syncKey('hip', 'hip_joint');
    syncKey('knee', 'knee_joint');
    syncKey('ankle', 'ankle_joint');
  }
  return out;
}

function overlay1000ToUnit(overlay1000: Record<string, [number, number]>): Record<string, [number, number]> {
  const out: Record<string, [number, number]> = {};
  for (const [k, pt] of Object.entries(overlay1000)) {
    out[k] = [Number((pt[0] / 1000).toFixed(4)), Number((pt[1] / 1000).toFixed(4))];
  }
  return out;
}

export function sanitizeSpanishClinicalText(text: string): string {
  if (!text) return text;
  return text
    .replace(/alcoh[oó]licamente/gi, 'anatómicamente')
    .replace(/\bGood humeral alignment\b/gi, 'Buena alineación humeral')
    .replace(/\bFull extension achieved\b/gi, 'Extensión completa lograda')
    .replace(/\bGood alignment\b/gi, 'Buena alineación')
    .replace(/\bFull lockout\b/gi, 'Bloqueo completo')
    .replace(/retenci[oó]n escapular/gi, 'retracción escapular')
    .trim();
}

export function enforceLateralRaisePhaseSeparation(
  frames: PoseLandmarkFrame[],
  stretchIdx: number,
  peakIdx: number,
  startIdx: number,
  endIdx: number
): { stretchIdx: number; peakIdx: number; corrected: boolean } {
  if (!frames.length) return { stretchIdx, peakIdx, corrected: false };
  const sElbowY = frames[stretchIdx]?.joints.elbow.y ?? 0;
  const pElbowY = frames[peakIdx]?.joints.elbow.y ?? 0;
  if (Math.abs(sElbowY - pElbowY) >= 0.06 && sElbowY > pElbowY) {
    return { stretchIdx, peakIdx, corrected: false };
  }

  const collectReliable = (from: number, to: number) => {
    const out: number[] = [];
    const lo = Math.max(0, from);
    const hi = Math.min(frames.length - 1, to);
    for (let i = lo; i <= hi; i++) {
      const f = frames[i];
      if (f && f.personPresent && (f.joints.elbow.score ?? 0) >= 0.45) {
        out.push(i);
      }
    }
    return out;
  };

  let pool = collectReliable(startIdx, endIdx);
  if (pool.length < 2) {
    pool = collectReliable(0, frames.length - 1);
  }
  if (pool.length < 2) {
    return { stretchIdx, peakIdx, corrected: false };
  }

  let bestStretch = pool[0];
  let bestPeak = pool[0];
  for (const idx of pool) {
    const ey = frames[idx].joints.elbow.y;
    if (ey > frames[bestStretch].joints.elbow.y) bestStretch = idx;
    if (ey < frames[bestPeak].joints.elbow.y) bestPeak = idx;
  }
  if (bestStretch === bestPeak) {
    return { stretchIdx, peakIdx, corrected: false };
  }
  return { stretchIdx: bestStretch, peakIdx: bestPeak, corrected: true };
}

export function enforceMinimumPhaseSeparation(
  frames: PoseLandmarkFrame[],
  timestamps: number[],
  stretchIdx: number,
  peakIdx: number,
  startIdx: number,
  endIdx: number,
  minSepSec = 0.45
): { stretchIdx: number; peakIdx: number; corrected: boolean } {
  if (frames.length < 2 || timestamps.length < 2) {
    return { stretchIdx, peakIdx, corrected: false };
  }
  const lo = Math.max(0, Math.min(startIdx, frames.length - 1));
  const hi = Math.max(lo, Math.min(endIdx, frames.length - 1));
  const repSpan = Math.abs((timestamps[hi] ?? 0) - (timestamps[lo] ?? 0));
  const totalSpan = Math.abs(
    (timestamps[timestamps.length - 1] ?? 0) - (timestamps[0] ?? 0)
  );
  if (repSpan > 0 && repSpan < 0.9 && totalSpan < 0.9) {
    return { stretchIdx, peakIdx, corrected: false };
  }
  if (repSpan > 0 && repSpan < 0.9) {
    return { stretchIdx, peakIdx, corrected: false };
  }

  const sTime = timestamps[stretchIdx] ?? 0;
  const pTime = timestamps[peakIdx] ?? 0;
  if (Math.abs(pTime - sTime) >= minSepSec) {
    return { stretchIdx, peakIdx, corrected: false };
  }

  const pickBest = (from: number, to: number): number | null => {
    let bestMeeting: number | null = null;
    let bestMeetingDist = -1;
    let bestAny: number | null = null;
    let bestAnyDist = -1;
    for (let i = Math.max(0, from); i <= Math.min(frames.length - 1, to); i++) {
      if (i === stretchIdx || !frames[i]?.personPresent) continue;
      const dist = Math.abs((timestamps[i] ?? 0) - sTime);
      if (dist >= minSepSec && dist > bestMeetingDist) {
        bestMeeting = i;
        bestMeetingDist = dist;
      }
      if (dist > bestAnyDist) {
        bestAny = i;
        bestAnyDist = dist;
      }
    }
    return bestMeeting ?? bestAny;
  };

  const cand = pickBest(lo, hi) ?? pickBest(0, frames.length - 1);
  if (cand === null || cand === stretchIdx) {
    return { stretchIdx, peakIdx, corrected: false };
  }
  return { stretchIdx, peakIdx: cand, corrected: true };
}

export function enforcePushPhaseOrder<TStretch, TPeak>(params: {
  exerciseFamily: string;
  stretchElbowDeg: number | null | undefined;
  peakElbowDeg: number | null | undefined;
  stretch: TStretch;
  peak: TPeak;
}): { swapped: boolean; stretch: TStretch; peak: TPeak } {
  if (
    params.exerciseFamily !== 'push' ||
    params.stretchElbowDeg === null ||
    params.stretchElbowDeg === undefined ||
    params.peakElbowDeg === null ||
    params.peakElbowDeg === undefined
  ) {
    return { swapped: false, stretch: params.stretch, peak: params.peak };
  }
  if (params.stretchElbowDeg > params.peakElbowDeg + 10) {
    return {
      swapped: true,
      stretch: params.peak as unknown as TStretch,
      peak: params.stretch as unknown as TPeak,
    };
  }
  return { swapped: false, stretch: params.stretch, peak: params.peak };
}

export function enforceCurlPhaseOrder<TStretch, TPeak>(params: {
  exerciseFamily: string;
  isTriceps: boolean;
  stretchElbowDeg: number | null | undefined;
  peakElbowDeg: number | null | undefined;
  stretch: TStretch;
  peak: TPeak;
}): { swapped: boolean; stretch: TStretch; peak: TPeak } {
  if (
    params.exerciseFamily !== 'isolation_elbow' ||
    params.isTriceps ||
    params.stretchElbowDeg === null ||
    params.stretchElbowDeg === undefined ||
    params.peakElbowDeg === null ||
    params.peakElbowDeg === undefined
  ) {
    return { swapped: false, stretch: params.stretch, peak: params.peak };
  }
  // In a bicep curl: stretch = extended (larger elbow angle), peak = flexed (smaller elbow angle)
  if (params.stretchElbowDeg < params.peakElbowDeg - 10) {
    return {
      swapped: true,
      stretch: params.peak as unknown as TStretch,
      peak: params.stretch as unknown as TPeak,
    };
  }
  return { swapped: false, stretch: params.stretch, peak: params.peak };
}

export function selectCurlExtremesFromFrames(
  frames: PoseLandmarkFrame[],
  startIdx: number,
  endIdx: number
): { stretchIdx: number; peakIdx: number; maxElbowDeg: number; minElbowDeg: number } {
  const lo = Math.max(0, startIdx);
  const hi = Math.min(frames.length - 1, endIdx);
  let stretchIdx = lo;
  let peakIdx = lo;
  let maxElbowDeg = -1;
  let minElbowDeg = 999;

  for (let i = lo; i <= hi; i++) {
    const f = frames[i];
    if (!f || !f.personPresent) continue;
    const { shoulder, elbow, wrist } = f.joints;
    if (shoulder.score < 0.35 || elbow.score < 0.35 || wrist.score < 0.35) continue;
    const deg = computeAngleDeg(shoulder, elbow, wrist);
    if (deg > maxElbowDeg) {
      maxElbowDeg = deg;
      stretchIdx = i;
    }
    if (deg < minElbowDeg) {
      minElbowDeg = deg;
      peakIdx = i;
    }
  }

  return { stretchIdx, peakIdx, maxElbowDeg, minElbowDeg };
}

function syncClinicalNoteAngle(
  note: string,
  angles: Record<string, number>,
  vlmAlign: FrameAnglesEval | undefined
): string {
  let synced = sanitizeSpanishClinicalText(note);
  const pairs: Array<[number | undefined, number | null | undefined]> = [
    [angles.knee, vlmAlign?.knee_angle],
    [angles.hip, vlmAlign?.hip_angle],
    [angles.elbow, vlmAlign?.elbow_angle],
  ];
  for (const [chosen, rawVlm] of pairs) {
    if (
      chosen !== undefined &&
      rawVlm !== null &&
      rawVlm !== undefined &&
      Math.round(rawVlm) !== chosen
    ) {
      const oldDeg = Math.round(rawVlm);
      synced = synced.replace(new RegExp(`\\b${oldDeg}°`, 'g'), `${chosen}°`);
    }
  }
  return synced;
}

export function extractJointOverlayFromFrame(
  frame: PoseLandmarkFrame | undefined
): Record<string, [number, number]> {
  if (!frame) return {};
  const j = frame.joints;
  const out: Record<string, [number, number]> = {};
  const keys = ['shoulder', 'elbow', 'wrist', 'hip', 'knee', 'ankle'] as const;
  for (const k of keys) {
    const pt = j[k];
    if (pt && pt.score >= 0.35) {
      out[k] = [Number(pt.x.toFixed(4)), Number(pt.y.toFixed(4))];
    }
  }
  return out;
}

export function extractJointOverlay1000FromFrame(
  frame: PoseLandmarkFrame | undefined
): Record<string, [number, number]> {
  if (!frame) return {};
  const j = frame.joints;
  const out: Record<string, [number, number]> = {};
  const keys = ['shoulder', 'elbow', 'wrist', 'hip', 'knee', 'ankle'] as const;
  for (const k of keys) {
    const pt = j[k];
    if (pt && pt.score >= 0.3) {
      out[k] = [clamp1000(pt.x * 1000), clamp1000(pt.y * 1000)];
    }
  }
  return out;
}

export function evaluateStretchAnchorGuards(params: {
  anchors100: FrameAnchors100;
  exerciseFamily: string;
  facingDirection: 'left' | 'right' | 'front' | 'back';
  occludedParts: string[];
  mpWristCrop100: Point2D | null;
  momentArmApplicable: boolean;
}): string[] {
  if (!params.momentArmApplicable) return [];
  const { anchors100, exerciseFamily, facingDirection, occludedParts, mpWristCrop100 } = params;
  const isLower =
    exerciseFamily === 'hip_hinge' ||
    exerciseFamily === 'squat' ||
    exerciseFamily === 'glute_kickback';
  if (!isLower) return [];

  const failed: string[] = [];
  const lp = anchors100.load_point;
  const hp = anchors100.hip_joint;
  const kn = anchors100.knee_joint;

  if (!hp || !kn) {
    failed.push('missing_hip_or_knee_anchor');
    return failed;
  }

  // (a) Hip must be anatomically above knee (smaller Y)
  if (hp.y >= kn.y) {
    failed.push(`hip_y (${hp.y}) >= knee_y (${kn.y})`);
  }

  if (exerciseFamily === 'glute_kickback') {
    return failed;
  }

  // (b) In RDL stretch, hip horizontal distance from load must exceed knee distance
  const dHip = Math.abs(hp.x - lp.x);
  const dKnee = Math.abs(kn.x - lp.x);
  if (exerciseFamily === 'hip_hinge' && dHip <= dKnee) {
    failed.push(`rdl_d_hip (${dHip.toFixed(1)}) <= d_knee (${dKnee.toFixed(1)})`);
  }

  // (c) Coherence with facing_direction
  if (facingDirection === 'left' && (hp.x <= lp.x || hp.x <= kn.x)) {
    failed.push('facing_left_but_hip_not_behind_bar_and_knee');
  } else if (facingDirection === 'right' && (hp.x >= lp.x || hp.x >= kn.x)) {
    failed.push('facing_right_but_hip_not_behind_bar_and_knee');
  }

  // (d) Wrist anchor coherence with MediaPipe when vis >= 0.55
  if (mpWristCrop100 && Math.abs(lp.x - mpWristCrop100.x) > 18) {
    failed.push(`load_x (${lp.x}) diverges from MediaPipe wrist (${mpWristCrop100.x.toFixed(1)})`);
  }

  // (e) Occluded hip/knee in RDL triggers visual verification
  if (
    exerciseFamily === 'hip_hinge' &&
    occludedParts.some((p) => /hip|cadera|knee|rodilla/i.test(p))
  ) {
    failed.push(`occluded_lower_joints: ${occludedParts.join(',')}`);
  }

  return failed;
}

function applyAnchorCorrections(
  base: FrameAnchors100,
  corr?: AnchorCorrections100 | null
): FrameAnchors100 {
  if (!corr) return base;
  const clampPt = (pt?: Point2D | null, fallback?: Point2D | null): Point2D | null | undefined => {
    if (!pt) return fallback;
    return { x: clamp100(pt.x), y: clamp100(pt.y) };
  };
  return {
    ...base,
    load_point: clampPt(corr.load_point, base.load_point) || base.load_point,
    force_origin: clampPt(corr.force_origin, base.force_origin),
    shoulder_joint: clampPt(corr.shoulder_joint, base.shoulder_joint),
    elbow_joint: clampPt(corr.elbow_joint, base.elbow_joint),
    wrist_joint: clampPt(corr.wrist_joint, base.wrist_joint),
    hip_joint: clampPt(corr.hip_joint, base.hip_joint),
    knee_joint: clampPt(corr.knee_joint, base.knee_joint),
    ankle_joint: clampPt(corr.ankle_joint, base.ankle_joint),
  };
}

export function computeQualitativeMomentArmLabel(
  anchors1000: LeverAnchorsData,
  exerciseFamily: string,
  isStretch: boolean = false
): {
  primaryPct: number;
  secondaryPct: number;
  label: string;
  primaryFoot: Point2D | null;
  secondaryFoot: Point2D | null;
  dMainJointPx: number;
} {
  const imgW = anchors1000.img_w ?? 1000;
  const imgH = anchors1000.img_h ?? 1000;
  const isUpper =
    exerciseFamily === 'push' || exerciseFamily === 'pull' || exerciseFamily === 'isolation_elbow';

  const primaryJoint = isUpper
    ? anchors1000.shoulder_joint ?? null
    : exerciseFamily === 'squat'
    ? anchors1000.knee_joint ?? null
    : anchors1000.hip_joint ?? null;
  const secondaryJoint = isUpper
    ? anchors1000.elbow_joint ?? null
    : exerciseFamily === 'squat'
    ? anchors1000.hip_joint ?? null
    : anchors1000.knee_joint ?? null;

  const metrics = computePixelMomentArmMetrics({
    loadPoint: anchors1000.load_point,
    forceOrigin: anchors1000.force_origin ?? null,
    forceMode: anchors1000.force_mode,
    primaryJoint,
    secondaryJoint,
    exerciseFamily,
    tensionMinimal: Boolean(anchors1000.tension_minimal),
    isStretch,
    imgW,
    imgH,
  });

  return {
    primaryPct: metrics.primaryPct,
    secondaryPct: metrics.secondaryPct,
    label: metrics.qualitativeLabel,
    primaryFoot: metrics.primaryFootNorm1000,
    secondaryFoot: metrics.secondaryFootNorm1000,
    dMainJointPx:
      exerciseFamily === 'isolation_elbow' ? metrics.dSecondaryPx : metrics.dPrimaryPx,
  };
}

export function computeRecommendedPulleyResistanceProfile(params: {
  equipmentType: EquipmentCategory;
  momentArmApplicable: boolean;
  dStretchPx?: number | null;
  dPeakPx?: number | null;
}): 'stretched' | 'mid' | 'shortened' | null {
  if (params.equipmentType !== 'cable_pulley' || !params.momentArmApplicable) {
    return null;
  }
  const ds = params.dStretchPx;
  const dp = params.dPeakPx;
  if (ds === null || ds === undefined || dp === null || dp === undefined) {
    return null;
  }
  if (ds > dp * 1.25) return 'stretched';
  if (dp > ds * 1.25) return 'shortened';
  return 'mid';
}

function remapAnchors100ToOrig1000(
  anchors100: FrameAnchors100,
  cropRect: CropRect,
  mpFrame: PoseLandmarkFrame | undefined,
  exerciseFamily: string,
  isStretch: boolean,
  imgW: number,
  imgH: number
): LeverAnchorsData {
  const mapOpt = (pt?: Point2D | null): Point2D | null => {
    if (!pt) return null;
    const mapped = mapCrop100ToOrig1000(pt, cropRect);
    return { x: clamp1000(mapped.x), y: clamp1000(mapped.y) };
  };

  const loadPoint = mapOpt(anchors100.load_point) || { x: 500, y: 500 };
  const forceOrigin = mapOpt(anchors100.force_origin);
  let hipJoint = mapOpt(anchors100.hip_joint);
  let kneeJoint = mapOpt(anchors100.knee_joint);
  let shoulderJoint = mapOpt(anchors100.shoulder_joint);
  const ankleJoint = mapOpt(anchors100.ankle_joint);
  let elbowJoint = mapOpt(anchors100.elbow_joint);
  const wristJoint = mapOpt(anchors100.wrist_joint);
  const mpJoints = mpFrame?.joints;

  // Final safety clamp: hip_y < knee_y
  if (hipJoint && kneeJoint && hipJoint.y >= kneeJoint.y) {
    if (mpJoints?.hip && mpJoints?.knee && mpJoints.hip.y < mpJoints.knee.y) {
      hipJoint = { x: clamp1000(mpJoints.hip.x * 1000), y: clamp1000(mpJoints.hip.y * 1000) };
      kneeJoint = { x: clamp1000(mpJoints.knee.x * 1000), y: clamp1000(mpJoints.knee.y * 1000) };
    } else {
      const midY = Math.round((hipJoint.y + kneeJoint.y) / 2);
      hipJoint = { x: hipJoint.x, y: clamp1000(midY - 80) };
      kneeJoint = { x: kneeJoint.x, y: clamp1000(midY + 80) };
    }
  }

  // Final safety clamp for RDL stretch: d_hip > d_knee
  if (isStretch && exerciseFamily === 'hip_hinge' && hipJoint && kneeJoint) {
    const dHip = Math.abs(hipJoint.x - loadPoint.x);
    const dKnee = Math.abs(kneeJoint.x - loadPoint.x);
    if (dHip <= dKnee && mpJoints?.hip && mpJoints.hip.score >= 0.35) {
      const mpHipX = clamp1000(mpJoints.hip.x * 1000);
      if (Math.abs(mpHipX - loadPoint.x) > dKnee) {
        hipJoint = { x: mpHipX, y: hipJoint.y };
      }
    }
  }

  // Anchor upper-body shoulder & elbow to MediaPipe lockedSide if missing or drifted > 80
  const isUpper = exerciseFamily === 'push' || exerciseFamily === 'pull' || exerciseFamily === 'isolation_elbow';
  if (isUpper && mpJoints) {
    if (mpJoints.shoulder.score >= 0.45) {
      const mpSh = { x: clamp1000(mpJoints.shoulder.x * 1000), y: clamp1000(mpJoints.shoulder.y * 1000) };
      if (!shoulderJoint || Math.hypot(shoulderJoint.x - mpSh.x, shoulderJoint.y - mpSh.y) > 80) {
        shoulderJoint = mpSh;
      }
    }
    if (mpJoints.elbow.score >= 0.45) {
      const mpEl = { x: clamp1000(mpJoints.elbow.x * 1000), y: clamp1000(mpJoints.elbow.y * 1000) };
      if (!elbowJoint || Math.hypot(elbowJoint.x - mpEl.x, elbowJoint.y - mpEl.y) > 80) {
        elbowJoint = mpEl;
      }
    }
  }

  let forceLine: { ux: number; uy: number } | null = null;
  if (anchors100.force_mode === 'gravity_vertical') {
    forceLine = { ux: 0, uy: 1 };
  } else if (forceOrigin) {
    const dx = loadPoint.x - forceOrigin.x;
    const dy = loadPoint.y - forceOrigin.y;
    const norm = Math.hypot(dx, dy);
    if (norm > 10) {
      forceLine = { ux: Number((dx / norm).toFixed(4)), uy: Number((dy / norm).toFixed(4)) };
    }
  } else if (exerciseFamily === 'pull' && shoulderJoint && elbowJoint) {
    const rawDx = loadPoint.x - elbowJoint.x;
    const rawDy = (loadPoint.y - elbowJoint.y) * 0.35;
    const norm = Math.hypot(rawDx, rawDy);
    const ux = norm > 10 ? rawDx / norm : loadPoint.x <= shoulderJoint.x ? -1 : 1;
    const uy = norm > 10 ? rawDy / norm : 0;
    forceLine = { ux: Number(ux.toFixed(4)), uy: Number(uy.toFixed(4)) };
  } else {
    forceLine = { ux: 0, uy: 1 };
  }

  // Never mark stretch phase as minimal tension when there is a real moment arm
  const primaryRef = isUpper ? shoulderJoint : hipJoint;
  const hasRealStretchArm =
    isStretch &&
    primaryRef !== null &&
    Math.hypot(primaryRef.x - loadPoint.x, primaryRef.y - loadPoint.y) > 25;

  return {
    load_point: loadPoint,
    force_mode: anchors100.force_mode ?? 'gravity_vertical',
    force_origin: forceOrigin,
    hip_joint: hipJoint,
    knee_joint: kneeJoint,
    shoulder_joint: shoulderJoint,
    ankle_joint: ankleJoint,
    elbow_joint: elbowJoint,
    wrist_joint: wristJoint,
    tension_minimal: hasRealStretchArm ? false : Boolean(anchors100.tension_minimal),
    force_line: forceLine,
    img_w: imgW,
    img_h: imgH,
  };
}

function findClosestFrameIdx(timestamps: number[], targetRelSec: number): number {
  if (timestamps.length === 0) return 0;
  const t0 = timestamps[0];
  let bestIdx = 0;
  let bestDiff = Infinity;
  for (let i = 0; i < timestamps.length; i++) {
    const diff = Math.abs(timestamps[i] - t0 - targetRelSec);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function buildFrameAnglesAndArcs(
  frame: PoseLandmarkFrame | undefined,
  overlay1000: Record<string, [number, number]>,
  vlmAlign: FrameAnglesEval | undefined,
  isUpperBody: boolean,
  imgW: number,
  imgH: number,
  cameraView: 'lateral' | 'oblique' | 'frontal' | 'rear_oblique'
): {
  angles: Record<string, number>;
  arcs: AlignmentAngleArc[];
} {
  const angles: Record<string, number> = {};
  const arcs: AlignmentAngleArc[] = [];
  const toPt = (k: string): Point2D | null =>
    overlay1000[k] ? { x: overlay1000[k][0], y: overlay1000[k][1] } : null;

  const sh = toPt('shoulder');
  const el = toPt('elbow');
  const wr = toPt('wrist');
  const hp = toPt('hip');
  const kn = toPt('knee');
  const ak = toPt('ankle');

  const pxElbow =
    isUpperBody && sh && el && wr
      ? Math.round(computeInternalAngleDegPx(sh, el, wr, imgW, imgH))
      : null;
  const pxHip =
    sh && hp && kn
      ? Math.round(computeInternalAngleDegPx(sh, hp, kn, imgW, imgH))
      : null;
  const pxKnee =
    hp && kn && ak
      ? Math.round(computeInternalAngleDegPx(hp, kn, ak, imgW, imgH))
      : null;

  const isObliqueOrFrontal =
    cameraView === 'frontal' || cameraView === 'oblique' || cameraView === 'rear_oblique';
  const pickAngle = (pxVal: number | null, vlmValRaw: number | null | undefined): number | null => {
    const vlmVal =
      vlmValRaw !== null && vlmValRaw !== undefined && !Number.isNaN(Number(vlmValRaw))
        ? Math.round(Number(vlmValRaw))
        : null;
    if (vlmVal !== null && (isObliqueOrFrontal || pxVal === null || Math.abs(pxVal - vlmVal) > 12)) {
      return vlmVal;
    }
    return pxVal ?? vlmVal;
  };

  const elbowDeg = isUpperBody ? pickAngle(pxElbow, vlmAlign?.elbow_angle) : null;
  const hipDeg = !isUpperBody ? pickAngle(pxHip, vlmAlign?.hip_angle) : null;
  const kneeDeg = !isUpperBody ? pickAngle(pxKnee, vlmAlign?.knee_angle) : null;
  const shAbdDeg = isUpperBody ? vlmAlign?.shoulder_abduction ?? null : null;

  if (isUpperBody && elbowDeg !== null) angles.elbow = elbowDeg;
  if (isUpperBody && shAbdDeg !== null) angles.shoulder_abduction = shAbdDeg;
  if (!isUpperBody && hipDeg !== null) angles.hip = hipDeg;
  if (!isUpperBody && kneeDeg !== null) angles.knee = kneeDeg;

  if (isUpperBody && elbowDeg !== null && sh && el && wr) {
    arcs.push({
      id: 'elbow',
      label: 'Codo',
      degrees: elbowDeg,
      a: 'shoulder',
      vertex: 'elbow',
      b: 'wrist',
      color: '#38BDF8',
    });
  }
  if (!isUpperBody && hipDeg !== null && sh && hp && kn) {
    arcs.push({
      id: 'hip',
      label: 'Cadera',
      degrees: hipDeg,
      a: 'shoulder',
      vertex: 'hip',
      b: 'knee',
      color: '#F59E0B',
    });
  }
  if (!isUpperBody && kneeDeg !== null && hp && kn && ak) {
    arcs.push({
      id: 'knee',
      label: 'Rodilla',
      degrees: kneeDeg,
      a: 'hip',
      vertex: 'knee',
      b: 'ankle',
      color: '#34D399',
    });
  }

  return { angles, arcs };
}

async function postWorkerJson<T>(
  url: string,
  token: string,
  payload: unknown,
  signal?: AbortSignal
): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) headers['X-MIA-Token'] = token;

  const resp = await fetch(url, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
    signal,
  });

  if (!resp.ok) {
    const text = await resp.text().catch(() => '');
    throw new Error(`Worker HTTP ${resp.status}: ${text.slice(0, 200)}`);
  }

  return (await resp.json()) as T;
}

function toAgentLandmarks(
  frame: PoseLandmarkFrame | undefined
): Record<string, { x: number; y: number; visibility: number }> {
  if (!frame) return {};
  const out: Record<string, { x: number; y: number; visibility: number }> = {};
  const keys = ['shoulder', 'elbow', 'wrist', 'hip', 'knee', 'ankle'] as const;
  for (const k of keys) {
    const pt = frame.joints[k];
    if (pt) {
      out[k] = {
        x: Number(pt.x.toFixed(4)),
        y: Number(pt.y.toFixed(4)),
        visibility: Number(Math.max(0, Math.min(1, pt.score)).toFixed(3)),
      };
    }
  }
  return out;
}

export async function analyzeKeyframesWithSpringBackend(params: {
  exerciseId: string;
  machineBrandModel?: string;
  cameraView: 'lateral' | 'frontal' | 'diagonal';
  stretchFrame: PoseLandmarkFrame | undefined;
  contractionFrame: PoseLandmarkFrame | undefined;
  repsCompleted: number;
  targetRir?: number;
  setNumber?: number;
  signal?: AbortSignal;
}): Promise<PythonAgentReport | null> {
  const springUrl = readEnvVar('VITE_SPRING_API_URL').trim().replace(/\/+$/, '');
  const pythonUrl = readEnvVar('VITE_PYTHON_AGENT_URL').trim().replace(/\/+$/, '');
  const endpoint = springUrl
    ? `${springUrl}/api/v1/biomechanics/analyze-keyframes`
    : pythonUrl
    ? `${pythonUrl}/api/v1/analyze`
    : '';
  if (!endpoint) return null;

  try {
    const resp = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        exercise_id: params.exerciseId,
        machine_brand_model: params.machineBrandModel || null,
        camera_view: params.cameraView,
        keyframes: {
          peak_stretch: { landmarks: toAgentLandmarks(params.stretchFrame) },
          peak_contraction: { landmarks: toAgentLandmarks(params.contractionFrame) },
        },
        training_context: {
          reps_completed: Math.max(0, params.repsCompleted),
          target_rir: params.targetRir ?? null,
          set_number: params.setNumber ?? 1,
        },
      }),
      signal: params.signal,
    });
    if (!resp.ok) return null;
    return (await resp.json()) as PythonAgentReport;
  } catch {
    return null;
  }
}

export async function submitBiomechanicsFeedback(params: {
  exerciseId: string;
  machineBrandModel?: string;
  correctionNote: string;
  cameraView?: 'lateral' | 'frontal' | 'diagonal';
}): Promise<boolean> {
  const springUrl = readEnvVar('VITE_SPRING_API_URL').trim().replace(/\/+$/, '');
  const pythonUrl = readEnvVar('VITE_PYTHON_AGENT_URL').trim().replace(/\/+$/, '');
  const endpoint = springUrl
    ? `${springUrl}/api/v1/biomechanics/feedback`
    : pythonUrl
    ? `${pythonUrl}/api/v1/feedback`
    : '';
  if (!endpoint) return false;

  try {
    const resp = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        exercise_id: params.exerciseId,
        machine_brand_model: params.machineBrandModel || null,
        correction_note: params.correctionNote,
        camera_view: params.cameraView || null,
      }),
    });
    return resp.ok;
  } catch {
    return false;
  }
}

export async function runHybridVideoAnalysis(
  videoBlob: Blob,
  config: ExerciseConfig,
  fileId: string,
  options?: HybridAnalysisOptions
): Promise<BiomechanicsAnalysisResponse> {
  if (getAnalysisEngineMode() === 'cerebrium') {
    return analyzeVideoWithModal(videoBlob, config, fileId, options);
  }

  const tStart = performance.now();
  const trimStart = Math.max(0, options?.range?.startTime ?? 0);
  const trimEnd = Math.max(trimStart + 0.5, options?.range?.endTime ?? trimStart + 30);
  const onProgress = options?.onProgress;
  const exerciseFamily = resolveExerciseFamily(config.exerciseType, config.exerciseName);
  const isUpperBody =
    exerciseFamily === 'push' || exerciseFamily === 'pull' || exerciseFamily === 'isolation_elbow';

  let ownsObjectUrl = false;
  const videoUrl =
    options?.videoUrl ||
    (() => {
      ownsObjectUrl = true;
      return URL.createObjectURL(videoBlob);
    })();

  try {
    // 1. Local Pose Extraction + Bounding Box
    onProgress?.('Analizando movimiento local', 10);
    const poseOutput = await runLocalPoseExtraction({
      videoUrl,
      videoBlob,
      trimStart,
      trimEnd,
      targetFps: 8,
      signal: options?.signal,
      onProgress: (stage, pct) => {
        onProgress?.(stage, Math.min(55, Math.max(10, Math.round(10 + pct * 0.45))));
      },
    });

    const frames = poseOutput.frames;
    const timestamps = frames.map((f) => f.timeSec);
    const t0 = timestamps[0] ?? trimStart;
    const duration =
      frames.length > 1
        ? Math.max(0.5, timestamps[frames.length - 1] - t0)
        : Math.max(0.5, trimEnd - trimStart);
    const effectiveFps =
      frames.length > 1 ? Number(((frames.length - 1) / duration).toFixed(2)) : 14;

    // 2. Local Schmitt Trigger + Scientific VBT
    onProgress?.('Calculando cinemática VBT', 60);
    const kin = computeLocalKinematicsAndVbt(
      frames,
      config.exerciseType,
      config.exerciseName,
      options?.perceivedRir
    );

    const isTricepsIso = /tricep|tr[ií]ceps|pushdown|skull_crusher|franc[eé]s/i.test(
      `${config.exerciseType} ${config.exerciseName || ''}`
    );
    const isLateralRaiseExercise = /lateral_raise|elevaci[oó]n lateral|elevaciones laterales/i.test(
      `${config.exerciseType} ${config.exerciseName || ''}`
    );
    let defaultStretchIdx = 0;
    let defaultPeakIdx = Math.max(0, Math.floor(frames.length / 2));
    let medRepStartIdx = 0;
    let medRepEndIdx = Math.max(0, frames.length - 1);
    if (kin.repetitionsSummary.length > 0) {
      const medRep = kin.repetitionsSummary[Math.floor(kin.repetitionsSummary.length / 2)];
      const repStartSec = Number(medRep.start_sec ?? 0);
      const stretchSec = Number(medRep.valley_sec ?? medRep.start_sec ?? 0);
      const rawPeakSec = Number(medRep.end_sec ?? stretchSec + 0.8);
      // For deadlift/squat, capture ascent/lockout slightly earlier (85% of concentric) before static pause
      const peakSec =
        exerciseFamily === 'hip_hinge' || exerciseFamily === 'squat'
          ? stretchSec + 0.85 * Math.max(0.2, rawPeakSec - stretchSec)
          : rawPeakSec;
      medRepStartIdx = findClosestFrameIdx(timestamps, repStartSec);
      medRepEndIdx = findClosestFrameIdx(timestamps, rawPeakSec);
      defaultStretchIdx = findClosestFrameIdx(timestamps, stretchSec);
      defaultPeakIdx = findClosestFrameIdx(timestamps, peakSec);

      if (exerciseFamily === 'isolation_elbow' && !isTricepsIso) {
        const curlExt = selectCurlExtremesFromFrames(frames, medRepStartIdx, medRepEndIdx);
        if (curlExt.minElbowDeg < curlExt.maxElbowDeg - 15) {
          defaultStretchIdx = curlExt.stretchIdx;
          defaultPeakIdx = curlExt.peakIdx;
        }
      }
    }

    // 3. Contact Sheet 4x3 + POST /v1/select-keyframes
    let stretchIdx = defaultStretchIdx;
    let peakIdx = defaultPeakIdx;
    let cameraView: 'lateral' | 'oblique' | 'frontal' | 'rear_oblique' = 'lateral';
    let sceneValid = true;
    let invalidReason: string | null = null;
    let vlmError: string | null = null;
    let vlmUsed = false;
    let providerUsed = 'local';
    let modelUsed = 'mediapipe';
    let fallbackErrors: string[] = [];
    let vlmSelectMs = 0;
    let vlmAnalyzeMs = 0;
    let vlmVerifyMs = 0;
    let agentSelfCorrected = false;
    let agentCorrectionNote: string | null = null;
    let techniqueResult: TechniqueAuditApiResponse['data'] | null = null;

    const { workerUrl, clientToken } = getWorkerConfig();
    const contactSheet = await buildContactSheet(
      videoUrl,
      timestamps,
      kin.repetitionsSummary,
      exerciseFamily,
      poseOutput.hasPrimaryPerson,
      poseOutput.capturedFrames
    );

    const primaryPersonCount = (poseOutput.hasPrimaryPerson || frames.map((f) => f.personPresent)).filter(
      Boolean
    ).length;
    if (frames.length > 0 && primaryPersonCount < 2) {
      sceneValid = false;
      invalidReason = 'No se detecta ningún atleta en primer plano en el tramo recortado.';
    }

    if (workerUrl) {
      try {
        onProgress?.('Seleccionando fotogramas clave (IA)', 70);
        const kfResp = await postWorkerJson<KeyframeSelectionApiResponse>(
          `${workerUrl}/v1/select-keyframes`,
          clientToken,
          {
            contactSheetBase64: contactSheet.contactSheetBase64,
            exerciseName: config.exerciseName || config.exerciseType,
            exerciseFamily,
            tileTimestamps: contactSheet.tileTimestampsSec,
          },
          options?.signal
        );

        vlmSelectMs = kfResp.latencyMs;
        sceneValid = kfResp.data.scene_valid;
        invalidReason = kfResp.data.invalid_reason ?? null;
        cameraView = kfResp.data.camera_view || 'lateral';
        providerUsed = kfResp.providerUsed;
        modelUsed = kfResp.modelUsed;
        fallbackErrors = kfResp.fallbackErrors || kfResp.fallbackChainErrors || [];

        const rawCandStretch =
          contactSheet.tileFrameIndices[kfResp.data.stretch_tile_idx] ?? defaultStretchIdx;
        const rawCandPeak =
          contactSheet.tileFrameIndices[kfResp.data.peak_tile_idx] ?? defaultPeakIdx;

        const candStretch = resolveValidTileCandidate(
          rawCandStretch,
          kfResp.data.stretch_frame_valid,
          kfResp.data.alt_stretch_tile_idx,
          contactSheet.tileFrameIndices,
          frames,
          isUpperBody,
          defaultStretchIdx
        );
        const candPeak = resolveValidTileCandidate(
          rawCandPeak,
          kfResp.data.peak_frame_valid,
          kfResp.data.alt_peak_tile_idx,
          contactSheet.tileFrameIndices,
          frames,
          isUpperBody,
          defaultPeakIdx
        );

        if (exerciseFamily === 'hip_thrust') {
          const sHipY = frames[candStretch]?.joints.hip.y ?? 0;
          const pHipY = frames[candPeak]?.joints.hip.y ?? 0;
          if (sHipY > pHipY + 0.06) {
            stretchIdx = candStretch;
            peakIdx = candPeak;
          } else {
            stretchIdx = defaultStretchIdx;
            peakIdx = defaultPeakIdx;
          }
        } else if (exerciseFamily === 'pull' && frames[candStretch] && frames[candPeak]) {
          const sF = frames[candStretch].joints;
          const pF = frames[candPeak].joints;
          const sEl = computeAngleDeg(sF.shoulder, sF.elbow, sF.wrist);
          const pEl = computeAngleDeg(pF.shoulder, pF.elbow, pF.wrist);
          if (sEl + 15 < pEl) {
            stretchIdx = candPeak;
            peakIdx = candStretch;
          } else {
            stretchIdx = candStretch;
            peakIdx = candPeak;
          }
        } else if (exerciseFamily === 'push' && frames[candStretch] && frames[candPeak]) {
          const sF = frames[candStretch].joints;
          const pF = frames[candPeak].joints;
          const sEl = computeAngleDeg(sF.shoulder, sF.elbow, sF.wrist);
          const pEl = computeAngleDeg(pF.shoulder, pF.elbow, pF.wrist);
          if (sEl > pEl + 10) {
            stretchIdx = candPeak;
            peakIdx = candStretch;
          } else {
            stretchIdx = candStretch;
            peakIdx = candPeak;
          }
        } else if (exerciseFamily === 'isolation_elbow' && !isTricepsIso && frames[candStretch] && frames[candPeak]) {
          const sF = frames[candStretch].joints;
          const pF = frames[candPeak].joints;
          const sEl = computeAngleDeg(sF.shoulder, sF.elbow, sF.wrist);
          const pEl = computeAngleDeg(pF.shoulder, pF.elbow, pF.wrist);
          if (pEl > 105 || sEl < pEl + 15) {
            const curlExt = selectCurlExtremesFromFrames(frames, medRepStartIdx, medRepEndIdx);
            if (curlExt.minElbowDeg < curlExt.maxElbowDeg - 15) {
              stretchIdx = curlExt.stretchIdx;
              peakIdx = curlExt.peakIdx;
            } else {
              stretchIdx = defaultStretchIdx;
              peakIdx = defaultPeakIdx;
            }
          } else {
            stretchIdx = candStretch;
            peakIdx = candPeak;
          }
        } else {
          stretchIdx = candStretch;
          peakIdx =
            (exerciseFamily === 'hip_hinge' || exerciseFamily === 'squat') && candPeak > candStretch + 3
              ? Math.max(candStretch + 2, candPeak - 1)
              : candPeak;
        }
      } catch (err) {
        vlmError = err instanceof Error ? err.message : String(err);
      }
    }

    if (isLateralRaiseExercise) {
      const latGuard = enforceLateralRaisePhaseSeparation(
        frames,
        stretchIdx,
        peakIdx,
        medRepStartIdx,
        medRepEndIdx
      );
      stretchIdx = latGuard.stretchIdx;
      peakIdx = latGuard.peakIdx;
    }

    const sepGuard = enforceMinimumPhaseSeparation(
      frames,
      timestamps,
      stretchIdx,
      peakIdx,
      medRepStartIdx,
      medRepEndIdx,
      0.45
    );
    stretchIdx = sepGuard.stretchIdx;
    peakIdx = sepGuard.peakIdx;

    if (!sceneValid && kin.totalReps < 2) {
      const totalSec = (performance.now() - tStart) / 1000;
      return {
        fps: effectiveFps,
        duration,
        total_duration_sec: duration,
        total_reps: 0,
        locked_side: poseOutput.lockedSide,
        camera_plane: cameraView,
        detected_exercise_type: config.exerciseType,
        target_muscle: config.targetMuscle,
        load_type: config.loadType,
        body_region: isUpperBody ? 'upper' : 'lower',
        is_upper_body: isUpperBody,
        repetitions_summary: [],
        analysis_quality: 'insufficient',
        quality_reason:
          invalidReason ||
          'No se detecta suficiente parte de la serie o no hay una persona entrenando en plano.',
        person_present_ratio: Number((kin.personPresentPct / 100).toFixed(2)),
        vlm_used: false,
        vlm_error: vlmError,
        vlm_mode: 'fallback',
        frames: [],
        timings: {
          model_load_s: 0,
          ffmpeg_s: 0,
          det_s: 0,
          pose_s: Number((poseOutput.poseLatencyMs / 1000).toFixed(2)),
          render_snapshots_s: 0,
          total_s: Number(totalSec.toFixed(2)),
        },
      };
    }

    // Snap to nearest reliable frame if target frame lacks subject presence
    stretchIdx = findNearestReliableFrameIdx(frames, stretchIdx, isUpperBody);
    peakIdx = findNearestReliableFrameIdx(frames, peakIdx, isUpperBody);

    // 4. Tight Crop + 10x10 Set-of-Mark Grid Extraction
    onProgress?.('Preparando recortes de alta precisión', 78);
    let stretchAbsSec = timestamps[stretchIdx] ?? t0;
    let peakAbsSec = timestamps[peakIdx] ?? t0 + duration * 0.5;
    let stretchTimeSec = Math.max(0, stretchAbsSec - t0);
    let peakTimeSec = Math.max(0, peakAbsSec - t0);

    let [stretchVisual, peakVisual] = await Promise.all([
      extractTightCroppedGridFrame(
        videoUrl,
        stretchAbsSec,
        frames[stretchIdx],
        exerciseFamily,
        poseOutput.capturedFrames
      ),
      extractTightCroppedGridFrame(
        videoUrl,
        peakAbsSec,
        frames[peakIdx],
        exerciseFamily,
        poseOutput.capturedFrames
      ),
    ]);

    const detectBBoxSafe = async (
      b64: string
    ): Promise<{ detected: boolean; bbox: PersonBBox | null }> => {
      try {
        if (typeof detectPersonBBoxInImageBase64 === 'function') {
          return await detectPersonBBoxInImageBase64(b64, 0.22);
        }
      } catch {
        // Fallback when partial test mock only stubs detectPersonInImageBase64
      }
      const detected = await detectPersonInImageBase64(b64, 0.22);
      return { detected, bbox: null };
    };

    // Final-JPEG ObjectDetector barrier (2 inferences, <40ms) on the exact images sent to VLM & UI
    let [stretchDet, peakDet] = await Promise.all([
      detectBBoxSafe(stretchVisual.cleanHdBase64),
      detectBBoxSafe(peakVisual.cleanHdBase64),
    ]);
    let stretchPersonDetected = stretchDet.detected;
    let peakPersonDetected = peakDet.detected;
    let stretchPersonBBox: PersonBBox | null = stretchDet.bbox;
    let peakPersonBBox: PersonBBox | null = peakDet.bbox;

    if (!stretchPersonDetected && poseOutput.capturedFrames && poseOutput.capturedFrames.length > 0) {
      const altIdx = findNearestReliableFrameIdx(
        frames,
        defaultStretchIdx !== stretchIdx ? defaultStretchIdx : Math.min(frames.length - 1, stretchIdx + 2),
        isUpperBody,
        frames.length
      );
      if (altIdx !== stretchIdx && isFrameSubjectReliable(frames[altIdx], isUpperBody)) {
        const candVisual = await extractTightCroppedGridFrame(
          videoUrl,
          timestamps[altIdx] ?? stretchAbsSec,
          frames[altIdx],
          exerciseFamily,
          poseOutput.capturedFrames
        );
        const detOk = await detectBBoxSafe(candVisual.cleanHdBase64);
        if (detOk.detected) {
          stretchIdx = altIdx;
          stretchAbsSec = timestamps[stretchIdx] ?? t0;
          stretchTimeSec = Math.max(0, stretchAbsSec - t0);
          stretchVisual = candVisual;
          stretchPersonDetected = true;
          stretchPersonBBox = detOk.bbox;
        }
      }
    }
    if (!peakPersonDetected && poseOutput.capturedFrames && poseOutput.capturedFrames.length > 0) {
      const altIdx = findNearestReliableFrameIdx(
        frames,
        defaultPeakIdx !== peakIdx ? defaultPeakIdx : Math.max(0, peakIdx - 2),
        isUpperBody,
        frames.length
      );
      if (altIdx !== peakIdx && isFrameSubjectReliable(frames[altIdx], isUpperBody)) {
        const candVisual = await extractTightCroppedGridFrame(
          videoUrl,
          timestamps[altIdx] ?? peakAbsSec,
          frames[altIdx],
          exerciseFamily,
          poseOutput.capturedFrames
        );
        const detOk = await detectBBoxSafe(candVisual.cleanHdBase64);
        if (detOk.detected) {
          peakIdx = altIdx;
          peakAbsSec = timestamps[peakIdx] ?? t0 + duration * 0.5;
          peakTimeSec = Math.max(0, peakAbsSec - t0);
          peakVisual = candVisual;
          peakPersonDetected = true;
          peakPersonBBox = detOk.bbox;
        }
      }
    }

    // 5. POST /v1/analyze-technique + 1-shot frame re-selection if VLM rejects frame + Verify Anchors
    let stretchAnchors100: FrameAnchors100 | null = null;
    let peakAnchors100: FrameAnchors100 | null = null;
    let verifyStretchValid = stretchPersonDetected;
    let verifyPeakValid = peakPersonDetected;
    let stretchLiteralScene: string | null = null;
    let peakLiteralScene: string | null = null;

    if (workerUrl && !vlmError && (stretchPersonDetected || peakPersonDetected)) {
      try {
        onProgress?.('Analizando técnica y palancas (IA)', 86);
        let techResp = await postWorkerJson<TechniqueAuditApiResponse>(
          `${workerUrl}/v1/analyze-technique`,
          clientToken,
          {
            stretchGridBase64: stretchVisual.gridBase64,
            peakGridBase64: peakVisual.gridBase64,
            exerciseContext: {
              exerciseName: config.exerciseName || config.exerciseType,
              exerciseType: config.exerciseType,
              cameraView,
              stretchTimeSec,
              peakTimeSec,
            },
            kinematicsSummary: `${kin.totalReps} reps, tempo ${kin.avgTempoStr}, pérdida vel. ${kin.velocityLossPct}%, RIR ${kin.estimatedRir}`,
          },
          options?.signal
        );

        // 1-shot re-selection if VLM flagged stretch or peak frame invalid
        if (techResp.data.stretch_frame_valid === false || techResp.data.peak_frame_valid === false) {
          let reselected = false;
          if (techResp.data.stretch_frame_valid === false) {
            const altIdx = findNearestReliableFrameIdx(
              frames,
              defaultStretchIdx !== stretchIdx ? defaultStretchIdx : Math.max(0, stretchIdx + 3),
              isUpperBody,
              frames.length
            );
            if (altIdx !== stretchIdx && isFrameSubjectReliable(frames[altIdx], isUpperBody)) {
              stretchIdx = altIdx;
              stretchAbsSec = timestamps[stretchIdx] ?? t0;
              stretchTimeSec = Math.max(0, stretchAbsSec - t0);
              stretchVisual = await extractTightCroppedGridFrame(
                videoUrl,
                stretchAbsSec,
                frames[stretchIdx],
                exerciseFamily
              );
              reselected = true;
            }
          }
          if (techResp.data.peak_frame_valid === false) {
            const altIdx =
              exerciseFamily === 'isolation_elbow' && !isTricepsIso
                ? selectCurlExtremesFromFrames(frames, 0, frames.length - 1).peakIdx
                : findNearestReliableFrameIdx(
                    frames,
                    defaultPeakIdx !== peakIdx ? defaultPeakIdx : Math.min(frames.length - 1, peakIdx + 3),
                    isUpperBody,
                    frames.length
                  );
            if (altIdx !== peakIdx && isFrameSubjectReliable(frames[altIdx], isUpperBody)) {
              peakIdx = altIdx;
              peakAbsSec = timestamps[peakIdx] ?? t0 + duration * 0.5;
              peakTimeSec = Math.max(0, peakAbsSec - t0);
              peakVisual = await extractTightCroppedGridFrame(
                videoUrl,
                peakAbsSec,
                frames[peakIdx],
                exerciseFamily
              );
              reselected = true;
            }
          }
          if (reselected) {
            onProgress?.('Re-evaluando fotogramas más limpios', 89);
            techResp = await postWorkerJson<TechniqueAuditApiResponse>(
              `${workerUrl}/v1/analyze-technique`,
              clientToken,
              {
                stretchGridBase64: stretchVisual.gridBase64,
                peakGridBase64: peakVisual.gridBase64,
                exerciseContext: {
                  exerciseName: config.exerciseName || config.exerciseType,
                  exerciseType: config.exerciseType,
                  cameraView,
                  stretchTimeSec,
                  peakTimeSec,
                },
                kinematicsSummary: `${kin.totalReps} reps, tempo ${kin.avgTempoStr}, pérdida vel. ${kin.velocityLossPct}%, RIR ${kin.estimatedRir}`,
              },
              options?.signal
            );
          }
        }

        vlmAnalyzeMs = techResp.latencyMs;
        techniqueResult = techResp.data;
        providerUsed = techResp.providerUsed;
        modelUsed = techResp.modelUsed;
        fallbackErrors = [
          ...fallbackErrors,
          ...(techResp.fallbackErrors || techResp.fallbackChainErrors || []),
        ];
        vlmUsed = true;

        stretchAnchors100 = { ...techniqueResult.stretch_anchors };
        peakAnchors100 = { ...techniqueResult.peak_anchors };

        // Universal Visual Self-Verification (Draw -> Critica Dura -> Fix in 1 call for ALL exercises)
        try {
          onProgress?.('Autoverificando anclajes visuales', 93);
          const combinedSheetB64 = await renderCombinedVerificationSheet(
            stretchVisual.gridBase64,
            peakVisual.gridBase64,
            stretchAnchors100,
            peakAnchors100,
            exerciseFamily
          );

          let verifyResp = await postWorkerJson<VerifyAnchorsApiResponse>(
            `${workerUrl}/v1/verify-anchors`,
            clientToken,
            {
              combinedAnnotatedBase64: combinedSheetB64,
              exerciseFamily,
              facingDirection: techniqueResult.facing_direction,
              stretchAnchors: stretchAnchors100,
              peakAnchors: peakAnchors100,
            },
            options?.signal
          );

          const evaluateVerifyValidity = (vd: VerifyAnchorsApiResponse['data']) => {
            const emptyStretch =
              vd.athlete_clearly_performing_stretch === false ||
              vd.stretch_frame_valid === false ||
              containsEmptySceneKeywords(vd.stretch_literal_scene) ||
              containsEmptySceneKeywords(vd.under_stretch_markers);
            const emptyPeak =
              vd.athlete_clearly_performing_peak === false ||
              vd.peak_frame_valid === false ||
              containsEmptySceneKeywords(vd.peak_literal_scene) ||
              containsEmptySceneKeywords(vd.under_peak_markers);
            return { stretchOk: !emptyStretch, peakOk: !emptyPeak };
          };

          let vStatus = evaluateVerifyValidity(verifyResp.data);
          // 1 automatic retry with another hasPrimaryPerson frame inside median rep if auditor flags empty scene
          if ((!vStatus.stretchOk || !vStatus.peakOk) && frames.length > 4) {
            const mask = poseOutput.hasPrimaryPerson || frames.map((f) => f.personPresent);
            let retried = false;
            if (!vStatus.stretchOk) {
              const altS = findNearestReliableFrameIdx(
                frames,
                medRepStartIdx !== stretchIdx ? medRepStartIdx : Math.min(frames.length - 1, stretchIdx + 2),
                isUpperBody,
                frames.length
              );
              if (altS !== stretchIdx && mask[altS]) {
                stretchIdx = altS;
                stretchAbsSec = timestamps[stretchIdx] ?? t0;
                stretchTimeSec = Math.max(0, stretchAbsSec - t0);
                stretchVisual = await extractTightCroppedGridFrame(
                  videoUrl,
                  stretchAbsSec,
                  frames[stretchIdx],
                  exerciseFamily
                );
                retried = true;
              }
            }
            if (!vStatus.peakOk) {
              const altP = findNearestReliableFrameIdx(
                frames,
                medRepEndIdx !== peakIdx ? medRepEndIdx : Math.max(0, peakIdx - 2),
                isUpperBody,
                frames.length
              );
              if (altP !== peakIdx && mask[altP]) {
                peakIdx = altP;
                peakAbsSec = timestamps[peakIdx] ?? t0 + duration * 0.5;
                peakTimeSec = Math.max(0, peakAbsSec - t0);
                peakVisual = await extractTightCroppedGridFrame(
                  videoUrl,
                  peakAbsSec,
                  frames[peakIdx],
                  exerciseFamily
                );
                retried = true;
              }
            }
            if (retried) {
              const retrySheet = await renderCombinedVerificationSheet(
                stretchVisual.gridBase64,
                peakVisual.gridBase64,
                stretchAnchors100,
                peakAnchors100,
                exerciseFamily
              );
              verifyResp = await postWorkerJson<VerifyAnchorsApiResponse>(
                `${workerUrl}/v1/verify-anchors`,
                clientToken,
                {
                  combinedAnnotatedBase64: retrySheet,
                  exerciseFamily,
                  facingDirection: techniqueResult.facing_direction,
                  stretchAnchors: stretchAnchors100,
                  peakAnchors: peakAnchors100,
                },
                options?.signal
              );
              vStatus = evaluateVerifyValidity(verifyResp.data);
            }
          }

          vlmVerifyMs = verifyResp.latencyMs;
          verifyStretchValid = stretchPersonDetected && vStatus.stretchOk;
          verifyPeakValid = peakPersonDetected && vStatus.peakOk;
          stretchLiteralScene = verifyResp.data.stretch_literal_scene || null;
          peakLiteralScene = verifyResp.data.peak_literal_scene || null;
          if (verifyResp.audit?.worker_version) {
            (techniqueResult as any).__worker_version = verifyResp.audit.worker_version;
          }
          agentSelfCorrected =
            !verifyResp.data.all_accurate ||
            !vStatus.stretchOk ||
            !vStatus.peakOk ||
            verifyResp.data.joints_on_real_anatomy === false ||
            verifyResp.data.phases_distinct_and_correct === false ||
            verifyResp.data.checklist?.joints_on_anatomy === false ||
            verifyResp.data.checklist?.force_line_coherent === false ||
            verifyResp.data.checklist?.phases_distinct_and_correct === false ||
            verifyResp.data.checklist?.subject_present_both === false;
          agentCorrectionNote = verifyResp.data.correction_note || null;
          if (verifyResp.data.stretch_corrections) {
            stretchAnchors100 = applyAnchorCorrections(
              stretchAnchors100,
              verifyResp.data.stretch_corrections
            );
          }
          if (verifyResp.data.peak_corrections) {
            peakAnchors100 = applyAnchorCorrections(
              peakAnchors100,
              verifyResp.data.peak_corrections
            );
          }
        } catch (verifyErr) {
          console.warn('[MIA Verify] Fallback a anclajes iniciales:', verifyErr);
        }
      } catch (err) {
        vlmError = err instanceof Error ? err.message : String(err);
      }
    }

    onProgress?.('Finalizando informe', 100);

    // Anti-inversion guard for push exercises: elbow_stretch must be < elbow_peak
    if (techniqueResult && stretchAnchors100 && peakAnchors100) {
      const pushOrder = enforcePushPhaseOrder({
        exerciseFamily,
        stretchElbowDeg: techniqueResult.angles.stretch.elbow_angle,
        peakElbowDeg: techniqueResult.angles.peak.elbow_angle,
        stretch: {
          idx: stretchIdx,
          timeSec: stretchTimeSec,
          visual: stretchVisual,
          anchors: stretchAnchors100,
          angles: techniqueResult.angles.stretch,
          status: techniqueResult.alignment_status.stretch,
          note: techniqueResult.clinical_notes.stretch,
        },
        peak: {
          idx: peakIdx,
          timeSec: peakTimeSec,
          visual: peakVisual,
          anchors: peakAnchors100,
          angles: techniqueResult.angles.peak,
          status: techniqueResult.alignment_status.peak,
          note: techniqueResult.clinical_notes.peak,
        },
      });
      if (pushOrder.swapped) {
        stretchIdx = pushOrder.stretch.idx;
        peakIdx = pushOrder.peak.idx;
        stretchTimeSec = pushOrder.stretch.timeSec;
        peakTimeSec = pushOrder.peak.timeSec;
        stretchVisual = pushOrder.stretch.visual;
        peakVisual = pushOrder.peak.visual;
        stretchAnchors100 = pushOrder.stretch.anchors;
        peakAnchors100 = pushOrder.peak.anchors;
        techniqueResult = {
          ...techniqueResult,
          angles: { stretch: pushOrder.stretch.angles, peak: pushOrder.peak.angles },
          alignment_status: { stretch: pushOrder.stretch.status, peak: pushOrder.peak.status },
          clinical_notes: { stretch: pushOrder.stretch.note, peak: pushOrder.peak.note },
        };
      }

      const curlOrder = enforceCurlPhaseOrder({
        exerciseFamily,
        isTriceps: isTricepsIso,
        stretchElbowDeg: techniqueResult.angles.stretch.elbow_angle,
        peakElbowDeg: techniqueResult.angles.peak.elbow_angle,
        stretch: {
          idx: stretchIdx,
          timeSec: stretchTimeSec,
          visual: stretchVisual,
          anchors: stretchAnchors100,
          angles: techniqueResult.angles.stretch,
          status: techniqueResult.alignment_status.stretch,
          note: techniqueResult.clinical_notes.stretch,
        },
        peak: {
          idx: peakIdx,
          timeSec: peakTimeSec,
          visual: peakVisual,
          anchors: peakAnchors100,
          angles: techniqueResult.angles.peak,
          status: techniqueResult.alignment_status.peak,
          note: techniqueResult.clinical_notes.peak,
        },
      });
      if (curlOrder.swapped) {
        stretchIdx = curlOrder.stretch.idx;
        peakIdx = curlOrder.peak.idx;
        stretchTimeSec = curlOrder.stretch.timeSec;
        peakTimeSec = curlOrder.peak.timeSec;
        stretchVisual = curlOrder.stretch.visual;
        peakVisual = curlOrder.peak.visual;
        stretchAnchors100 = curlOrder.stretch.anchors;
        peakAnchors100 = curlOrder.peak.anchors;
        techniqueResult = {
          ...techniqueResult,
          angles: { stretch: curlOrder.stretch.angles, peak: curlOrder.peak.angles },
          alignment_status: { stretch: curlOrder.stretch.status, peak: curlOrder.peak.status },
          clinical_notes: { stretch: curlOrder.stretch.note, peak: curlOrder.peak.note },
        };
      }
    }

    // 6. Remap [0..100] crop anchors -> [0..1000] original clean photo coordinates
    const stretchLeverAnchors = stretchAnchors100
      ? remapAnchors100ToOrig1000(
          stretchAnchors100,
          stretchVisual.cropRect,
          frames[stretchIdx],
          exerciseFamily,
          true,
          stretchVisual.imgW,
          stretchVisual.imgH
        )
      : null;

    const peakLeverAnchors = peakAnchors100
      ? remapAnchors100ToOrig1000(
          peakAnchors100,
          peakVisual.cropRect,
          frames[peakIdx],
          exerciseFamily,
          false,
          peakVisual.imgW,
          peakVisual.imgH
        )
      : null;

    const stretchQual = stretchLeverAnchors
      ? computeQualitativeMomentArmLabel(stretchLeverAnchors, exerciseFamily, true)
      : null;
    if (stretchLeverAnchors && stretchQual) {
      stretchLeverAnchors.primary_foot = stretchQual.primaryFoot;
      stretchLeverAnchors.secondary_foot = stretchQual.secondaryFoot;
    }

    const peakQual = peakLeverAnchors
      ? computeQualitativeMomentArmLabel(peakLeverAnchors, exerciseFamily, false)
      : null;
    if (peakLeverAnchors && peakQual) {
      peakLeverAnchors.primary_foot = peakQual.primaryFoot;
      peakLeverAnchors.secondary_foot = peakQual.secondaryFoot;
    }

    const rawStretchOverlay1000 = mergeVerifiedVlmOverlay1000(
      frames[stretchIdx],
      stretchLeverAnchors,
      isUpperBody,
      stretchPersonBBox
    );
    const rawPeakOverlay1000 = mergeVerifiedVlmOverlay1000(
      frames[peakIdx],
      peakLeverAnchors,
      isUpperBody,
      peakPersonBBox
    );

    const vlmStretchValid =
      (techniqueResult?.stretch_frame_valid ?? true) && verifyStretchValid;
    const vlmPeakValid =
      (techniqueResult?.peak_frame_valid ?? true) && verifyPeakValid;

    const stretchFrameValid = resolveFrameValidity(
      frames[stretchIdx],
      rawStretchOverlay1000,
      isUpperBody,
      vlmUsed,
      vlmStretchValid
    );
    const peakFrameValid = resolveFrameValidity(
      frames[peakIdx],
      rawPeakOverlay1000,
      isUpperBody,
      vlmUsed,
      vlmPeakValid
    );

    const stretchOverlay1000 = stretchFrameValid ? rawStretchOverlay1000 : {};
    const peakOverlay1000 = peakFrameValid ? rawPeakOverlay1000 : {};
    const stretchJointOverlay = overlay1000ToUnit(stretchOverlay1000);
    const peakJointOverlay = overlay1000ToUnit(peakOverlay1000);

    const stretchAnglesArcs = stretchFrameValid
      ? buildFrameAnglesAndArcs(
          frames[stretchIdx],
          stretchOverlay1000,
          techniqueResult?.angles.stretch,
          isUpperBody,
          stretchVisual.imgW,
          stretchVisual.imgH,
          cameraView
        )
      : { angles: {}, arcs: [] };
    const peakAnglesArcs = peakFrameValid
      ? buildFrameAnglesAndArcs(
          frames[peakIdx],
          peakOverlay1000,
          techniqueResult?.angles.peak,
          isUpperBody,
          peakVisual.imgW,
          peakVisual.imgH,
          cameraView
        )
      : { angles: {}, arcs: [] };

    const isHipAbductor = /abduct|abducci[oó]n/i.test(
      `${config.exerciseType} ${config.exerciseName || ''}`
    );
    const isLateralRaise = /lateral_raise|elevaci[oó]n lateral|elevaciones laterales/i.test(
      `${config.exerciseType} ${config.exerciseName || ''}`
    );
    if (isLateralRaise && cameraView === 'rear_oblique') {
      delete stretchAnglesArcs.angles.shoulder_abduction;
      delete peakAnglesArcs.angles.shoulder_abduction;
    }
    const abductorNoteSuffix =
      isHipAbductor && (cameraView === 'lateral' || cameraView === 'rear_oblique')
        ? ' (Ángulo orientativo en este plano lateral/lejano; prioriza el recorrido completo controlado de la máquina.)'
        : isLateralRaise && (cameraView === 'lateral' || cameraView === 'rear_oblique')
        ? ' (Plano lateral/trasero: lectura angular de abducción orientativa; prioriza la elevación controlada sin encoger trapecio.)'
        : '';

    const stretchClinicalNote = stretchFrameValid
      ? `${syncClinicalNoteAngle(
          techniqueResult?.clinical_notes.stretch || 'Posición de máximo estiramiento registrada.',
          stretchAnglesArcs.angles,
          techniqueResult?.angles.stretch
        )}${abductorNoteSuffix}`
      : 'Sujeto no visible con claridad en este fotograma (medición angular omitida).';
    const peakClinicalNote = peakFrameValid
      ? `${syncClinicalNoteAngle(
          techniqueResult?.clinical_notes.peak || 'Posición de contracción / bloqueo registrada.',
          peakAnglesArcs.angles,
          techniqueResult?.angles.peak
        )}${abductorNoteSuffix}`
      : 'Sujeto no visible con claridad en este fotograma (medición angular omitida).';

    const equipmentType = classifyEquipmentType(
      config.exerciseType,
      config.exerciseName,
      config.loadType
    );
    const momentArmApplicable = computeMomentArm2dApplicable(
      equipmentType,
      exerciseFamily,
      cameraView
    );
    const recommendedResistanceProfile = computeRecommendedPulleyResistanceProfile({
      equipmentType,
      momentArmApplicable,
      dStretchPx: stretchQual?.dMainJointPx ?? null,
      dPeakPx: peakQual?.dMainJointPx ?? null,
    });
    const rawAlignmentImpact = sanitizeSpanishClinicalText(
      techniqueResult?.alignment_stimulus_impact || ''
    );
    const rawLimitingReason = sanitizeSpanishClinicalText(
      techniqueResult?.limiting_factor_reason ||
        'Evaluado según palancas articulares y ejecución en el rango de movimiento.'
    );
    const alignmentImpact =
      rawAlignmentImpact &&
      rawAlignmentImpact.toLowerCase() !== rawLimitingReason.toLowerCase()
        ? rawAlignmentImpact
        : '';

    const primaryMuscle = techniqueResult?.primary_muscle || config.targetMuscle;
    const primL = primaryMuscle.trim().toLowerCase();
    const seenSyn = new Set<string>();
    const synergists: SynergistMuscle[] = [];
    for (let idx = 0; idx < (techniqueResult?.synergists || []).length; idx++) {
      const s = techniqueResult!.synergists[idx];
      const nameL = (s.muscle_name || '').trim().toLowerCase();
      if (!nameL || nameL === primL || seenSyn.has(nameL)) continue;
      seenSyn.add(nameL);
      synergists.push({
        muscle_id: nameL.replace(/[^a-z0-9]+/g, '_') || `synergist_${idx}`,
        muscle_name: s.muscle_name,
        effective_set_credit: Math.min(0.95, Math.max(0.05, s.effective_set_credit ?? 0.35)),
        reason: s.reason || undefined,
      });
    }
    if (isHipAbductor && !synergists.some((s) => /gl[uú]teo\s*mayor/i.test(s.muscle_name))) {
      synergists.unshift({
        muscle_id: 'gluteo_mayor',
        muscle_name: 'Glúteo Mayor',
        effective_set_credit: 0.45,
        reason: 'Asiste en la abducción y rotación externa de cadera junto al Glúteo Medio.',
      });
    }

    const stretchLabel =
      exerciseFamily === 'pull' || exerciseFamily === 'isolation_elbow'
        ? '1. Estiramiento'
        : '1. Fondo';
    const peakLabel =
      exerciseFamily === 'pull' || exerciseFamily === 'isolation_elbow'
        ? '2. Contracción'
        : '2. Bloqueo';

    const alignmentFrames: AlignmentFrame[] = [
      {
        id: 'stretch',
        title: stretchLabel,
        phase_label: stretchLabel,
        frame_idx: stretchIdx,
        timestamp_sec: Number(stretchTimeSec.toFixed(2)),
        snapshot_b64: stretchVisual.cleanHdBase64,
        img_w: stretchVisual.imgW,
        img_h: stretchVisual.imgH,
        agent_verified: vlmVerifyMs > 0,
        frame_valid: stretchFrameValid,
        joints: stretchJointOverlay,
        joint_overlay: stretchOverlay1000,
        angle_arcs: stretchAnglesArcs.arcs,
        status: techniqueResult?.alignment_status.stretch || 'optimal',
        angles: stretchAnglesArcs.angles,
        clinical_note: stretchClinicalNote,
      },
      {
        id: 'contraction',
        title: peakLabel,
        phase_label: peakLabel,
        frame_idx: peakIdx,
        timestamp_sec: Number(peakTimeSec.toFixed(2)),
        snapshot_b64: peakVisual.cleanHdBase64,
        img_w: peakVisual.imgW,
        img_h: peakVisual.imgH,
        agent_verified: vlmVerifyMs > 0,
        frame_valid: peakFrameValid,
        joints: peakJointOverlay,
        joint_overlay: peakOverlay1000,
        angle_arcs: peakAnglesArcs.arcs,
        status: techniqueResult?.alignment_status.peak || 'optimal',
        angles: peakAnglesArcs.angles,
        clinical_note: peakClinicalNote,
      },
    ];

    const compactFrames = frames.map((f, idx) => {
      const relSec = Math.max(0, f.timeSec - t0);
      const activeRep = kin.repetitionsSummary.find(
        (r) => relSec >= Number(r.start_sec ?? 0) && relSec <= Number(r.end_sec ?? 0)
      );
      let phase: 'IDLE' | 'ECCENTRIC' | 'PAUSE' | 'CONCENTRIC' = 'IDLE';
      if (activeRep) {
        phase = relSec <= Number(activeRep.valley_sec ?? 0) ? 'ECCENTRIC' : 'CONCENTRIC';
      }
      return {
        frame_idx: idx,
        time: Number(relSec.toFixed(2)),
        timestamp_sec: Number(relSec.toFixed(2)),
        rep_number: activeRep ? activeRep.rep_index : 0,
        phase,
        vbt_pct: activeRep ? activeRep.mean_concentric_vel : undefined,
        angles: {},
        main_angle: 0,
        secondary_angle: 0,
        keypoints_norm: {},
        moment_arms: {},
        verdict: {},
      };
    }) as unknown as BiomechanicsFrame[];

    const agentCameraView: 'lateral' | 'frontal' | 'diagonal' =
      cameraView === 'frontal'
        ? 'frontal'
        : cameraView === 'oblique' || cameraView === 'rear_oblique'
        ? 'diagonal'
        : 'lateral';
    const pythonAgentReport = await analyzeKeyframesWithSpringBackend({
      exerciseId: config.exerciseType,
      machineBrandModel: config.exerciseName,
      cameraView: agentCameraView,
      stretchFrame: frames[stretchIdx],
      contractionFrame: frames[peakIdx],
      repsCompleted: kin.totalReps,
      targetRir: kin.exactRir,
      setNumber: 1,
      signal: options?.signal,
    });

    const totalSec = (performance.now() - tStart) / 1000;

    const workerVersion = (techniqueResult as any)?.__worker_version || 'v3-camino-a-auditor';
    console.info('[MIA Audit]', {
      engine: 'edge_vlm',
      worker_version: workerVersion,
      equipment_type: equipmentType,
      moment_arm_2d_applicable: momentArmApplicable,
      stretch_person_detected: stretchPersonDetected,
      peak_person_detected: peakPersonDetected,
      stretch_timestamp_sec: Number(stretchTimeSec.toFixed(2)),
      peak_timestamp_sec: Number(peakTimeSec.toFixed(2)),
      stretch_literal_scene: stretchLiteralScene,
      peak_literal_scene: peakLiteralScene,
      provider_used: providerUsed,
      model_used: modelUsed,
      agent_self_corrected: agentSelfCorrected,
      agent_correction_note: agentCorrectionNote,
      fallback_errors: fallbackErrors,
    });
    if (poseOutput.capturedFrames) {
      poseOutput.capturedFrames.length = 0;
    }
    console.info('[MIA Timings]', {
      local_pose_s: Number((poseOutput.poseLatencyMs / 1000).toFixed(2)),
      vlm_select_s: Number((vlmSelectMs / 1000).toFixed(2)),
      vlm_analyze_s: Number((vlmAnalyzeMs / 1000).toFixed(2)),
      vlm_verify_s: Number((vlmVerifyMs / 1000).toFixed(2)),
      total_s: Number(totalSec.toFixed(2)),
    });

    return {
      fps: effectiveFps,
      duration,
      total_duration_sec: duration,
      total_reps: kin.totalReps,
      locked_side: poseOutput.lockedSide,
      camera_plane: cameraView,
      moment_arms_2d_valid: momentArmApplicable,
      equipment_type: equipmentType,
      alignment_impact: alignmentImpact || null,
      debug_pose_audit: {
        engine: 'edge_vlm',
        worker_version: workerVersion,
        equipment_type: equipmentType,
        camera_plane: cameraView,
        moment_arms_2d_valid: momentArmApplicable,
        locked_side: poseOutput.lockedSide,
        proximal_source: 'mediapipe_pose_landmarker',
        proximal_vitpose_error: 0,
        provider_used: providerUsed,
        model_used: modelUsed,
        decoder_mode: poseOutput.decoderMode,
        vlm_verify_s: Number((vlmVerifyMs / 1000).toFixed(2)),
        agent_self_corrected: agentSelfCorrected,
        agent_correction_note: agentCorrectionNote,
        fallback_errors: fallbackErrors,
        vlm_error: vlmError,
      },
      detected_exercise_type: config.exerciseType,
      target_muscle: primaryMuscle,
      load_type: config.loadType,
      body_region: isUpperBody ? 'upper' : 'lower',
      is_upper_body: isUpperBody,
      analysis_quality: 'ok',
      person_present_ratio: Number((kin.personPresentPct / 100).toFixed(2)),
      moment_arm_applicable: momentArmApplicable,
      recommended_resistance_profile: recommendedResistanceProfile,
      repetitions_summary: kin.repetitionsSummary,
      snapshot_stretch_b64: stretchVisual.cleanHdBase64,
      snapshot_peak_b64: peakVisual.cleanHdBase64,
      joints_stretch: stretchJointOverlay,
      joints_peak: peakJointOverlay,
      alignment_frames: alignmentFrames,
      radiography: {
        stretch_frame_idx: stretchIdx,
        peak_frame_idx: peakIdx,
        stretch_timestamp_sec: Number(stretchTimeSec.toFixed(2)),
        peak_timestamp_sec: Number(peakTimeSec.toFixed(2)),
        stretch_snapshot_b64: stretchVisual.cleanHdBase64,
        peak_snapshot_b64: peakVisual.cleanHdBase64,
        stretch_lever_pct: stretchQual
          ? {
              primary_pct: stretchQual.primaryPct,
              secondary_pct: stretchQual.secondaryPct,
              tension_minimal: stretchLeverAnchors?.tension_minimal,
              label: stretchQual.label,
            }
          : undefined,
        peak_lever_pct: peakQual
          ? {
              primary_pct: peakQual.primaryPct,
              secondary_pct: peakQual.secondaryPct,
              tension_minimal: peakLeverAnchors?.tension_minimal,
              label: peakQual.label,
            }
          : undefined,
        stretch_lever_anchors: stretchLeverAnchors,
        peak_lever_anchors: peakLeverAnchors,
        vector_rendered: Boolean(stretchLeverAnchors || peakLeverAnchors),
      },
      timeline_cues: kin.keyMoments,
      alignment_and_discomfort: {
        joint_stress_level:
          techniqueResult?.alignment_status.stretch === 'risk' ||
          techniqueResult?.alignment_status.peak === 'risk'
            ? 'high'
            : techniqueResult?.alignment_status.stretch === 'caution' ||
              techniqueResult?.alignment_status.peak === 'caution'
            ? 'moderate'
            : 'low',
        discomfort_risk_summary: sanitizeSpanishClinicalText(
          techniqueResult?.clinical_notes.stretch ||
            'Alineación articular dentro de parámetros seguros.'
        ),
        checks: (techniqueResult?.cues || []).map((c) => ({
          joint: c.affected_joint || 'hip',
          status: c.type === 'critical' ? 'critical' : c.type === 'warning' ? 'warning' : 'pass',
          observation: sanitizeSpanishClinicalText(c.message),
          fix: sanitizeSpanishClinicalText(c.technical_fix),
        })),
      },
      stimulus_and_specificity: {
        target_muscle: primaryMuscle,
        limiting_factor: {
          muscle_id: primaryMuscle.toLowerCase().replace(/[^a-z0-9]+/g, '_'),
          muscle_name: primaryMuscle,
          effective_set_credit: 1,
          reason: sanitizeSpanishClinicalText(
            techniqueResult?.limiting_factor_reason ||
              techniqueResult?.moment_arm_assessment ||
              'Análisis local de velocidad y rango de movimiento completado.'
          ),
        },
        synergists,
        actionable_adjustments: (techniqueResult?.actionable_adjustments || []).map(
          sanitizeSpanishClinicalText
        ),
      },
      intensity_audit: {
        reps_completed: kin.totalReps,
        rir_estimated: kin.exactRir,
        rpe_estimated: kin.exactRpe,
        velocity_loss_pct: kin.velocityLossPct,
        failure_proximity: kin.failureProximity,
        coach_verdict: kin.coachVerdict,
      },
      avg_tempo: {
        eccentric_s:
          kin.repetitionsSummary.reduce((s, r) => s + r.eccentric_sec, 0) /
          Math.max(1, kin.totalReps),
        pause_s:
          kin.repetitionsSummary.reduce((s, r) => s + r.pause_sec, 0) /
          Math.max(1, kin.totalReps),
        concentric_s:
          kin.repetitionsSummary.reduce((s, r) => s + r.concentric_sec, 0) /
          Math.max(1, kin.totalReps),
        formatted: kin.avgTempoStr,
      },
      vlm_used: vlmUsed,
      vlm_error: vlmError,
      vlm_mode: vlmUsed ? 'keyframes_jpeg' : 'fallback',
      vlm_model_used: `${providerUsed}/${modelUsed}`,
      python_agent_report: pythonAgentReport,
      frames: compactFrames,
      timings: {
        model_load_s: 0,
        ffmpeg_s: 0,
        det_s: 0,
        pose_s: Number((poseOutput.poseLatencyMs / 1000).toFixed(2)),
        render_snapshots_s: 0,
        total_s: Number(totalSec.toFixed(2)),
      },
    };
  } finally {
    if (ownsObjectUrl) {
      URL.revokeObjectURL(videoUrl);
    }
  }
}
