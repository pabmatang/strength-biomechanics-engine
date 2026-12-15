import React, { createContext, useContext, useState, useRef, useCallback } from 'react';
import { CheckCircle2, Loader2, AlertTriangle, RotateCcw, X } from 'lucide-react';
import {
  BiomechanicsAnalysisResponse,
  ExerciseConfig,
} from '../services/modalBiomechanicsClient';
import { getAnalysisEngineMode, runHybridVideoAnalysis } from '../services/videoAnalysisClient';
import { trimAndCompressVideo, type FrozenTrimRange } from '../utils/videoCompressor';

export type BackgroundJobStatus = 'compressing' | 'analyzing' | 'completed' | 'error';

export type PerceivedFocusOption =
  | 'Músculo objetivo'
  | 'Brazos / Sinergistas'
  | 'Molestia articular'
  | null;

export interface BackgroundCheckInState {
  completed: boolean;
  subjectiveRir: string | null;
  perceivedMuscle: PerceivedFocusOption;
}

export interface BackgroundVideoAnalysisJob {
  id: string;
  status: BackgroundJobStatus;
  progress: number;
  stageMessage: string;
  exerciseId: string;
  exerciseName: string;
  targetMuscle: string;
  loadType: string;
  fileName: string;
  sourceFile?: File;
  videoObjectUrl: string;
  trimmedBlobUrl: string | null;
  trimRange: FrozenTrimRange | null;
  frozenTrimRange: FrozenTrimRange | null;
  checkIn: BackgroundCheckInState;
  perceivedRir: number | null;
  perceivedRirLabel: string | null;
  perceivedFocus: PerceivedFocusOption;
  result: BiomechanicsAnalysisResponse | null;
  errorMessage: string | null;
}

export interface StartBackgroundJobParams {
  sourceFile: File;
  fileId: string;
  videoObjectUrl: string;
  trimRange: FrozenTrimRange;
  config: ExerciseConfig;
  exerciseId: string;
  exerciseName: string;
  targetMuscle: string;
  loadType: string;
  shouldCompress: boolean;
}

interface VideoAnalysisQueueContextValue {
  job: BackgroundVideoAnalysisJob | null;
  startJob: (params: StartBackgroundJobParams) => Promise<BiomechanicsAnalysisResponse | null>;
  retryLastJob: () => Promise<BiomechanicsAnalysisResponse | null>;
  dismissJob: () => void;
  updateCheckIn: (patch: {
    completed?: boolean;
    perceivedRir?: number | null;
    perceivedRirLabel?: string | null;
    perceivedFocus?: PerceivedFocusOption;
  }) => void;
}

const VideoAnalysisQueueContext = createContext<VideoAnalysisQueueContextValue | null>(null);

