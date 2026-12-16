/**
 * Hybrid Video Analysis Client (Client-side MediaPipe Pose + Edge Multi-VLM Worker).
 * Feature flag VITE_ANALYSIS_ENGINE:
 *   - "edge_vlm" (default): Local PoseLandmarker + Schmitt Trigger VBT + Cloudflare Multi-VLM Proxy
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
import { runLocalPoseExtraction } from './localPoseEngine';
import {
  computeLocalSamplingIndices,
  extractCleanHdFrame,
  extractContactSheet4x3,
} from './localFrameExtractor';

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
    camera_view: 'lateral' | 'oblique' | 'frontal' | 'rear_oblique';
  };
  providerUsed: string;
  modelUsed: string;
  latencyMs: number;
  fallbackChainErrors?: string[];
}

export interface LeverPoint {
  x: number;
  y: number;
}

export interface TechniqueLeverEval {
  load_point: LeverPoint;
  hip_joint?: LeverPoint | null;
  knee_joint?: LeverPoint | null;
  shoulder_joint?: LeverPoint | null;
  ankle_joint?: LeverPoint | null;
  elbow_joint?: LeverPoint | null;
  tension_minimal?: boolean;
  moment_arm_split?: Array<{ label: string; pct: number }>;
}

export interface TechniqueAuditApiResponse {
  data: {
    detected_equipment?: string;
    knee_angle_bottom?: number | null;
    knee_angle_lockout?: number | null;
    moment_arm_applicable: boolean;
    stretch_alignment: {
      status: 'optimal' | 'caution' | 'risk';
      elbow_angle?: number | null;
      shoulder_abduction?: number | null;
      hip_angle?: number | null;
      knee_angle?: number | null;
      torso_inclination?: number | null;
      narrow_grip_detected?: boolean;
      clinical_note: string;
    };
    peak_alignment: {
      status: 'optimal' | 'caution' | 'risk';
      elbow_angle?: number | null;
      shoulder_abduction?: number | null;
      hip_angle?: number | null;
      knee_angle?: number | null;
      torso_inclination?: number | null;
      narrow_grip_detected?: boolean;
      clinical_note: string;
    };
    stretch_lever: TechniqueLeverEval;
    peak_lever: TechniqueLeverEval;
    primary_muscle: string;
    limiting_factor_reason: string;
    synergists: Array<{
      muscle_name: string;
      effective_set_credit?: number;
      reason?: string | null;
    }>;
    actionable_adjustments: string[];
    technique_cues: Array<{
      badge: string;
      type: 'positive' | 'warning' | 'critical';
      frame_target: 'stretch' | 'peak';
      message: string;
      technical_fix: string;
      affected_joint?: string;
    }>;
  };
  providerUsed: string;
  modelUsed: string;
  latencyMs: number;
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

const DEFAULT_VLM_WORKER_URL = 'https://c6a38fd4-mia-vlm-proxy.pablo-mateos.workers.dev';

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

function buildFrameAnglesAndArcs(
  frame: PoseLandmarkFrame | undefined,
  overlay1000: Record<string, [number, number]>,
  vlmAlign: TechniqueAuditApiResponse['data']['stretch_alignment'] | undefined,
  isUpperBody: boolean
): {
  angles: Record<string, number>;
  arcs: AlignmentAngleArc[];
} {
  const angles: Record<string, number> = {};
  const arcs: AlignmentAngleArc[] = [];

  const mpElbow = frame ? Math.round(computeAngleDeg(frame.joints.shoulder, frame.joints.elbow, frame.joints.wrist)) : null;
  const mpHip = frame ? Math.round(computeAngleDeg(frame.joints.shoulder, frame.joints.hip, frame.joints.knee)) : null;
  const mpKnee = frame ? Math.round(computeAngleDeg(frame.joints.hip, frame.joints.knee, frame.joints.ankle)) : null;

  const elbowDeg = vlmAlign?.elbow_angle ?? (overlay1000.shoulder && overlay1000.elbow && overlay1000.wrist ? mpElbow : null);
  const hipDeg = vlmAlign?.hip_angle ?? (overlay1000.shoulder && overlay1000.hip && overlay1000.knee ? mpHip : null);
  const kneeDeg = vlmAlign?.knee_angle ?? (overlay1000.hip && overlay1000.knee && overlay1000.ankle ? mpKnee : null);
  const shAbdDeg = vlmAlign?.shoulder_abduction ?? null;

  if (elbowDeg !== null) angles.elbow = elbowDeg;
  if (shAbdDeg !== null) angles.shoulder_abduction = shAbdDeg;
  if (!isUpperBody && hipDeg !== null) angles.hip = hipDeg;
  if (!isUpperBody && kneeDeg !== null) angles.knee = kneeDeg;

  if (elbowDeg !== null && overlay1000.shoulder && overlay1000.elbow && overlay1000.wrist) {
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
  if (!isUpperBody && hipDeg !== null && overlay1000.shoulder && overlay1000.hip && overlay1000.knee) {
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
  if (!isUpperBody && kneeDeg !== null && overlay1000.hip && overlay1000.knee && overlay1000.ankle) {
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

/**
 * Applies deterministic geometric sanity guards to VLM [0..1000] lever anchors
 * using MediaPipe ground-truth landmarks when available.
 */
