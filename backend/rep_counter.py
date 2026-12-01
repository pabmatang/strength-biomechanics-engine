"""
Clean, perspective-invariant repetition counter for MIA Biomechanics Engine.
Uses 1D PCA-1 end-effector trajectory computed strictly on `person_present` frames,
Savitzky-Golay (~0.35s) smoothing, robust [p5, p95] normalization to [0, 1],
and `find_peaks(prominence=0.25, distance=0.70*fps)` so consecutive reps never fuse.
"""

from typing import Dict, List, Optional, Tuple
import numpy as np
import scipy.signal


def _fill_short_false_gaps(mask: np.ndarray, max_gap_frames: int) -> np.ndarray:
    """Interpolate/bridge short False gaps (<= max_gap_frames) between True segments."""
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
    on `person_present` frames (interpolating short gaps <= 0.3s) and smooth with
    Savitzky-Golay (~0.35s, polyorder=2).
    """
    n = len(eff_x)
    if (valid_end - valid_start + 1) < 7 or n < 7:
        return None

    active_mask = np.zeros(n, dtype=bool)
    if person_present_mask is not None and len(person_present_mask) == n:
        bridged = _fill_short_false_gaps(person_present_mask, max(1, int(round(0.30 * effective_fps))))
        active_mask[valid_start : valid_end + 1] = bridged[valid_start : valid_end + 1]
    else:
        active_mask[valid_start : valid_end + 1] = True

    active_idxs = np.where(active_mask)[0]
    if len(active_idxs) < 7:
        return None

    # Interpolate eff_x/eff_y across any non-active frames using nearest active samples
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

    sg_win = max(5, int(round(0.35 * effective_fps)))
    if sg_win % 2 == 0:
        sg_win += 1
    sg_win = min(sg_win, len(proj_raw) if len(proj_raw) % 2 == 1 else len(proj_raw) - 1)
    if sg_win >= 5:
        return scipy.signal.savgol_filter(proj_raw, window_length=sg_win, polyorder=2)
    return proj_raw.copy()


def count_reps_sliding_window(
    pca_smooth: Optional[np.ndarray],
    timestamps: List[float],
    valid_start: int,
    valid_end: int,
    effective_fps: float,
    min_amp_floor: float = 0.015,
    person_present_mask: Optional[np.ndarray] = None,
) -> Tuple[List[Tuple[int, int, int]], float]:
    """
    Detect complete repetition cycles (start_frame, valley_frame, peak_frame)
    on smoothed 1D PCA-1 signal normalized to [0, 1] via (p5, p95) on active frames.
    Uses find_peaks(prominence=0.25, distance=0.70*fps) so consecutive reps never merge.
    Filters out phases outside [0.30s, 5.5s] or amplitudes < 0.35 * median_rep_rom.
    """
    if pca_smooth is None or (valid_end - valid_start + 1) < 7:
        return [], 0.0

    n = len(pca_smooth)
    active_mask = np.zeros(n, dtype=bool)
    if person_present_mask is not None and len(person_present_mask) == n:
        bridged = _fill_short_false_gaps(person_present_mask, max(1, int(round(0.30 * effective_fps))))
        active_mask[valid_start : valid_end + 1] = bridged[valid_start : valid_end + 1]
    else:
        active_mask[valid_start : valid_end + 1] = True

    active_idxs = np.where(active_mask)[0]
    if len(active_idxs) < 7:
        return [], 0.0

    p5 = float(np.percentile(pca_smooth[active_idxs], 5))
    p95 = float(np.percentile(pca_smooth[active_idxs], 95))
    raw_span = max(0.0, p95 - p5)
    # Use 5s sliding-window median amplitude on active frames so a 3x terminal outlier never inflates [p5, p95]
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
    norm_scale = min(raw_span, max(1e-4, 1.45 * typical_amp)) if typical_amp >= 0.030 else raw_span
    if norm_scale < max(0.030, min_amp_floor):
        return [], norm_scale

    pca_seg = pca_smooth[valid_start : valid_end + 1]
    norm_seg = np.clip((pca_seg - p5) / max(1e-6, norm_scale), 0.0, 1.5)

    prom = 0.25
    min_dist = max(3, int(round(0.70 * effective_fps)))
    pad_w = min(4, len(norm_seg) - 1)
    norm_pad = np.pad(norm_seg, pad_width=pad_w, mode="reflect") if pad_w >= 1 else norm_seg

    pk_pad, _ = scipy.signal.find_peaks(norm_pad, prominence=prom, distance=min_dist)
    vl_pad, _ = scipy.signal.find_peaks(-norm_pad, prominence=prom, distance=min_dist)
    pk_list = sorted(set(valid_start + max(0, min(len(norm_seg) - 1, int(x) - pad_w)) for x in pk_pad))
    vl_list = sorted(set(valid_start + max(0, min(len(norm_seg) - 1, int(x) - pad_w)) for x in vl_pad))

    if person_present_mask is not None and len(person_present_mask) == n:
        pk_list = [p for p in pk_list if active_mask[p]]
        vl_list = [v for v in vl_list if active_mask[v]]

    if len(pk_list) >= 1 and not any(v < pk_list[0] for v in vl_list):
        search_sl = slice(valid_start, pk_list[0] + 1)
        v0 = valid_start + int(np.argmin(pca_smooth[search_sl]))
        if active_mask[v0] and float(pca_smooth[pk_list[0]] - pca_smooth[v0]) >= 0.25 * norm_scale:
            vl_list = [v0] + vl_list

    if len(vl_list) >= 1 and not any(p > vl_list[-1] for p in pk_list):
        search_sl = slice(vl_list[-1], valid_end + 1)
        pe = vl_list[-1] + int(np.argmax(pca_smooth[search_sl]))
        if active_mask[pe] and float(pca_smooth[pe] - pca_smooth[vl_list[-1]]) >= 0.25 * norm_scale:
            pk_list.append(pe)

    cand_windows: List[Tuple[int, int, int, float]] = []
    prev_pk = valid_start
    for idx_v, vf in enumerate(vl_list):
        c_pks = [p for p in pk_list if p > vf and (timestamps[p] - timestamps[vf]) >= 0.30]
        if not c_pks:
            continue
        pf = c_pks[0]
        amp_rep = float(pca_smooth[pf] - pca_smooth[vf])
        conc_dur = float(timestamps[pf] - timestamps[vf])
        if amp_rep < 0.25 * norm_scale or conc_dur < 0.30 or conc_dur > 5.5:
            continue

        if idx_v == 0:
            pre_max = float(np.max(pca_smooth[valid_start : vf + 1]))
            if pre_max - float(pca_smooth[vf]) >= 0.25 * norm_scale:
                sf = valid_start
                for f_sc in range(valid_start, vf):
                    if pre_max - float(pca_smooth[f_sc]) >= 0.10 * (pre_max - float(pca_smooth[vf])):
                        sf = max(valid_start, f_sc - 1)
                        break
            else:
                sf = vf
        else:
            sf = max(prev_pk, valid_start)

        ecc_dur = float(timestamps[vf] - timestamps[sf])
        if ecc_dur > 5.5:
            sf = max(sf, vf - int(round(4.0 * effective_fps)))

        cand_windows.append((sf, vf, pf, amp_rep))
        prev_pk = pf

    if not cand_windows:
        return [], raw_span

    median_rep_rom = float(np.median([w[3] for w in cand_windows]))
    rep_windows = [(sf, vf, pf) for (sf, vf, pf, amp) in cand_windows if amp >= 0.35 * median_rep_rom]
    return rep_windows, raw_span
