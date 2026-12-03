"""诊断时由两层模型给出各信号的健康预期值（替代原来按电传转速的单一仿真模型，接口不变：ModelView）。

线性化点 Q*（实际流量参照，故障隔离中各观测量都是相对它的偏离）：
- 被试件已启用模型：Q* = 被试件健康基准按电传转速、油温、P1 给出的流量；锚点（“实际流量”观测）表示
  “实际流量应等于该被试件的基准”，离散为被试件模型的交叉验证误差。锚点偏离 = 被试泵出力相对自身基准的变化；
- 学习中 / 未知被试件：Q* = 辅助流量计（不参与诊断的其他流量计、齿轮流量计）扣除固有偏差后的中位数，
  锚点表示“实际流量应等于辅助流量计的读数”；不判断被试泵出力（没有基准）；
- 没有辅助流量计：Q* = 两只诊断流量计的均值，不设锚点，实际流量由 P5、P6 约束。

各信号的预期：流量计 = Q*·(1 + 固有偏差)；P5、P6 = 台架模型(Q*, 油温, P1) × (1 + 安装偏差)；
P9 = P1 + 台架供油段压降(Q*, 油温) + 安装偏差；回油温度 = 供油温度 + 被试件温升（只在被试件模型启用后）。
"""
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

import numpy as np
import pandas as pd

from pump_test_bench.app.adaptive import models as md, regression as rg
from pump_test_bench.app.diagnosis.bench_signals import (INLET_PRESSURE, RETURN_FLOW, RETURN_TEMPERATURE, SPEED,
                                                          SUPPLY_FLOW, SUPPLY_TEMPERATURE, SignalSet)
from pump_test_bench.app.diagnosis.checks import NOTICE, finding
from pump_test_bench.app.diagnosis.expectation import DECISIVE, OFF, Expected, ModelView

MODEL_ID = "bench"   # 沿用原标准台系统模型的 id：诊断方案（参与结论 / 仅作参考 / 关闭）对两层模型同样有效
MODEL_NAME = "两层模型（台架 + 被试件）"
STATE_TEXT = {"learning": "学习中", "ready": "已启用"}


@dataclass
class Layered:
    """一次诊断用到的模型与被试件信息（learning.context() 生成）。"""
    acfg: Dict
    bench: Dict
    bench_meta: Dict
    specimen: Optional[Dict] = None          # 被试件档案（None：未指定、未识别）
    spec_model: Optional[Dict] = None        # 启用中的被试件模型
    spec_meta: Optional[Dict] = None
    offsets: Dict[str, Dict] = field(default_factory=dict)   # 台架输出在该被试件上的安装偏差
    identification: Dict = field(default_factory=dict)       # {source, text, directory}
    channels: List[Dict] = field(default_factory=list)       # 通道自检的说明
    learning: Dict = field(default_factory=dict)             # 学习进度（覆盖度）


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