export const VideoAnalysisQueueProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [job, setJob] = useState<BackgroundVideoAnalysisJob | null>(null);
  const lastParamsRef = useRef<StartBackgroundJobParams | null>(null);
  const activeRunIdRef = useRef<string | null>(null);

  const executeJob = useCallback(async (params: StartBackgroundJobParams): Promise<BiomechanicsAnalysisResponse | null> => {
    const runId = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    activeRunIdRef.current = runId;
    lastParamsRef.current = params;

    const boundedStart = Math.max(0, params.trimRange.start);
    const boundedEnd = Math.max(boundedStart + 0.1, Math.min(params.trimRange.end, boundedStart + 60.0));
    const boundedTrim: FrozenTrimRange = {
      start: boundedStart,
      end: boundedEnd,
      duration: Math.max(0.1, boundedEnd - boundedStart),
    };

    setJob({
      id: runId,
      status: params.shouldCompress ? 'compressing' : 'analyzing',
      progress: params.shouldCompress ? 5 : 15,
      stageMessage: params.shouldCompress
        ? 'Preparando vídeo localmente...'
        : 'Procesando cinemática clínica en GPU...',
      exerciseId: params.exerciseId,
      exerciseName: params.exerciseName,
      targetMuscle: params.targetMuscle,
      loadType: params.loadType,
      fileName: params.sourceFile.name,
      sourceFile: params.sourceFile,
      videoObjectUrl: params.videoObjectUrl,
      trimmedBlobUrl: null,
      trimRange: boundedTrim,
      frozenTrimRange: boundedTrim,
      checkIn: {
        completed: false,
        subjectiveRir: null,
        perceivedMuscle: null,
      },
      perceivedRir: null,
      perceivedRirLabel: null,
      perceivedFocus: null,
      result: null,
      errorMessage: null,
    });

    try {
      const useEdgeVlm = getAnalysisEngineMode() !== 'cerebrium';
      let uploadBlob: Blob = params.sourceFile;
      let sendRange: { startTime: number; endTime: number } | undefined = {
        startTime: boundedTrim.start,
        endTime: boundedTrim.end,
      };

      if (!useEdgeVlm && params.shouldCompress) {
        const compressedBlob = await trimAndCompressVideo(
          params.sourceFile,
          params.trimRange.start,
          params.trimRange.end,
          {
            maxWidth: 480,
            targetFps: 15,
            bitrate: 800_000,
            maxDurationSec: 60,
            onProgress: (pct) => {
              if (activeRunIdRef.current !== runId) return;
              setJob((prev) =>
                prev && prev.id === runId
                  ? {
                      ...prev,
                      status: 'compressing',
                      progress: Math.max(5, Math.min(95, pct)),
                      stageMessage: `Optimizando tramo (${pct}%)...`,
                    }
                  : prev
              );
            },
          }
        );
        if (activeRunIdRef.current !== runId) return null;
        uploadBlob = compressedBlob;
        sendRange = { startTime: 0, endTime: boundedTrim.duration };
      }

      if (activeRunIdRef.current !== runId) return null;
      setJob((prev) =>
        prev && prev.id === runId
          ? {
              ...prev,
              status: 'analyzing',
              progress: 12,
              stageMessage: useEdgeVlm ? 'Analizando pose local...' : 'Analizando cinemática en GPU...',
            }
          : prev
      );

      const resData = await runHybridVideoAnalysis(uploadBlob, params.config, params.fileId, {
        range: sendRange,
        videoUrl: useEdgeVlm ? params.videoObjectUrl : undefined,
        onProgress: (stage, pct) => {
          if (activeRunIdRef.current !== runId) return;
          setJob((prev) =>
            prev && prev.id === runId
              ? {
                  ...prev,
                  status: 'analyzing',
                  progress: pct,
                  stageMessage: `${stage} (${pct}%)`,
                }
              : prev
          );
        },
      });

      if (activeRunIdRef.current !== runId) return null;
      setJob((prev) =>
        prev && prev.id === runId
          ? {
              ...prev,
              status: 'completed',
              progress: 100,
              stageMessage: 'Análisis listo',
              result: resData,
              errorMessage: null,
            }
          : prev
      );
      return resData;
    } catch (err: any) {
      if (activeRunIdRef.current !== runId) return null;
      const errMsg = err?.message || 'Error al analizar el vídeo.';
      setJob((prev) =>
        prev && prev.id === runId
          ? {
              ...prev,
              status: 'error',
              errorMessage: errMsg,
              stageMessage: 'Error en análisis',
            }
          : prev
      );
      return null;
    }
  }, []);

  const startJob = useCallback(
    (params: StartBackgroundJobParams) => executeJob(params),
    [executeJob]
  );

  const retryLastJob = useCallback(async () => {
    if (!lastParamsRef.current) return null;
    return executeJob(lastParamsRef.current);
  }, [executeJob]);

  const dismissJob = useCallback(() => {
    activeRunIdRef.current = null;
    setJob(null);
  }, []);

  const updateCheckIn = useCallback(
    (patch: {
      completed?: boolean;
      perceivedRir?: number | null;
      perceivedRirLabel?: string | null;
      perceivedFocus?: PerceivedFocusOption;
    }) => {
      setJob((prev) => {
        if (!prev) return prev;
        const nextRirLabel =
          patch.perceivedRirLabel !== undefined ? patch.perceivedRirLabel : prev.perceivedRirLabel;
        const nextFocus =
          patch.perceivedFocus !== undefined ? patch.perceivedFocus : prev.perceivedFocus;
        return {
          ...prev,
          ...patch,
          checkIn: {
            completed: patch.completed !== undefined ? patch.completed : prev.checkIn.completed,
            subjectiveRir: nextRirLabel ?? prev.checkIn.subjectiveRir,
            perceivedMuscle: nextFocus ?? prev.checkIn.perceivedMuscle,
          },
        };
      });
    },
    []
  );

  return (
    <VideoAnalysisQueueContext.Provider
      value={{
        job,
        startJob,
        retryLastJob,
        dismissJob,
        updateCheckIn,
      }}
    >
      {children}
    </VideoAnalysisQueueContext.Provider>
  );
};

