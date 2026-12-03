"""诊断时由标准实验台数据拟合模型 + 被试泵参照给出各诊断信号的健康预期值（接口沿用 ModelView）。

只用 bench.json 的 9 个诊断信号（流量只看供油流量1-2、回油流量1-2）。

线性化点 Q*（实际流量参照，故障隔离中各观测量都是相对它的偏离）：
- 有被试泵参照（该被试件的数据基准，或标定过的仿真模型）：Q* = 参照按电传转速、油温、P1 给出的流量；
  锚点（“实际流量”观测）表示“实际流量应等于该被试件的基准”，锚点偏离 = 被试泵出力相对基准的变化；
- 没有（学习中、未识别、方案中不判断）：Q* = 两只诊断流量计（扣除固有偏差）的均值，不设锚点，
  实际流量由两只流量计与 P5、P6 互相约束；不判断被试泵出力与温升。

各信号的预期：流量计 = Q*·(1 + 固有偏差)；P5、P6 = 标准实验台数据拟合模型(Q*, 油温, P1) × (1 + 安装偏差)；
P9 = P1 + 供油段压降(Q*, 油温) + 安装偏差；回油温度 = 供油温度 + 被试件温升（只用数据基准时）。
"""
import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set

import numpy as np
import pandas as pd

from pump_test_bench.app.adaptive import models as md, regression as rg
from pump_test_bench.app.diagnosis.bench_signals import (INLET_PRESSURE, RETURN_FLOW, RETURN_TEMPERATURE, SPEED,
                                                          SUPPLY_FLOW, SUPPLY_TEMPERATURE, SignalSet)
from pump_test_bench.app.diagnosis.checks import NOTICE, finding
from pump_test_bench.app.diagnosis.expectation import DECISIVE, OFF, Expected, ModelView

MODEL_ID = "bench_data"
MODEL_NAME = "标准实验台数据拟合模型"
STATE_TEXT = {"learning": "学习中", "ready": "已启用"}


@dataclass
class SpecimenRef:
    """被试泵参照：给定工况的健康流量（与温升）。kind = data（该被试件的数据基准）/ sim（仿真模型 + 标定）。"""
    kind: str
    label: str
    flow: Callable[[pd.DataFrame, float, float, float], Optional[float]]   # (数据段, 转速, 油温, P1) → 流量 L/h
    sigma: float
    outside: Callable[[float, float, float], list] = lambda n, t, p: []
    rise: Optional[Callable[[float, float, float], Optional[float]]] = None
    rise_sigma: float = 0.0
    meta: Dict = field(default_factory=dict)


@dataclass
class Layered:
    """一次诊断用到的模型与被试件信息（learning.context() 生成）。"""
    acfg: Dict
    bench: Dict
    bench_meta: Dict
    specimen: Optional[Dict] = None          # 被试件档案（None：未指定、未识别）
    ref: Optional[SpecimenRef] = None        # 被试泵参照（None：不判断）
    ref_note: str = ""                       # 没有参照的原因
    offsets: Dict[str, Dict] = field(default_factory=dict)   # 该被试件的安装偏差（流量计的只在数据基准启用后扣除）
    identification: Dict = field(default_factory=dict)       # {source, text, directory}
    learning: Dict = field(default_factory=dict)             # 学习进度（覆盖度）
    equipped: Optional[Set[str]] = None      # 该被试件的数据中有读数的诊断信号（None：未知）
    scheme: Dict = field(default_factory=dict)


@dataclass
class Expectation:
    q: Optional[float]
    anchor_kind: str
    anchor_sigma: float
    rows: Dict[str, Expected]
    elasticity: Dict[str, float]
    outside: List[str]
    notes: List[str]
    refs: Dict[str, Optional[float]]


def _floor(acfg: Dict, kind: str) -> float:
    return float((acfg.get("sigma_floor") or {}).get(kind, 0.0))


def _inflation(acfg: Dict, items) -> float:
    d = max((x[4] for x in items), default=0.0)
    return 1.0 + float(acfg.get("extrapolation_inflation", 2.0)) * d


