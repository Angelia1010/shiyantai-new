"""分段检查：只有一个信号可比、不参与流量隔离的部分。

- 供油段：P9 在供油流量计上游、P1 在被试泵进口，P1 由增压泵闭环控制在设定值。P9 相对模型预期的偏离
  反映供油段（流量计、滤网、管路）的阻力，或 P9 / P1 传感器的偏差。单次测试分不清三者，按偏离方向
  给出可能性的先后；偏差随流量变大更像阻力（堵塞），各流量下相同更像传感器零点漂移（看历史趋势）。
- 温升：回油温度1-1 相对模型预期（由供油温度1-2、电传转速、P1 给出）的偏离，反映被试泵发热异常、
  两只温度传感器之一偏差，或油温还没有达到热平衡（加热/冷却过程中回油温度滞后）。有同位置的冗余温度传感器
  （thresholds.temperature_rise.redundant，如回油温度1-2、供油温度1-1）时用它们区分：
  两对各自一致 → 读数可信：回油偏冷是热平衡问题（注意），偏热是被试泵发热（预警）；
  某一对不一致 → 是那只传感器偏了。
"""
from typing import Dict, List, Optional

from pump_test_bench.app.diagnosis.bench_signals import (CONTROL_PRESSURE, INLET_PRESSURE, RETURN_TEMPERATURE,
                                                          SUPPLY_TEMPERATURE, SignalSet)
from pump_test_bench.app.diagnosis.checks import INFO, NOTICE, finding, grade
from pump_test_bench.app.diagnosis.expectation import REFERENCE, ModelView
from pump_test_bench.app.diagnosis.sensor_checks import SensorStatus


def _limits(th: Dict, sigma: float, scaled: bool, k=(4.0, 8.0)):
    if scaled and sigma:
        return max(th["warn"], k[0] * sigma), max(th["alarm"], k[1] * sigma)
    return th["warn"], th["alarm"]


def _usable(signals: SignalSet, status: Dict[str, SensorStatus], key: str) -> Optional[str]:
    col = signals.column(key)
    st = status.get(col) if col else None
    return col if st and st.usable else None


def _make(view: ModelView, category: str, sev: str, title: str, detail: str, target: str, label: str,
          component: Optional[str], value: float, limit: str, hypotheses: List[str]) -> Dict:
    f = finding(category, sev, title, detail, target, label, component, value, limit)
    f["hypotheses"] = hypotheses
    if view.mode == REFERENCE:
        f["raw_severity"], f["severity"], f["reference_only"] = sev, NOTICE, True
    return f


def supply_section(signals: SignalSet, status: Dict[str, SensorStatus], view: ModelView, cfg: Dict,
                   scaled: bool) -> List[Dict]:
    p9, p1 = _usable(signals, status, CONTROL_PRESSURE), _usable(signals, status, INLET_PRESSURE)
    e = view.get(p9) if p9 else None
    if not e or not p1:
        return []
    measured = status[p9].mean
    r = e.residual(measured)
    th = cfg["thresholds"]["supply_drop"]
    warn, alarm = _limits(th, e.sigma, scaled, view.limit_k)
    sev = grade(r, warn, alarm)
    if sev == INFO:
        return []
    p1v = status[p1].mean
    drop, exp_drop = measured - p1v, e.value - p1v
    if r > 0:
        hyps = ["供油段阻力增大（供油流量计、滤网或管路堵塞）", "P9控制腔压力 传感器偏高", "P1进口压力 传感器偏低（实际进口压力高于读数）"]
    else:
        hyps = ["P1进口压力 传感器偏高（读数在设定值，实际进口压力偏低）", "P9控制腔压力 传感器偏低"]
    detail = (f"P9 实测 {measured:.3f} MPa，模型预期 {e.value:.3f} MPa，偏离 {r:+.3f} MPa；"
              f"P9 与 P1 之差 {drop:.3f} MPa（预期 {exp_drop:.3f} MPa）。可能：" + "；".join(hyps))
    s = signals.by_column(p9)
    return [_make(view, "supply_drop", sev, "供油段压差异常", detail, p9, "供油段（P9–P1）", s.component, r,
                  f"预警 ±{warn:.3f} MPa，异常 ±{alarm:.3f} MPa", hyps)]


def _pair(seg, col: str, alt: Optional[str], value: float, tol: float):
    """(冗余传感器读数, 是否一致)；没有冗余传感器时返回 (None, None)。"""
    if seg is None or not alt or alt not in seg.columns:
        return None, None
    import pandas as pd
    v = pd.to_numeric(seg[alt], errors="coerce").dropna()
    if not len(v):
        return None, None
    m = float(v.mean())
    return m, abs(m - value) <= tol