export function useVideoAnalysisQueue(): VideoAnalysisQueueContextValue {
  const ctx = useContext(VideoAnalysisQueueContext);
  if (!ctx) {
    throw new Error('useVideoAnalysisQueue must be used within VideoAnalysisQueueProvider');
  }
  return ctx;
}

export function useOptionalVideoAnalysisQueue(): VideoAnalysisQueueContextValue | null {
  return useContext(VideoAnalysisQueueContext);
}

export const FloatingVideoAnalysisPill: React.FC<{
  job: BackgroundVideoAnalysisJob | null;
  isModalOpen: boolean;
  onOpenModal: () => void;
  onRetry: () => void;
  onDismiss: () => void;
}> = ({ job, isModalOpen, onOpenModal, onRetry, onDismiss }) => {
  if (!job || isModalOpen) return null;

  const isWorking = job.status === 'compressing' || job.status === 'analyzing';
  const isDone = job.status === 'completed';
  const isErr = job.status === 'error';

  return (
    <div
      data-testid="floating-video-analysis-pill"
      className="fixed bottom-20 right-4 z-40 max-w-xs sm:max-w-sm shadow-2xl"
    >
      <div
        className={`flex items-center gap-2.5 px-3.5 py-2.5 rounded-2xl border backdrop-blur-md transition ${
          isDone
            ? 'bg-emerald-950/90 border-emerald-500/50 text-emerald-100'
            : isErr
            ? 'bg-rose-950/90 border-rose-500/50 text-rose-100'
            : 'bg-slate-900/95 border-cyan-500/40 text-slate-100'
        }`}
      >
        <button
          type="button"
          onClick={onOpenModal}
          className="flex items-center gap-2 text-left min-w-0 flex-1"
        >
          {isWorking && <Loader2 className="w-4 h-4 animate-spin text-cyan-400 shrink-0" />}
          {isDone && <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />}
          {isErr && <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />}
          <div className="min-w-0">
            <p className="text-xs font-bold truncate">
              {isDone
                ? 'Análisis listo · Ver resultados'
                : isErr
                ? 'Error en análisis de vídeo'
                : `Analizando ${job.exerciseName}...`}
            </p>
            <p className="text-[10px] opacity-80 truncate">
              {isWorking
                ? `${job.progress}% · Toca para abrir`
                : isDone
                ? job.exerciseName
                : job.errorMessage || 'No se pudo completar el análisis'}
            </p>
          </div>
        </button>

        {isErr && (
          <button
            type="button"
            onClick={onRetry}
            aria-label="Reintentar análisis"
            className="px-2 py-1 rounded-lg bg-rose-500/20 hover:bg-rose-500/30 border border-rose-400/40 text-[10px] font-bold flex items-center gap-1 shrink-0"
          >
            <RotateCcw className="w-3 h-3" />
            <span>Reintentar</span>
          </button>
        )}

        {!isWorking && (
          <button
            type="button"
            onClick={onDismiss}
            aria-label="Cerrar aviso"
            className="p-1 rounded-lg hover:bg-white/10 text-slate-300 shrink-0"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
    </div>
  );
};
