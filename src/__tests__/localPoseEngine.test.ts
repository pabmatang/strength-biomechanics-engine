import { describe, expect, it } from 'vitest';
import { computeSquareLetterbox, unpadSquareLandmark } from '../services/localPoseEngine';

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
});