def temperature_pairs(signals: SignalSet, status: Dict[str, SensorStatus], cfg: Dict, seg) -> List[Dict]:
    """同位置的两只温度传感器读数不一致：其中一只偏了（与油温是否稳定无关）。
    诊断信号（供油温度1-2、回油温度1-1）与它的冗余传感器比较，超过 pair_warn / pair_alarm 报出。"""
    th = cfg["thresholds"]["temperature_rise"]
    redundant = th.get("redundant") or {}
    warn, alarm = float(th.get("pair_warn", 3.0)), float(th.get("pair_alarm", 6.0))
    out = []
    for key in (SUPPLY_TEMPERATURE, RETURN_TEMPERATURE):
        col = _usable(signals, status, key)
        if not col or col not in redundant:
            continue
        alt, _ = _pair(seg, col, redundant[col], status[col].mean, 0.0)
        if alt is None:
            continue
        d = status[col].mean - alt
        sev = grade(d, warn, alarm)
        if sev == INFO:
            continue
        s = signals.by_column(col)
        f = finding("temperature_pair", sev, "温度传感器读数不一致",
                    f"{col} 读数 {status[col].mean:.1f} ℃，同位置的 {redundant[col]} 为 {alt:.1f} ℃，相差 {d:+.1f} ℃。"
                    f"两只传感器测的是同一处油温，其中一只偏了；{col} 参与诊断，更可能需要检查的是它"
                    "（热电阻老化、接线电阻、没有插到油里）",
                    col, col, s.component if s else None, d, f"预警 ±{warn:.1f} ℃，异常 ±{alarm:.1f} ℃")
        f["hypotheses"] = [f"{col} 传感器{'偏高' if d > 0 else '偏低'}", f"{redundant[col]} 传感器{'偏低' if d > 0 else '偏高'}"]
        out.append(f)
    return out


def temperature_rise(signals: SignalSet, status: Dict[str, SensorStatus], view: ModelView, cfg: Dict,
                     scaled: bool, seg=None) -> List[Dict]:
    tr, ts = _usable(signals, status, RETURN_TEMPERATURE), _usable(signals, status, SUPPLY_TEMPERATURE)
    e = view.get(tr) if tr else None
    if not e or not ts:
        return []
    measured = status[tr].mean
    r = e.residual(measured)
    th = cfg["thresholds"]["temperature_rise"]
    warn, alarm = _limits(th, e.sigma, scaled, view.limit_k)
    sev = grade(r, warn, alarm)
    if sev == INFO:
        return []
    supply = status[ts].mean
    redundant, tol = th.get("redundant") or {}, float(th.get("pair_tolerance", 1.5))
    r_alt, r_ok = _pair(seg, tr, redundant.get(tr), measured, tol)
    s_alt, s_ok = _pair(seg, ts, redundant.get(ts), supply, tol)
    pair_warn = float(th.get("pair_warn", 3.0))
    if (r_alt is not None and abs(measured - r_alt) > pair_warn) or (s_alt is not None and abs(supply - s_alt) > pair_warn):
        return []   # 传感器不一致已由 temperature_pairs 报出，温升偏离只是它的后果
    checked = []
    if r_alt is not None:
        checked.append(f"{redundant[tr]} {r_alt:.1f} ℃（与 {tr} {'一致' if r_ok else f'相差 {measured - r_alt:+.1f} ℃'}）")
    if s_alt is not None:
        checked.append(f"{redundant[ts]} {s_alt:.1f} ℃（与 {ts} {'一致' if s_ok else f'相差 {supply - s_alt:+.1f} ℃'}）")
    title, category = "温升异常", "temperature_rise"
    if r_ok is False and s_ok is not False:
        hyps = [f"{tr} 传感器{'偏高' if measured > r_alt else '偏低'}（与同位置的 {redundant[tr]} 不一致）"]
    elif s_ok is False and r_ok is not False:
        hyps = [f"{ts} 传感器{'偏低' if supply < s_alt else '偏高'}（与同位置的 {redundant[ts]} 不一致）"]
    elif r_ok and s_ok:
        if r > 0:
            hyps = ["被试泵发热增大（容积效率下降、内泄漏增大）（两对温度传感器各自一致，读数可信）"]
        else:
            hyps = ["油温还没有达到热平衡（加热或冷却过程中，回油温度滞后于供油温度）"]
            title, sev = "油温未达到热平衡", NOTICE
    elif r > 0:
        hyps = ["被试泵发热增大（容积效率下降、内泄漏增大）", f"{tr} 传感器偏高", f"{ts} 传感器偏低"]
    else:
        hyps = [f"{tr} 传感器偏低", f"{ts} 传感器偏高", "油温还没有达到热平衡"]
    detail = (f"{tr} 实测 {measured:.1f} ℃，按 {ts}（{supply:.1f} ℃）与工况预期 {e.value:.1f} ℃，"
              f"偏离 {r:+.1f} ℃；温升 {measured - supply:+.1f} ℃（预期 {e.value - supply:+.1f} ℃）。"
              + (f"冗余传感器：{'；'.join(checked)}。" if checked else "") + "可能：" + "；".join(hyps))
    s = signals.by_column(tr)
    target = tr
    if s_ok is False and r_ok is not False:
        target = ts
    return [_make(view, category, sev, title, detail, target, "温升（回油−供油）", s.component, r,
                  f"预警 ±{warn:.1f} ℃，异常 ±{alarm:.1f} ℃", hyps)]
