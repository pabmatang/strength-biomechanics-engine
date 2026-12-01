"""
Clean, perspective-invariant repetition counter for MIA Biomechanics Engine.
Uses 1D PCA-1 end-effector trajectory with 5-second sliding-window median
amplitude thresholding so standing-up / racking outliers never inflate thresholds.
"""

from typing import Dict, List, Optional, Tuple
import numpy as np
import scipy.signal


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
) -> Optional[np.ndarray]:
    """Project 2D end-effector trajectory onto dominant PCA-1 axis and smooth with Savitzky-Golay."""
    v_sl = slice(valid_start, valid_end + 1)
    if (valid_end - valid_start + 1) < 7 or (np.ptp(eff_x[v_sl]) + np.ptp(eff_y[v_sl])) <= 0.015:
        return None

    mx = float(np.mean(eff_x[v_sl]))
    my = float(np.mean(eff_y[v_sl]))
    pts_v = np.column_stack([eff_x[v_sl] - mx, eff_y[v_sl] - my])
    cov = np.cov(pts_v, rowvar=False)
    ev_vals, ev_vecs = np.linalg.eigh(cov)
    v_pca = ev_vecs[:, int(np.argmax(ev_vals))]
    pts_all = np.column_stack([eff_x - mx, eff_y - my])
    proj_raw = pts_all @ v_pca

    # Orient concentric direction positive
    if is_pattern_a:
        if clean_primary_angle is not None and np.ptp(clean_primary_angle[v_sl]) >= 15.0:
            c_p = np.corrcoef(proj_raw[v_sl], -clean_primary_angle[v_sl])[0, 1]
            if not np.isnan(c_p) and c_p < 0:
                proj_raw = -proj_raw
        elif v_pca[1] > 0:
            proj_raw = -proj_raw
    else:
        if clean_primary_angle is not None and np.ptp(clean_primary_angle[v_sl]) >= 25.0:
            c_p = np.corrcoef(proj_raw[v_sl], clean_primary_angle[v_sl])[0, 1]
            if not np.isnan(c_p) and c_p < 0:
                proj_raw = -proj_raw
        elif v_pca[1] > 0:
            proj_raw = -proj_raw

    sg_win = max(5, int(round(0.45 * effective_fps)))
    if sg_win % 2 == 0:
        sg_win += 1
    sg_win = min(sg_win, len(proj_raw) if len(proj_raw) % 2 == 1 else len(proj_raw) - 1)
    if sg_win >= 5:
        return scipy.signal.savgol_filter(proj_raw, window_length=sg_win, polyorder=2)
    return proj_raw.copy()


def compute_sliding_typical_amplitude(
    signal_seg: np.ndarray,
    effective_fps: float,
    window_sec: float = 5.0,
) -> float:
    """
    Compute typical repetition amplitude as the median of peak-to-peak amplitudes
    over 5-second sliding windows. Immune to terminal standing-up / racking outliers.
    """
    n = len(signal_seg)
    if n < 3:
        return float(np.ptp(signal_seg)) if n > 0 else 0.0
    win = max(5, min(n, int(round(window_sec * effective_fps))))
    step = max(1, win // 3)
    win_amps: List[float] = []
    for start in range(0, max(1, n - win + 1), step):
        seg_w = signal_seg[start : start + win]
        amp_w = float(np.max(seg_w) - np.min(seg_w))
        if amp_w > 1e-4:
            win_amps.append(amp_w)
    if not win_amps:
        return float(np.max(signal_seg) - np.min(signal_seg))
    return float(np.median(win_amps))


def count_reps_sliding_window(
    pca_smooth: Optional[np.ndarray],
    timestamps: List[float],
    valid_start: int,
    valid_end: int,
    effective_fps: float,
    min_amp_floor: float = 0.015,
) -> Tuple[List[Tuple[int, int, int]], float]:
    """
    Detect complete repetition cycles (start_frame, valley_frame, peak_frame)
    on smoothed 1D PCA-1 signal using 5s sliding-window median amplitude thresholding.
    Filters out physiologically impossible half-cycles (<0.35s or >7.0s) or <40% typical_rep_amp.
    """
    if pca_smooth is None or (valid_end - valid_start + 1) < 7:
        return [], 0.0

    pca_seg = pca_smooth[valid_start : valid_end + 1]
    typical_rep_amp = compute_sliding_typical_amplitude(pca_seg, effective_fps, window_sec=5.0)
    if typical_rep_amp < 0.030:
        return [], typical_rep_amp

    prom = max(0.45 * typical_rep_amp, min_amp_floor)
    min_dist = max(3, int(round(0.75 * effective_fps)))
    pad_w = min(4, len(pca_seg) - 1)
    pca_pad = np.pad(pca_seg, pad_width=pad_w, mode="reflect") if pad_w >= 1 else pca_seg

    pk_pad, _ = scipy.signal.find_peaks(pca_pad, prominence=prom, distance=min_dist)
    vl_pad, _ = scipy.signal.find_peaks(-pca_pad, prominence=prom, distance=min_dist)
    pk_list = sorted(set(valid_start + max(0, min(len(pca_seg) - 1, int(x) - pad_w)) for x in pk_pad))
    vl_list = sorted(set(valid_start + max(0, min(len(pca_seg) - 1, int(x) - pad_w)) for x in vl_pad))

    if len(pk_list) >= 1 and not any(v < pk_list[0] for v in vl_list):
        v0 = valid_start + int(np.argmin(pca_smooth[valid_start : pk_list[0] + 1]))
        if float(pca_smooth[pk_list[0]] - pca_smooth[v0]) >= 0.40 * typical_rep_amp:
            vl_list = [v0] + vl_list

    if len(vl_list) >= 1 and not any(p > vl_list[-1] for p in pk_list):
        pe = vl_list[-1] + int(np.argmax(pca_smooth[vl_list[-1] : valid_end + 1]))
        if float(pca_smooth[pe] - pca_smooth[vl_list[-1]]) >= 0.40 * typical_rep_amp:
            pk_list.append(pe)

    rep_windows: List[Tuple[int, int, int]] = []
    prev_pk = valid_start
    for idx_v, vf in enumerate(vl_list):
        c_pks = [p for p in pk_list if p > vf and (timestamps[p] - timestamps[vf]) >= 0.35]
        if not c_pks:
            continue
        pf = c_pks[0]
        amp_rep = float(pca_smooth[pf] - pca_smooth[vf])
        conc_dur = float(timestamps[pf] - timestamps[vf])
        if amp_rep < 0.40 * typical_rep_amp or conc_dur < 0.35 or conc_dur > 7.0:
            continue

        if idx_v == 0:
            pre_max = float(np.max(pca_smooth[valid_start : vf + 1]))
            if pre_max - float(pca_smooth[vf]) >= 0.40 * typical_rep_amp:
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
        if ecc_dur > 7.0:
            sf = max(sf, vf - int(round(4.0 * effective_fps)))

        rep_windows.append((sf, vf, pf))
        prev_pk = pf

    return rep_windows, typical_rep_amp