VAR_TEXT = {"q": "实际流量", "t": "油温", "p": "P1", "n": "电传转速"}


def _outside_text(items, layer: str) -> List[str]:
    out = []
    for k, v, lo, hi, _ in items:
        if k == "q":
            v, lo, hi = math.exp(v), math.exp(lo), math.exp(hi)
        out.append(f"{layer}{VAR_TEXT.get(k, k)} {v:.4g}（建模范围 {lo:.4g}–{hi:.4g}）")
    return out


def expect(L: Layered, signals: SignalSet, seg: pd.DataFrame, values: Dict[str, float], speed: Optional[float],
           temp: float, p1: float, unusable: Set[str], thermal_steady: bool = True) -> Expectation:
    """thermal_steady：油温是否稳定（不稳定时回油温度滞后于供油温度，不给温升预期）。"""
    acfg, bench = L.acfg, L.bench
    S, R = signals.column(SUPPLY_FLOW), signals.column(RETURN_FLOW)
    diag = [c for c in (S, R) if c and c not in unusable and values.get(c)]
    meters = bench["meters"]
    q_meas = md.flow_reference(values, diag, temp, meters) if diag else None
    q_spec = None
    notes: List[str] = []
    outside: List[str] = []
    spec_far = []
    ref = L.ref
    if ref and speed:
        spec_out = ref.outside(speed, temp, p1)
        limit = float(acfg["specimen"].get("max_extrapolation", 0.25))
        spec_far = [x for x in spec_out if x[4] > limit]
        if spec_far:
            notes.append("工况超出被试泵参照的范围（" + "；".join(_outside_text(spec_far, "")) +
                         "），本次不判断被试泵出力与温升；这次的数据会用于扩展基准")
        else:
            q_spec = ref.flow(seg, speed, temp, p1)
            outside += _outside_text(spec_out, f"{ref.label}：")
    if q_spec:
        kind, q = "specimen", q_spec
        anchor = max(ref.sigma * _inflation(acfg, ref.outside(speed, temp, p1)), _floor(acfg, "anchor"))
    else:
        kind, q, anchor = "none", q_meas, 0.0
    rows: Dict[str, Expected] = {}
    elastic: Dict[str, float] = {}
    if not q:
        return Expectation(None, kind, anchor, rows, elastic, outside, notes,
                           {"measured": q_meas, "specimen": q_spec, "extrapolated": bool(spec_far)})
    bench_out = md.bench_outside(bench, q, temp, p1)
    outside += _outside_text(bench_out, "标准实验台数据拟合模型：")
    infl = _inflation(acfg, bench_out)
    far_flow = [x for x in bench_out if x[0] == "q" and x[4] > float(acfg["bench"].get("max_extrapolation", 0.1))]
    if far_flow:
        notes.append("实际流量超出标准实验台数据拟合模型的范围（" + "；".join(_outside_text(far_flow, "")) +
                     "），本次不比较 P5、P6、P9；这次的数据会用于扩展标准实验台数据拟合模型（新版本需在“诊断模型”页确认）")

    def meta(col):
        s = signals.by_column(col)
        return (s.unit, s.component) if s else ("", None)

    use_meter_offsets = q_spec is not None and ref is not None and ref.kind == "data"
    for col in (S, R):
        if not col or col in unusable:
            continue
        m = meters.get(col)
        b = md.meter_bias(m, q, temp)
        sigma = max((rg.noise(m) if m else 0.01) * infl, _floor(acfg, "flow"))
        off = L.offsets.get(col) if use_meter_offsets else None
        if off and off.get("meter"):
            cap = float(acfg["specimen"].get("meter_offset_cap", 0.01))
            b += max(-cap, min(cap, off["offset"]))
            if off.get("sigma") and off["n"] >= int(acfg["coverage"]["min_samples"]):
                sigma = max(off["sigma"] * infl, _floor(acfg, "flow"))
        unit, comp = meta(col)
        rows[col] = Expected(col, "流量", q * (1 + b), "relative", sigma, "flow", unit or "L/h", comp)
    shrink = acfg["specimen"]["offset_shrink"]
    for col, o in bench["outputs"].items():
        if col in unusable or far_flow:
            continue
        off = L.offsets.get(col) or {"offset": 0.0, "n": 0}
        y = md.bench_predict(bench, col, q, temp, p1) + off["offset"]
        value = md.output_value(o, y, values)
        if value is None:
            continue
        if off.get("sigma") and off["n"] >= int(acfg["coverage"]["min_samples"]):
            sigma = off["sigma"] * infl          # 该被试件自己的离散（样本够多时）
        else:
            prior = float((acfg["bench"].get("offset_prior") or {}).get(o["form"], 0.0))
            tau = max(float(o.get("tau", 0.0)), prior) * shrink / (off["n"] + shrink)
            sigma = math.hypot(rg.noise(o["fit"]) * infl, tau)
        unit, comp = meta(col)
        if o["form"] == "log":
            rows[col] = Expected(col, col, value, "relative", max(sigma, _floor(acfg, "pressure")), "pressure",
                                 unit or "MPa", comp)
            e = md.elasticity(bench, col, q, temp, p1)
            elastic[col] = e if e is not None and 0.1 < e < 3 else 0.8
        else:
            rows[col] = Expected(col, f"{col}（供油段压降）", value, "absolute", max(sigma, _floor(acfg, "difference")),
                                 "pressure", unit or "MPa", comp)
    tr = signals.column(RETURN_TEMPERATURE)
    rise = ref.rise(speed, temp, p1) if (q_spec and ref.rise and speed) else None
    if tr and tr not in unusable and rise is not None and thermal_steady:
        unit, comp = meta(tr)
        rows[tr] = Expected(tr, "回油温度", temp + rise, "absolute", max(ref.rise_sigma, _floor(acfg, "rise")),
                            "temperature", unit or "℃", comp)
    return Expectation(q, kind, anchor, rows, elastic, outside, notes,
                       {"measured": q_meas, "specimen": q_spec, "extrapolated": bool(spec_far)})


