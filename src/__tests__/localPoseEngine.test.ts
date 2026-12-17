import { describe, expect, it, vi } from 'vitest';

const { createPose, createObj, forVisionTasks } = vi.hoisted(() => ({
  createPose: vi.fn(async () => ({ detectForVideo: vi.fn() })),
  createObj: vi.fn(async () => ({ detectForVideo: vi.fn() })),
  forVisionTasks: vi.fn(async () => ({ wasm: true })),
}));

vi.mock('@mediapipe/tasks-vision', () => ({
  FilesetResolver: { forVisionTasks },
  PoseLandmarker: { createFromOptions: createPose },
  ObjectDetector: { createFromOptions: createObj },
}));

import {
  computeSquareLetterbox,
  evaluatePersonDetectionHeight,
  getObjectDetector,
  getPoseLandmarker,
  interpolatePrimaryPersonMask,
  resetLocalDetectorSingletonsForTests,
  unpadSquareLandmark,
} from '../services/localPoseEngine';
import {
  computeContactSheetTimestamps,
  computeLocalSamplingIndices,
} from '../services/localFrameExtractor';

describe('localPoseEngine (256x256 square letterbox & 8fps budget)', () => {
  it('exact round-trip unpadding for 9:16 portrait video (720x1280)', () => {
    const lb = computeSquareLetterbox(720, 1280, 256);
    expect(lb.drawW).toBe(144);
    expect(lb.drawH).toBe(256);
    expect(lb.padX).toBe(56);
    expect(lb.padY).toBe(0);

    // Center of video (0.5, 0.5) -> center of square (0.5, 0.5)
    const center = unpadSquareLandmark(0.5, 0.5, lb);
    expect(center.x).toBeCloseTo(0.5, 4);
    expect(center.y).toBeCloseTo(0.5, 4);

    // Left edge of actual video inside 256x256 square is at x = 56/256
    const leftEdge = unpadSquareLandmark(56 / 256, 0.25, lb);
    expect(leftEdge.x).toBeCloseTo(0, 4);
    expect(leftEdge.y).toBeCloseTo(0.25, 4);

    // Right edge of actual video inside 256x256 square is at x = (56+144)/256 = 200/256
    const rightEdge = unpadSquareLandmark(200 / 256, 0.75, lb);
    expect(rightEdge.x).toBeCloseTo(1, 4);
    expect(rightEdge.y).toBeCloseTo(0.75, 4);
  });

  it('exact round-trip unpadding for 16:9 landscape video (1920x1080)', () => {
    const lb = computeSquareLetterbox(1920, 1080, 256);
    expect(lb.drawW).toBe(256);
    expect(lb.drawH).toBe(144);
    expect(lb.padX).toBe(0);
    expect(lb.padY).toBe(56);

    const topEdge = unpadSquareLandmark(0.3, 56 / 256, lb);
    expect(topEdge.x).toBeCloseTo(0.3, 4);
    expect(topEdge.y).toBeCloseTo(0, 4);

    const bottomEdge = unpadSquareLandmark(0.8, 200 / 256, lb);
    expect(bottomEdge.x).toBeCloseTo(0.8, 4);
    expect(bottomEdge.y).toBeCloseTo(1, 4);
  });

  it('filters Contact Sheet strictly to hasPrimaryPerson frames (20s-30s) when first 15s are empty bench with towel', () => {
    // 30s at 2 fps -> 60 frames: 0..39 empty (0..19.5s), 40..59 athlete present (20..29.5s)
    const timestamps = Array.from({ length: 60 }, (_, i) => i * 0.5);
    const sampled = [
      { idx: 0, hasPerson: evaluatePersonDetectionHeight([], 256, 0.22) }, // false
      { idx: 20, hasPerson: evaluatePersonDetectionHeight([{ boundingBox: { height: 30 } }], 256, 0.22) }, // small background < 56.3px -> false
      { idx: 44, hasPerson: evaluatePersonDetectionHeight([{ boundingBox: { height: 140 } }], 256, 0.22) }, // primary -> true
      { idx: 56, hasPerson: evaluatePersonDetectionHeight([{ boundingBox: { height: 145 } }], 256, 0.22) }, // primary -> true
    ];
    const mask = interpolatePrimaryPersonMask(60, sampled);
    expect(mask[0]).toBe(false);
    expect(mask[20]).toBe(false);
    expect(mask[44]).toBe(true);

    const tiles = computeLocalSamplingIndices(60, timestamps, [], null, mask);
    expect(tiles).toHaveLength(12);
    for (const idx of tiles) {
      expect(mask[idx]).toBe(true);
      expect(timestamps[idx]).toBeGreaterThanOrEqual(16);
    }
  });

  it('preserves trimStart offset in computeContactSheetTimestamps (absSec = trimStart + relSec)', () => {
    const trimStart = 12.5;
    const timestamps = Array.from({ length: 20 }, (_, i) => trimStart + i * 0.5);
    const mapped = computeContactSheetTimestamps(timestamps, [0, 2, 4, 6, 8, 10, 12, 14, 16, 17, 18, 19]);
    expect(mapped[0].absSec).toBeCloseTo(12.5, 4);
    expect(mapped[0].relSec).toBeCloseTo(0, 4);
    expect(mapped[11].absSec).toBeCloseTo(22.0, 4);
    expect(mapped[11].relSec).toBeCloseTo(9.5, 4);
  });

  it('reuses singleton promises for getPoseLandmarker and getObjectDetector across consecutive calls', async () => {
    resetLocalDetectorSingletonsForTests();
    createPose.mockClear();
    createObj.mockClear();
    forVisionTasks.mockClear();

    const [p1, p2] = await Promise.all([getPoseLandmarker(), getPoseLandmarker()]);
    const p3 = await getPoseLandmarker();
    expect(p1).toBe(p2);
    expect(p2).toBe(p3);
    expect(createPose).toHaveBeenCalledTimes(1);

    const [o1, o2] = await Promise.all([getObjectDetector(), getObjectDetector()]);
    const o3 = await getObjectDetector();
    expect(o1).toBe(o2);
    expect(o2).toBe(o3);
    expect(createObj).toHaveBeenCalledTimes(1);

    resetLocalDetectorSingletonsForTests();
  });
});
