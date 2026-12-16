/**
 * Client-side 2D Pose Engine using @mediapipe/tasks-vision (PoseLandmarker).
 * Samples [trimStart, trimEnd] at 12-15 fps on a <=384px offscreen canvas,
 * tries GPU delegate with automatic CPU fallback, locks dominant side, and
 * applies a >22% single-frame anti-jump Subject Lock filter.
 */

import type { JointPoint2D, PoseLandmarkFrame } from './localRepCounter';

export interface LocalPoseRunOptions {
  videoUrl: string;
  trimStart: number;
  trimEnd: number;
  targetFps?: number;
  maxHeight?: number;
  onProgress?: (stage: string, pct: number) => void;
  signal?: AbortSignal;
}

export interface LocalPoseRunOutput {
  frames: PoseLandmarkFrame[];
  lockedSide: 'left' | 'right';
  delegateUsed: 'GPU' | 'CPU';
  poseLatencyMs: number;
}

const DEFAULT_WASM_ROOT = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@latest/wasm';
const DEFAULT_POSE_MODEL =
  'https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task';

let cachedLandmarker: { instance: any; delegate: 'GPU' | 'CPU' } | null = null;
let lastMonotonicVideoTsMs = 0;

async function getPoseLandmarker(): Promise<{ instance: any; delegate: 'GPU' | 'CPU' }> {
  if (cachedLandmarker) return cachedLandmarker;

  const { FilesetResolver, PoseLandmarker } = await import('@mediapipe/tasks-vision');
  const vision = await FilesetResolver.forVisionTasks(DEFAULT_WASM_ROOT);

  for (const delegate of ['GPU', 'CPU'] as const) {
    try {
      const instance = await PoseLandmarker.createFromOptions(vision, {
        baseOptions: {
          modelAssetPath: DEFAULT_POSE_MODEL,
          delegate,
        },
        runningMode: 'VIDEO',
        numPoses: 1,
        minPoseDetectionConfidence: 0.45,
        minPosePresenceConfidence: 0.45,
        minTrackingConfidence: 0.45,
      });
      cachedLandmarker = { instance, delegate };
      return cachedLandmarker;
    } catch (err) {
      if (delegate === 'CPU') throw err;
      console.warn('[LocalPoseEngine] GPU delegate unavailable, falling back to CPU:', err);
    }
  }
  throw new Error('No se pudo inicializar MediaPipe PoseLandmarker.');
}

function toJoint(lm: any): JointPoint2D {
  if (!lm) return { x: 0.5, y: 0.5, score: 0 };
  return {
    x: Math.max(0, Math.min(1, Number(lm.x ?? 0.5))),
    y: Math.max(0, Math.min(1, Number(lm.y ?? 0.5))),
    score: Math.max(0, Math.min(1, Number(lm.visibility ?? lm.presence ?? 0.85))),
  };
}

function seekVideoElement(video: HTMLVideoElement, targetSec: number): Promise<void> {
  return new Promise((resolve) => {
    const clamped = Math.max(0, Math.min(video.duration || targetSec, targetSec));
    if (Math.abs((video.currentTime || 0) - clamped) < 0.015 && video.readyState >= 2) {
      resolve();
      return;
    }
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      video.removeEventListener('seeked', done);
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(done, 450);
    video.addEventListener('seeked', done, { once: true });
    try {
      video.currentTime = clamped;
    } catch {
      done();
    }
  });
}

function loadVideoMetadata(video: HTMLVideoElement, src: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const onLoaded = () => {
      cleanup();
      resolve();
    };
    const onError = () => {
      cleanup();
      reject(new Error('No se pudo abrir el vídeo para análisis local.'));
    };
    const cleanup = () => {
      video.removeEventListener('loadedmetadata', onLoaded);
      video.removeEventListener('error', onError);
    };
    video.addEventListener('loadedmetadata', onLoaded, { once: true });
    video.addEventListener('error', onError, { once: true });
    video.src = src;
    video.load();
  });
}