def _mean(seg: pd.DataFrame, col: Optional[str]) -> Optional[float]:
    if not col or col not in seg.columns:
        return None
    v = pd.to_numeric(seg[col], errors="coerce").dropna()
    return float(v.mean()) if len(v) else None


def _inputs(seg: pd.DataFrame, signals: SignalSet, unusable: Set[str]):
    speed_col, p1_col = signals.column(SPEED), signals.column(INLET_PRESSURE)
    temp_col = signals.column(SUPPLY_TEMPERATURE)
    speed = _mean(seg, speed_col) if speed_col not in unusable else None
    p1 = _mean(seg, p1_col) if p1_col not in unusable else None
    temp = _mean(seg, temp_col) if temp_col and temp_col not in unusable else None
    if temp is not None and not -40 <= temp <= 120:
        temp = None
    return speed, temp, p1, temp_col


def _second_means(seg: pd.DataFrame, col: Optional[str]) -> Optional[pd.Series]:
    if not col or col not in seg.columns:
        return None
    from pump_test_bench.app.diagnosis.signals import time_axis
    v = pd.to_numeric(seg[col], errors="coerce")
    m = v.groupby(np.floor(time_axis(seg)).astype(int)).mean().dropna()
    return m if len(m) >= 2 else None


def _temperature_drift(seg: pd.DataFrame, col: Optional[str]) -> tuple:
    """稳定段内油温（1 秒均值）的最大变化，以及单向变化的方向（+1 升温、−1 降温；来回波动时为 0）。"""
    m = _second_means(seg, col)
    if m is None:
        return 0.0, 0
    k = max(1, len(m) // 5)
    span, net = float(m.max() - m.min()), float(m.iloc[-k:].mean() - m.iloc[:k].mean())
    return span, int(np.sign(net)) if span > 0 and abs(net) >= 0.6 * span else 0


def _thermal(seg: pd.DataFrame, supply_col: Optional[str], return_col: Optional[str]) -> Dict:
    """油温是否处于热平衡的依据：供油温度在段内的变化范围与方向，回油温度的变化速度（℃/min）。"""
    drift, trend = _temperature_drift(seg, supply_col)
    out = {"drift": drift, "trend": trend}
    s = _second_means(seg, supply_col)
    if s is not None:
        out.update(supply_min=float(s.min()), supply_max=float(s.max()), supply_mean=float(s.mean()))
    r = _second_means(seg, return_col)
    if r is not None and len(r) >= 5:
        x = np.asarray(r.index, dtype=float)
        out["return_rate"] = float(np.polyfit(x - x.mean(), r.to_numpy(dtype=float), 1)[0] * 60.0)
    return out


def _values(seg: pd.DataFrame, columns) -> Dict[str, float]:
    out = {}
    for c in columns:
        v = _mean(seg, c)
        if v is not None:
            out[c] = v
    return out


def specimen_text(L: Layered) -> str:
    sp = L.specimen
    if not sp:
        return "未指定被试件"
    return sp["name"] + (f"（型号 {sp['model_code']}）" if sp.get("model_code") else "")


def model_view(seg: pd.DataFrame, cfg: Dict, signals: SignalSet, unusable: Set[str], L: Layered) -> ModelView:
    bench_s, spec_s = L.scheme.get("bench", {}), L.scheme.get("specimen", {})
    mode = bench_s.get("mode", DECISIVE)
    label = f"试验台 v{L.bench_meta.get('version')}" + (f" · {L.ref.label}" if L.ref else "")
    view = ModelView(False, MODEL_ID, MODEL_NAME, mode, label, L.bench_meta.get("created"))
    view.layer = layer_info(L)
    view.limit_k = (float(bench_s.get("sigma_warn", 4.0)), float(bench_s.get("sigma_alarm", 7.0)))
    view.specimen_k = (float(spec_s.get("sigma_warn", 4.0)), float(spec_s.get("sigma_alarm", 7.0)))
    view.specimen_mode = spec_s.get("mode", DECISIVE) if L.ref else OFF
    view.turbine_mode = (L.scheme.get("auxiliary") or {}).get("turbine", DECISIVE)
    if mode == OFF:
        view.notes.append("标准实验台数据拟合模型已在诊断方案中关闭")
        return view
    speed, temp, p1, temp_col = _inputs(seg, signals, unusable)
    missing = [name for name, v in (("油温", temp), ("P1进口压力", p1)) if v is None]
    if missing:
        view.notes.append(f"工况信号 {'、'.join(missing)} 不可用，无法计算模型预期值")
        return view
    cols = set(signals.columns) | {o.get("minus") for o in L.bench["outputs"].values()}
    values = _values(seg, [c for c in cols if c])
    tr_col = signals.column(RETURN_TEMPERATURE)
    view.thermal = _thermal(seg, temp_col, tr_col if tr_col not in unusable else None)
    view.thermal["steady"] = view.thermal["drift"] <= float(L.acfg["quality"]["max_temperature_drift"])
    view.thermal["lag_minutes"] = float((L.acfg.get("thermal") or {}).get("lag_minutes", 3.0))
    ex = expect(L, signals, seg, values, speed, temp, p1, unusable)
    view.notes += ex.notes
    if not ex.q:
        view.notes.append("没有可用的流量读数，无法确定实际流量")
        return view
    view.condition = {k: v for k, v in (("实际流量参照", ex.q), ("电传转速", speed), ("油温", temp), ("进口压力", p1))
                      if v is not None}
    view.outside = ex.outside
    view.expected = ex.rows
    view.elasticity = ex.elasticity
    view.anchor_kind = ex.anchor_kind
    view.obs_sigma = {c: e.sigma for c, e in ex.rows.items() if e.kind in ("flow", "pressure") and e.mode == "relative"}
    if ex.anchor_kind != "none":
        from pump_test_bench.app.diagnosis.hypotheses import ANCHOR
        view.obs_sigma[ANCHOR] = ex.anchor_sigma
    view.available = bool(view.expected)
    view.layer["flow_reference"] = {"anchor": ex.anchor_kind, "q": ex.q, **ex.refs}
    view.notices = _notices(L, ex)

    def predict_frame(part: pd.DataFrame) -> Dict[str, float]:
        sp, t, p, _ = _inputs(part, signals, unusable)
        if t is None or p is None:
            return {}
        e = expect(L, signals, part, _values(part, [c for c in cols if c]), sp, t, p, unusable)
        return {c: x.value for c, x in e.rows.items()}

    view.predict_frame = predict_frame
    return view


def layer_info(L: Layered) -> Dict:
    sp = L.specimen
    ref = L.ref
    return {
        "specimen": {"id": sp["id"], "name": sp["name"], "model_code": sp.get("model_code") or "",
                     "serial": sp.get("serial") or "", "state": sp["state"],
                     "state_text": STATE_TEXT.get(sp["state"], sp["state"])} if sp else None,
        "identification": L.identification,
        "bench": {"id": L.bench_meta.get("id"), "version": L.bench_meta.get("version"),
                  "created": L.bench_meta.get("created"), "samples": L.bench.get("samples")},
        "reference": ({"kind": ref.kind, "label": ref.label, "error": ref.sigma, **ref.meta} if ref else None),
        "reference_note": L.ref_note,
        "specimen_model": ({"id": ref.meta.get("id"), "version": ref.meta.get("version"),
                            "created": ref.meta.get("created"), "error": ref.sigma, "rise": ref.rise is not None}
                           if ref and ref.kind == "data" else None),
        "offsets": {c: round(o["offset"], 5) for c, o in L.offsets.items() if not o.get("meter")},
        "learning": L.learning,
        "scheme": L.scheme,
    }


def _notices(L: Layered, ex: Expectation) -> List[Dict]:
    out = []
    name = specimen_text(L)
    if not ex.refs.get("specimen"):
        if ex.refs.get("extrapolated"):
            pass   # 原因已在模型说明中
        elif L.specimen and L.specimen["state"] == "learning" and L.ref is None and not L.ref_note:
            prog = L.learning or {}
            text = (f"被试件“{name}”还在学习中（已有合格健康样本 {prog.get('samples', 0)} 条"
                    + (f"，还缺：{'；'.join(prog.get('missing') or [])}" if prog.get("missing") else "") + "）。"
                    "本次只按标准实验台数据拟合模型诊断流量计、压力测点、管路与泄漏；被试泵出力与温升在该被试件的基准建立后才判断")
            out.append(finding("specimen", NOTICE, "被试件学习中", text, "specimen", "被试件", None))
        elif not L.specimen and L.ref is None and not L.ref_note:
            out.append(finding("specimen", NOTICE, "未指定被试件",
                               "没有指定被试件，也无法按目录识别：只按标准实验台数据拟合模型诊断流量计、压力测点、管路与泄漏，"
                               "不判断被试泵出力与温升。可在“诊断模型”页建立被试件档案", "specimen", "被试件", None))
        elif L.ref_note:
            out.append(finding("specimen", NOTICE, "未判断被试泵", L.ref_note, "specimen", "被试件", None))
    else:
        obs = ex.refs.get("measured")
        if obs:
            dev = obs / ex.refs["specimen"] - 1
            lim = float(L.acfg["identification"]["mismatch"])
            if abs(dev) > lim:
                out.append(finding("specimen", NOTICE, "流量特性与所选被试件明显不符",
                                   f"实测流量 {obs:.1f} L/h，“{name}”的被试泵参照（{L.ref.label}）为 {ex.refs['specimen']:.1f} L/h"
                                   f"（{dev * 100:+.1f}%，超过 ±{lim * 100:.0f}%）。请确认在台的被试件是否选对；"
                                   "如果确实是该被试件，说明其状态变化很大（如维修后），可在“诊断模型”页重新学习",
                                   "specimen", "被试件", None, dev * 100))
    if L.identification.get("source") == "signature":
        out.append(finding("specimen", NOTICE, "按流量特性推断被试件", L.identification.get("text", ""),
                           "specimen", "被试件", None))
    return out
