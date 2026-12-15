import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PoseLandmarkFrame } from '../services/localRepCounter';

const { mockRunLocalPoseExtraction, mockExtractContactSheet, mockExtractHdFrame } = vi.hoisted(() => ({
  mockRunLocalPoseExtraction: vi.fn(),
  mockExtractContactSheet: vi.fn(),
  mockExtractHdFrame: vi.fn(),
}));

vi.mock('../services/localPoseEngine', () => ({
  runLocalPoseExtraction: mockRunLocalPoseExtraction,
}));

vi.mock('../services/localFrameExtractor', async () => {
  const actual = await vi.importActual<typeof import('../services/localFrameExtractor')>(
    '../services/localFrameExtractor'
  );
  return {
    ...actual,
    extractContactSheet4x3: mockExtractContactSheet,
    extractCleanHdFrame: mockExtractHdFrame,
  };
});

import {
  applyLeverGeometricGuards,
  runHybridVideoAnalysis,
} from '../services/videoAnalysisClient';

function buildHipThrustFrames(count = 60): PoseLandmarkFrame[] {
  const frames: PoseLandmarkFrame[] = [];
  for (let i = 0; i < count; i++) {
    const t = i / 15;
    // 2 cycles: hipY goes 0.65 (bottom) -> 0.40 (lockout) -> 0.65
    const wave = 0.5 * (1 - Math.cos((2 * Math.PI * i) / 30));
    const hipY = 0.65 - wave * 0.25;
    frames.push({
      timeSec: t,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.36, y: 0.42, score: 0.9 },
        elbow: { x: 0.38, y: 0.48, score: 0.85 },
        wrist: { x: 0.42, y: 0.52, score: 0.85 },
        hip: { x: 0.52, y: hipY, score: 0.95 },
        knee: { x: 0.68, y: 0.44, score: 0.95 },
        ankle: { x: 0.69, y: 0.68, score: 0.9 },
      },
    });
  }
  return frames;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

describe('videoAnalysisClient', () => {
  it('applies RDL geometric guards (hip_y < knee_y, wrist.x priority, d_hip > d_knee)', () => {
    const mpFrame: PoseLandmarkFrame = {
      timeSec: 1.0,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.46, y: 0.40, score: 0.9 },
        elbow: { x: 0.46, y: 0.52, score: 0.9 },
        wrist: { x: 0.45, y: 0.64, score: 0.92 },
        hip: { x: 0.63, y: 0.49, score: 0.85 },
        knee: { x: 0.51, y: 0.71, score: 0.9 },
        ankle: { x: 0.52, y: 0.89, score: 0.9 },
      },
    };

    // Inverted hip_y > knee_y and bad load_point.x (shifted to head/edge 250 instead of wrist 450)
    const guarded = applyLeverGeometricGuards(
      {
        load_point: { x: 250, y: 640 },
        hip_joint: { x: 470, y: 760 },
        knee_joint: { x: 510, y: 690 },
        moment_arm_split: [
          { label: 'Cadera', pct: 40 },
          { label: 'Rodilla', pct: 60 },
        ],
      },
      mpFrame,
      'hip_hinge',
      true
    );

    expect(guarded.anchors.load_point.x).toBe(450);
    expect(guarded.anchors.hip_joint!.y).toBeLessThan(guarded.anchors.knee_joint!.y);
    expect(
      Math.abs(guarded.anchors.hip_joint!.x - guarded.anchors.load_point.x)
    ).toBeGreaterThan(
      Math.abs(guarded.anchors.knee_joint!.x - guarded.anchors.load_point.x)
    );
  });

  it('overrides inverted Hip Thrust VLM keyframes using hip_y[stretch] > hip_y[peak] + 0.06', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');
    vi.stubEnv('VITE_VLM_CLIENT_TOKEN', 'secret-token');

    const frames = buildHipThrustFrames(60);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      poseLatencyMs: 320,
    });
    mockExtractContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55],
      tileTimestampsSec: [0, 0.33, 0.67, 1, 1.33, 1.67, 2, 2.33, 2.67, 3, 3.33, 3.67],
    });
    mockExtractHdFrame.mockResolvedValue('ZmFrZV9oZA==');

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/v1/select-keyframes')) {
        // Deliberately return inverted tiles: tile 3 (idx 15 = lockout top, hipY=0.40) as stretch,
        // tile 0 (idx 0 = bottom, hipY=0.65) as peak!
        return new Response(
          JSON.stringify({
            data: {
              scene_valid: true,
              invalid_reason: null,
              stretch_tile_idx: 3,
              peak_tile_idx: 0,
              camera_view: 'lateral',
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 420,
          }),
          { status: 200 }
        );
      }
      return new Response(
        JSON.stringify({
          data: {
            detected_equipment: 'barra',
            knee_angle_bottom: 90,
            knee_angle_lockout: 90,
            moment_arm_applicable: false,
            stretch_alignment: { status: 'optimal', clinical_note: 'Fondo correcto.' },
            peak_alignment: { status: 'optimal', clinical_note: 'Bloqueo 90°.' },
            stretch_lever: { load_point: { x: 500, y: 600 }, tension_minimal: false },
            peak_lever: { load_point: { x: 500, y: 400 }, tension_minimal: false },
            primary_muscle: 'Glúteo Mayor',
            limiting_factor_reason: 'Pico de tensión en bloqueo.',
            synergists: [{ muscle_name: 'Isquiosurales', effective_set_credit: 0.3 }],
            actionable_adjustments: [],
            technique_cues: [],
          },
          providerUsed: 'google_ai_studio',
          modelUsed: 'gemini-3.5-flash-lite',
          latencyMs: 510,
        }),
        { status: 200 }
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'hip_thrust',
        exerciseName: 'Hip Thrust',
        targetMuscle: 'Glúteo Mayor',
        loadType: 'free_weight',
      },
      'test-ht-1',
      { range: { startTime: 0, endTime: 4 }, videoUrl: 'blob:fake-ht' }
    );

    expect(res.total_reps).toBe(2);
    expect(res.moment_arm_applicable).toBe(false);
    // Inverted VLM stretchIdx (15, hipY=0.40) must be overridden so stretch hipY > peak hipY
    const stretchIdx = res.radiography!.stretch_frame_idx;
    const peakIdx = res.radiography!.peak_frame_idx;
    expect(frames[stretchIdx].joints.hip.y).toBeGreaterThan(frames[peakIdx].joints.hip.y);
  });

  it('falls back gracefully to local VBT/RIR when Worker fails on network error', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildHipThrustFrames(60);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'CPU',
      poseLatencyMs: 280,
    });
    mockExtractContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55],
      tileTimestampsSec: [0, 0.33, 0.67, 1, 1.33, 1.67, 2, 2.33, 2.67, 3, 3.33, 3.67],
    });
    mockExtractHdFrame.mockResolvedValue('ZmFrZV9oZA==');
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Network offline')));

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'hip_thrust',
        exerciseName: 'Hip Thrust',
        targetMuscle: 'Glúteo Mayor',
        loadType: 'free_weight',
      },
      'test-offline',
      { range: { startTime: 0, endTime: 4 }, videoUrl: 'blob:fake-offline' }
    );

    expect(res.total_reps).toBe(2);
    expect(res.vlm_used).toBe(false);
    expect(res.vlm_mode).toBe('fallback');
    expect(res.vlm_error).toContain('Network offline');
    expect(res.intensity_audit?.reps_completed).toBe(2);
  });
});
