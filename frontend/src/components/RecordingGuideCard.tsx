import React, { useState } from 'react';
import { HelpCircle, AlertTriangle, Scissors, X } from 'lucide-react';

export const RECORDING_GUIDE_STORAGE_KEY = 'mia_hide_recording_guide_v1';

export function readGuideDismissed(storage: Pick<Storage, 'getItem'> | undefined = typeof window !== 'undefined' ? window.localStorage : undefined): boolean {
  try {
    return storage?.getItem(RECORDING_GUIDE_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

export function writeGuideDismissed(dismissed: boolean, storage: Pick<Storage, 'setItem' | 'removeItem'> | undefined = typeof window !== 'undefined' ? window.localStorage : undefined): void {
  try {
    if (!storage) return;
    if (dismissed) {
      storage.setItem(RECORDING_GUIDE_STORAGE_KEY, '1');
    } else {
      storage.removeItem(RECORDING_GUIDE_STORAGE_KEY);
    }
  } catch {
    // ignore storage quota / privacy errors
  }
}

interface RecordingGuideCardProps {
  visible: boolean;
  onDismiss: (persistNeverShow: boolean) => void;
}

export const RecordingGuideCard: React.FC<RecordingGuideCardProps> = ({ visible, onDismiss }) => {
  const [dontShowAgain, setDontShowAgain] = useState(false);
  if (!visible) return null;

  return (
    <div
      data-testid="recording-guide-card"
      className="p-2.5 rounded-xl bg-slate-950/90 border border-cyan-500/30 space-y-2"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-bold text-cyan-300 flex items-center gap-1.5">
          <HelpCircle className="w-3.5 h-3.5" />
          Guía rápida de toma (1 vistazo)
        </span>
        <button
          type="button"
          aria-label="Cerrar guía"
          onClick={() => onDismiss(dontShowAgain)}
          className="text-slate-400 hover:text-white p-0.5 rounded transition"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        {/* Micro-tarjeta 1: Ángulo ideal */}
        <div className="flex items-start gap-2 p-2 rounded-lg bg-slate-900/90 border border-slate-800">
          <svg
            viewBox="0 0 40 40"
            className="w-8 h-8 shrink-0 text-cyan-400"
            fill="none"
            aria-hidden="true"
          >
            <rect x="4" y="10" width="9" height="16" rx="2" stroke="currentColor" strokeWidth="1.8" />
            <circle cx="8.5" cy="18" r="2" fill="currentColor" />
            <path d="M14 18 L24 14 M14 18 L24 22" stroke="currentColor" strokeWidth="1.2" strokeDasharray="2 2" />
            <circle cx="29" cy="11" r="2.8" stroke="#38BDF8" strokeWidth="1.8" />
            <path d="M29 14 L27 23 L33 27 M29 16 L24 20" stroke="#38BDF8" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <div className="min-w-0">
            <span className="text-[10px] font-bold text-white block">Ángulo ideal</span>
            <p className="text-[10px] text-slate-400 leading-tight">
              Plano lateral (~75°–90°) a la altura del pecho/cadera, móvil fijo y cuerpo centrado.
            </p>
          </div>
        </div>

        {/* Micro-tarjeta 2: Recorte limpio */}
        <div className="flex items-start gap-2 p-2 rounded-lg bg-slate-900/90 border border-slate-800">
          <svg
            viewBox="0 0 40 40"
            className="w-8 h-8 shrink-0 text-emerald-400"
            fill="none"
            aria-hidden="true"
          >
            <rect x="4" y="12" width="32" height="16" rx="3" stroke="#334155" strokeWidth="1.6" />
            <rect x="11" y="12" width="18" height="16" rx="2" fill="currentColor" fillOpacity="0.18" stroke="currentColor" strokeWidth="1.8" />
            <line x1="11" y1="9" x2="11" y2="31" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
            <line x1="29" y1="9" x2="29" y2="31" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
          <div className="min-w-0">
            <span className="text-[10px] font-bold text-white block">Recorte limpio</span>
            <p className="text-[10px] text-slate-400 leading-tight">
              Recorta justo desde la 1ª bajada hasta soltar la carga (sin banco vacío).
            </p>
          </div>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 pt-0.5">
        <label className="flex items-center gap-1.5 text-[10px] text-slate-400 cursor-pointer select-none">
          <input
            type="checkbox"
            checked={dontShowAgain}
            onChange={(e) => {
              const checked = e.target.checked;
              setDontShowAgain(checked);
              if (checked) onDismiss(true);
            }}
            className="rounded border-slate-700 bg-slate-900 text-cyan-500 focus:ring-cyan-500/40"
          />
          <span>No volver a mostrar</span>
        </label>
        <button
          type="button"
          onClick={() => onDismiss(dontShowAgain)}
          className="text-[10px] font-bold text-cyan-300 hover:text-cyan-200 px-2 py-0.5 rounded bg-cyan-950/60 border border-cyan-500/30 transition"
        >
          Entendido
        </button>
      </div>
    </div>
  );
};

interface InsufficientQualityCardProps {
  reason?: string | null;
  onAdjustTrimAndRetry: () => void;
}

export const InsufficientQualityCard: React.FC<InsufficientQualityCardProps> = ({
  reason,
  onAdjustTrimAndRetry,
}) => {
  return (
    <div
      data-testid="insufficient-quality-card"
      className="p-4 rounded-2xl bg-amber-950/30 border border-amber-500/40 space-y-3 text-center"
    >
      <div className="w-10 h-10 rounded-full bg-amber-500/15 border border-amber-500/30 flex items-center justify-center mx-auto">
        <AlertTriangle className="w-5 h-5 text-amber-400" />
      </div>
      <div className="space-y-1">
        <h4 className="text-sm font-black text-white">Vídeo insuficiente para análisis fiable</h4>
        <p className="text-xs text-amber-200/90 leading-relaxed">
          {reason || 'No se detecta suficiente parte de la serie o el inicio incluye demasiado tiempo sin persona en plano.'}
        </p>
      </div>
      <button
        type="button"
        onClick={onAdjustTrimAndRetry}
        className="w-full py-2.5 px-4 rounded-xl bg-gradient-to-r from-cyan-600 to-blue-600 hover:from-cyan-500 hover:to-blue-500 text-white text-xs font-black flex items-center justify-center gap-2 shadow-lg shadow-cyan-500/20 transition"
      >
        <Scissors className="w-3.5 h-3.5" />
        <span>Ajustar recorte y reintentar</span>
      </button>
    </div>
  );
};
