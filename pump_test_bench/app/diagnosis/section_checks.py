"""分段检查：只有一个信号可比、不参与流量隔离的部分。

- 供油段：P9 在供油流量计上游、P1 在被试泵进口，P1 由增压泵闭环控制在设定值。P9 相对模型预期的偏离
  反映供油段（流量计、滤网、管路）的阻力，或 P9 / P1 传感器的偏差。单次测试分不清三者，按偏离方向
  给出可能性的先后；偏差随流量变大更像阻力（堵塞），各流量下相同更像传感器零点漂移（看历史趋势）。
- 温升：回油温度1-1 相对模型预期（由供油温度1-2、电传转速、P1 给出）的偏离，反映被试泵发热异常、
  两只温度传感器之一偏差，或油温还没有达到热平衡（加热/冷却过程中回油温度滞后）。只用 9 个诊断信号，
  分不清是哪一种，按偏离方向列出可能。
"""
import math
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


def _thermal_lag(th: Dict, r: float):
    """回油温度反映的是之前一段时间的供油温度（泵、管路与油箱的热惯性）。返回（可能只是滞后的说明，计入判断的偏离）：
    - 供油温度在段内来回波动时，短短一段的平均值确定不了回油所对应的供油温度：只计段内任何一个供油温度都解释不了的部分；
    - 供油温度单向变化超过稳定段门槛时，升温时回油偏冷、降温时偏热可能只是滞后，不判断；
    - 回油温度正在向预期值变化时（油温还没有达到热平衡），按当前速度在 lag_minutes 分钟（热惯性）内能追上的部分不计入。"""
    r_eff = r
    lo, hi, mean = th.get("supply_min"), th.get("supply_max"), th.get("supply_mean")
    if lo is not None and hi is not None and mean is not None:
        r_eff = max(0.0, r - (hi - mean)) if r > 0 else min(0.0, r + (mean - lo))
    trend = th.get("trend", 0)
    if not th.get("steady", True) and trend and r * trend < 0:
        return f"段内供油温度持续{'上升' if trend > 0 else '下降'} {th['drift']:.1f} ℃，回油偏{'冷' if trend > 0 else '热'}可能只是滞后", 0.0
    rate = th.get("return_rate")
    if rate and r_eff * rate < 0:
        excuse = min(abs(r_eff), abs(rate) * float(th.get("lag_minutes", 3.0)))
        if excuse >= 0.1:
            return (f"回油温度正以 {abs(rate):.1f} ℃/min 向预期值{'上升' if rate > 0 else '下降'}（油温还没有达到热平衡），"
                    f"其中约 {excuse:.1f} ℃ 可能只是滞后"), r_eff - math.copysign(excuse, r_eff)
    return "", r_eff


def temperature_rise(signals: SignalSet, status: Dict[str, SensorStatus], view: ModelView, cfg: Dict,
                     scaled: bool) -> List[Dict]:
    tr, ts = _usable(signals, status, RETURN_TEMPERATURE), _usable(signals, status, SUPPLY_TEMPERATURE)
    e = view.get(tr) if tr else None
    if not e or not ts:
        return []
    measured = status[tr].mean
    r = e.residual(measured)
    th = cfg["thresholds"]["temperature_rise"]
    warn, alarm = _limits(th, e.sigma, scaled, view.specimen_k)
    supply = status[ts].mean
    lag, r_eff = _thermal_lag(view.thermal or {}, r)
    sev = grade(r_eff, warn, alarm)
    if sev == INFO:
        if not lag or grade(r, warn, alarm) == INFO:
            return []
        s = signals.by_column(tr)
        detail = (f"{tr} 实测 {measured:.1f} ℃，与工况预期 {e.value:.1f} ℃ 偏离 {r:+.1f} ℃（温升 {measured - supply:+.1f} ℃，"
                  f"预期 {e.value - supply:+.1f} ℃）。{lag}，扣除后不足预警，本次不判断温升；油温稳定后复测。")
        return [finding("temperature_rise", NOTICE, "温升未判断：油温未达到热平衡", detail, tr, "温升（回油−供油）",
                        s.component, r, f"预警 ±{warn:.1f} ℃，异常 ±{alarm:.1f} ℃")]
    if r > 0:
        hyps = ["被试泵发热增大（容积效率下降、内泄漏增大）", f"{tr} 传感器偏高", f"{ts} 传感器偏低",
                "油温还没有达到热平衡（降温过程中，回油温度滞后于供油温度）"]
    elif measured < supply:   # 回油比供油还冷：正常运行时不会出现，最常见的是油温还没有达到热平衡
        hyps = ["油温还没有达到热平衡（加热过程中，回油温度滞后于供油温度）", f"{tr} 传感器偏低", f"{ts} 传感器偏高"]
    else:
        hyps = [f"{tr} 传感器偏低", f"{ts} 传感器偏高", "油温还没有达到热平衡（加热或冷却过程中，回油温度滞后于供油温度）"]
    swing = ""
    if abs(r_eff - r) > 0.05:
        th_ = view.thermal
        why = [f"段内供油温度在 {th_['supply_min']:.1f}–{th_['supply_max']:.1f} ℃ 之间变化"] \
            if th_.get("supply_max", 0) - th_.get("supply_min", 0) > 0.5 else []
        why += [lag] if lag else []
        swing = f"（{'；'.join(why)}；计入判断 {r_eff:+.1f} ℃）"
    detail = (f"{tr} 实测 {measured:.1f} ℃，按 {ts}（{supply:.1f} ℃）与工况预期 {e.value:.1f} ℃，"
              f"偏离 {r:+.1f} ℃{swing}；温升 {measured - supply:+.1f} ℃（预期 {e.value - supply:+.1f} ℃）。可能："
              + "；".join(hyps))
    s = signals.by_column(tr)
    f = _make(view, "temperature_rise", sev, "温升异常", detail, tr, "温升（回油−供油）", s.component, r_eff,
              f"预警 ±{warn:.1f} ℃，异常 ±{alarm:.1f} ℃", hyps)
    if view.specimen_mode == REFERENCE and not f.get("reference_only"):   # 温升属于被试泵判断
        f["raw_severity"], f["severity"], f["reference_only"] = sev, NOTICE, True
    return [f]