def expect(L: Layered, signals: SignalSet, values: Dict[str, float], speed: Optional[float], temp: float,
           p1: float, unusable: Set[str], active_flow: float, thermal_steady: bool = True) -> Expectation:
    """thermal_steady：油温是否稳定（不稳定时回油温度滞后于供油温度，不给温升预期）。"""
    acfg, bench = L.acfg, L.bench
    S, R = signals.column(SUPPLY_FLOW), signals.column(RETURN_FLOW)
    diag = [c for c in (S, R) if c and c not in unusable and values.get(c)]
    aux = [c for c in acfg["flow_columns"] if c not in (S, R) and c not in unusable
           and (values.get(c) or 0) > active_flow]
    meters = bench["meters"]
    q_aux = md.flow_reference(values, aux, temp, meters) if aux else None
    q_meas = md.flow_reference(values, diag, temp, meters) if diag else None
    q_spec = md.specimen_flow(L.spec_model, speed, temp, p1) if (L.spec_model and speed) else None
    notes: List[str] = []
    outside: List[str] = []
    spec_far = []
    if q_spec:
        # 远超被试件基准的建模范围：外推不可靠，本次不以被试件基准为参照（不判断出力与温升）
        limit = float(acfg["specimen"].get("max_extrapolation", 0.25))
        spec_far = [x for x in md.specimen_outside(L.spec_model, speed, temp, p1) if x[4] > limit]
        if spec_far:
            notes.append("工况超出该被试件健康基准的范围（" + "；".join(_outside_text(spec_far, "")) +
                         "），本次不判断被试泵出力与温升；这次的数据会用于扩展基准")
            q_spec = None
    if q_spec:
        kind, q = "specimen", q_spec
        spec_out = md.specimen_outside(L.spec_model, speed, temp, p1)
        outside += _outside_text(spec_out, "被试件模型：")
        anchor = max(rg.noise(L.spec_model["flow"]) * _inflation(acfg, spec_out), _floor(acfg, "anchor"))
    elif q_aux:
        kind, q = "auxiliary", q_aux
        anchor = max(min(rg.noise(meters[c]) if c in meters else 0.01 for c in aux), _floor(acfg, "anchor"))
    else:
        kind, q, anchor = "none", q_meas, 0.0
    rows: Dict[str, Expected] = {}
    elastic: Dict[str, float] = {}
    if not q:
        return Expectation(None, kind, anchor, rows, elastic, outside, notes,
                           {"aux": q_aux, "measured": q_meas, "specimen": q_spec})
    bench_out = md.bench_outside(bench, q, temp, p1)
    outside += _outside_text(bench_out, "台架模型：")
    infl = _inflation(acfg, bench_out)
    far_flow = [x for x in bench_out if x[0] == "q" and x[4] > float(acfg["bench"].get("max_extrapolation", 0.1))]
    if far_flow:
        notes.append("实际流量超出台架模型的范围（" + "；".join(_outside_text(far_flow, "")) +
                     "），本次不比较 P5、P6、P9；这次的数据会用于扩展台架模型（新版本需在“被试件与模型”中确认）")

    def meta(col):
        s = signals.by_column(col)
        return (s.unit, s.component) if s else ("", None)

    for col in (S, R):
        if not col or col in unusable:
            continue
        m = meters.get(col)
        if m is None:
            notes.append(f"{col} 没有固有偏差数据（台架模型训练时该通道没有读数），按 0 计")
        b = md.meter_bias(m, q, temp)
        sigma = max((rg.noise(m) if m else 0.01) * infl, _floor(acfg, "flow"))
        off = L.offsets.get(col) if L.spec_model is not None else None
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
    rise = md.specimen_rise(L.spec_model, speed, temp, p1) if (L.spec_model and speed and not spec_far) else None
    if tr and tr not in unusable and rise is not None and thermal_steady:
        unit, comp = meta(tr)
        rows[tr] = Expected(tr, "回油温度", temp + rise, "absolute",
                            max(rg.noise(L.spec_model["rise"]), _floor(acfg, "rise")), "temperature", unit or "℃", comp)
    return Expectation(q, kind, anchor, rows, elastic, outside, notes,
                       {"aux": q_aux, "measured": q_meas, "specimen": q_spec, "extrapolated": bool(spec_far)})


def _mean(seg: pd.DataFrame, col: Optional[str]) -> Optional[float]:
    if not col or col not in seg.columns:
        return None
    v = pd.to_numeric(seg[col], errors="coerce").dropna()
    return float(v.mean()) if len(v) else None


def _inputs(seg: pd.DataFrame, L: Layered, signals: SignalSet, unusable: Set[str]):
    speed_col, p1_col = signals.column(SPEED), signals.column(INLET_PRESSURE)
    temp_cols = [signals.column(SUPPLY_TEMPERATURE)] + list(L.acfg["inputs"].get("temperature_fallback") or [])
    temp_col = next((c for c in temp_cols if c and c not in unusable and _mean(seg, c) is not None
                     and -40 <= _mean(seg, c) <= 120), None)
    speed = _mean(seg, speed_col) if speed_col not in unusable else None
    p1 = _mean(seg, p1_col) if p1_col not in unusable else None
    return speed, (_mean(seg, temp_col) if temp_col else None), p1, temp_col


def _temperature_drift(seg: pd.DataFrame, col: Optional[str]) -> float:
    """稳定段内油温（1 秒均值）的最大变化。"""
    if not col or col not in seg.columns:
        return 0.0
    from pump_test_bench.app.diagnosis.signals import time_axis
    v = pd.to_numeric(seg[col], errors="coerce")
    t = time_axis(seg)
    m = v.groupby(np.floor(t).astype(int)).mean().dropna()
    return float(m.max() - m.min()) if len(m) else 0.0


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
    name = sp["name"] + (f"（型号 {sp['model_code']}）" if sp.get("model_code") else "")
    return name


