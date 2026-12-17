/**
 * Client-side 2D Pose Engine using @mediapipe/tasks-vision (PoseLandmarker).
 * - Fast zero-seek sequential MP4Box + WebCodecs VideoDecoder at 8 fps (fallback 6 fps seek).
 * - Renders into a 256x256 square letterboxed canvas and unpads landmarks back to [0..1],
 *   eliminating MediaPipe's `NORM_RECT without IMAGE_DIMENSIONS` warning and cutting inference time.
 * - Uses GPU delegate with automatic CPU fallback, locked dominant side, and >22% anti-jump Subject Lock.
 */

import * as MP4Box from 'mp4box';
import type { JointPoint2D, PoseLandmarkFrame } from './localRepCounter';

export interface LocalPoseRunOptions {
  videoUrl: string;
  videoBlob?: Blob;
  trimStart: number;
  trimEnd: number;
  targetFps?: number;
  onProgress?: (stage: string, pct: number) => void;
  signal?: AbortSignal;
}

export interface CapturedVideoFrame {
  frameIdx: number;
  timestampSec: number;
  jpegBase64: string;
  width: number;
  height: number;
}

export interface LocalPoseRunOutput {
  frames: PoseLandmarkFrame[];
  hasPrimaryPerson: boolean[];
  capturedFrames: CapturedVideoFrame[];
  lockedSide: 'left' | 'right';
  delegateUsed: 'GPU' | 'CPU';
  poseLatencyMs: number;
  decoderMode: 'webcodecs_8fps' | 'seek_6fps';
}

export interface SquareLetterbox {
  squareSize: number;
  drawW: number;
  drawH: number;
  padX: number;
  padY: number;
}

export function computeSquareLetterbox(
  videoW: number,
  videoH: number,
  squareSize: number = 256
): SquareLetterbox {
  const safeW = Math.max(1, videoW);
  const safeH = Math.max(1, videoH);
  const scale = Math.min(squareSize / safeW, squareSize / safeH);
  const drawW = Math.max(1, safeW * scale);
  const drawH = Math.max(1, safeH * scale);
  const padX = (squareSize - drawW) / 2;
  const padY = (squareSize - drawH) / 2;
  return { squareSize, drawW, drawH, padX, padY };
}

export function unpadSquareLandmark(
  nx: number,
  ny: number,
  lb: SquareLetterbox
): { x: number; y: number } {
  const ux = (nx * lb.squareSize - lb.padX) / Math.max(1e-6, lb.drawW);
  const uy = (ny * lb.squareSize - lb.padY) / Math.max(1e-6, lb.drawH);
  return {
    x: Math.max(0, Math.min(1, ux)),
    y: Math.max(0, Math.min(1, uy)),
  };
}

const DEFAULT_WASM_ROOT = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@latest/wasm';
const DEFAULT_POSE_MODEL =
  'https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task';
const DEFAULT_DETECTOR_MODEL =
  'https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float16/1/efficientdet_lite0.tflite';
const SQUARE_SIZE = 256;

let cachedLandmarker: { instance: any; delegate: 'GPU' | 'CPU' } | null = null;
let cachedObjectDetector: { instance: any; delegate: 'GPU' | 'CPU' } | null = null;
let visionTasksPromise: Promise<any> | null = null;
let landmarkerPromise: Promise<{ instance: any; delegate: 'GPU' | 'CPU' }> | null = null;
let objectDetectorPromise: Promise<{ instance: any; delegate: 'GPU' | 'CPU' } | null> | null = null;
let lastMonotonicVideoTsMs = 0;
let lastMonotonicDetTsMs = 0;

export function resetLocalDetectorSingletonsForTests(): void {
  cachedLandmarker = null;
  cachedObjectDetector = null;
  visionTasksPromise = null;
  landmarkerPromise = null;
  objectDetectorPromise = null;
}