export function applyLeverGeometricGuards(
  lever: TechniqueLeverEval,
  mpFrame: PoseLandmarkFrame | undefined,
  exerciseFamily: string,
  isStretch: boolean
): {
  anchors: LeverAnchorsData;
  primaryPct: number;
  secondaryPct: number;
} {
  const mpJoints = mpFrame?.joints;
  const clonePt = (p?: LeverPoint | null): LeverPoint | null =>
    p ? { x: clamp1000(p.x), y: clamp1000(p.y) } : null;

  let loadPoint = clonePt(lever.load_point) || { x: 500, y: 500 };
  let hipJoint = clonePt(lever.hip_joint);
  let kneeJoint = clonePt(lever.knee_joint);
  let shoulderJoint = clonePt(lever.shoulder_joint);
  const ankleJoint = clonePt(lever.ankle_joint);
  let elbowJoint = clonePt(lever.elbow_joint);

  // Guard 1: Prioritize MediaPipe wrist.x for load_point.x when wrist is clearly visible
  if (
    mpJoints?.wrist &&
    mpJoints.wrist.score >= 0.5 &&
    (exerciseFamily === 'hip_hinge' || exerciseFamily === 'squat' || exerciseFamily === 'push' || exerciseFamily === 'pull')
  ) {
    const mpWristX = clamp1000(mpJoints.wrist.x * 1000);
    if (Math.abs(loadPoint.x - mpWristX) > 120) {
      loadPoint = { x: mpWristX, y: loadPoint.y };
    }
  }

  // Guard 2: Ensure hip_joint is anatomically above knee_joint (smaller Y in [0..1000])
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

  // Guard 2b: Anchor upper-body shoulder/elbow to camera-facing MediaPipe lockedSide
  const isUpper = exerciseFamily === 'push' || exerciseFamily === 'pull' || exerciseFamily === 'isolation_elbow';
  if (isUpper && mpJoints) {
    if (mpJoints.shoulder.score >= 0.4) {
      const mpSh = { x: clamp1000(mpJoints.shoulder.x * 1000), y: clamp1000(mpJoints.shoulder.y * 1000) };
      if (!shoulderJoint || Math.hypot(shoulderJoint.x - mpSh.x, shoulderJoint.y - mpSh.y) > 60) {
        shoulderJoint = mpSh;
      }
    }
    if (mpJoints.elbow.score >= 0.4) {
      const mpEl = { x: clamp1000(mpJoints.elbow.x * 1000), y: clamp1000(mpJoints.elbow.y * 1000) };
      const vlmTooCloseToLoad = elbowJoint ? Math.hypot(elbowJoint.x - loadPoint.x, elbowJoint.y - loadPoint.y) < 70 : true;
      const mpFurtherFromLoad = Math.hypot(mpEl.x - loadPoint.x, mpEl.y - loadPoint.y) > 70;
      if (!elbowJoint || (vlmTooCloseToLoad && mpFurtherFromLoad) || Math.hypot(elbowJoint.x - mpEl.x, elbowJoint.y - mpEl.y) > 60) {
        elbowJoint = mpEl;
      }
    }
  }

  // Guard 3: Compute deterministic moment-arm split from guarded distances
  let primaryPct = lever.moment_arm_split?.[0]?.pct ?? 68;
  let secondaryPct = lever.moment_arm_split?.[1]?.pct ?? 32;
  let forceLine: { ux: number; uy: number } | null = null;

  if ((exerciseFamily === 'hip_hinge' || exerciseFamily === 'squat') && hipJoint && kneeJoint) {
    let dHip = Math.abs(hipJoint.x - loadPoint.x);
    const dKnee = Math.abs(kneeJoint.x - loadPoint.x);
    if (isStretch && exerciseFamily === 'hip_hinge' && dHip <= dKnee) {
      if (mpJoints?.hip && mpJoints.hip.score >= 0.35) {
        const mpHipX = clamp1000(mpJoints.hip.x * 1000);
        if (Math.abs(mpHipX - loadPoint.x) > dKnee) {
          hipJoint = { x: mpHipX, y: hipJoint.y };
          dHip = Math.abs(hipJoint.x - loadPoint.x);
        }
      }
    }
    const eps = 35;
    if (exerciseFamily === 'squat') {
      primaryPct = Math.round(((dKnee + eps) / (dHip + dKnee + 2 * eps)) * 100);
      secondaryPct = 100 - primaryPct;
    } else {
      primaryPct = Math.round(((dHip + eps) / (dHip + dKnee + 2 * eps)) * 100);
      secondaryPct = 100 - primaryPct;
      if (isStretch && dHip <= dKnee) {
        primaryPct = Math.max(primaryPct, 65);
        secondaryPct = 100 - primaryPct;
      }
    }
  } else if (exerciseFamily === 'pull' && shoulderJoint && elbowJoint) {
    // Pull / Row Line of Force: handle/cable pull vector from elbow toward wrist/machine front
    const rawDx = loadPoint.x - elbowJoint.x;
    const rawDy = (loadPoint.y - elbowJoint.y) * 0.35;
    const norm = Math.hypot(rawDx, rawDy);
    const ux = norm > 10 ? rawDx / norm : (loadPoint.x <= shoulderJoint.x ? -1 : 1);
    const uy = norm > 10 ? rawDy / norm : 0;
    forceLine = { ux: Number(ux.toFixed(4)), uy: Number(uy.toFixed(4)) };

    // Perpendicular moment arm from each joint to the Line of Force
    const dSh = Math.abs((shoulderJoint.x - loadPoint.x) * uy - (shoulderJoint.y - loadPoint.y) * ux);
    const dEl = Math.abs((elbowJoint.x - loadPoint.x) * uy - (elbowJoint.y - loadPoint.y) * ux);
    const eps = 35;
    primaryPct = Math.round(((dSh + eps) / (dSh + dEl + 2 * eps)) * 100);
    secondaryPct = 100 - primaryPct;
  } else if (isUpper && shoulderJoint && elbowJoint) {
    const dSh = Math.abs(shoulderJoint.x - loadPoint.x);
    const dEl = Math.abs(elbowJoint.x - loadPoint.x);
    if (dSh + dEl > 20) {
      const eps = 35;
      primaryPct = Math.round(((dSh + eps) / (dSh + dEl + 2 * eps)) * 100);
      secondaryPct = 100 - primaryPct;
    }
  }

  return {
    anchors: {
      load_point: loadPoint,
      hip_joint: hipJoint,
      knee_joint: kneeJoint,
      shoulder_joint: shoulderJoint,
      ankle_joint: ankleJoint,
      elbow_joint: elbowJoint,
      tension_minimal: Boolean(lever.tension_minimal),
      force_line: forceLine,
    },
    primaryPct,
    secondaryPct,
  };
}

