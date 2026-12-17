/**
 * Visual Agent Canvas Tools (Block 2):
 *  1. buildContactSheet: 4x3 Contact Sheet (~1024px, JPEG 0.78) with #0..#11 + XX.Xs badges
 *  2. computeTightCropRect + bidirectional mapping: crop [0..100] <-> original [0..1000]
 *  3. renderGridOverlay: 10x10 Set-of-Mark semi-transparent grid + X/Y 10..90 axis labels + subtle wrist W marker
 *  4. renderVerificationImage: draws load plumb line + CADERA (orange) + RODILLA (cyan) for Draw -> Look -> Fix
 */

import type { PoseLandmarkFrame } from './localRepCounter';
import type { CapturedVideoFrame } from './localPoseEngine';
import {
  computeLocalSamplingIndices,
  extractContactSheet4x3,
  extractContactSheet4x3FromBuffer,
  lookupCapturedFrameForTimestamp,
  type ContactSheetResult,
} from './localFrameExtractor';

export interface CropRect {
  x: number; // normalized [0..1]
  y: number; // normalized [0..1]
  w: number; // normalized [0..1]
  h: number; // normalized [0..1]
}

export interface Point2D {
  x: number;
  y: number;
}

export interface TightGridFrameResult {
  cleanHdBase64: string;
  gridBase64: string;
  cropRect: CropRect;
  mpWristCrop100: Point2D | null;
  imgW: number;
  imgH: number;
}

export function mapCrop100ToOrig1000(pt: Point2D, cropRect: CropRect): Point2D {
  const ox = (cropRect.x + (pt.x / 100) * cropRect.w) * 1000;
  const oy = (cropRect.y + (pt.y / 100) * cropRect.h) * 1000;
  return {
    x: Math.max(0, Math.min(1000, Number(ox.toFixed(2)))),
    y: Math.max(0, Math.min(1000, Number(oy.toFixed(2)))),
  };
}

export function mapOrig1000ToCrop100(pt: Point2D, cropRect: CropRect): Point2D {
  const cx = ((pt.x / 1000 - cropRect.x) / Math.max(1e-6, cropRect.w)) * 100;
  const cy = ((pt.y / 1000 - cropRect.y) / Math.max(1e-6, cropRect.h)) * 100;
  return {
    x: Math.max(0, Math.min(100, Number(cx.toFixed(2)))),
    y: Math.max(0, Math.min(100, Number(cy.toFixed(2)))),
  };
}

export function computeTightCropRect(
  frame: PoseLandmarkFrame | undefined,
  marginPct: number = 0.18
): CropRect {
  if (!frame) {
    return { x: 0, y: 0, w: 1, h: 1 };
  }

  let minX = frame.bbox?.minX ?? 1;
  let minY = frame.bbox?.minY ?? 1;
  let maxX = frame.bbox?.maxX ?? 0;
  let maxY = frame.bbox?.maxY ?? 0;

  if (!frame.bbox) {
    const pts = Object.values(frame.joints).filter((p): p is NonNullable<typeof p> => Boolean(p && p.score >= 0.25));
    if (pts.length === 0) return { x: 0, y: 0, w: 1, h: 1 };
    minX = Math.min(...pts.map((p) => p.x));
    minY = Math.min(...pts.map((p) => p.y));
    maxX = Math.max(...pts.map((p) => p.x));
    maxY = Math.max(...pts.map((p) => p.y));
  }

  // Expand slightly around barbell/plates if wrist is visible
  const wr = frame.joints.wrist;
  if (wr && wr.score >= 0.35) {
    minX = Math.min(minX, wr.x - 0.08);
    maxX = Math.max(maxX, wr.x + 0.08);
    maxY = Math.max(maxY, wr.y + 0.10);
  }

  const rawW = Math.max(0.22, maxX - minX);
  const rawH = Math.max(0.28, maxY - minY);
  const padX = rawW * marginPct;
  const padY = rawH * marginPct;

  const x = Math.max(0, minX - padX);
  const y = Math.max(0, minY - padY);
  const x2 = Math.min(1, maxX + padX);
  const y2 = Math.min(1, maxY + padY);

  return {
    x: Number(x.toFixed(4)),
    y: Number(y.toFixed(4)),
    w: Number(Math.max(0.25, x2 - x).toFixed(4)),
    h: Number(Math.max(0.25, y2 - y).toFixed(4)),
  };
}

