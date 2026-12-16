import { describe, expect, it } from 'vitest';
import {
  mapCrop100ToOrig1000,
  mapOrig1000ToCrop100,
  type CropRect,
} from '../services/visualAgentCanvas';

describe('visualAgentCanvas bidirectional cropRect mapping', () => {
  it('maps crop [0..100] -> original [0..1000] and back with < 0.5 tolerance', () => {
    const cropRect: CropRect = { x: 0.15, y: 0.10, w: 0.60, h: 0.75 };
    const cropPt = { x: 42.5, y: 63.2 };

    const orig1000 = mapCrop100ToOrig1000(cropPt, cropRect);
    // Expected: x = (0.15 + 0.425 * 0.60) * 1000 = 405.0
    //           y = (0.10 + 0.632 * 0.75) * 1000 = 574.0
    expect(Math.abs(orig1000.x - 405.0)).toBeLessThan(0.5);
    expect(Math.abs(orig1000.y - 574.0)).toBeLessThan(0.5);

    const roundTrip = mapOrig1000ToCrop100(orig1000, cropRect);
    expect(Math.abs(roundTrip.x - cropPt.x)).toBeLessThan(0.5);
    expect(Math.abs(roundTrip.y - cropPt.y)).toBeLessThan(0.5);
  });
});
