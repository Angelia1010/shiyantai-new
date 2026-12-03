"""从数据文件中取出训练样本：一个稳定段 = 一条样本。

样本只保存稳定段的均值与质量指标（几十个数），不保存原始数据行：一次测试只产生一两条样本，
积累几年也只有几千条，重新训练全部模型不到一秒；同时每条样本都记着来源文件和时间段，可以追溯。

一个文件里有几个工况（如升速过程中几个转速平台）时，切出几个稳定段，每段一条样本。

质量门槛（config/adaptive.json 的 quality），不合格的样本仍然入库（便于查看原因），但不参与训练：
- 稳定段时长 ≥ min_duration_s；
- 稳定段内油温变化 ≤ max_temperature_drift（油温还在变时流量、压力都不是该油温下的稳态值）；
- 转速波动 ≤ max_speed_cv；
- P1 偏离最近的设定档位 ≤ max_setpoint_error；
- 实际流量 ≥ min_flow。
"""
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from pump_test_bench.app.diagnosis.signals import Segment, find_steady, time_axis

PRESSURE_COLUMNS = ("P1进口压力", "P5低压压力", "P6定压压力", "P9控制腔压力")
EXTRA_COLUMNS = ("回油质量流量1", "回油质量流量2", "回油温度1-2", "供油温度1-1")


def _num(df: pd.DataFrame, col: str) -> Optional[np.ndarray]:
    if col not in df.columns:
        return None
    return pd.to_numeric(df[col], errors="coerce").to_numpy(dtype=float)


def valid_flows(df: pd.DataFrame, columns: List[str], min_flow: float) -> List[str]:
    out = []
    for c in columns:
        v = _num(df, c)
        if v is not None and np.isfinite(v).any() and np.nanmedian(v) > min_flow and np.nanstd(v) > 0:
            out.append(c)
    return out


def _segments(values: np.ndarray, t: np.ndarray, steady_cfg: Dict, min_duration: float, depth: int = 0) -> List[Segment]:
    """递归找出所有足够长的稳定段（先找最长的，再在它两侧继续找）。"""
    if len(values) < 10 or depth > 4:
        return []
    seg = find_steady(values, t, steady_cfg)
    if not seg.found or seg.duration < min_duration:
        return []
    out = [seg]
    for lo, hi in ((0, seg.start), (seg.end, len(values))):
        if hi - lo < 10:
            continue
        for sub in _segments(values[lo:hi], t[lo:hi], steady_cfg, min_duration, depth + 1):
            out.append(Segment(sub.start + lo, sub.end + lo, sub.start_s, sub.end_s, True))
    return out


def _distinct(segments: List[Segment], speed: Optional[np.ndarray]) -> List[Segment]:
    """同一工况被毛刺切成的几段只保留最长的一段（转速相差 3% 以内视为同一工况）。"""
    kept: List[Segment] = []
    for seg in sorted(segments, key=lambda s: -s.duration):
        if speed is not None:
            n = float(np.nanmean(speed[seg.start:seg.end]))
            if any(abs(n / max(float(np.nanmean(speed[k.start:k.end])), 1e-9) - 1) < 0.03 for k in kept):
                continue
        elif kept:
            continue
        kept.append(seg)
    return sorted(kept, key=lambda s: s.start)


def _window_range(x: np.ndarray, t: np.ndarray, window: float = 1.0) -> float:
    ids = np.floor((t - t[0]) / window).astype(int)
    m = pd.Series(x).groupby(ids).mean().dropna()
    return float(m.max() - m.min()) if len(m) else 0.0


def nearest_setpoint(value: float, setpoints: List[float]) -> float:
    return min(setpoints, key=lambda s: abs(s - value)) if setpoints else value


def extract(df: pd.DataFrame, acfg: Dict, diag_cfg: Dict, setpoints: Optional[List[float]] = None) -> List[Dict]:
    """返回样本列表（可能为空：没有流量或没有稳定段）。"""
    q = acfg["quality"]
    inputs = acfg["inputs"]
    flows = valid_flows(df, acfg["flow_columns"], q["min_flow"])
    if not flows:
        return []
    t = time_axis(df)
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)   # 个别行所有流量计都没有读数
            consensus = np.nanmedian(np.vstack([_num(df, c) for c in flows]), axis=0)
    steady = dict(diag_cfg.get("steady") or {})
    speed = _num(df, inputs["speed"])
    segs = _distinct(_segments(consensus, t, steady, float(steady.get("min_duration_s", 5))), speed)
    temp_cols = [inputs["temperature"]] + list(inputs.get("temperature_fallback") or [])
    out = []
    for seg in segs:
        sl = slice(seg.start, seg.end)
        tt = t[sl]
        means: Dict[str, float] = {}
        for col in list(acfg["flow_columns"]) + list(PRESSURE_COLUMNS) + list(EXTRA_COLUMNS) + \
                [inputs["speed"], inputs["return_temperature"]] + temp_cols:
            v = _num(df, col)
            if v is not None and np.isfinite(v[sl]).any():
                means[col] = float(np.nanmean(v[sl]))
        temp_col = next((c for c in temp_cols if c in means and -40 <= means[c] <= 120), None)
        sample = {
            "segment": [round(seg.start_s, 2), round(seg.end_s, 2)],
            "duration": round(seg.duration, 2),
            "rows": seg.end - seg.start,
            "flows": [c for c in flows if c in means],
            "values": means,
            "speed": means.get(inputs["speed"]),
            "temperature": means.get(temp_col) if temp_col else None,
            "temperature_column": temp_col,
            "return_temperature": means.get(inputs["return_temperature"]),
            "p1": means.get(inputs["inlet_pressure"]),
            "flow": float(np.median([means[c] for c in flows if c in means])),
        }
        reasons = []
        if seg.duration < q["min_duration_s"]:
            reasons.append(f"稳定段只有 {seg.duration:.0f} 秒（至少 {q['min_duration_s']:.0f} 秒）")
        if temp_col:
            drift = _window_range(_num(df, temp_col)[sl], tt)
            sample["temperature_drift"] = round(drift, 2)
            if drift > q["max_temperature_drift"]:
                reasons.append(f"稳定段内油温变化 {drift:.1f} ℃（不超过 {q['max_temperature_drift']:.0f} ℃）")
        else:
            reasons.append("没有有效的油温")
        if speed is not None and sample["speed"]:
            cv = float(np.nanstd(speed[sl]) / max(abs(sample["speed"]), 1e-9))
            sample["speed_cv"] = round(cv, 5)
            if cv > q["max_speed_cv"]:
                reasons.append(f"转速波动 {cv * 100:.1f}%")
        else:
            reasons.append("没有电传转速")
        if sample["p1"] is not None and setpoints:
            err = abs(sample["p1"] - nearest_setpoint(sample["p1"], setpoints))
            sample["setpoint_error"] = round(err, 4)
            if err > q["max_setpoint_error"]:
                reasons.append(f"P1 偏离设定档位 {err:.3f} MPa")
        elif sample["p1"] is None:
            reasons.append("没有 P1 进口压力")
        if sample["flow"] < q["min_flow"]:
            reasons.append("流量过小")
        sample["quality"] = {"ok": not reasons, "reasons": reasons}
        out.append(sample)
    return out