export async function buildContactSheet(
  videoUrl: string,
  timestamps: number[],
  repetitionsSummary: Array<{ start_sec?: number; end_sec?: number; valley_sec?: number; start_time?: number; end_time?: number }>,
  exerciseFamily: string,
  hasPrimaryPerson?: boolean[],
  capturedFrames?: CapturedVideoFrame[]
): Promise<ContactSheetResult> {
  let customWindow: [number, number] | null = null;
  if (exerciseFamily === 'hip_thrust' && repetitionsSummary.length >= 1 && timestamps.length > 2) {
    const t0 = timestamps[0] || 0;
    const med = repetitionsSummary[Math.floor(repetitionsSummary.length / 2)];
    const rS = Number(med.valley_sec ?? med.start_sec ?? 0);
    const rE = Number(med.end_sec ?? rS + 1.0);
    const wStart = Math.max(0, Math.min(rS, rE) - 0.3);
    const wEnd = Math.max(wStart + 0.4, Math.max(rS, rE) + 0.3);
    let idxS = 0;
    let idxE = timestamps.length - 1;
    let dS = Infinity;
    let dE = Infinity;
    for (let i = 0; i < timestamps.length; i++) {
      const rel = timestamps[i] - t0;
      if (Math.abs(rel - wStart) < dS) {
        dS = Math.abs(rel - wStart);
        idxS = i;
      }
      if (Math.abs(rel - wEnd) < dE) {
        dE = Math.abs(rel - wEnd);
        idxE = i;
      }
    }
    customWindow = [idxS, Math.max(idxS, idxE)];
  }

  const tileIndices = computeLocalSamplingIndices(
    timestamps.length,
    timestamps,
    repetitionsSummary,
    customWindow,
    hasPrimaryPerson
  );
  if (capturedFrames && capturedFrames.length > 0) {
    return extractContactSheet4x3FromBuffer(capturedFrames, timestamps, tileIndices, 1024, 0.78);
  }
  return extractContactSheet4x3(videoUrl, timestamps, tileIndices, 1024, 0.78);
}

export function renderGridOverlay(
  canvas: HTMLCanvasElement,
  ctx: CanvasRenderingContext2D,
  mpWristCrop100?: Point2D | null
): void {
  const w = canvas.width;
  const h = canvas.height;

  ctx.save();
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.28)';
  ctx.lineWidth = 1;

  for (let step = 10; step <= 90; step += 10) {
    const gx = (step / 100) * w;
    const gy = (step / 100) * h;

    ctx.beginPath();
    ctx.moveTo(gx, 0);
    ctx.lineTo(gx, h);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(0, gy);
    ctx.lineTo(w, gy);
    ctx.stroke();
  }

  // Axis labels (10..90)
  ctx.font = 'bold 11px monospace';
  for (let step = 10; step <= 90; step += 10) {
    const gx = (step / 100) * w;
    const gy = (step / 100) * h;

    // X top & bottom
    ctx.fillStyle = 'rgba(2, 6, 23, 0.72)';
    ctx.fillRect(gx - 10, 2, 20, 14);
    ctx.fillRect(gx - 10, h - 16, 20, 14);
    ctx.fillStyle = '#F8FAFC';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(`${step}`, gx, 9);
    ctx.fillText(`${step}`, gx, h - 9);

    // Y left & right
    ctx.fillStyle = 'rgba(2, 6, 23, 0.72)';
    ctx.fillRect(2, gy - 7, 20, 14);
    ctx.fillRect(w - 22, gy - 7, 20, 14);
    ctx.fillStyle = '#F8FAFC';
    ctx.fillText(`${step}`, 12, gy);
    ctx.fillText(`${step}`, w - 12, gy);
  }

  // Subtle wrist reference marker if MediaPipe confidence >= 0.55
  if (mpWristCrop100) {
    const wx = (mpWristCrop100.x / 100) * w;
    const wy = (mpWristCrop100.y / 100) * h;
    ctx.fillStyle = 'rgba(250, 204, 21, 0.85)';
    ctx.beginPath();
    ctx.arc(wx, wy, 7, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = '#0F172A';
    ctx.font = 'bold 9px monospace';
    ctx.fillText('W', wx, wy + 0.5);
  }

  ctx.restore();
}