async function getVisionTasks(): Promise<any> {
  if (!visionTasksPromise) {
    visionTasksPromise = (async () => {
      const { FilesetResolver } = await import('@mediapipe/tasks-vision');
      return FilesetResolver.forVisionTasks(DEFAULT_WASM_ROOT);
    })().catch((err) => {
      visionTasksPromise = null;
      throw err;
    });
  }
  return visionTasksPromise;
}

export async function getObjectDetector(): Promise<{ instance: any; delegate: 'GPU' | 'CPU' } | null> {
  if (cachedObjectDetector) return cachedObjectDetector;
  if (!objectDetectorPromise) {
    objectDetectorPromise = (async () => {
      try {
        const [{ ObjectDetector }, vision] = await Promise.all([
          import('@mediapipe/tasks-vision'),
          getVisionTasks(),
        ]);
        for (const delegate of ['GPU', 'CPU'] as const) {
          try {
            const instance = await ObjectDetector.createFromOptions(vision, {
              baseOptions: {
                modelAssetPath: DEFAULT_DETECTOR_MODEL,
                delegate,
              },
              runningMode: 'VIDEO',
              scoreThreshold: 0.55,
              categoryAllowlist: ['person'],
              maxResults: 5,
            });
            cachedObjectDetector = { instance, delegate };
            return cachedObjectDetector;
          } catch {
            // Try next delegate (GPU -> CPU)
          }
        }
      } catch {
        // Graceful fallback if ObjectDetector unavailable
      }
      objectDetectorPromise = null;
      return null;
    })();
  }
  return objectDetectorPromise;
}

export function evaluatePersonDetectionHeight(
  detections: Array<{ boundingBox?: { height?: number } }> | undefined,
  frameDrawHeight: number,
  minHeightRatio: number = 0.22
): boolean {
  if (!detections || detections.length === 0) return false;
  const threshold = minHeightRatio * Math.max(1, frameDrawHeight);
  return detections.some((d) => Number(d?.boundingBox?.height ?? 0) >= threshold);
}

export interface PersonBBox {
  xMin: number;
  yMin: number;
  xMax: number;
  yMax: number;
}

export async function detectPersonBBoxInImageBase64(
  jpegBase64: string,
  minHeightRatio: number = 0.22
): Promise<{ detected: boolean; bbox: PersonBBox | null }> {
  const detObj = await getObjectDetector();
  if (!detObj?.instance || !jpegBase64) return { detected: true, bbox: null };
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = () => reject(new Error('Image load error'));
      im.src = jpegBase64.startsWith('data:') ? jpegBase64 : `data:image/jpeg;base64,${jpegBase64}`;
    });
    const lb = computeSquareLetterbox(img.naturalWidth || 480, img.naturalHeight || 640, SQUARE_SIZE);
    const canvas = document.createElement('canvas');
    canvas.width = SQUARE_SIZE;
    canvas.height = SQUARE_SIZE;
    const ctx = canvas.getContext('2d', { alpha: false });
    if (!ctx) return { detected: true, bbox: null };
    ctx.fillStyle = '#000000';
    ctx.fillRect(0, 0, SQUARE_SIZE, SQUARE_SIZE);
    ctx.drawImage(img, lb.padX, lb.padY, lb.drawW, lb.drawH);

    const detTsMs = lastMonotonicDetTsMs + 500;
    lastMonotonicDetTsMs = detTsMs;
    const detRes = detObj.instance.detectForVideo(canvas, detTsMs);
    const detections = detRes?.detections as Array<{ boundingBox?: { originX?: number; originY?: number; width?: number; height?: number } }> | undefined;
    const detected = evaluatePersonDetectionHeight(detections, lb.drawH, minHeightRatio);
    if (!detected || !detections || detections.length === 0) {
      return { detected, bbox: null };
    }
    const threshold = minHeightRatio * Math.max(1, lb.drawH);
    const best = detections
      .filter((d) => Number(d?.boundingBox?.height ?? 0) >= threshold)
      .sort((a, b) => Number(b?.boundingBox?.height ?? 0) - Number(a?.boundingBox?.height ?? 0))[0];
    const bb = best?.boundingBox;
    if (!bb) return { detected, bbox: null };
    const tl = unpadSquareLandmark(Number(bb.originX ?? 0) / SQUARE_SIZE, Number(bb.originY ?? 0) / SQUARE_SIZE, lb);
    const br = unpadSquareLandmark(
      (Number(bb.originX ?? 0) + Number(bb.width ?? 0)) / SQUARE_SIZE,
      (Number(bb.originY ?? 0) + Number(bb.height ?? 0)) / SQUARE_SIZE,
      lb
    );
    return {
      detected: true,
      bbox: {
        xMin: Math.max(0, Math.min(1, tl.x)),
        yMin: Math.max(0, Math.min(1, tl.y)),
        xMax: Math.max(0, Math.min(1, br.x)),
        yMax: Math.max(0, Math.min(1, br.y)),
      },
    };
  } catch {
    return { detected: true, bbox: null };
  }
}

