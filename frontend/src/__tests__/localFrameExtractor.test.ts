import { describe, expect, it } from 'vitest';
import {
  computeContactSheetTimestamps,
  lookupCapturedFrameForTimestamp,
} from '../services/localFrameExtractor';
import type { CapturedVideoFrame } from '../services/localPoseEngine';

describe('localFrameExtractor (WebCodecs buffer sync & trimStart)', () => {
  it('selects the exact buffered frame at trimStart + relSec (10s + 8.4s = 18.4s) without double-adding trimStart', () => {
    const trimStart = 10.0;
    const timestamps = Array.from({ length: 40 }, (_, i) => trimStart + i * 0.4); // 10.0s .. 25.6s
    const capturedFrames: CapturedVideoFrame[] = timestamps.map((t, idx) => ({
      frameIdx: idx,
      timestampSec: t,
      jpegBase64: `frame_at_${t.toFixed(1)}`,
      width: 480,
      height: 720,
    }));

    // relSec = 8.4s corresponds to index 21 -> absSec = 18.4s
    const mapped = computeContactSheetTimestamps(timestamps, [0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30, 39]);
    const entry = mapped[7];
    expect(entry.relSec).toBeCloseTo(8.4, 2);
    expect(entry.absSec).toBeCloseTo(18.4, 2);

    const buf = lookupCapturedFrameForTimestamp(capturedFrames, entry.absSec);
    expect(buf).not.toBeNull();
    expect(buf?.timestampSec).toBeCloseTo(18.4, 2);
    expect(buf?.jpegBase64).toBe('frame_at_18.4');
  });
});
