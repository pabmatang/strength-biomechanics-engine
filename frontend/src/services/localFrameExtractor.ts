/**
 * Client-side HTML5 Canvas Frame Extractor:
 *  1. Generates 4x3 Contact Sheet (~1024px wide, JPEG 0.78) with high-contrast #0..#11 + XX.Xs badges.
 *  2. Extracts 2 clean HD frames (<=720px long side, JPEG 0.85) for VLM Technique Analysis & UI cards.
 */

import type { CapturedVideoFrame } from './localPoseEngine';

export interface ContactSheetResult {
  contactSheetBase64: string;
  tileFrameIndices: number[];
  tileTimestampsSec: number[];
}

export function lookupCapturedFrameForTimestamp(
  capturedFrames: CapturedVideoFrame[],
  targetAbsSec: number
): CapturedVideoFrame | null {
  if (!capturedFrames || capturedFrames.length === 0) return null;
  let best = capturedFrames[0];
  let bestDiff = Math.abs(best.timestampSec - targetAbsSec);
  for (let i = 1; i < capturedFrames.length; i++) {
    const d = Math.abs(capturedFrames[i].timestampSec - targetAbsSec);
    if (d < bestDiff) {
      bestDiff = d;
      best = capturedFrames[i];
    }
  }
  return best;
}

export async function extractContactSheet4x3FromBuffer(
  capturedFrames: CapturedVideoFrame[],
  timestamps: number[],
  tileFrameIndices: number[],
  targetWidth: number = 1024,
  jpegQuality: number = 0.78
): Promise<ContactSheetResult> {
  const first = capturedFrames[0];
  const vw = first?.width || 480;
  const vh = first?.height || 640;
  const cellW = Math.floor(targetWidth / 4);
  const cellH = Math.max(48, Math.round((cellW * vh) / Math.max(1, vw)));

  const canvas = document.createElement('canvas');
  canvas.width = cellW * 4;
  canvas.height = cellH * 3;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('Canvas 2D no disponible.');

  const mappedTimes = computeContactSheetTimestamps(timestamps, tileFrameIndices);
  const tileTimestampsSec: number[] = [];

  const loadImage = (b64: string) =>
    new Promise<HTMLImageElement>((resolve, reject) => {
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = () => reject(new Error('Frame buffer JPEG inválido.'));
      im.src = b64.startsWith('data:') ? b64 : `data:image/jpeg;base64,${b64}`;
    });

  for (let i = 0; i < 12; i++) {
    const entry = mappedTimes[i] ?? { frameIdx: 0, absSec: timestamps[0] || 0, relSec: 0 };
    tileTimestampsSec.push(Number(entry.relSec.toFixed(2)));
    const bufFrame = lookupCapturedFrameForTimestamp(capturedFrames, entry.absSec);
    const col = i % 4;
    const row = Math.floor(i / 4);
    const x = col * cellW;
    const y = row * cellH;

    if (bufFrame) {
      const im = await loadImage(bufFrame.jpegBase64);
      ctx.drawImage(im, x, y, cellW, cellH);
    }

    const label = `#${i} ${entry.relSec.toFixed(1)}s`;
    ctx.font = 'bold 14px monospace';
    const tw = ctx.measureText(label).width;
    ctx.fillStyle = 'rgba(2, 6, 23, 0.88)';
    ctx.fillRect(x + 4, y + 4, tw + 12, 22);
    ctx.strokeStyle = '#38BDF8';
    ctx.lineWidth = 1;
    ctx.strokeRect(x + 4, y + 4, tw + 12, 22);
    ctx.fillStyle = '#F8FAFC';
    ctx.fillText(label, x + 10, y + 20);
  }

  const dataUrl = canvas.toDataURL('image/jpeg', jpegQuality);
  const contactSheetBase64 = dataUrl.split(',')[1] || '';
  return { contactSheetBase64, tileFrameIndices, tileTimestampsSec };
}