export async function runLocalPoseExtraction(options: LocalPoseRunOptions): Promise<LocalPoseRunOutput> {
  const {
    videoUrl,
    trimStart,
    trimEnd,
    targetFps = 13,
    maxHeight = 384,
    onProgress,
    signal,
  } = options;

  const tStart = performance.now();
  onProgress?.('Cargando motor de pose local...', 5);
  const { instance: landmarker, delegate: delegateUsed } = await getPoseLandmarker();

  const video = document.createElement('video');
  video.muted = true;
  video.playsInline = true;
  video.preload = 'auto';

  await loadVideoMetadata(video, videoUrl);
  const vidDur = video.duration || trimEnd;
  const effStart = Math.max(0, Math.min(vidDur, trimStart));
  const effEnd = Math.max(effStart + 0.2, Math.min(vidDur, trimEnd, effStart + 60));
  const span = effEnd - effStart;
  const totalSamples = Math.max(8, Math.min(900, Math.round(span * targetFps)));

  const vw = video.videoWidth || 480;
  const vh = video.videoHeight || 640;
  const scale = Math.min(1, maxHeight / Math.max(1, vh));
  const cw = Math.max(64, Math.round(vw * scale));
  const ch = Math.max(64, Math.round(vh * scale));

  const canvas = document.createElement('canvas');
  canvas.width = cw;
  canvas.height = ch;
  const ctx = canvas.getContext('2d', { willReadFrequently: false });
  if (!ctx) throw new Error('No se pudo inicializar el canvas de inferencia.');

  const rawSamples: Array<{
    timeSec: number;
    leftScore: number;
    rightScore: number;
    left: PoseLandmarkFrame['joints'];
    right: PoseLandmarkFrame['joints'];
    allJoints: Record<string, JointPoint2D>;
    bbox?: { minX: number; minY: number; maxX: number; maxY: number };
    torsoCx: number;
    personPresent: boolean;
  }> = [];

  let prevTorsoCx: number | null = null;

  for (let i = 0; i < totalSamples; i++) {
    if (signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }
    const frac = totalSamples > 1 ? i / (totalSamples - 1) : 0;
    const tSec = effStart + frac * span;
    await seekVideoElement(video, tSec);
    ctx.drawImage(video, 0, 0, cw, ch);

    const tsMs = lastMonotonicVideoTsMs + Math.max(33, Math.round(1000 / Math.max(1, targetFps)));
    lastMonotonicVideoTsMs = tsMs;
    const res = landmarker.detectForVideo(canvas, tsMs);
    const lms = res?.landmarks?.[0];

    if (!lms || lms.length < 29) {
      rawSamples.push({
        timeSec: tSec,
        leftScore: 0,
        rightScore: 0,
        left: {
          shoulder: { x: 0.5, y: 0.35, score: 0 },
          elbow: { x: 0.5, y: 0.45, score: 0 },
          wrist: { x: 0.5, y: 0.55, score: 0 },
          hip: { x: 0.5, y: 0.55, score: 0 },
          knee: { x: 0.5, y: 0.75, score: 0 },
          ankle: { x: 0.5, y: 0.92, score: 0 },
        },
        right: {
          shoulder: { x: 0.5, y: 0.35, score: 0 },
          elbow: { x: 0.5, y: 0.45, score: 0 },
          wrist: { x: 0.5, y: 0.55, score: 0 },
          hip: { x: 0.5, y: 0.55, score: 0 },
          knee: { x: 0.5, y: 0.75, score: 0 },
          ankle: { x: 0.5, y: 0.92, score: 0 },
        },
        allJoints: {},
        torsoCx: prevTorsoCx ?? 0.5,
        personPresent: false,
      });
    } else {
      const lSh = toJoint(lms[11]);
      const rSh = toJoint(lms[12]);
      const lEl = toJoint(lms[13]);
      const rEl = toJoint(lms[14]);
      const lWr = toJoint(lms[15]);
      const rWr = toJoint(lms[16]);
      const lHp = toJoint(lms[23]);
      const rHp = toJoint(lms[24]);
      const lKn = toJoint(lms[25]);
      const rKn = toJoint(lms[26]);
      const lAk = toJoint(lms[27]);
      const rAk = toJoint(lms[28]);
      const lEar = toJoint(lms[7]);
      const rEar = toJoint(lms[8]);

      const leftScore = lSh.score + lEl.score + lWr.score + lHp.score + lKn.score;
      const rightScore = rSh.score + rEl.score + rWr.score + rHp.score + rKn.score;
      const torsoCx = (lSh.x + rSh.x + lHp.x + rHp.x) * 0.25;

      // Subject Lock anti-jump (>22% width jump in 1 frame)
      const isJump = prevTorsoCx !== null && Math.abs(torsoCx - prevTorsoCx) > 0.22;
      const maxJointVis = Math.max(lSh.score, rSh.score, lHp.score, rHp.score);
      const valid = !isJump && maxJointVis >= 0.40;
      if (valid) {
        prevTorsoCx = torsoCx;
      }

      rawSamples.push({
        timeSec: tSec,
        leftScore,
        rightScore,
        left: { shoulder: lSh, elbow: lEl, wrist: lWr, hip: lHp, knee: lKn, ankle: lAk, ear: lEar },
        right: { shoulder: rSh, elbow: rEl, wrist: rWr, hip: rHp, knee: rKn, ankle: rAk, ear: rEar },
        allJoints: {
          left_shoulder: lSh,
          right_shoulder: rSh,
          left_elbow: lEl,
          right_elbow: rEl,
          left_wrist: lWr,
          right_wrist: rWr,
          left_hip: lHp,
          right_hip: rHp,
          left_knee: lKn,
          right_knee: rKn,
          left_ankle: lAk,
          right_ankle: rAk,
        },
        bbox: (() => {
          const pts = [lSh, rSh, lEl, rEl, lWr, rWr, lHp, rHp, lKn, rKn, lAk, rAk, lEar, rEar].filter(
            (p) => p.score >= 0.30
          );
          if (pts.length === 0) return undefined;
          return {
            minX: Math.max(0, Math.min(...pts.map((p) => p.x))),
            minY: Math.max(0, Math.min(...pts.map((p) => p.y))),
            maxX: Math.min(1, Math.max(...pts.map((p) => p.x))),
            maxY: Math.min(1, Math.max(...pts.map((p) => p.y))),
          };
        })(),
        torsoCx,
        personPresent: valid,
      });
    }

    if (i % 4 === 0 || i === totalSamples - 1) {
      const pct = Math.max(10, Math.min(70, Math.round(10 + frac * 60)));
      onProgress?.(`Analizando pose local: ${pct}%`, pct);
    }
  }

  video.src = '';

  const totalL = rawSamples.reduce((s, f) => s + f.leftScore, 0);
  const totalR = rawSamples.reduce((s, f) => s + f.rightScore, 0);
  const lockedSide: 'left' | 'right' = totalL >= totalR ? 'left' : 'right';

  const frames: PoseLandmarkFrame[] = rawSamples.map((s) => ({
    timeSec: s.timeSec,
    personPresent: s.personPresent,
    lockedSide,
    joints: lockedSide === 'left' ? s.left : s.right,
    allJoints: s.allJoints,
    bbox: s.bbox,
  }));

  return {
    frames,
    lockedSide,
    delegateUsed,
    poseLatencyMs: Math.round(performance.now() - tStart),
  };
}