export function renderGridWithSeeds(
  canvas: HTMLCanvasElement,
  ctx: CanvasRenderingContext2D,
  frame: PoseLandmarkFrame | undefined,
  cropRect: CropRect,
  exerciseFamily: string
): void {
  renderGridOverlay(canvas, ctx, null);
  if (!frame) return;

  const isLower =
    exerciseFamily === 'hip_hinge' ||
    exerciseFamily === 'hip_thrust' ||
    exerciseFamily === 'squat' ||
    exerciseFamily === 'isolation_knee';

  const seedDefs: Array<{ key: keyof PoseLandmarkFrame['joints']; label: string }> = isLower
    ? [
        { key: 'shoulder', label: 'S' },
        { key: 'hip', label: 'H' },
        { key: 'knee', label: 'K' },
        { key: 'ankle', label: 'A' },
        { key: 'wrist', label: 'W' },
      ]
    : [
        { key: 'shoulder', label: 'S' },
        { key: 'elbow', label: 'E' },
        { key: 'wrist', label: 'W' },
        { key: 'hip', label: 'H' },
      ];

  const w = canvas.width;
  const h = canvas.height;
  ctx.save();
  for (const { key, label } of seedDefs) {
    const pt = frame.joints[key];
    if (!pt || pt.score < 0.45) continue;
    const c100 = mapOrig1000ToCrop100({ x: pt.x * 1000, y: pt.y * 1000 }, cropRect);
    const sx = (c100.x / 100) * w;
    const sy = (c100.y / 100) * h;

    ctx.fillStyle = '#FFFFFF';
    ctx.strokeStyle = '#020617';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(sx, sy, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = 'rgba(2, 6, 23, 0.85)';
    ctx.fillRect(sx + 6, sy - 7, 13, 14);
    ctx.fillStyle = '#F8FAFC';
    ctx.font = 'bold 10px monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, sx + 12.5, sy);
  }
  ctx.restore();
}

export async function extractTightCroppedGridFrameFromBuffer(
  capturedFrames: CapturedVideoFrame[],
  absTimestampSec: number,
  frame: PoseLandmarkFrame | undefined,
  exerciseFamily: string = 'general'
): Promise<TightGridFrameResult> {
  const bufFrame = lookupCapturedFrameForTimestamp(capturedFrames, absTimestampSec);
  if (!bufFrame) {
    throw new Error('No hay fotograma en buffer WebCodecs para extraer recorte.');
  }
  const img = await new Promise<HTMLImageElement>((resolve, reject) => {
    const im = new Image();
    im.onload = () => resolve(im);
    im.onerror = () => reject(new Error('Error cargando fotograma del buffer WebCodecs.'));
    im.src = bufFrame.jpegBase64.startsWith('data:')
      ? bufFrame.jpegBase64
      : `data:image/jpeg;base64,${bufFrame.jpegBase64}`;
  });

  const vw = img.naturalWidth || bufFrame.width || 480;
  const vh = img.naturalHeight || bufFrame.height || 640;

  const cropRect = computeTightCropRect(frame, 0.18);
  const sx = Math.round(cropRect.x * vw);
  const sy = Math.round(cropRect.y * vh);
  const sw = Math.max(64, Math.round(cropRect.w * vw));
  const sh = Math.max(64, Math.round(cropRect.h * vh));

  const gScale = Math.min(1, 640 / Math.max(sw, sh));
  const gCanvas = document.createElement('canvas');
  gCanvas.width = Math.max(120, Math.round(sw * gScale));
  gCanvas.height = Math.max(120, Math.round(sh * gScale));
  const gCtx = gCanvas.getContext('2d');
  if (!gCtx) throw new Error('Canvas 2D no disponible.');
  gCtx.drawImage(img, sx, sy, sw, sh, 0, 0, gCanvas.width, gCanvas.height);

  let mpWristCrop100: Point2D | null = null;
  if (frame?.joints.wrist && frame.joints.wrist.score >= 0.55) {
    mpWristCrop100 = mapOrig1000ToCrop100(
      { x: frame.joints.wrist.x * 1000, y: frame.joints.wrist.y * 1000 },
      cropRect
    );
  }

  renderGridWithSeeds(gCanvas, gCtx, frame, cropRect, exerciseFamily);
  const gridBase64 = gCanvas.toDataURL('image/jpeg', 0.80).split(',')[1] || '';

  return {
    cleanHdBase64: bufFrame.jpegBase64,
    gridBase64,
    cropRect,
    mpWristCrop100,
    imgW: vw,
    imgH: vh,
  };
}

export async function extractTightCroppedGridFrame(
  videoUrl: string,
  absTimestampSec: number,
  frame: PoseLandmarkFrame | undefined,
  exerciseFamily: string = 'general',
  capturedFrames?: CapturedVideoFrame[]
): Promise<TightGridFrameResult> {
  if (capturedFrames && capturedFrames.length > 0) {
    return extractTightCroppedGridFrameFromBuffer(capturedFrames, absTimestampSec, frame, exerciseFamily);
  }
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
      reject(new Error('No se pudo cargar vídeo para recorte del agente.'));
    };
    v.addEventListener('loadeddata', onLoad, { once: true });
    v.addEventListener('error', onErr, { once: true });
    v.src = videoUrl;
  });

  try {
    const clampedT = Math.max(0, Math.min(video.duration || absTimestampSec, absTimestampSec));
    await new Promise<void>((resolve) => {
      const done = () => {
        clearTimeout(tm);
        resolve();
      };
      const tm = setTimeout(done, 500);
      video.addEventListener('seeked', done, { once: true });
      video.currentTime = clampedT;
    });

    const vw = video.videoWidth || 480;
    const vh = video.videoHeight || 640;

    // 1. Clean original HD frame (<= 720px long side)
    const hdScale = Math.min(1, 720 / Math.max(vw, vh));
    const hdCanvas = document.createElement('canvas');
    hdCanvas.width = Math.max(64, Math.round(vw * hdScale));
    hdCanvas.height = Math.max(64, Math.round(vh * hdScale));
    const hdCtx = hdCanvas.getContext('2d');
    if (!hdCtx) throw new Error('Canvas 2D no disponible.');
    hdCtx.drawImage(video, 0, 0, hdCanvas.width, hdCanvas.height);
    const cleanHdBase64 = (hdCanvas.toDataURL('image/jpeg', 0.85).split(',')[1] || '');

    // 2. Tight crop + 10x10 Set-of-Mark grid for VLM
    const cropRect = computeTightCropRect(frame, 0.18);
    const sx = Math.round(cropRect.x * vw);
    const sy = Math.round(cropRect.y * vh);
    const sw = Math.max(64, Math.round(cropRect.w * vw));
    const sh = Math.max(64, Math.round(cropRect.h * vh));

    const gScale = Math.min(1, 640 / Math.max(sw, sh));
    const gCanvas = document.createElement('canvas');
    gCanvas.width = Math.max(120, Math.round(sw * gScale));
    gCanvas.height = Math.max(120, Math.round(sh * gScale));
    const gCtx = gCanvas.getContext('2d');
    if (!gCtx) throw new Error('Canvas 2D no disponible.');
    gCtx.drawImage(video, sx, sy, sw, sh, 0, 0, gCanvas.width, gCanvas.height);

    let mpWristCrop100: Point2D | null = null;
    if (frame?.joints.wrist && frame.joints.wrist.score >= 0.55) {
      mpWristCrop100 = mapOrig1000ToCrop100(
        { x: frame.joints.wrist.x * 1000, y: frame.joints.wrist.y * 1000 },
        cropRect
      );
    }

    renderGridWithSeeds(gCanvas, gCtx, frame, cropRect, exerciseFamily);
    const gridBase64 = (gCanvas.toDataURL('image/jpeg', 0.80).split(',')[1] || '');

    return {
      cleanHdBase64,
      gridBase64,
      cropRect,
      mpWristCrop100,
      imgW: hdCanvas.width,
      imgH: hdCanvas.height,
    };
  } finally {
    video.src = '';
  }
}

