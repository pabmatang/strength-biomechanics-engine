import { z } from 'zod';
import {
  buildKeyframeSelectionPrompt,
  buildTechniqueAuditPrompt,
  buildVerifyAnchorsPrompt,
} from './prompts';
import { callVlmWithFallback, stripDataUriPrefix, type RouterEnv } from './router';
import {
  applyClinicalRulesPostProcess,
  KeyframeSelectionSchema,
  TechniqueAuditSchema,
  VerifyAnchorsSchema,
} from './schemas';

export const WORKER_PIPELINE_VERSION = 'v3-camino-a-auditor';

export interface Env extends RouterEnv {
  MIA_CLIENT_TOKEN?: string;
  ALLOWED_ORIGINS?: string;
}

const SelectKeyframesRequestSchema = z
  .object({
    contactSheetBase64: z.string().min(32),
    exerciseName: z.string().min(1),
    exerciseFamily: z.string().optional(),
    exerciseType: z.string().optional(),
    tileTimestamps: z.array(z.number()).length(12).optional(),
    tileTimestampsSec: z.array(z.number()).length(12).optional(),
  })
  .transform((v) => ({
    contactSheetBase64: v.contactSheetBase64,
    exerciseName: v.exerciseName,
    exerciseFamily: v.exerciseFamily || v.exerciseType || 'general',
    tileTimestamps: v.tileTimestamps || v.tileTimestampsSec || [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
  }));

const AnalyzeTechniqueRequestSchema = z
  .object({
    stretchGridBase64: z.string().min(32).optional(),
    peakGridBase64: z.string().min(32).optional(),
    stretchFrameBase64: z.string().min(32).optional(),
    peakFrameBase64: z.string().min(32).optional(),
    exerciseContext: z
      .object({
        exerciseName: z.string().min(1),
        exerciseType: z.string().default('general'),
        cameraView: z.string().default('lateral'),
        stretchTimeSec: z.number().min(0).default(0),
        peakTimeSec: z.number().min(0).default(1),
      })
      .optional(),
    exerciseName: z.string().optional(),
    exerciseType: z.string().optional(),
    cameraView: z.string().optional(),
    stretchTimeSec: z.number().optional(),
    peakTimeSec: z.number().optional(),
    kinematicsSummary: z.string().optional(),
    localSummary: z.string().optional(),
  })
  .transform((v) => ({
    stretchImg: v.stretchGridBase64 || v.stretchFrameBase64 || '',
    peakImg: v.peakGridBase64 || v.peakFrameBase64 || '',
    exerciseName: v.exerciseContext?.exerciseName || v.exerciseName || 'Ejercicio',
    exerciseType: v.exerciseContext?.exerciseType || v.exerciseType || 'general',
    cameraView: v.exerciseContext?.cameraView || v.cameraView || 'lateral',
    stretchTimeSec: v.exerciseContext?.stretchTimeSec ?? v.stretchTimeSec ?? 0,
    peakTimeSec: v.exerciseContext?.peakTimeSec ?? v.peakTimeSec ?? 1,
    kinematicsSummary: v.kinematicsSummary || v.localSummary,
  }));

const VerifyAnchorsRequestSchema = z
  .object({
    combinedAnnotatedBase64: z.string().min(32).optional(),
    combinedSheetBase64: z.string().min(32).optional(),
    annotatedGridBase64: z.string().min(32).optional(),
    exerciseFamily: z.string().default('general'),
    facingDirection: z.string().default('left'),
    stretchAnchors: z.record(z.unknown()).default({}),
    peakAnchors: z.record(z.unknown()).default({}),
  })
  .transform((v) => ({
    imageB64: v.combinedAnnotatedBase64 || v.combinedSheetBase64 || v.annotatedGridBase64 || '',
    exerciseFamily: v.exerciseFamily,
    facingDirection: v.facingDirection,
    stretchAnchors: v.stretchAnchors,
    peakAnchors: v.peakAnchors,
  }));

function buildCorsHeaders(request: Request, env: Env): Record<string, string> {
  const origin = request.headers.get('Origin') || '*';
  const allowed = (env.ALLOWED_ORIGINS || '*').split(',').map((s) => s.trim());
  const allowOrigin =
    allowed.includes('*') || allowed.includes(origin) ? origin : allowed[0] || '*';

  return {
    'Access-Control-Allow-Origin': allowOrigin,
    'Access-Control-Allow-Methods': 'POST, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, X-MIA-Token, Authorization',
    'Access-Control-Max-Age': '86400',
  };
}

function jsonResponse(
  body: unknown,
  status: number,
  corsHeaders: Record<string, string>
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json',
      ...corsHeaders,
    },
  });
}