def model_view(seg: pd.DataFrame, cfg: Dict, signals: SignalSet, unusable: Set[str], profile: Optional[Dict],
               L: Layered) -> ModelView:
    mode = ((profile or {}).get(MODEL_ID) or {}).get("mode") or DECISIVE
    label = f"台架 v{L.bench_meta.get('version')}" + (f" · 被试件 v{L.spec_meta['version']}" if L.spec_meta else "")
    view = ModelView(False, MODEL_ID, MODEL_NAME, mode, label, L.bench_meta.get("created"))
    view.layer = layer_info(L)
    lk = L.acfg.get("limit_sigma") or {}
    view.limit_k = (float(lk.get("warn", 4.0)), float(lk.get("alarm", 8.0)))
    if mode == OFF:
        view.notes.append(f"{MODEL_NAME}已在诊断方案中关闭")
        return view
    speed, temp, p1, temp_col = _inputs(seg, L, signals, unusable)
    missing = [name for name, v in (("油温", temp), ("P1进口压力", p1)) if v is None]
    if missing:
        view.notes.append(f"工况信号 {'、'.join(missing)} 不可用，无法计算模型预期值")
        return view
    active_flow = float(cfg["thresholds"]["active_flow"])
    cols = set(L.acfg["flow_columns"]) | set(signals.columns) | {o.get("minus") for o in L.bench["outputs"].values()}
    values = _values(seg, [c for c in cols if c])
    drift = _temperature_drift(seg, temp_col)
    steady = drift <= float(L.acfg["quality"]["max_temperature_drift"])
    ex = expect(L, signals, values, speed, temp, p1, unusable, active_flow, steady)
    view.notes += ex.notes
    if not steady and L.spec_model is not None and L.spec_model.get("rise_enabled"):
        view.notes.append(f"稳定段内油温变化 {drift:.1f} ℃，回油温度滞后于供油温度，本次不做温升检查")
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
    view.notices = _notices(L, ex, speed, temp, p1)
    if temp_col and temp_col != signals.column(SUPPLY_TEMPERATURE):
        view.notes.append(f"{signals.column(SUPPLY_TEMPERATURE)} 不可用，油温改用 {temp_col}")

    def predict_frame(part: pd.DataFrame) -> Dict[str, float]:
        sp, t, p, _ = _inputs(part, L, signals, unusable)
        if t is None or p is None:
            return {}
        e = expect(L, signals, _values(part, [c for c in cols if c]), sp, t, p, unusable, active_flow, steady)
        return {c: x.value for c, x in e.rows.items()}

    view.predict_frame = predict_frame
    return view


def layer_info(L: Layered) -> Dict:
    sp = L.specimen
    info = {
        "specimen": {"id": sp["id"], "name": sp["name"], "model_code": sp.get("model_code") or "",
                     "serial": sp.get("serial") or "", "state": sp["state"],
                     "state_text": STATE_TEXT.get(sp["state"], sp["state"])} if sp else None,
        "identification": L.identification,
        "bench": {"id": L.bench_meta.get("id"), "version": L.bench_meta.get("version"),
                  "created": L.bench_meta.get("created"), "samples": L.bench.get("samples")},
        "specimen_model": ({"id": L.spec_meta.get("id"), "version": L.spec_meta.get("version"),
                            "created": L.spec_meta.get("created"), "error": L.spec_model["flow"]["sigma"],
                            "rise": bool(L.spec_model.get("rise_enabled"))} if L.spec_meta else None),
        "offsets": {c: round(o["offset"], 5) for c, o in L.offsets.items() if not o.get("meter")},
        "meter_offsets": ({c: round(o["offset"], 5) for c, o in L.offsets.items() if o.get("meter")}
                          if L.spec_model is not None else {}),
        "channels": L.channels,
        "learning": L.learning,
    }
    return info


def _notices(L: Layered, ex: Expectation, speed, temp, p1) -> List[Dict]:
    out = []
    name = specimen_text(L)
    if L.spec_model is None:
        if L.specimen:
            prog = L.learning or {}
            text = (f"被试件“{name}”还在学习中（已有合格健康样本 {prog.get('samples', 0)} 条"
                    + (f"，还缺：{'；'.join(prog.get('missing') or [])}" if prog.get("missing") else "") + "）。"
                    "本次只按台架模型诊断流量计、压力测点、管路与泄漏；被试泵出力与温升在被试件模型建立后才判断")
        else:
            text = ("没有指定被试件，也无法按目录识别：只按台架模型诊断流量计、压力测点、管路与泄漏，"
                    "不判断被试泵出力与温升。可在“被试件管理”中建立被试件档案")
        out.append(finding("specimen", NOTICE, "被试件学习中" if L.specimen else "未指定被试件", text,
                           "specimen", "被试件", None))
    else:
        obs = ex.refs.get("aux") or ex.refs.get("measured")
        if obs and ex.refs.get("specimen"):
            dev = obs / ex.refs["specimen"] - 1
            lim = float(L.acfg["identification"]["mismatch"])
            if abs(dev) > lim:
                out.append(finding("specimen", NOTICE, "流量特性与所选被试件明显不符",
                                   f"实测流量 {obs:.1f} L/h，被试件“{name}”的健康基准为 {ex.refs['specimen']:.1f} L/h"
                                   f"（{dev * 100:+.1f}%，超过 ±{lim * 100:.0f}%）。请确认在台的被试件是否选对；"
                                   "如果确实是该被试件，说明其状态变化很大（如维修后），可在“被试件管理”中重新学习",
                                   "specimen", "被试件", None, dev * 100))
    if L.identification.get("source") in ("signature",):
        out.append(finding("specimen", NOTICE, "按流量特性推断被试件", L.identification.get("text", ""),
                           "specimen", "被试件", None))
    for note in L.channels:
        from pump_test_bench.app.adaptive.channels import note_text
        out.append(finding("channel", NOTICE, "诊断通道已自动切换", note_text(note), note["to"], note["to"], None))
    return out