export async function renderVerificationImage(
  gridBase64: string,
  anchors100: {
    load_point: Point2D;
    hip_joint?: Point2D | null;
    knee_joint?: Point2D | null;
  }
): Promise<string> {
  const img = await new Promise<HTMLImageElement>((resolve, reject) => {
    const im = new Image();
    im.onload = () => resolve(im);
    im.onerror = () => reject(new Error('No se pudo renderizar imagen de verificación.'));
    im.src = gridBase64.startsWith('data:') ? gridBase64 : `data:image/jpeg;base64,${gridBase64}`;
  });

  const canvas = document.createElement('canvas');
  canvas.width = img.naturalWidth || 480;
  canvas.height = img.naturalHeight || 640;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('Canvas 2D no disponible.');

  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);

  const px = (x100: number) => (x100 / 100) * canvas.width;
  const py = (y100: number) => (y100 / 100) * canvas.height;

  // Yellow dashed vertical load plumb line
  const lx = px(anchors100.load_point.x);
  ctx.save();
  ctx.strokeStyle = '#FACC15';
  ctx.lineWidth = 3;
  ctx.setLineDash([10, 8]);
  ctx.beginPath();
  ctx.moveTo(lx, 0);
  ctx.lineTo(lx, canvas.height);
  ctx.stroke();
  ctx.setLineDash([]);

  // Orange circle labeled CADERA
  if (anchors100.hip_joint) {
    const hx = px(anchors100.hip_joint.x);
    const hy = py(anchors100.hip_joint.y);
    ctx.fillStyle = '#F59E0B';
    ctx.strokeStyle = '#FFFFFF';
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.arc(hx, hy, 11, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = 'rgba(2, 6, 23, 0.85)';
    ctx.fillRect(hx + 13, hy - 9, 54, 18);
    ctx.fillStyle = '#FCD34D';
    ctx.font = 'bold 10px monospace';
    ctx.textBaseline = 'middle';
    ctx.fillText('CADERA', hx + 16, hy);
  }

  // Cyan circle labeled RODILLA
  if (anchors100.knee_joint) {
    const kx = px(anchors100.knee_joint.x);
    const ky = py(anchors100.knee_joint.y);
    ctx.fillStyle = '#38BDF8';
    ctx.strokeStyle = '#FFFFFF';
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.arc(kx, ky, 10, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = 'rgba(2, 6, 23, 0.85)';
    ctx.fillRect(kx + 12, ky - 9, 60, 18);
    ctx.fillStyle = '#7DD3FC';
    ctx.font = 'bold 10px monospace';
    ctx.textBaseline = 'middle';
    ctx.fillText('RODILLA', kx + 15, ky);
  }

  ctx.restore();
  return canvas.toDataURL('image/jpeg', 0.85).split(',')[1] || '';
}

export interface VerificationAnchorSet {
  load_point: Point2D;
  force_origin?: Point2D | null;
  shoulder_joint?: Point2D | null;
  elbow_joint?: Point2D | null;
  wrist_joint?: Point2D | null;
  hip_joint?: Point2D | null;
  knee_joint?: Point2D | null;
  ankle_joint?: Point2D | null;
}

function drawHalfVerificationPanel(
  ctx: CanvasRenderingContext2D,
  img: HTMLImageElement,
  offsetX: number,
  panelW: number,
  panelH: number,
  badgeTitle: string,
  anchors: VerificationAnchorSet,
  isUpper: boolean
): void {
  const scale = Math.min(panelW / Math.max(1, img.naturalWidth), panelH / Math.max(1, img.naturalHeight));
  const dw = img.naturalWidth * scale;
  const dh = img.naturalHeight * scale;
  const dx = offsetX + (panelW - dw) / 2;
  const dy = (panelH - dh) / 2;

  ctx.drawImage(img, dx, dy, dw, dh);

  const px = (x100: number) => dx + (x100 / 100) * dw;
  const py = (y100: number) => dy + (y100 / 100) * dh;

  // Badge header
  ctx.fillStyle = 'rgba(2, 6, 23, 0.88)';
  ctx.fillRect(offsetX + 8, 8, 148, 22);
  ctx.strokeStyle = '#38BDF8';
  ctx.lineWidth = 1;
  ctx.strokeRect(offsetX + 8, 8, 148, 22);
  ctx.fillStyle = '#F8FAFC';
  ctx.font = 'bold 12px monospace';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  ctx.fillText(badgeTitle, offsetX + 14, 19);

  // Force line (yellow dashed)
  const lp = anchors.load_point;
  const fo = anchors.force_origin || { x: lp.x, y: 100 };
  const vx = fo.x - lp.x;
  const vy = fo.y - lp.y;
  const vLen = Math.hypot(vx, vy) || 1;
  const ux = vx / vLen;
  const uy = vy / vLen;

  ctx.save();
  ctx.strokeStyle = '#FACC15';
  ctx.lineWidth = 2.5;
  ctx.setLineDash([8, 6]);
  ctx.beginPath();
  ctx.moveTo(px(lp.x - 120 * ux), py(lp.y - 120 * uy));
  ctx.lineTo(px(lp.x + 120 * ux), py(lp.y + 120 * uy));
  ctx.stroke();
  ctx.setLineDash([]);

  // Skeleton segments
  const segPairs: Array<[Point2D | null | undefined, Point2D | null | undefined]> = isUpper
    ? [
        [anchors.hip_joint, anchors.shoulder_joint],
        [anchors.shoulder_joint, anchors.elbow_joint],
        [anchors.elbow_joint, anchors.wrist_joint || anchors.load_point],
      ]
    : [
        [anchors.shoulder_joint, anchors.hip_joint],
        [anchors.hip_joint, anchors.knee_joint],
        [anchors.knee_joint, anchors.ankle_joint],
      ];

  ctx.strokeStyle = '#E2E8F0';
  ctx.lineWidth = 2;
  for (const [p1, p2] of segPairs) {
    if (p1 && p2) {
      ctx.beginPath();
      ctx.moveTo(px(p1.x), py(p1.y));
      ctx.lineTo(px(p2.x), py(p2.y));
      ctx.stroke();
    }
  }

  // Moment-arm perpendiculars (orange primary, cyan secondary)
  const p1 = isUpper ? anchors.shoulder_joint : anchors.hip_joint;
  const p2 = isUpper ? anchors.elbow_joint : anchors.knee_joint;
  const drawPerp = (pt: Point2D | null | undefined, color: string) => {
    if (!pt) return;
    const fx = px(lp.x);
    const fy = py(lp.y);
    const ex = px(fo.x);
    const ey = py(fo.y);
    const dxL = ex - fx;
    const dyL = ey - fy;
    const len2 = dxL * dxL + dyL * dyL || 1;
    const jx = px(pt.x);
    const jy = py(pt.y);
    const t = ((jx - fx) * dxL + (jy - fy) * dyL) / len2;
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.moveTo(jx, jy);
    ctx.lineTo(fx + t * dxL, fy + t * dyL);
    ctx.stroke();
  };
  drawPerp(p1, '#F59E0B');
  drawPerp(p2, '#38BDF8');

  // Labeled joints
  const nodes: Array<{ pt?: Point2D | null; label: string; color: string }> = [
    { pt: anchors.shoulder_joint, label: 'S', color: isUpper ? '#F59E0B' : '#FFFFFF' },
    { pt: anchors.elbow_joint, label: 'E', color: isUpper ? '#38BDF8' : '#FFFFFF' },
    { pt: anchors.wrist_joint || anchors.load_point, label: 'W', color: '#FACC15' },
    { pt: anchors.hip_joint, label: 'H', color: !isUpper ? '#F59E0B' : '#FFFFFF' },
    { pt: anchors.knee_joint, label: 'K', color: !isUpper ? '#38BDF8' : '#FFFFFF' },
    { pt: anchors.ankle_joint, label: 'A', color: '#FFFFFF' },
  ];

  // Blind verification nodes: draw ONLY circles without S/E/W/H/K/A seed letters to avoid complacency bias
  for (const n of nodes) {
    if (!n.pt) continue;
    const nx = px(n.pt.x);
    const ny = py(n.pt.y);
    ctx.fillStyle = n.color;
    ctx.strokeStyle = '#020617';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(nx, ny, 6, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  }
  ctx.restore();
}

export async function renderCombinedVerificationSheet(
  stretchGridB64: string,
  peakGridB64: string,
  stretchProposal: VerificationAnchorSet,
  peakProposal: VerificationAnchorSet,
  exerciseFamily: string
): Promise<string> {
  const loadImg = (b64: string) =>
    new Promise<HTMLImageElement>((resolve, reject) => {
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = () => reject(new Error('No se pudo cargar imagen para hoja de auditoría.'));
      im.src = b64.startsWith('data:') ? b64 : `data:image/jpeg;base64,${b64}`;
    });

  const [imgA, imgB] = await Promise.all([loadImg(stretchGridB64), loadImg(peakGridB64)]);
  if (!imgA.complete || imgA.naturalWidth <= 0 || !imgB.complete || imgB.naturalWidth <= 0) {
    throw new Error('Imágenes de verificación incompletas o inválidas.');
  }
  const canvas = document.createElement('canvas');
  canvas.width = 1024;
  canvas.height = 512;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('Canvas 2D no disponible.');

  ctx.fillStyle = '#020617';
  ctx.fillRect(0, 0, 1024, 512);

  const isUpper =
    exerciseFamily === 'push' || exerciseFamily === 'pull' || exerciseFamily === 'isolation_elbow';

  drawHalfVerificationPanel(ctx, imgA, 0, 512, 512, 'A: ESTIRAMIENTO', stretchProposal, isUpper);
  drawHalfVerificationPanel(ctx, imgB, 512, 512, 512, 'B: BLOQUEO', peakProposal, isUpper);

  // Center divider
  ctx.strokeStyle = '#334155';
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(512, 0);
  ctx.lineTo(512, 512);
  ctx.stroke();

  const outB64 = canvas.toDataURL('image/jpeg', 0.80).split(',')[1] || '';
  if (outB64.length <= 5000) {
    throw new Error(`Hoja de verificación inválida (${outB64.length} bytes).`);
  }
  return outB64;
}