export async function detectPersonInImageBase64(
  jpegBase64: string,
  minHeightRatio: number = 0.22
): Promise<boolean> {
  const res = await detectPersonBBoxInImageBase64(jpegBase64, minHeightRatio);
  return res.detected;
}

export function interpolatePrimaryPersonMask(
  totalFrames: number,
  sampled: Array<{ idx: number; hasPerson: boolean }>
): boolean[] {
  if (totalFrames <= 0) return [];
  if (sampled.length === 0) return new Array(totalFrames).fill(true);
  const out = new Array<boolean>(totalFrames).fill(false);
  for (let i = 0; i < totalFrames; i++) {
    let best = sampled[0];
    let bestDist = Math.abs(i - best.idx);
    for (let j = 1; j < sampled.length; j++) {
      const dist = Math.abs(i - sampled[j].idx);
      if (dist < bestDist) {
        bestDist = dist;
        best = sampled[j];
      }
    }
    out[i] = best.hasPerson;
  }
  return out;
}

export async function getPoseLandmarker(): Promise<{ instance: any; delegate: 'GPU' | 'CPU' }> {
  if (cachedLandmarker) return cachedLandmarker;
  if (!landmarkerPromise) {
    landmarkerPromise = (async () => {
      const [{ PoseLandmarker }, vision] = await Promise.all([
        import('@mediapipe/tasks-vision'),
        getVisionTasks(),
      ]);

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
        } catch {
          // Try next delegate (GPU -> CPU)
        }
      }
      throw new Error('No se pudo inicializar MediaPipe PoseLandmarker en GPU ni CPU.');
    })().catch((err) => {
      landmarkerPromise = null;
      throw err;
    });
  }
  return landmarkerPromise;
}

function toUnpaddedJoint(lm: any | undefined, lb: SquareLetterbox): JointPoint2D {
  if (!lm) return { x: 0.5, y: 0.5, score: 0 };
  const rawX = Number(lm.x ?? 0.5);
  const rawY = Number(lm.y ?? 0.5);
  const { x, y } = unpadSquareLandmark(rawX, rawY, lb);
  return {
    x,
    y,
    score: Number(lm.visibility ?? lm.presence ?? 0),
  };
}

function extractRotationFromMp4Matrix(matrix?: number[]): number {
  if (!matrix || matrix.length < 6) return 0;
  const a = matrix[0] / 65536;
  const b = matrix[1] / 65536;
  const angle = Math.round((Math.atan2(b, a) * 180) / Math.PI);
  return ((angle % 360) + 360) % 360;
}

interface RawPoseSample {
  timeSec: number;
  leftScore: number;
  rightScore: number;
  left: PoseLandmarkFrame['joints'];
  right: PoseLandmarkFrame['joints'];
  allJoints: Record<string, JointPoint2D>;
  bbox?: { minX: number; minY: number; maxX: number; maxY: number };
  torsoCx: number;
  personPresent: boolean;
}

