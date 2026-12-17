import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  callVlmWithFallback,
  clearModelCooldownsForTests,
  stripDataUriPrefix,
  type RouterEnv,
} from '../src/router';
import workerHandler from '../src/index';
import {
  applyClinicalRulesPostProcess,
  KeyframeSelectionSchema,
  sanitizeSpanishClinicalText,
  TechniqueAuditSchema,
  VerifyAnchorsSchema,
  type TechniqueAudit,
} from '../src/schemas';
import { buildTechniqueAuditPrompt } from '../src/prompts';

afterEach(() => {
  vi.restoreAllMocks();
  clearModelCooldownsForTests();
});

describe('VLM multi-provider cascade router', () => {
  it('cascades on 429 from gemini-3.5-flash-lite -> gemini-3.1-flash-lite -> openrouter -> cloudflare_workers_ai', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('gemini-3.5-flash-lite')) {
        return new Response('Rate limited', { status: 429 });
      }
      if (url.includes('gemini-3.1-flash-lite')) {
        return new Response('Rate limited', { status: 429 });
      }
      if (url.includes('gemini-2.5-flash-lite') || url.includes('gemini-2.5-flash') || url.includes('gemini-2.0-flash')) {
        return new Response('Rate limited', { status: 429 });
      }
      if (url.includes('openrouter.ai')) {
        return new Response('Upstream busy', { status: 503 });
      }
      return new Response('Unexpected URL', { status: 500 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const aiRunMock = vi.fn(async () => ({
      response: JSON.stringify({
        scene_valid: true,
        invalid_reason: null,
        stretch_tile_idx: 3,
        peak_tile_idx: 7,
        camera_view: 'lateral',
      }),
    }));

    const env: RouterEnv = {
      GEMINI_API_KEY: 'test-gemini',
      OPENROUTER_API_KEY: 'test-or',
      AI: { run: aiRunMock },
    };

    const res = await callVlmWithFallback({
      env,
      prompt: 'Select keyframes',
      imagesBase64: ['ZmFrZQ=='],
      schema: KeyframeSelectionSchema,
    });

    expect(res.providerUsed).toBe('cloudflare_workers_ai');
    expect(res.data.stretch_tile_idx).toBe(3);
    expect(res.data.peak_tile_idx).toBe(7);
    expect(res.fallbackChainErrors).toHaveLength(6);
    expect(fetchMock).toHaveBeenCalledTimes(6);
    expect(aiRunMock).toHaveBeenCalledTimes(1);
  });

  it('guarantees stretch_tile_idx !== peak_tile_idx when scene_valid is true', () => {
    const parsed = KeyframeSelectionSchema.parse({
      scene_valid: true,
      stretch_tile_idx: 5,
      peak_tile_idx: 5,
      camera_view: 'lateral',
    });
    expect(parsed.stretch_tile_idx).not.toBe(parsed.peak_tile_idx);
  });
});

function makeBaseTechniqueAudit(overrides?: Partial<TechniqueAudit>): TechniqueAudit {
  return TechniqueAuditSchema.parse({
    facing_direction: 'left',
    occluded_parts: [],
    visual_reasoning: 'Mira a la izquierda; barra en X=42; cadera en X=66.',
    stretch_anchors: {
      load_point: { x: 42, y: 66 },
      hip_joint: { x: 66, y: 46 },
      knee_joint: { x: 50, y: 70 },
      tension_minimal: false,
    },
    peak_anchors: {
      load_point: { x: 49, y: 54 },
      hip_joint: { x: 51, y: 48 },
      knee_joint: { x: 50, y: 70 },
      tension_minimal: true,
    },
    angles: {
      stretch: { hip_angle: 70, knee_angle: 165, torso_inclination: 80 },
      peak: { hip_angle: 175, knee_angle: 175, torso_inclination: 3 },
    },
    alignment_status: { stretch: 'optimal', peak: 'optimal' },
    clinical_notes: { stretch: 'Buena bisagra.', peak: 'Bloqueo limpio.' },
    primary_muscle: 'Isquiosurales (Femoral)',
    synergists: [
      { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.4 },
      { muscle_name: 'Glúteo Mayor', effective_set_credit: 0.45 },
    ],
    cues: [],
    moment_arm_applicable: true,
    moment_arm_assessment: 'Alta demanda en cadera.',
    ...overrides,
  });
}