function seekVideoForFrame(video: HTMLVideoElement, targetSec: number): Promise<void> {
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
    const timer = setTimeout(done, 500);
    video.addEventListener('seeked', done, { once: true });
    try {
      video.currentTime = clamped;
    } catch {
      done();
    }
  });
}

function openVideoForExtraction(videoUrl: string): Promise<HTMLVideoElement> {
  return new Promise((resolve, reject) => {
    const video = document.createElement('video');
    video.muted = true;
    video.playsInline = true;
    video.preload = 'auto';
    const onLoaded = () => {
      cleanup();
      resolve(video);
    };
    const onErr = () => {
      cleanup();
      reject(new Error('No se pudo cargar el vídeo para extraer fotogramas.'));
    };
    const cleanup = () => {
      video.removeEventListener('loadedmetadata', onLoaded);
      video.removeEventListener('error', onErr);
    };
    video.addEventListener('loadedmetadata', onLoaded, { once: true });
    video.addEventListener('error', onErr, { once: true });
    video.src = videoUrl;
    video.load();
  });
}

export function computeContactSheetTimestamps(
  timestamps: number[],
  tileFrameIndices: number[]
): Array<{ frameIdx: number; absSec: number; relSec: number }> {
  const t0 = timestamps[0] ?? 0;
  return tileFrameIndices.slice(0, 12).map((fIdx) => {
    const absSec = timestamps[fIdx] ?? t0;
    const relSec = Math.max(0, absSec - t0);
    return { frameIdx: fIdx, absSec, relSec };
  });
}

export function computeLocalSamplingIndices(
  totalFrames: number,
  timestamps: number[],
  repetitionsSummary: Array<{ start_sec?: number; end_sec?: number; start_time?: number; end_time?: number }>,
  customWindow?: [number, number] | null,
  hasPrimaryPerson?: boolean[]
): number[] {
  if (totalFrames <= 0) return new Array(12).fill(0);

  let startIdx = 0;
  let endIdx = totalFrames - 1;

  if (customWindow) {
    startIdx = Math.max(0, Math.min(totalFrames - 1, customWindow[0]));
    endIdx = Math.max(startIdx, Math.min(totalFrames - 1, customWindow[1]));
  } else if (repetitionsSummary.length >= 1 && timestamps.length === totalFrames) {
    const t0 = timestamps[0] || 0;
    const clipDur = Math.max(0, timestamps[totalFrames - 1] - t0);
    const med = repetitionsSummary[Math.floor(repetitionsSummary.length / 2)];
    const rStart = Number(med.start_sec ?? med.start_time ?? 0);
    const rEnd = Number(med.end_sec ?? med.end_time ?? clipDur);
    const winStart = Math.max(0, rStart);
    const winEnd = Math.min(clipDur, rEnd);

    let bestS = 0;
    let bestE = totalFrames - 1;
    let diffS = Infinity;
    let diffE = Infinity;
    for (let i = 0; i < totalFrames; i++) {
      const rel = timestamps[i] - t0;
      if (Math.abs(rel - winStart) < diffS) {
        diffS = Math.abs(rel - winStart);
        bestS = i;
      }
      if (Math.abs(rel - winEnd) < diffE) {
        diffE = Math.abs(rel - winEnd);
        bestE = i;
      }
    }
    startIdx = bestS;
    endIdx = Math.max(bestS, bestE);
  } else {
    startIdx = Math.round(0.15 * Math.max(0, totalFrames - 1));
    endIdx = Math.round(0.90 * Math.max(0, totalFrames - 1));
  }

  // Strictly filter to frames where hasPrimaryPerson[i] === true when mask is provided
  if (hasPrimaryPerson && hasPrimaryPerson.length === totalFrames) {
    const validInWindow: number[] = [];
    for (let i = startIdx; i <= endIdx; i++) {
      if (hasPrimaryPerson[i]) validInWindow.push(i);
    }
    const validPool =
      validInWindow.length >= 2
        ? validInWindow
        : hasPrimaryPerson.map((ok, i) => (ok ? i : -1)).filter((i) => i >= 0);

    if (validPool.length > 0) {
      const out: number[] = [];
      for (let k = 0; k < 12; k++) {
        const pick = validPool[Math.round((k / 11) * (validPool.length - 1))];
        out.push(pick);
      }
      return out;
    }
  }

  if (endIdx === startIdx) return new Array(12).fill(startIdx);
  const out: number[] = [];
  for (let k = 0; k < 12; k++) {
    out.push(Math.max(0, Math.min(totalFrames - 1, Math.round(startIdx + (k / 11) * (endIdx - startIdx)))));
  }
  return out;
}