function buildSampleFromLandmarks(
  lms: any[] | undefined,
  tSec: number,
  lb: SquareLetterbox,
  prevTorsoCx: number | null
): { sample: RawPoseSample; nextTorsoCx: number | null } {
  if (!lms || lms.length < 29) {
    return {
      nextTorsoCx: prevTorsoCx,
      sample: {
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
      },
    };
  }

  const lSh = toUnpaddedJoint(lms[11], lb);
  const rSh = toUnpaddedJoint(lms[12], lb);
  const lEl = toUnpaddedJoint(lms[13], lb);
  const rEl = toUnpaddedJoint(lms[14], lb);
  const lWr = toUnpaddedJoint(lms[15], lb);
  const rWr = toUnpaddedJoint(lms[16], lb);
  const lHp = toUnpaddedJoint(lms[23], lb);
  const rHp = toUnpaddedJoint(lms[24], lb);
  const lKn = toUnpaddedJoint(lms[25], lb);
  const rKn = toUnpaddedJoint(lms[26], lb);
  const lAk = toUnpaddedJoint(lms[27], lb);
  const rAk = toUnpaddedJoint(lms[28], lb);
  const lEar = toUnpaddedJoint(lms[7], lb);
  const rEar = toUnpaddedJoint(lms[8], lb);

  const leftScore = lSh.score + lEl.score + lWr.score + lHp.score + lKn.score;
  const rightScore = rSh.score + rEl.score + rWr.score + rHp.score + rKn.score;
  const torsoCx = (lSh.x + rSh.x + lHp.x + rHp.x) * 0.25;

  const isJump = prevTorsoCx !== null && Math.abs(torsoCx - prevTorsoCx) > 0.22;
  const maxJointVis = Math.max(lSh.score, rSh.score, lHp.score, rHp.score);
  const valid = !isJump && maxJointVis >= 0.40;
  const nextTorsoCx = valid ? torsoCx : prevTorsoCx;

  const pts = [lSh, rSh, lEl, rEl, lWr, rWr, lHp, rHp, lKn, rKn, lAk, rAk, lEar, rEar].filter(
    (p) => p.score >= 0.30
  );
  const bbox =
    pts.length > 0
      ? {
          minX: Math.max(0, Math.min(...pts.map((p) => p.x))),
          minY: Math.max(0, Math.min(...pts.map((p) => p.y))),
          maxX: Math.min(1, Math.max(...pts.map((p) => p.x))),
          maxY: Math.min(1, Math.max(...pts.map((p) => p.y))),
        }
      : undefined;

  return {
    nextTorsoCx,
    sample: {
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
      bbox,
      torsoCx,
      personPresent: valid,
    },
  };
}