describe('TechniqueAuditSchema spatial ordering & clinical rules', () => {
  it('declares facing_direction, occluded_parts, visual_reasoning before anchors', () => {
    const keys = Object.keys(TechniqueAuditSchema.shape);
    expect(keys.indexOf('facing_direction')).toBeLessThan(keys.indexOf('stretch_anchors'));
    expect(keys.indexOf('occluded_parts')).toBeLessThan(keys.indexOf('stretch_anchors'));
    expect(keys.indexOf('visual_reasoning')).toBeLessThan(keys.indexOf('stretch_anchors'));
  });

  it('sets Glúteo Mayor for RDL at 140° and Isquiosurales at 165°, deduping synergists', () => {
    const rdl140 = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: null, shoulder_abduction: null, hip_angle: 70, knee_angle: 140, torso_inclination: 75, narrow_grip_detected: false },
          peak: { elbow_angle: null, shoulder_abduction: null, hip_angle: 175, knee_angle: 174, torso_inclination: 4, narrow_grip_detected: false },
        },
      }),
      'romanian_deadlift',
      'Peso Muerto Rumano'
    );
    expect(rdl140.moment_arm_applicable).toBe(true);
    expect(rdl140.primary_muscle).toBe('Glúteo Mayor');
    expect(rdl140.synergists.some((s) => s.muscle_name.toLowerCase().includes('glúteo'))).toBe(false);

    const rdl165 = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit(),
      'romanian_deadlift',
      'Peso Muerto Rumano'
    );
    expect(rdl165.primary_muscle).toBe('Isquiosurales (Femoral)');
    expect(rdl165.synergists.some((s) => s.muscle_name.toLowerCase().includes('isquios'))).toBe(false);
  });

  it('sets moment_arm_applicable=false and knee-angle rules for Hip Thrust', () => {
    const htClosed = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: null, shoulder_abduction: null, hip_angle: 110, knee_angle: 76, torso_inclination: 20, narrow_grip_detected: false },
          peak: { elbow_angle: null, shoulder_abduction: null, hip_angle: 176, knee_angle: 76, torso_inclination: 0, narrow_grip_detected: false },
        },
      }),
      'hip_thrust',
      'Hip Thrust en Barra'
    );
    expect(htClosed.moment_arm_applicable).toBe(false);
    expect(htClosed.primary_muscle).toBe('Glúteo Mayor');
    expect(htClosed.alignment_status.peak).toBe('caution');
    expect(htClosed.peak_anchors.tension_minimal).toBe(false);
    expect(htClosed.synergists.find((s) => s.muscle_name.includes('Cuádriceps'))?.effective_set_credit).toBe(0.5);
  });

  it('supports universal force_mode, force_origin, wrist_joint and VerifyAnchorsSchema', () => {
    const rowAudit = TechniqueAuditSchema.parse({
      facing_direction: 'right',
      occluded_parts: [],
      visual_reasoning: 'Remo en máquina con tracción horizontal hacia el codo.',
      stretch_anchors: {
        load_point: { x: 75, y: 50 },
        force_mode: 'directed_axis',
        force_origin: { x: 25, y: 48 },
        shoulder_joint: { x: 48, y: 42 },
        elbow_joint: { x: 64, y: 50 },
        wrist_joint: { x: 75, y: 50 },
        tension_minimal: false,
      },
      peak_anchors: {
        load_point: { x: 58, y: 52 },
        force_mode: 'directed_axis',
        force_origin: { x: 22, y: 50 },
        shoulder_joint: { x: 46, y: 42 },
        elbow_joint: { x: 40, y: 55 },
        wrist_joint: { x: 58, y: 52 },
        tension_minimal: false,
      },
      angles: {
        stretch: { elbow_angle: 160, shoulder_abduction: 35, torso_inclination: 20 },
        peak: { elbow_angle: 78, shoulder_abduction: 30, torso_inclination: 18 },
      },
      alignment_status: { stretch: 'optimal', peak: 'optimal' },
      clinical_notes: { stretch: 'Buen estiramiento.', peak: 'Retracción completa.' },
      primary_muscle: 'Espalda Alta',
      synergists: [{ muscle_name: 'Bíceps Braquial', effective_set_credit: 0.25 }],
      cues: [],
      moment_arm_applicable: true,
      moment_arm_assessment: 'Vector horizontal alineado al codo.',
    });
    expect(rowAudit.stretch_anchors.force_mode).toBe('directed_axis');
    expect(rowAudit.stretch_anchors.force_origin).toEqual({ x: 25, y: 48 });
    expect(rowAudit.peak_anchors.wrist_joint).toEqual({ x: 58, y: 52 });

    const verify = VerifyAnchorsSchema.parse({
      all_accurate: false,
      correction_note: 'Ajustado hombro y codo en estiramiento.',
      stretch_corrections: {
        shoulder_joint: { x: 49, y: 43 },
        elbow_joint: { x: 65, y: 51 },
      },
      peak_corrections: null,
    });
    expect(verify.all_accurate).toBe(false);
    expect(verify.stretch_corrections?.shoulder_joint).toEqual({ x: 49, y: 43 });
    expect(verify.peak_corrections).toEqual({});
  });

  it('stripDataUriPrefix strips data:image/jpeg;base64, and whitespace in /v1/verify-anchors before Gemini payload', async () => {
    const cleaned = stripDataUriPrefix('  data:image/jpeg;base64,QUJD\nREVG  ');
    expect(cleaned.mimeType).toBe('image/jpeg');
    expect(cleaned.data).toBe('QUJDREVG');

    let capturedInlineData = '';
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const bodyObj = JSON.parse(String(init?.body || '{}'));
      capturedInlineData = bodyObj?.contents?.[0]?.parts?.[1]?.inline_data?.data || '';
      return new Response(
        JSON.stringify({
          candidates: [
            {
              content: {
                parts: [
                  {
                    text: JSON.stringify({
                      all_accurate: true,
                      correction_note: '',
                      stretch_corrections: {},
                      peak_corrections: {},
                    }),
                  },
                ],
              },
            },
          ],
        }),
        { status: 200 }
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const fakeB64 = 'A'.repeat(64);
    const req = new Request('https://mia-vlm-proxy.example.workers.dev/v1/verify-anchors', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        combinedAnnotatedBase64: `data:image/jpeg;base64,${fakeB64}\n`,
        exerciseFamily: 'pull',
        facingDirection: 'right',
        stretchAnchors: { load_point: { x: 75, y: 50 } },
        peakAnchors: { load_point: { x: 55, y: 50 } },
      }),
    });

    const resp = await workerHandler.fetch(req, { GEMINI_API_KEY: 'test-gemini' });
    expect(resp.status).toBe(200);
    expect(capturedInlineData).toBe(fakeB64);
    expect(capturedInlineData.startsWith('data:')).toBe(false);
  });

  it('classifies row_machine dynamically: shoulder_abduction 42° -> Dorsal Ancho, 68° -> Espalda Alta', () => {
    const closeRow = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: 162, shoulder_abduction: 40, hip_angle: null, knee_angle: null, torso_inclination: 15, narrow_grip_detected: false },
          peak: { elbow_angle: 74, shoulder_abduction: 42, hip_angle: null, knee_angle: null, torso_inclination: 15, narrow_grip_detected: false },
        },
        primary_muscle: 'Espalda Alta',
      }),
      'row_machine',
      'Technogym Pure Strength Row'
    );
    expect(closeRow.row_grip_profile).toBe('close_lat');
    expect(closeRow.primary_muscle).toBe('Dorsal Ancho');
    expect(closeRow.synergists.some((s) => s.muscle_name.includes('Espalda Alta'))).toBe(true);
    expect(closeRow.synergists.some((s) => s.muscle_name.includes('Deltoides Posterior'))).toBe(true);

    const wideRow = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: 160, shoulder_abduction: 65, hip_angle: null, knee_angle: null, torso_inclination: 15, narrow_grip_detected: false },
          peak: { elbow_angle: 82, shoulder_abduction: 68, hip_angle: null, knee_angle: null, torso_inclination: 15, narrow_grip_detected: false },
        },
        primary_muscle: 'Dorsal Ancho',
      }),
      'row_machine',
      'Technogym Pure Strength Row'
    );
    expect(wideRow.row_grip_profile).toBe('wide_upper_back');
    expect(wideRow.primary_muscle).toBe('Espalda Alta (Trapecio y Deltoides Posterior)');
    expect(wideRow.synergists.some((s) => s.muscle_name.includes('Dorsal Ancho'))).toBe(true);
  });

  it('classifies RDL at 154° as Glúteo Mayor and Conventional Deadlift at 118° as Cuádriceps', () => {
    const rdl154 = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: null, shoulder_abduction: null, hip_angle: 72, knee_angle: 154, torso_inclination: 75, narrow_grip_detected: false },
          peak: { elbow_angle: null, shoulder_abduction: null, hip_angle: 175, knee_angle: 174, torso_inclination: 4, narrow_grip_detected: false },
        },
        primary_muscle: 'Isquiosurales (Femoral)',
      }),
      'romanian_deadlift',
      'Peso Muerto Rumano'
    );
    expect(rdl154.primary_muscle).toBe('Glúteo Mayor');
    expect(rdl154.synergists.some((s) => s.muscle_name.includes('Isquios'))).toBe(true);

    const dl118 = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: null, shoulder_abduction: null, hip_angle: 68, knee_angle: 118, torso_inclination: 52, narrow_grip_detected: false },
          peak: { elbow_angle: null, shoulder_abduction: null, hip_angle: 176, knee_angle: 175, torso_inclination: 3, narrow_grip_detected: false },
        },
        primary_muscle: 'Isquiosurales (Femoral)',
      }),
      'deadlift',
      'Peso Muerto Convencional'
    );
    expect(dl118.primary_muscle).toBe('Cuádriceps');
    expect(dl118.synergists.some((s) => s.muscle_name.includes('Glúteo'))).toBe(true);
  });

  it('sanitizeSpanishClinicalText fixes VLM typos like alcohólicamente -> anatómicamente', () => {
    expect(sanitizeSpanishClinicalText('Codo alcohólicamente alineado.')).toBe(
      'Codo anatómicamente alineado.'
    );
    expect(sanitizeSpanishClinicalText('Good humeral alignment en el press.')).toBe(
      'Buena alineación humeral en el press.'
    );

    const parsedVerify = VerifyAnchorsSchema.parse({
      all_accurate: false,
      correction_note: 'Punto alcohólicamente centrado en la articulación.',
      stretch_corrections: {},
      peak_corrections: {},
    });
    expect(parsedVerify.correction_note).toBe(
      'Punto anatómicamente centrado en la articulación.'
    );
  });

  it('t_bar_row sets primary_muscle=Espalda Alta and boosts Dorsal Ancho credit on neutral/semi_pronated grip vs pronated', () => {
    const pronated = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        t_bar_grip: 'pronated',
        angles: {
          stretch: { elbow_angle: 162, shoulder_abduction: 62, hip_angle: null, knee_angle: null, torso_inclination: 45, narrow_grip_detected: false },
          peak: { elbow_angle: 80, shoulder_abduction: 64, hip_angle: null, knee_angle: null, torso_inclination: 45, narrow_grip_detected: false },
        },
        primary_muscle: 'Dorsal Ancho',
      }),
      't_bar_row',
      'Remo en T'
    );
    const neutral = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        t_bar_grip: 'neutral',
        angles: {
          stretch: { elbow_angle: 162, shoulder_abduction: 36, hip_angle: null, knee_angle: null, torso_inclination: 45, narrow_grip_detected: false },
          peak: { elbow_angle: 78, shoulder_abduction: 38, hip_angle: null, knee_angle: null, torso_inclination: 45, narrow_grip_detected: false },
        },
        primary_muscle: 'Dorsal Ancho',
      }),
      't_bar_row',
      'Remo en T'
    );

    expect(pronated.primary_muscle).toBe('Espalda Alta');
    expect(neutral.primary_muscle).toBe('Espalda Alta');
    const pronatedLat = pronated.synergists.find((s) => s.muscle_name === 'Dorsal Ancho')?.effective_set_credit ?? 0;
    const neutralLat = neutral.synergists.find((s) => s.muscle_name === 'Dorsal Ancho')?.effective_set_credit ?? 0;
    expect(neutralLat).toBeGreaterThan(pronatedLat);
  });

  it('hip_abduction sets primary_muscle=Glúteo Medio and includes Glúteo Mayor & TFL without duplicates', () => {
    const abductor = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        primary_muscle: 'Glúteo Medio',
        synergists: [
          { muscle_name: 'Glúteo Medio', effective_set_credit: 1.0 },
          { muscle_name: 'Glúteo Mayor', effective_set_credit: 0.45 },
          { muscle_name: 'Glúteo Mayor', effective_set_credit: 0.45 },
        ],
      }),
      'hip_abduction',
      'Abductor de Cadera de Pie'
    );

    expect(abductor.primary_muscle).toBe('Glúteo Medio');
    expect(abductor.synergists.some((s) => s.muscle_name === 'Glúteo Mayor')).toBe(true);
    expect(abductor.synergists.some((s) => s.muscle_name.includes('TFL'))).toBe(true);
    expect(abductor.synergists.filter((s) => s.muscle_name === 'Glúteo Mayor')).toHaveLength(1);
    expect(abductor.synergists.every((s) => (s.effective_set_credit ?? 0) < 1)).toBe(true);
  });

  it('RDL with clear knee flexion (156°) does not classify as Isquiosurales (Femoral) and verify-anchors flags inconsistencies', async () => {
    const rdl156 = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: null, shoulder_abduction: null, hip_angle: 75, knee_angle: 156, torso_inclination: 72, narrow_grip_detected: false },
          peak: { elbow_angle: null, shoulder_abduction: null, hip_angle: 175, knee_angle: 174, torso_inclination: 4, narrow_grip_detected: false },
        },
        primary_muscle: 'Isquiosurales (Femoral)',
      }),
      'romanian_deadlift',
      'Peso Muerto con Mancuernas'
    );
    expect(rdl156.primary_muscle).toBe('Glúteo Mayor');
    expect(rdl156.primary_muscle).not.toBe('Isquiosurales (Femoral)');

    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          candidates: [
            {
              content: {
                parts: [
                  {
                    text: JSON.stringify({
                      all_accurate: false,
                      correction_note: 'En 2. Contracción el codo estaba extendido; ajustada muñeca y codo.',
                      stretch_corrections: {},
                      peak_corrections: {
                        wrist_joint: { x: 46, y: 34 },
                        elbow_joint: { x: 48, y: 54 },
                      },
                    }),
                  },
                ],
              },
            },
          ],
        }),
        { status: 200 }
      )
    );
    vi.stubGlobal('fetch', fetchMock);

    const req = new Request('https://mia-vlm-proxy.example.workers.dev/v1/verify-anchors', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        combinedAnnotatedBase64: 'A'.repeat(64),
        exerciseFamily: 'isolation_elbow',
        facingDirection: 'right',
        stretchAnchors: { elbow_joint: { x: 48, y: 54 } },
        peakAnchors: { elbow_joint: { x: 48, y: 54 } },
      }),
    });
    const resp = await workerHandler.fetch(req, { GEMINI_API_KEY: 'test-gemini' });
    const json = (await resp.json()) as { data: { all_accurate: boolean; peak_corrections: Record<string, unknown> } };
    expect(resp.status).toBe(200);
    expect(json.data.all_accurate).toBe(false);
    expect(json.data.peak_corrections.wrist_joint).toEqual({ x: 46, y: 34 });
  });

  it('KeyframeSelectionSchema and VerifyAnchorsSchema support frame_valid, alt_tile_idx and 4-point checklist', () => {
    const kf = KeyframeSelectionSchema.parse({
      scene_valid: true,
      stretch_tile_idx: 0,
      peak_tile_idx: 6,
      stretch_frame_valid: false,
      peak_frame_valid: true,
      alt_stretch_tile_idx: 3,
      alt_peak_tile_idx: null,
      camera_view: 'lateral',
    });
    expect(kf.stretch_frame_valid).toBe(false);
    expect(kf.alt_stretch_tile_idx).toBe(3);

    const ver = VerifyAnchorsSchema.parse({
      checklist: {
        subject_present_both: false,
        phases_distinct_and_correct: true,
        joints_on_anatomy: false,
        force_line_coherent: true,
      },
      stretch_frame_valid: false,
      peak_frame_valid: true,
      phase_order_valid: true,
      all_accurate: false,
      correction_note: 'Sujeto ausente en estiramiento.',
      stretch_corrections: {},
      peak_corrections: { shoulder_joint: { x: 48, y: 36 } },
    });
    expect(ver.checklist?.subject_present_both).toBe(false);
    expect(ver.stretch_frame_valid).toBe(false);
    expect(ver.all_accurate).toBe(false);
    expect(ver.peak_corrections.shoulder_joint).toEqual({ x: 48, y: 36 });
  });

  it('/v1/verify-anchors uses AUDITOR_GEMINI_MODELS (cascades Flash -> 3.5-flash-lite on 429), returns v3-camino-a-auditor and literal fields first', async () => {
    const schemaKeys = Object.keys(VerifyAnchorsSchema.shape);
    expect(schemaKeys.indexOf('stretch_literal_scene')).toBeLessThan(
      schemaKeys.indexOf('athlete_clearly_performing_stretch')
    );
    expect(schemaKeys.indexOf('under_stretch_markers')).toBeLessThan(
      schemaKeys.indexOf('all_accurate')
    );

    const calledUrls: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      calledUrls.push(url);
      if (url.includes('gemini-3-flash') || url.includes('gemini-3.6-flash') || url.includes('gemini-3.8-flash')) {
        return new Response('Rate limited', { status: 429 });
      }
      return new Response(
        JSON.stringify({
          candidates: [
            {
              content: {
                parts: [
                  {
                    text: JSON.stringify({
                      stretch_literal_scene: 'Banco vacío con una toalla azul.',
                      peak_literal_scene: 'Atleta de pie con mancuernas.',
                      under_stretch_markers: 'Toca el respaldo vacío.',
                      under_peak_markers: 'Hombro y cadera reales.',
                      athlete_clearly_performing_stretch: false,
                      athlete_clearly_performing_peak: true,
                      phases_distinct_and_correct: false,
                      joints_on_real_anatomy: false,
                      all_accurate: false,
                      correction_note: 'Banco vacío en A.',
                      stretch_corrections: {},
                      peak_corrections: {},
                    }),
                  },
                ],
              },
            },
          ],
        }),
        { status: 200 }
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const req = new Request('https://mia-vlm-proxy.example.workers.dev/v1/verify-anchors', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        combinedAnnotatedBase64: 'A'.repeat(64),
        exerciseFamily: 'push',
        facingDirection: 'left',
        stretchAnchors: { load_point: { x: 50, y: 50 } },
        peakAnchors: { load_point: { x: 50, y: 30 } },
      }),
    });

    const resp = await workerHandler.fetch(req, {
      GEMINI_API_KEY: 'test-gemini',
      AUDITOR_GEMINI_MODELS: 'gemini-3-flash,gemini-3.6-flash,gemini-3.8-flash,gemini-3.5-flash-lite',
    });
    const json = (await resp.json()) as {
      audit?: { worker_version?: string };
      modelUsed: string;
      data: { stretch_literal_scene: string; athlete_clearly_performing_stretch: boolean };
    };

    expect(resp.status).toBe(200);
    expect(json.audit?.worker_version).toBe('v3-camino-a-auditor');
    expect(calledUrls[0]).toContain('gemini-3-flash');
    expect(json.modelUsed).toBe('gemini-3.5-flash-lite');
    expect(json.data.stretch_literal_scene).toContain('Banco vacío');
    expect(json.data.athlete_clearly_performing_stretch).toBe(false);
  });

  it('fail-fast with 0 retries on 503/429 and 60s cooldown skips cooled-down model on next call', async () => {
    const calledModels: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      calledModels.push(url);
      if (url.includes('gemini-3.6-flash')) {
        return new Response('Service Unavailable', { status: 503 });
      }
      return new Response(
        JSON.stringify({
          candidates: [
            {
              content: {
                parts: [
                  {
                    text: JSON.stringify({
                      stretch_literal_scene: 'Atleta entrenando.',
                      peak_literal_scene: 'Atleta entrenando.',
                      under_stretch_markers: 'Hombro real.',
                      under_peak_markers: 'Hombro real.',
                      athlete_clearly_performing_stretch: true,
                      athlete_clearly_performing_peak: true,
                      phases_distinct_and_correct: true,
                      joints_on_real_anatomy: true,
                      all_accurate: true,
                      correction_note: '',
                      stretch_corrections: {},
                      peak_corrections: {},
                    }),
                  },
                ],
              },
            },
          ],
        }),
        { status: 200 }
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const env: RouterEnv = {
      GEMINI_API_KEY: 'test-gemini',
      AUDITOR_GEMINI_MODELS: 'gemini-3.6-flash,gemini-3.1-flash-lite,gemini-3.5-flash-lite',
    };

    // Call 1: 3.6-flash fails with 503 once (0 retries) -> falls back to 3.1-flash-lite
    const res1 = await callVlmWithFallback({
      env,
      prompt: 'Audit',
      imagesBase64: ['A'.repeat(64)],
      schema: VerifyAnchorsSchema,
      role: 'auditor',
    });
    expect(res1.modelUsed).toBe('gemini-3.1-flash-lite');
    expect(calledModels.filter((u) => u.includes('gemini-3.6-flash'))).toHaveLength(1);

    // Call 2: 3.6-flash is in 60s cooldown -> skipped immediately without fetch!
    calledModels.length = 0;
    const res2 = await callVlmWithFallback({
      env,
      prompt: 'Audit 2',
      imagesBase64: ['A'.repeat(64)],
      schema: VerifyAnchorsSchema,
      role: 'auditor',
    });
    expect(res2.modelUsed).toBe('gemini-3.1-flash-lite');
    expect(calledModels.some((u) => u.includes('gemini-3.6-flash'))).toBe(false);
    expect(res2.fallbackChainErrors.some((e) => e.includes('60s cooldown'))).toBe(true);
  });

  it('supports alignment_stimulus_impact, fixes retención escapular, anchors lateral_raise, and configures fast auditor generationConfig on Gemini 3', async () => {
    expect(sanitizeSpanishClinicalText('Mantener retención escapular controlada.')).toBe(
      'Mantener retracción escapular controlada.'
    );

    const latRaise = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        alignment_stimulus_impact:
          'Los codos alineados en el plano escapular mantienen la carga en el deltoides lateral.',
        primary_muscle: 'Deltoides Posterior',
        synergists: [
          { muscle_name: 'Infraespinoso', effective_set_credit: 0.4 },
          { muscle_name: 'Deltoides Posterior', effective_set_credit: 0.35 },
        ],
      }),
      'lateral_raise',
      'Delts Machine'
    );
    expect(latRaise.primary_muscle).toBe('Deltoides Lateral');
    expect(latRaise.alignment_stimulus_impact).toContain('plano escapular');
    expect(latRaise.synergists.some((s) => s.muscle_name === 'Trapecio (Fibras Superiores)')).toBe(true);
    expect(latRaise.synergists.some((s) => s.muscle_name === 'Estabilizadores del Hombro')).toBe(true);
    expect(latRaise.synergists.some((s) => /Posterior|Infraespinoso/i.test(s.muscle_name))).toBe(false);

    let capturedBody: any = null;
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      capturedBody = init?.body ? JSON.parse(String(init.body)) : null;
      return new Response(
        JSON.stringify({
          candidates: [
            {
              content: {
                parts: [
                  {
                    text: JSON.stringify({
                      stretch_literal_scene: 'Atleta entrenando.',
                      peak_literal_scene: 'Atleta entrenando.',
                      under_stretch_markers: 'Hombro real.',
                      under_peak_markers: 'Hombro real.',
                      athlete_clearly_performing_stretch: true,
                      athlete_clearly_performing_peak: true,
                      phases_distinct_and_correct: true,
                      joints_on_real_anatomy: true,
                      all_accurate: true,
                      correction_note: '',
                      stretch_corrections: {},
                      peak_corrections: {},
                    }),
                  },
                ],
              },
            },
          ],
        }),
        { status: 200 }
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const env: RouterEnv = {
      GEMINI_API_KEY: 'test-gemini',
      AUDITOR_GEMINI_MODELS: 'gemini-3.5-flash-lite',
    };

    await callVlmWithFallback({
      env,
      prompt: 'Audit',
      imagesBase64: ['A'.repeat(64)],
      schema: VerifyAnchorsSchema,
      role: 'auditor',
    });

    expect(capturedBody?.generationConfig?.maxOutputTokens).toBe(512);
    expect(capturedBody?.generationConfig?.thinkingConfig).toEqual({ thinkingBudget: 0 });
  });

  it('glute_kickback prompt requests hip/knee/ankle cable anchors without Hip Thrust 85-95° rules and clears upper-body angles', () => {
    const prompt = buildTechniqueAuditPrompt({
      exerciseName: 'Patada de Glúteo en Polea',
      exerciseType: 'glute_kickback',
      cameraView: 'lateral',
      stretchTimeSec: 1.2,
      peakTimeSec: 2.4,
    });
    expect(prompt).toContain('glute_kickback');
    expect(prompt).toContain('hip_joint');
    expect(prompt).toContain('knee_joint');
    expect(prompt).toContain('load_point');
    expect(prompt).toContain('force_origin');
    expect(prompt).toContain('PROHIBIDO aplicar reglas de Hip Thrust');

    const processed = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({
        angles: {
          stretch: { elbow_angle: 165, shoulder_abduction: 20, hip_angle: 78, knee_angle: 130, torso_inclination: 35, narrow_grip_detected: false },
          peak: { elbow_angle: 165, shoulder_abduction: 20, hip_angle: 172, knee_angle: 112, torso_inclination: 35, narrow_grip_detected: false },
        },
        clinical_notes: {
          stretch: 'Buena flexión de cadera con estabilidad pélvica.',
          peak: 'Extensión completa de cadera en línea con el cable.',
        },
        primary_muscle: 'Espalda Alta',
      }),
      'glute_kickback',
      'Patada de Glúteo en Polea'
    );

    expect(processed.primary_muscle).toBe('Glúteo Mayor');
    expect(processed.angles.stretch.elbow_angle).toBeNull();
    expect(processed.angles.stretch.shoulder_abduction).toBeNull();
    expect(processed.angles.peak.elbow_angle).toBeNull();
    expect(processed.angles.peak.shoulder_abduction).toBeNull();
    expect(processed.clinical_notes.peak).not.toContain('Acerca los talones');
  });
});