async function postWorkerJson<T>(
  url: string,
  token: string,
  payload: unknown,
  signal?: AbortSignal
): Promise<T> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  if (token) {
    headers['X-MIA-Token'] = token;
  }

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

function toAgentLandmarks(frame: PoseLandmarkFrame | undefined): Record<string, { x: number; y: number; visibility: number }> {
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

  const payload = {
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
  };

  try {
    const resp = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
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
    // 1. Local Pose Extraction (MediaPipe PoseLandmarker)
    onProgress?.('Analizando pose local', 10);
    const poseOutput = await runLocalPoseExtraction({
      videoUrl,
      trimStart,
      trimEnd,
      targetFps: 14,
      maxHeight: 384,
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
      config.exerciseName
    );

    // Default stretch/peak frame indices from median rep or signal extrema
    let defaultStretchIdx = 0;
    let defaultPeakIdx = Math.max(0, Math.floor(frames.length / 2));
    if (kin.repetitionsSummary.length > 0) {
      const medRep = kin.repetitionsSummary[Math.floor(kin.repetitionsSummary.length / 2)];
      const stretchSec = Number(medRep.valley_sec ?? medRep.start_sec ?? 0);
      const peakSec = Number(medRep.end_sec ?? stretchSec + 0.8);
      defaultStretchIdx = findClosestFrameIdx(timestamps, stretchSec);
      defaultPeakIdx = findClosestFrameIdx(timestamps, peakSec);
    } else if (kin.primarySignalSmoothed.length > 0) {
      let minV = Infinity;
      let maxV = -Infinity;
      for (let i = 0; i < kin.primarySignalSmoothed.length; i++) {
        if (kin.primarySignalSmoothed[i] < minV) {
          minV = kin.primarySignalSmoothed[i];
          defaultStretchIdx = i;
        }
        if (kin.primarySignalSmoothed[i] > maxV) {
          maxV = kin.primarySignalSmoothed[i];
          defaultPeakIdx = i;
        }
      }
    }

    // 3. Contact Sheet 4x3 + Step 1 VLM Keyframe Selection
    let stretchIdx = defaultStretchIdx;
    let peakIdx = defaultPeakIdx;
    let cameraView: 'lateral' | 'oblique' | 'frontal' | 'rear_oblique' = 'lateral';
    let sceneValid = true;
    let invalidReason: string | null = null;
    let vlmError: string | null = null;
    let vlmUsed = false;
    let vlmModelUsed: string | null = null;
    let techniqueResult: TechniqueAuditApiResponse['data'] | null = null;

    const { workerUrl, clientToken } = getWorkerConfig();

    const tileIndices = computeLocalSamplingIndices(
      frames.length,
      timestamps,
      kin.repetitionsSummary
    );
    const contactSheet = await extractContactSheet4x3(videoUrl, timestamps, tileIndices);

    if (workerUrl) {
      try {
        onProgress?.('Seleccionando fotogramas clave (IA)', 72);
        const kfResp = await postWorkerJson<KeyframeSelectionApiResponse>(
          `${workerUrl}/v1/select-keyframes`,
          clientToken,
          {
            exerciseName: config.exerciseName || config.exerciseType,
            exerciseType: config.exerciseType,
            contactSheetBase64: contactSheet.contactSheetBase64,
            tileTimestampsSec: contactSheet.tileTimestampsSec,
          },
          options?.signal
        );

        sceneValid = kfResp.data.scene_valid;
        invalidReason = kfResp.data.invalid_reason ?? null;
        cameraView = kfResp.data.camera_view || 'lateral';
        vlmModelUsed = `${kfResp.providerUsed}/${kfResp.modelUsed}`;

        const candStretch =
          contactSheet.tileFrameIndices[kfResp.data.stretch_tile_idx] ?? defaultStretchIdx;
        const candPeak =
          contactSheet.tileFrameIndices[kfResp.data.peak_tile_idx] ?? defaultPeakIdx;

        // Physical guards for keyframe polarity:
        // 1) Hip Thrust: stretch hip_y must be lower on screen (larger y) than peak
        // 2) Pull / Row: stretch must have LARGER elbow angle (arms extended) than peak (arms flexed)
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
        } else {
          stretchIdx = candStretch;
          peakIdx = candPeak;
        }
      } catch (err) {
        vlmError = err instanceof Error ? err.message : String(err);
      }
    } else {
      vlmError = 'VITE_VLM_WORKER_URL no configurado; usando análisis cinemático local.';
    }

    // Gatekeeper anti-contradiction rule: never mark insufficient if >= 2 reps detected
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
        vlm_model_used: vlmModelUsed,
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

    // 4. Extract 2 Clean HD Frames
    onProgress?.('Extrayendo fotogramas HD', 82);
    const stretchAbsSec = timestamps[stretchIdx] ?? t0;
    const peakAbsSec = timestamps[peakIdx] ?? t0 + duration * 0.5;
    const stretchTimeSec = Math.max(0, stretchAbsSec - t0);
    const peakTimeSec = Math.max(0, peakAbsSec - t0);

    const [stretchHdB64, peakHdB64] = await Promise.all([
      extractCleanHdFrame(videoUrl, stretchAbsSec),
      extractCleanHdFrame(videoUrl, peakAbsSec),
    ]);

    // 5. Step 2 VLM Technique Audit
    if (workerUrl && !vlmError) {
      try {
        onProgress?.('Evaluando técnica y palancas (IA)', 90);
        const techResp = await postWorkerJson<TechniqueAuditApiResponse>(
          `${workerUrl}/v1/analyze-technique`,
          clientToken,
          {
            exerciseName: config.exerciseName || config.exerciseType,
            exerciseType: config.exerciseType,
            cameraView,
            stretchTimeSec,
            peakTimeSec,
            stretchFrameBase64: stretchHdB64,
            peakFrameBase64: peakHdB64,
            localSummary: `${kin.totalReps} reps, tempo ${kin.avgTempoStr}, pérdida vel. ${kin.velocityLossPct}%, RIR ${kin.estimatedRir}`,
          },
          options?.signal
        );
        techniqueResult = techResp.data;
        vlmUsed = true;
        vlmModelUsed = `${techResp.providerUsed}/${techResp.modelUsed}`;
      } catch (err) {
        vlmError = err instanceof Error ? err.message : String(err);
      }
    }

    onProgress?.('Finalizando informe', 100);

    // 6. Build BiomechanicsAnalysisResponse matching UI contract
    const stretchJointOverlay = extractJointOverlayFromFrame(frames[stretchIdx]);
    const peakJointOverlay = extractJointOverlayFromFrame(frames[peakIdx]);
    const stretchOverlay1000 = extractJointOverlay1000FromFrame(frames[stretchIdx]);
    const peakOverlay1000 = extractJointOverlay1000FromFrame(frames[peakIdx]);

    const stretchAnglesArcs = buildFrameAnglesAndArcs(
      frames[stretchIdx],
      stretchOverlay1000,
      techniqueResult?.stretch_alignment,
      isUpperBody
    );
    const peakAnglesArcs = buildFrameAnglesAndArcs(
      frames[peakIdx],
      peakOverlay1000,
      techniqueResult?.peak_alignment,
      isUpperBody
    );

    const stretchLeverResult = techniqueResult?.stretch_lever
      ? applyLeverGeometricGuards(
          techniqueResult.stretch_lever,
          frames[stretchIdx],
          exerciseFamily,
          true
        )
      : null;

    const peakLeverResult = techniqueResult?.peak_lever
      ? applyLeverGeometricGuards(
          techniqueResult.peak_lever,
          frames[peakIdx],
          exerciseFamily,
          false
        )
      : null;

    const momentArmApplicable =
      techniqueResult?.moment_arm_applicable ?? exerciseFamily !== 'hip_thrust';

    const primaryMuscle = techniqueResult?.primary_muscle || config.targetMuscle;
    const synergists: SynergistMuscle[] = (techniqueResult?.synergists || []).map((s, idx) => ({
      muscle_id: s.muscle_name.toLowerCase().replace(/[^a-z0-9]+/g, '_') || `synergist_${idx}`,
      muscle_name: s.muscle_name,
      effective_set_credit: s.effective_set_credit ?? 0.35,
      reason: s.reason || undefined,
    }));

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
        snapshot_b64: stretchHdB64,
        joints: stretchJointOverlay,
        joint_overlay: stretchOverlay1000,
        angle_arcs: stretchAnglesArcs.arcs,
        status: techniqueResult?.stretch_alignment.status || 'optimal',
        angles: stretchAnglesArcs.angles,
        clinical_note:
          techniqueResult?.stretch_alignment.clinical_note ||
          'Posición de máximo estiramiento registrada.',
      },
      {
        id: 'contraction',
        title: peakLabel,
        phase_label: peakLabel,
        frame_idx: peakIdx,
        timestamp_sec: Number(peakTimeSec.toFixed(2)),
        snapshot_b64: peakHdB64,
        joints: peakJointOverlay,
        joint_overlay: peakOverlay1000,
        angle_arcs: peakAnglesArcs.arcs,
        status: techniqueResult?.peak_alignment.status || 'optimal',
        angles: peakAnglesArcs.angles,
        clinical_note:
          techniqueResult?.peak_alignment.clinical_note ||
          'Posición de contracción / bloqueo registrada.',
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
      cameraView === 'frontal' ? 'frontal' : cameraView === 'oblique' || cameraView === 'rear_oblique' ? 'diagonal' : 'lateral';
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

    return {
      fps: effectiveFps,
      duration,
      total_duration_sec: duration,
      total_reps: kin.totalReps,
      locked_side: poseOutput.lockedSide,
      camera_plane: cameraView,
      moment_arms_2d_valid: cameraView !== 'frontal',
      detected_exercise_type: config.exerciseType,
      target_muscle: primaryMuscle,
      load_type: config.loadType,
      body_region: isUpperBody ? 'upper' : 'lower',
      is_upper_body: isUpperBody,
      analysis_quality: 'ok',
      person_present_ratio: Number((kin.personPresentPct / 100).toFixed(2)),
      moment_arm_applicable: momentArmApplicable,
      repetitions_summary: kin.repetitionsSummary,
      snapshot_stretch_b64: stretchHdB64,
      snapshot_peak_b64: peakHdB64,
      joints_stretch: stretchJointOverlay,
      joints_peak: peakJointOverlay,
      alignment_frames: alignmentFrames,
      radiography: {
        stretch_frame_idx: stretchIdx,
        peak_frame_idx: peakIdx,
        stretch_timestamp_sec: Number(stretchTimeSec.toFixed(2)),
        peak_timestamp_sec: Number(peakTimeSec.toFixed(2)),
        stretch_snapshot_b64: stretchHdB64,
        peak_snapshot_b64: peakHdB64,
        stretch_lever_pct: stretchLeverResult
          ? {
              primary_pct: stretchLeverResult.primaryPct,
              secondary_pct: stretchLeverResult.secondaryPct,
              tension_minimal: stretchLeverResult.anchors.tension_minimal,
            }
          : undefined,
        peak_lever_pct: peakLeverResult
          ? {
              primary_pct: peakLeverResult.primaryPct,
              secondary_pct: peakLeverResult.secondaryPct,
              tension_minimal: peakLeverResult.anchors.tension_minimal,
            }
          : undefined,
        stretch_lever_anchors: stretchLeverResult?.anchors ?? null,
        peak_lever_anchors: peakLeverResult?.anchors ?? null,
        vector_rendered: Boolean(stretchLeverResult || peakLeverResult),
      },
      timeline_cues: kin.keyMoments,
      alignment_and_discomfort: {
        joint_stress_level:
          techniqueResult?.stretch_alignment.status === 'risk' ||
          techniqueResult?.peak_alignment.status === 'risk'
            ? 'high'
            : techniqueResult?.stretch_alignment.status === 'caution' ||
              techniqueResult?.peak_alignment.status === 'caution'
            ? 'moderate'
            : 'low',
        discomfort_risk_summary:
          techniqueResult?.stretch_alignment.clinical_note ||
          'Alineación articular dentro de parámetros seguros.',
        checks: (techniqueResult?.technique_cues || []).map((c) => ({
          joint: c.affected_joint || 'hip',
          status: c.type === 'critical' ? 'critical' : c.type === 'warning' ? 'warning' : 'pass',
          observation: c.message,
          fix: c.technical_fix,
        })),
      },
      stimulus_and_specificity: {
        target_muscle: primaryMuscle,
        limiting_factor: {
          muscle_id: primaryMuscle.toLowerCase().replace(/[^a-z0-9]+/g, '_'),
          muscle_name: primaryMuscle,
          effective_set_credit: 1,
          reason:
            techniqueResult?.limiting_factor_reason ||
            'Análisis local de velocidad y rango de movimiento completado.',
        },
        synergists,
        actionable_adjustments: techniqueResult?.actionable_adjustments || [],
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
      vlm_model_used: vlmModelUsed,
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