async function runSequentialWebCodecsPass(params: {
  arrayBuffer: ArrayBuffer;
  landmarker: any;
  objectDetector: any | null;
  trimStart: number;
  trimEnd: number;
  targetFps: number;
  onProgress?: (stage: string, pct: number) => void;
  signal?: AbortSignal;
}): Promise<{ samples: RawPoseSample[]; hasPrimaryPerson: boolean[]; capturedFrames: CapturedVideoFrame[] } | null> {
  if (typeof VideoDecoder !== 'function' || typeof EncodedVideoChunk !== 'function') {
    return null;
  }

  const { arrayBuffer, landmarker, objectDetector, trimStart, trimEnd, targetFps, onProgress, signal } = params;
  const mp4boxfile = (MP4Box as any).createFile();
  let aborted = false;
  let decoder: VideoDecoder | null = null;

  try {
    const info: any = await new Promise((resolve) => {
      const tm = setTimeout(() => resolve(null), 4000);
      mp4boxfile.onReady = (i: any) => {
        clearTimeout(tm);
        resolve(i);
      };
      mp4boxfile.onError = () => {
        clearTimeout(tm);
        resolve(null);
      };
      const buf = arrayBuffer.slice(0) as any;
      buf.fileStart = 0;
      mp4boxfile.appendBuffer(buf);
    });

    const videoTrack = info?.videoTracks?.[0];
    if (!videoTrack || signal?.aborted) return null;

    let description: Uint8Array | undefined;
    try {
      const trak = mp4boxfile.getTrackById(videoTrack.id);
      for (const entry of trak?.mdia?.minf?.stbl?.stsd?.entries || []) {
        const box = entry.avcC || entry.hvcC || entry.vpcC;
        if (box && (MP4Box as any).DataStream) {
          const ds = new (MP4Box as any).DataStream(undefined, 0, (MP4Box as any).DataStream.BIG_ENDIAN);
          box.write(ds);
          description = new Uint8Array(ds.buffer, 8);
          break;
        }
      }
    } catch {
      // optional description
    }

    const decConfig: VideoDecoderConfig = {
      codec: videoTrack.codec,
      codedWidth: videoTrack.video?.width,
      codedHeight: videoTrack.video?.height,
      description,
    };
    const support = await VideoDecoder.isConfigSupported(decConfig);
    if (!support.supported || signal?.aborted) return null;

    const nativeW = videoTrack.video?.width || 640;
    const nativeH = videoTrack.video?.height || 480;
    const rotationDeg = extractRotationFromMp4Matrix(videoTrack.matrix);
    const outW = rotationDeg === 90 || rotationDeg === 270 ? nativeH : nativeW;
    const outH = rotationDeg === 90 || rotationDeg === 270 ? nativeW : nativeH;
    const lb = computeSquareLetterbox(outW, outH, SQUARE_SIZE);

    const sqCanvas = document.createElement('canvas');
    sqCanvas.width = SQUARE_SIZE;
    sqCanvas.height = SQUARE_SIZE;
    const ctx = sqCanvas.getContext('2d', { alpha: false });
    if (!ctx) return null;

    const hdScale = Math.min(1, 720 / Math.max(outW, outH));
    const hdCanvas = document.createElement('canvas');
    hdCanvas.width = Math.max(64, Math.round(outW * hdScale));
    hdCanvas.height = Math.max(64, Math.round(outH * hdScale));
    const hdCtx = hdCanvas.getContext('2d', { alpha: false });

    const effStart = Math.max(0, trimStart);
    const trackDur = videoTrack.duration && videoTrack.timescale ? videoTrack.duration / videoTrack.timescale : trimEnd;
    const effEnd = Math.max(effStart + 0.2, Math.min(trackDur, trimEnd, effStart + 60));
    const startUs = Math.round(effStart * 1_000_000);
    const endUs = Math.round(effEnd * 1_000_000);
    const stepUs = Math.round(1_000_000 / targetFps);
    let nextTargetUs = startUs;
    let prevTorsoCx: number | null = null;
    const samples: RawPoseSample[] = [];
    const sampledDetections: Array<{ idx: number; hasPerson: boolean }> = [];
    const capturedFrames: CapturedVideoFrame[] = [];

    decoder = new VideoDecoder({
      output: (frame) => {
        try {
          if (aborted || signal?.aborted) return;
          const tsUs = frame.timestamp;
          if (tsUs >= nextTargetUs && tsUs <= endUs) {
            ctx.fillStyle = '#000000';
            ctx.fillRect(0, 0, SQUARE_SIZE, SQUARE_SIZE);
            ctx.save();
            ctx.translate(SQUARE_SIZE / 2, SQUARE_SIZE / 2);
            ctx.rotate((rotationDeg * Math.PI) / 180);
            const dw = rotationDeg === 90 || rotationDeg === 270 ? lb.drawH : lb.drawW;
            const dh = rotationDeg === 90 || rotationDeg === 270 ? lb.drawW : lb.drawH;
            ctx.drawImage(frame, -dw / 2, -dh / 2, dw, dh);
            ctx.restore();

            const tsMs = lastMonotonicVideoTsMs + Math.max(33, Math.round(1000 / targetFps));
            lastMonotonicVideoTsMs = tsMs;
            const res = landmarker.detectForVideo(sqCanvas, tsMs);
            const tSec = tsUs / 1_000_000;
            const built = buildSampleFromLandmarks(res?.landmarks?.[0], tSec, lb, prevTorsoCx);
            prevTorsoCx = built.nextTorsoCx;
            const curIdx = samples.length;
            samples.push(built.sample);

            // Capture exact decoded frame at ~4 fps (every 2nd frame) into lightweight HD JPEG buffer
            if (hdCtx && curIdx % 2 === 0) {
              hdCtx.fillStyle = '#000000';
              hdCtx.fillRect(0, 0, hdCanvas.width, hdCanvas.height);
              hdCtx.save();
              hdCtx.translate(hdCanvas.width / 2, hdCanvas.height / 2);
              hdCtx.rotate((rotationDeg * Math.PI) / 180);
              const hdw = rotationDeg === 90 || rotationDeg === 270 ? hdCanvas.height : hdCanvas.width;
              const hdh = rotationDeg === 90 || rotationDeg === 270 ? hdCanvas.width : hdCanvas.height;
              hdCtx.drawImage(frame, -hdw / 2, -hdh / 2, hdw, hdh);
              hdCtx.restore();
              const jpegBase64 = hdCanvas.toDataURL('image/jpeg', 0.82).split(',')[1] || '';
              if (jpegBase64.length > 100) {
                capturedFrames.push({
                  frameIdx: curIdx,
                  timestampSec: tSec,
                  jpegBase64,
                  width: hdCanvas.width,
                  height: hdCanvas.height,
                });
              }
            }

            // Run ObjectDetector at 1 fps (every 8th frame at 8 fps) to keep local_pose_s <= 5s
            if (objectDetector && curIdx % 8 === 0) {
              const detTsMs = lastMonotonicDetTsMs + 1000;
              lastMonotonicDetTsMs = detTsMs;
              try {
                const detRes = objectDetector.detectForVideo(sqCanvas, detTsMs);
                const hasPerson = evaluatePersonDetectionHeight(detRes?.detections, lb.drawH, 0.22);
                sampledDetections.push({ idx: curIdx, hasPerson });
              } catch {
                // Skip detection error on single frame
              }
            }

            nextTargetUs = tsUs + stepUs;
            const spanUs = Math.max(1, endUs - startUs);
            const pct = Math.min(70, Math.max(10, Math.round(10 + ((tsUs - startUs) / spanUs) * 60)));
            if (samples.length % 3 === 0) {
              onProgress?.(`Analizando movimiento local: ${pct}%`, pct);
            }
          }
        } finally {
          frame.close();
        }
      },
      error: () => {
        aborted = true;
      },
    });
    decoder.configure(decConfig);

    await new Promise<void>((resolve) => {
      mp4boxfile.onSamples = (_id: number, _user: any, mp4Samples: any[]) => {
        for (const s of mp4Samples) {
          if (aborted || signal?.aborted) break;
          const ptsUs = Math.round((s.cts * 1_000_000) / s.timescale);
          if (ptsUs > endUs + stepUs * 2) continue;
          try {
            decoder?.decode(
              new EncodedVideoChunk({
                type: s.is_sync ? 'key' : 'delta',
                timestamp: ptsUs,
                duration: Math.round((s.duration * 1_000_000) / s.timescale),
                data: s.data,
              })
            );
          } catch {
            // skip malformed chunk
          }
        }
      };

      mp4boxfile.setExtractionOptions(videoTrack.id, null, { nbSamples: 80 });
      mp4boxfile.start();
      const fresh = arrayBuffer.slice(0) as any;
      fresh.fileStart = 0;
      mp4boxfile.appendBuffer(fresh);
      mp4boxfile.flush();
      setTimeout(() => resolve(), 50);
    });

    await decoder.flush();
    decoder.close();
    decoder = null;

    if (aborted || samples.length < 6) return null;
    const hasPrimaryPerson =
      sampledDetections.length > 0
        ? interpolatePrimaryPersonMask(samples.length, sampledDetections)
        : samples.map((s) => s.personPresent);
    for (let i = 0; i < samples.length; i++) {
      samples[i].personPresent = samples[i].personPresent && hasPrimaryPerson[i];
    }
    return { samples, hasPrimaryPerson, capturedFrames };
  } catch {
    try {
      decoder?.close();
    } catch {
      // ignore
    }
    return null;
  }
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

async function runSeekFallbackPass(params: {
  videoUrl: string;
  landmarker: any;
  objectDetector: any | null;
  trimStart: number;
  trimEnd: number;
  fallbackFps: number;
  onProgress?: (stage: string, pct: number) => void;
  signal?: AbortSignal;
}): Promise<{ samples: RawPoseSample[]; hasPrimaryPerson: boolean[]; capturedFrames: CapturedVideoFrame[] }> {
  const { videoUrl, landmarker, objectDetector, trimStart, trimEnd, fallbackFps, onProgress, signal } = params;
  const video = await new Promise<HTMLVideoElement>((resolve, reject) => {
    const v = document.createElement('video');
    v.muted = true;
    v.playsInline = true;
    v.preload = 'auto';
    const cleanup = () => {
      v.removeEventListener('loadeddata', onLoad);
      v.removeEventListener('error', onErr);
    };
    const onLoad = () => {
      cleanup();
      resolve(v);
    };
    const onErr = () => {
      cleanup();
      reject(new Error('No se pudo abrir el vídeo para análisis local.'));
    };
    v.addEventListener('loadeddata', onLoad, { once: true });
    v.addEventListener('error', onErr, { once: true });
    v.src = videoUrl;
  });

  try {
    const vidDur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : trimEnd;
    const effStart = Math.max(0, Math.min(trimStart, Math.max(0, vidDur - 0.5)));
    const effEnd = Math.max(effStart + 0.2, Math.min(vidDur, trimEnd, effStart + 60));
    const span = effEnd - effStart;
    const totalSamples = Math.max(8, Math.min(360, Math.round(span * fallbackFps)));

    const vw = video.videoWidth || 480;
    const vh = video.videoHeight || 640;
    const lb = computeSquareLetterbox(vw, vh, SQUARE_SIZE);

    const sqCanvas = document.createElement('canvas');
    sqCanvas.width = SQUARE_SIZE;
    sqCanvas.height = SQUARE_SIZE;
    const ctx = sqCanvas.getContext('2d', { alpha: false });
    if (!ctx) throw new Error('No se pudo inicializar el canvas 256x256.');

    const hdScale = Math.min(1, 720 / Math.max(vw, vh));
    const hdCanvas = document.createElement('canvas');
    hdCanvas.width = Math.max(64, Math.round(vw * hdScale));
    hdCanvas.height = Math.max(64, Math.round(vh * hdScale));
    const hdCtx = hdCanvas.getContext('2d', { alpha: false });

    const rawSamples: RawPoseSample[] = [];
    const sampledDetections: Array<{ idx: number; hasPerson: boolean }> = [];
    const capturedFrames: CapturedVideoFrame[] = [];
    let prevTorsoCx: number | null = null;

    for (let i = 0; i < totalSamples; i++) {
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
      const frac = totalSamples > 1 ? i / (totalSamples - 1) : 0;
      const tSec = effStart + frac * span;
      await seekVideoElement(video, tSec);

      ctx.fillStyle = '#000000';
      ctx.fillRect(0, 0, SQUARE_SIZE, SQUARE_SIZE);
      ctx.drawImage(video, lb.padX, lb.padY, lb.drawW, lb.drawH);

      const tsMs = lastMonotonicVideoTsMs + Math.max(33, Math.round(1000 / Math.max(1, fallbackFps)));
      lastMonotonicVideoTsMs = tsMs;
      const res = landmarker.detectForVideo(sqCanvas, tsMs);
      const built = buildSampleFromLandmarks(res?.landmarks?.[0], tSec, lb, prevTorsoCx);
      prevTorsoCx = built.nextTorsoCx;
      rawSamples.push(built.sample);

      if (hdCtx && i % 2 === 0) {
        hdCtx.drawImage(video, 0, 0, hdCanvas.width, hdCanvas.height);
        const jpegBase64 = hdCanvas.toDataURL('image/jpeg', 0.82).split(',')[1] || '';
        if (jpegBase64.length > 100) {
          capturedFrames.push({
            frameIdx: i,
            timestampSec: tSec,
            jpegBase64,
            width: hdCanvas.width,
            height: hdCanvas.height,
          });
        }
      }

      if (objectDetector && i % 6 === 0) {
        const detTsMs = lastMonotonicDetTsMs + 1000;
        lastMonotonicDetTsMs = detTsMs;
        try {
          const detRes = objectDetector.detectForVideo(sqCanvas, detTsMs);
          const hasPerson = evaluatePersonDetectionHeight(detRes?.detections, lb.drawH, 0.22);
          sampledDetections.push({ idx: i, hasPerson });
        } catch {
          // Skip detection error on single frame
        }
      }

      if (i % 3 === 0 || i === totalSamples - 1) {
        const pct = Math.max(10, Math.min(70, Math.round(10 + frac * 60)));
        onProgress?.(`Analizando movimiento local: ${pct}%`, pct);
      }
    }

    const hasPrimaryPerson =
      sampledDetections.length > 0
        ? interpolatePrimaryPersonMask(rawSamples.length, sampledDetections)
        : rawSamples.map((s) => s.personPresent);
    for (let i = 0; i < rawSamples.length; i++) {
      rawSamples[i].personPresent = rawSamples[i].personPresent && hasPrimaryPerson[i];
    }
    return { samples: rawSamples, hasPrimaryPerson, capturedFrames };
  } finally {
    video.src = '';
  }
}

export async function runLocalPoseExtraction(options: LocalPoseRunOptions): Promise<LocalPoseRunOutput> {
  const tStart = performance.now();
  const {
    videoUrl,
    videoBlob,
    trimStart,
    trimEnd,
    targetFps = 8,
    onProgress,
    signal,
  } = options;

  onProgress?.('Cargando detector de pose local', 4);
  const [{ instance: landmarker, delegate: delegateUsed }, detObj] = await Promise.all([
    getPoseLandmarker(),
    getObjectDetector(),
  ]);
  const objectDetector = detObj?.instance ?? null;

  let passResult: { samples: RawPoseSample[]; hasPrimaryPerson: boolean[]; capturedFrames: CapturedVideoFrame[] } | null = null;
  let decoderMode: 'webcodecs_8fps' | 'seek_6fps' = 'webcodecs_8fps';

  try {
    const buf = videoBlob
      ? await videoBlob.arrayBuffer()
      : await fetch(videoUrl).then((r) => r.arrayBuffer());
    passResult = await runSequentialWebCodecsPass({
      arrayBuffer: buf,
      landmarker,
      objectDetector,
      trimStart,
      trimEnd,
      targetFps: Math.min(8, targetFps),
      onProgress,
      signal,
    });
  } catch {
    passResult = null;
  }

  if (!passResult) {
    decoderMode = 'seek_6fps';
    passResult = await runSeekFallbackPass({
      videoUrl,
      landmarker,
      objectDetector,
      trimStart,
      trimEnd,
      fallbackFps: 6,
      onProgress,
      signal,
    });
  }

  const rawSamples = passResult.samples;
  const hasPrimaryPerson = passResult.hasPrimaryPerson;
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
    hasPrimaryPerson,
    capturedFrames: passResult.capturedFrames,
    lockedSide,
    delegateUsed,
    poseLatencyMs: Math.round(performance.now() - tStart),
    decoderMode,
  };
}