export async function extractContactSheet4x3(
  videoUrl: string,
  timestamps: number[],
  tileFrameIndices: number[],
  targetWidth: number = 1024,
  jpegQuality: number = 0.78
): Promise<ContactSheetResult> {
  const video = await openVideoForExtraction(videoUrl);
  try {
    const vw = video.videoWidth || 480;
    const vh = video.videoHeight || 640;
    const cellW = Math.floor(targetWidth / 4);
    const cellH = Math.max(48, Math.round((cellW * vh) / Math.max(1, vw)));

    const canvas = document.createElement('canvas');
    canvas.width = cellW * 4;
    canvas.height = cellH * 3;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('Canvas 2D no disponible.');

    const mappedTimes = computeContactSheetTimestamps(timestamps, tileFrameIndices);
    const tileTimestampsSec: number[] = [];

    for (let i = 0; i < 12; i++) {
      const entry = mappedTimes[i] ?? { frameIdx: 0, absSec: timestamps[0] || 0, relSec: 0 };
      tileTimestampsSec.push(Number(entry.relSec.toFixed(2)));

      await seekVideoForFrame(video, entry.absSec);
      const col = i % 4;
      const row = Math.floor(i / 4);
      const x = col * cellW;
      const y = row * cellH;
      ctx.drawImage(video, x, y, cellW, cellH);

      // High-contrast #i + XX.Xs badge in top-left corner
      const label = `#${i} ${entry.relSec.toFixed(1)}s`;
      ctx.font = 'bold 14px monospace';
      const tw = ctx.measureText(label).width;
      ctx.fillStyle = 'rgba(2, 6, 23, 0.88)';
      ctx.fillRect(x + 4, y + 4, tw + 12, 22);
      ctx.strokeStyle = '#38BDF8';
      ctx.lineWidth = 1;
      ctx.strokeRect(x + 4, y + 4, tw + 12, 22);
      ctx.fillStyle = '#F8FAFC';
      ctx.fillText(label, x + 10, y + 20);
    }

    const dataUrl = canvas.toDataURL('image/jpeg', jpegQuality);
    const contactSheetBase64 = dataUrl.split(',')[1] || '';
    return { contactSheetBase64, tileFrameIndices, tileTimestampsSec };
  } finally {
    video.src = '';
  }
}

export async function extractCleanHdFrame(
  videoUrl: string,
  absTimestampSec: number,
  maxLongEdge: number = 720,
  jpegQuality: number = 0.85
): Promise<string> {
  const video = await openVideoForExtraction(videoUrl);
  try {
    await seekVideoForFrame(video, absTimestampSec);
    const vw = video.videoWidth || 480;
    const vh = video.videoHeight || 640;
    const longEdge = Math.max(vw, vh);
    const scale = longEdge > maxLongEdge ? maxLongEdge / longEdge : 1;
    const outW = Math.max(32, Math.round(vw * scale));
    const outH = Math.max(32, Math.round(vh * scale));

    const canvas = document.createElement('canvas');
    canvas.width = outW;
    canvas.height = outH;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('Canvas 2D no disponible.');
    ctx.drawImage(video, 0, 0, outW, outH);

    const dataUrl = canvas.toDataURL('image/jpeg', jpegQuality);
    return dataUrl.split(',')[1] || '';
  } finally {
    video.src = '';
  }
}