function verifyClientToken(request: Request, env: Env): boolean {
  const expected = env.MIA_CLIENT_TOKEN?.trim();
  if (!expected) return true;
  const provided = request.headers.get('X-MIA-Token')?.trim();
  return provided === expected;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const corsHeaders = buildCorsHeaders(request, env);

    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: corsHeaders });
    }

    if (request.method !== 'POST') {
      return jsonResponse({ error: 'Method not allowed' }, 405, corsHeaders);
    }

    if (!verifyClientToken(request, env)) {
      return jsonResponse({ error: 'Unauthorized: invalid X-MIA-Token' }, 401, corsHeaders);
    }

    const url = new URL(request.url);

    try {
      const body = await request.json();

      if (url.pathname === '/v1/select-keyframes') {
        const reqData = SelectKeyframesRequestSchema.parse(body);
        const cleanContact = stripDataUriPrefix(reqData.contactSheetBase64);
        if (cleanContact.data.length < 4) {
          console.error('[select-keyframes] Invalid image', { mime: cleanContact.mimeType, bytes: cleanContact.data.length });
          return jsonResponse({ error: `Invalid contactSheet image: mime=${cleanContact.mimeType}, bytes=${cleanContact.data.length}` }, 400, corsHeaders);
        }
        const prompt = buildKeyframeSelectionPrompt(
          reqData.exerciseName,
          reqData.exerciseFamily,
          reqData.tileTimestamps
        );
        const result = await callVlmWithFallback({
          env,
          prompt,
          imagesBase64: [cleanContact.data],
          schema: KeyframeSelectionSchema,
          role: 'fast',
        });
        return jsonResponse(
          {
            ...result,
            fallbackErrors: result.fallbackChainErrors,
            audit: { worker_version: WORKER_PIPELINE_VERSION },
          },
          200,
          corsHeaders
        );
      }

      if (url.pathname === '/v1/analyze-technique') {
        const reqData = AnalyzeTechniqueRequestSchema.parse(body);
        const cleanStretch = stripDataUriPrefix(reqData.stretchImg);
        const cleanPeak = stripDataUriPrefix(reqData.peakImg);
        if (cleanStretch.data.length < 4 || cleanPeak.data.length < 4) {
          console.error('[analyze-technique] Invalid images', {
            stretchMime: cleanStretch.mimeType,
            stretchBytes: cleanStretch.data.length,
            peakMime: cleanPeak.mimeType,
            peakBytes: cleanPeak.data.length,
          });
          return jsonResponse({ error: 'Invalid stretch or peak image payload' }, 400, corsHeaders);
        }
        const prompt = buildTechniqueAuditPrompt({
          exerciseName: reqData.exerciseName,
          exerciseType: reqData.exerciseType,
          cameraView: reqData.cameraView,
          stretchTimeSec: reqData.stretchTimeSec,
          peakTimeSec: reqData.peakTimeSec,
          kinematicsSummary: reqData.kinematicsSummary,
        });
        const result = await callVlmWithFallback({
          env,
          prompt,
          imagesBase64: [cleanStretch.data, cleanPeak.data],
          schema: TechniqueAuditSchema,
          role: 'fast',
        });

        const postProcessed = applyClinicalRulesPostProcess(
          result.data,
          reqData.exerciseType,
          reqData.exerciseName
        );

        return jsonResponse(
          {
            ...result,
            fallbackErrors: result.fallbackChainErrors,
            audit: { worker_version: WORKER_PIPELINE_VERSION },
            data: postProcessed,
          },
          200,
          corsHeaders
        );
      }

      if (url.pathname === '/v1/verify-anchors') {
        const reqData = VerifyAnchorsRequestSchema.parse(body);
        const cleanVerify = stripDataUriPrefix(reqData.imageB64);
        if (cleanVerify.data.length < 4) {
          console.error('[verify-anchors] Invalid image', { mime: cleanVerify.mimeType, bytes: cleanVerify.data.length });
          return jsonResponse({ error: `Invalid verify image: mime=${cleanVerify.mimeType}, bytes=${cleanVerify.data.length}` }, 400, corsHeaders);
        }
        const prompt = buildVerifyAnchorsPrompt({
          exerciseFamily: reqData.exerciseFamily,
          facingDirection: reqData.facingDirection,
          stretchAnchorsJson: JSON.stringify(reqData.stretchAnchors),
          peakAnchorsJson: JSON.stringify(reqData.peakAnchors),
        });
        const result = await callVlmWithFallback({
          env,
          prompt,
          imagesBase64: [cleanVerify.data],
          schema: VerifyAnchorsSchema,
          role: 'auditor',
        });
        return jsonResponse(
          {
            ...result,
            fallbackErrors: result.fallbackChainErrors,
            audit: { worker_version: WORKER_PIPELINE_VERSION },
          },
          200,
          corsHeaders
        );
      }

      return jsonResponse({ error: 'Not found' }, 404, corsHeaders);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Bad request';
      const status = message.includes('All VLM providers failed') ? 502 : 400;
      return jsonResponse({ error: message }, status, corsHeaders);
    }
  },
};
