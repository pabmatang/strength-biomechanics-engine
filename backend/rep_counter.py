"""
Clean, perspective-invariant repetition counter for MIA Biomechanics Engine.
Uses 1D PCA-1 end-effector trajectory computed on `person_present` frames,
light Savitzky-Golay (~0.30s) smoothing, robust [p5, p95] normalization to [0, 1],
`find_peaks(prominence=0.18, distance=0.65*fps)`, and strict alternating
Peak <-> Valley collapsing so consecutive reps never merge or silently drop.
"""

from typing import Any, Dict, List, Optional, Tuple
import numpy as np
import scipy.signal


def _fill_short_false_gaps(mask: np.ndarray, max_gap_frames: int) -> np.ndarray:
    """Bridge short False gaps (<= max_gap_frames) between True segments."""
    out = np.asarray(mask, dtype=bool).copy()
    n = len(out)
    if n == 0 or max_gap_frames <= 0:
        return out
    i = 0
    while i < n:
        if not out[i]:
            j = i
            while j < n and not out[j]:
                j += 1
            if i > 0 and j < n and (j - i) <= max_gap_frames:
                out[i:j] = True
            i = j
        else:
            i += 1
    return out


def select_end_effector(
    all_smoothed: Dict[str, Dict[str, np.ndarray]],
    primary_joints: Dict[str, Dict[str, np.ndarray]],
    is_upper_body: bool,
    ex_combined: str,
    valid_start: int,
    valid_end: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """Select the 2D end-effector trajectory (relative to proximal joint when appropriate)."""
    v_sl = slice(valid_start, valid_end + 1)
    if is_upper_body:
        wl_vis = float(np.median(all_smoothed["left_wrist"]["score"][v_sl]))
        wr_vis = float(np.median(all_smoothed["right_wrist"]["score"][v_sl]))
        sl_vis = float(np.median(all_smoothed["left_shoulder"]["score"][v_sl]))
        sr_vis = float(np.median(all_smoothed["right_shoulder"]["score"][v_sl]))
        if min(wl_vis, wr_vis, sl_vis, sr_vis) >= 0.55:
            eff_x = 0.5 * (
                (np.asarray(all_smoothed["left_wrist"]["x"], dtype=np.float64) - np.asarray(all_smoothed["left_shoulder"]["x"], dtype=np.float64)) +
                (np.asarray(all_smoothed["right_wrist"]["x"], dtype=np.float64) - np.asarray(all_smoothed["right_shoulder"]["x"], dtype=np.float64))
            )
            eff_y = 0.5 * (
                (np.asarray(all_smoothed["left_wrist"]["y"], dtype=np.float64) - np.asarray(all_smoothed["left_shoulder"]["y"], dtype=np.float64)) +
                (np.asarray(all_smoothed["right_wrist"]["y"], dtype=np.float64) - np.asarray(all_smoothed["right_shoulder"]["y"], dtype=np.float64))
            )
            return eff_x, eff_y
        eff_x = np.asarray(primary_joints["wrist"]["x"], dtype=np.float64) - np.asarray(primary_joints["shoulder"]["x"], dtype=np.float64)
        eff_y = np.asarray(primary_joints["wrist"]["y"], dtype=np.float64) - np.asarray(primary_joints["shoulder"]["y"], dtype=np.float64)
        return eff_x, eff_y

    if any(k in ex_combined for k in ("leg_extension", "seated_leg_curl", "leg_curl")):
        eff_x = np.asarray(primary_joints["ankle"]["x"], dtype=np.float64) - np.asarray(primary_joints["knee"]["x"], dtype=np.float64)
        eff_y = np.asarray(primary_joints["ankle"]["y"], dtype=np.float64) - np.asarray(primary_joints["knee"]["y"], dtype=np.float64)
        return eff_x, eff_y

    eff_x = np.asarray(primary_joints["hip"]["x"], dtype=np.float64)
    eff_y = np.asarray(primary_joints["hip"]["y"], dtype=np.float64)
    return eff_x, eff_y


def smooth_1d_savgol(
    raw_1d: np.ndarray,
    effective_fps: float,
    valid_start: int,
    valid_end: int,
    person_present_mask: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Interpolate non-present gaps cleanly and apply light ~0.30s Savitzky-Golay smoothing."""
    n = len(raw_1d)
    arr = np.asarray(raw_1d, dtype=np.float64)
    if n < 5:
        return arr.copy()
    if person_present_mask is not None and len(person_present_mask) == n:
        bridged = _fill_short_false_gaps(person_present_mask, max(2, int(round(0.50 * effective_fps))))
        active_mask = np.zeros(n, dtype=bool)
        active_mask[valid_start : valid_end + 1] = bridged[valid_start : valid_end + 1]
        active_idxs = np.where(active_mask)[0]
        if len(active_idxs) >= 5:
            arr = np.interp(np.arange(n), active_idxs, arr[active_idxs])

    med_win = max(3, int(round(0.35 * effective_fps)))
    if med_win % 2 == 0:
        med_win += 1
    if n >= med_win and med_win >= 3:
        arr = scipy.signal.medfilt(arr, kernel_size=med_win)

    sg_win = max(5, int(round(0.45 * effective_fps)))
    if sg_win % 2 == 0:
        sg_win += 1
    sg_win = min(sg_win, n if n % 2 == 1 else n - 1)
    if sg_win >= 5:
        return scipy.signal.savgol_filter(arr, window_length=sg_win, polyorder=2)
    return arr.copy()


def compute_pca1_signal(
    eff_x: np.ndarray,
    eff_y: np.ndarray,
    valid_start: int,
    valid_end: int,
    effective_fps: float,
    is_pattern_a: bool,
    clean_primary_angle: Optional[np.ndarray] = None,
    person_present_mask: Optional[np.ndarray] = None,
) -> Optional[np.ndarray]:
    """
    Project 2D end-effector trajectory onto dominant PCA-1 axis computed exclusively
    on `person_present` frames (interpolating short gaps <= 0.6s) and smooth with
    light Savitzky-Golay (~0.30s, polyorder=2).
    """
    n = len(eff_x)
    if (valid_end - valid_start + 1) < 7 or n < 7:
        return None

    active_mask = np.zeros(n, dtype=bool)
    if person_present_mask is not None and len(person_present_mask) == n:
        bridged = _fill_short_false_gaps(person_present_mask, max(2, int(round(0.60 * effective_fps))))
        active_mask[valid_start : valid_end + 1] = bridged[valid_start : valid_end + 1]
    else:
        active_mask[valid_start : valid_end + 1] = True

    active_idxs = np.where(active_mask)[0]
    if len(active_idxs) < 7:
        return None

    ex_clean = np.interp(np.arange(n), active_idxs, np.asarray(eff_x, dtype=np.float64)[active_idxs])
    ey_clean = np.interp(np.arange(n), active_idxs, np.asarray(eff_y, dtype=np.float64)[active_idxs])

    if (np.ptp(ex_clean[active_idxs]) + np.ptp(ey_clean[active_idxs])) <= 0.015:
        return None

    mx = float(np.mean(ex_clean[active_idxs]))
    my = float(np.mean(ey_clean[active_idxs]))
    pts_v = np.column_stack([ex_clean[active_idxs] - mx, ey_clean[active_idxs] - my])
    cov = np.cov(pts_v, rowvar=False)
    ev_vals, ev_vecs = np.linalg.eigh(cov)
    v_pca = ev_vecs[:, int(np.argmax(ev_vals))]
    pts_all = np.column_stack([ex_clean - mx, ey_clean - my])
    proj_raw = pts_all @ v_pca

    # Orient concentric direction positive
    if is_pattern_a:
        if clean_primary_angle is not None and np.ptp(clean_primary_angle[active_idxs]) >= 15.0:
            c_p = np.corrcoef(proj_raw[active_idxs], -clean_primary_angle[active_idxs])[0, 1]
            if not np.isnan(c_p) and c_p < 0:
                proj_raw = -proj_raw
        elif v_pca[1] > 0:
            proj_raw = -proj_raw
    else:
        if clean_primary_angle is not None and np.ptp(clean_primary_angle[active_idxs]) >= 25.0:
            c_p = np.corrcoef(proj_raw[active_idxs], clean_primary_angle[active_idxs])[0, 1]
            if not np.isnan(c_p) and c_p < 0:
                proj_raw = -proj_raw
        elif v_pca[1] > 0:
            proj_raw = -proj_raw

    return smooth_1d_savgol(proj_raw, effective_fps, valid_start, valid_end, person_present_mask=None)


def _collapse_alternating_extrema(
    pk_list: List[int],
    vl_list: List[int],
    signal: np.ndarray,
) -> List[Tuple[int, str, float]]:
    """
    Merge peaks and valleys chronologically and collapse consecutive extrema
    of the same kind (keeping highest peak, lowest valley) to guarantee strict
    V-P-V-P... or P-V-P-V... alternation.
    """
    raw: List[Tuple[int, str, float]] = []
    for p in pk_list:
        raw.append((p, "peak", float(signal[p])))
    for v in vl_list:
        raw.append((v, "valley", float(signal[v])))
    raw.sort(key=lambda item: item[0])

    collapsed: List[Tuple[int, str, float]] = []
    for idx, kind, val in raw:
        if not collapsed:
            collapsed.append((idx, kind, val))
            continue
        prev_idx, prev_kind, prev_val = collapsed[-1]
        if prev_kind == kind:
            if (kind == "peak" and val > prev_val) or (kind == "valley" and val < prev_val):
                collapsed[-1] = (idx, kind, val)
        else:
            collapsed.append((idx, kind, val))
    return collapsed


def count_reps_sliding_window(
    pca_smooth: Optional[np.ndarray],
    timestamps: List[float],
    valid_start: int,
    valid_end: int,
    effective_fps: float,
    min_amp_floor: float = 0.015,
    person_present_mask: Optional[np.ndarray] = None,
    debug_out: Optional[Dict[str, Any]] = None,
    heavy_compound: bool = False,
) -> Tuple[List[Tuple[int, int, int]], float]:
    """
    Detect complete repetition cycles (start_frame, valley_frame, peak_frame)
    on smoothed 1D signal normalized to [0, 1] via (p5, p95) on active frames.
    Uses find_peaks(prominence=0.18, distance=0.65*fps) + strict alternating
    V-P-V-P extrema collapsing.
    """
    t0 = float(timestamps[0]) if timestamps else 0.0
    if pca_smooth is None or (valid_end - valid_start + 1) < 7:
        if debug_out is not None:
            debug_out["peak_times_s"] = []
            debug_out["valley_times_s"] = []
        return [], 0.0

    n = len(pca_smooth)
    active_mask = np.zeros(n, dtype=bool)
    if person_present_mask is not None and len(person_present_mask) == n:
        bridged = _fill_short_false_gaps(person_present_mask, max(2, int(round(0.60 * effective_fps))))
        active_mask[valid_start : valid_end + 1] = bridged[valid_start : valid_end + 1]
    else:
        active_mask[valid_start : valid_end + 1] = True

    active_idxs = np.where(active_mask)[0]
    if len(active_idxs) < 7:
        if debug_out is not None:
            debug_out["peak_times_s"] = []
            debug_out["valley_times_s"] = []
        return [], 0.0

    p5 = float(np.percentile(pca_smooth[active_idxs], 5))
    p95 = float(np.percentile(pca_smooth[active_idxs], 95))
    raw_span = max(0.0, p95 - p5)
    win_5s = max(5, min(len(active_idxs), int(round(5.0 * effective_fps))))
    step_5s = max(1, win_5s // 3)
    win_amps = []
    active_vals = pca_smooth[active_idxs]
    for s_w in range(0, max(1, len(active_vals) - win_5s + 1), step_5s):
        seg_w = active_vals[s_w : s_w + win_5s]
        amp_w = float(np.max(seg_w) - np.min(seg_w))
        if amp_w > 1e-4:
            win_amps.append(amp_w)
    typical_amp = float(np.median(win_amps)) if win_amps else raw_span
    norm_scale = min(raw_span, max(1e-4, 1.45 * typical_amp)) if typical_amp >= min_amp_floor else raw_span
    if norm_scale < max(0.025, min_amp_floor):
        if debug_out is not None:
            debug_out["signal_ptp_raw"] = round(raw_span, 4)
            debug_out["raw_peaks_count"] = 0
            debug_out["raw_valleys_count"] = 0
            debug_out["peak_times_s"] = []
            debug_out["valley_times_s"] = []
            debug_out["rejected_rep_reasons"] = [f"signal_ptp_too_small: {norm_scale:.4f}"]
        return [], norm_scale

    pca_seg = pca_smooth[valid_start : valid_end + 1]
    norm_seg = np.clip((pca_seg - p5) / max(1e-6, norm_scale), 0.0, 1.5)

    prom = 0.35 if heavy_compound else 0.20
    min_dist = max(int(round(1.2 * effective_fps)), 10) if heavy_compound else max(3, int(round(0.65 * effective_fps)))
    pad_w = min(4, len(norm_seg) - 1)
    norm_pad = np.pad(norm_seg, pad_width=pad_w, mode="reflect") if pad_w >= 1 else norm_seg

    pk_pad, _ = scipy.signal.find_peaks(norm_pad, prominence=prom, distance=min_dist)
    vl_pad, _ = scipy.signal.find_peaks(-norm_pad, prominence=prom, distance=min_dist)
    pk_list = sorted(set(valid_start + max(0, min(len(norm_seg) - 1, int(x) - pad_w)) for x in pk_pad))
    vl_list = sorted(set(valid_start + max(0, min(len(norm_seg) - 1, int(x) - pad_w)) for x in vl_pad))

    if len(pk_list) >= 1 and not any(v < pk_list[0] for v in vl_list):
        start_val = float(pca_smooth[valid_start])
        pk0_val = float(pca_smooth[pk_list[0]])
        if pk0_val - start_val >= 0.25 * norm_scale:
            v0 = valid_start + int(np.argmin(pca_smooth[valid_start : pk_list[0] + 1]))
            if float(pk0_val - pca_smooth[v0]) >= 0.18 * norm_scale:
                vl_list = [v0] + vl_list

    if len(vl_list) >= 1 and not any(p > vl_list[-1] for p in pk_list):
        search_sl = slice(vl_list[-1], valid_end + 1)
        pe = vl_list[-1] + int(np.argmax(pca_smooth[search_sl]))
        if float(pca_smooth[pe] - pca_smooth[vl_list[-1]]) >= 0.18 * norm_scale:
            pk_list.append(pe)

    extrema = _collapse_alternating_extrema(pk_list, vl_list, pca_smooth)
    reject_counts: Dict[str, int] = {}

    # Anti-subdivision filter: iteratively merge/prune micro-cycles caused by occlusion ripples
    if len(extrema) >= 4:
        pair_amps = [abs(float(extrema[k + 1][2]) - float(extrema[k][2])) for k in range(len(extrema) - 1)]
        ref_amp_ex = float(np.percentile(pair_amps, 75)) if pair_amps else 0.0
        min_excursion = 0.45 * ref_amp_ex
        changed = True
        while changed and len(extrema) >= 4:
            changed = False
            for k in range(len(extrema) - 1):
                idx_a, kind_a, val_a = extrema[k]
                idx_b, kind_b, val_b = extrema[k + 1]
                exc = abs(float(val_b) - float(val_a))
                dt_pair = float(timestamps[idx_b] - timestamps[idx_a])
                is_micro_amp = ref_amp_ex > 1e-6 and exc < min_excursion
                is_micro_dur = heavy_compound and dt_pair < 0.75
                if is_micro_amp or is_micro_dur:
                    if 0 < k and (k + 1) < (len(extrema) - 1):
                        extrema = extrema[:k] + extrema[k + 2 :]
                        reason_k = "merged_micro_amp" if is_micro_amp else "merged_micro_dur"
                        reject_counts[reason_k] = reject_counts.get(reason_k, 0) + 1
                        changed = True
                        break
                    elif k == 0:
                        extrema = extrema[1:]
                        reject_counts["merged_leading_micro"] = reject_counts.get("merged_leading_micro", 0) + 1
                        changed = True
                        break
                    else:
                        extrema = extrema[:-1]
                        reject_counts["merged_trailing_micro"] = reject_counts.get("merged_trailing_micro", 0) + 1
                        changed = True
                        break
            if changed:
                p_rem = [idx for idx, kind, _ in extrema if kind == "peak"]
                v_rem = [idx for idx, kind, _ in extrema if kind == "valley"]
                extrema = _collapse_alternating_extrema(p_rem, v_rem, pca_smooth)

    collapsed_pks = [idx for idx, kind, _ in extrema if kind == "peak"]
    collapsed_vls = [idx for idx, kind, _ in extrema if kind == "valley"]

    cand_windows: List[Tuple[int, int, int, float, bool]] = []
    for k in range(len(extrema) - 1):
        idx_a, kind_a, _ = extrema[k]
        idx_b, kind_b, _ = extrema[k + 1]
        if kind_a == "valley" and kind_b == "peak":
            vf, pf = idx_a, idx_b
            amp_rep = float(pca_smooth[pf] - pca_smooth[vf])
            conc_dur = float(timestamps[pf] - timestamps[vf])
            if amp_rep < 0.18 * norm_scale:
                reject_counts["amp_low"] = reject_counts.get("amp_low", 0) + 1
                continue
            if conc_dur < 0.25 or conc_dur > 6.5:
                reject_counts["dur_out_of_range"] = reject_counts.get("dur_out_of_range", 0) + 1
                continue

            has_prev_peak = k >= 1 and extrema[k - 1][1] == "peak"
            if has_prev_peak:
                sf = extrema[k - 1][0]
            else:
                sf = valid_start
                pre_max = float(np.max(pca_smooth[valid_start : vf + 1]))
                if pre_max - float(pca_smooth[vf]) >= 0.18 * norm_scale:
                    for f_sc in range(valid_start, vf):
                        if pre_max - float(pca_smooth[f_sc]) >= 0.10 * (pre_max - float(pca_smooth[vf])):
                            sf = max(valid_start, f_sc - 1)
                            break
                else:
                    sf = vf
            ecc_dur = float(timestamps[vf] - timestamps[sf])
            if ecc_dur > 6.5:
                sf = max(sf, vf - int(round(4.0 * effective_fps)))
            cand_windows.append((sf, vf, pf, amp_rep, has_prev_peak))

    rep_windows: List[Tuple[int, int, int]] = []
    if cand_windows:
        ref_amp = float(np.percentile([w[3] for w in cand_windows], 75))
        full_cycle_durs = [
            float(timestamps[w[2]] - timestamps[w[0]])
            for w in cand_windows
            if w[4] and w[2] > w[0]
        ]
        median_cycle_s = float(np.median(full_cycle_durs)) if len(full_cycle_durs) >= 4 else 0.0
        for (sf, vf, pf, amp, has_prev_peak) in cand_windows:
            cycle_dur = float(timestamps[pf] - timestamps[sf]) if pf > sf else float(timestamps[pf] - timestamps[vf])
            if amp < (0.45 if heavy_compound else 0.30) * ref_amp:
                reject_counts["below_ref_amp"] = reject_counts.get("below_ref_amp", 0) + 1
                continue
            if has_prev_peak and heavy_compound and cycle_dur < 1.5 and len(cand_windows) >= 2:
                reject_counts["cycle_lt_1_5s"] = reject_counts.get("cycle_lt_1_5s", 0) + 1
                continue
            if has_prev_peak and len(full_cycle_durs) >= 4 and median_cycle_s > 0.0 and cycle_dur < 0.40 * median_cycle_s:
                reject_counts["cycle_lt_40pct_median"] = reject_counts.get("cycle_lt_40pct_median", 0) + 1
                continue
            rep_windows.append((sf, vf, pf))

    if debug_out is not None:
        debug_out["signal_ptp_raw"] = round(raw_span, 4)
        debug_out["raw_peaks_count"] = len(collapsed_pks)
        debug_out["raw_valleys_count"] = len(collapsed_vls)
        debug_out["peak_times_s"] = [round(float(timestamps[p] - t0), 1) for p in collapsed_pks]
        debug_out["valley_times_s"] = [round(float(timestamps[v] - t0), 1) for v in collapsed_vls]
        debug_out["rejected_rep_reasons"] = [f"{k}: {v}" for k, v in reject_counts.items()]

    return rep_windows, norm_scale
