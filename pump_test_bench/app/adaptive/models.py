"""两层模型的建立与计算。

实际流量参照 Q：两只诊断流量计（供油流量1-2、回油流量1-2，9 个诊断信号中的）扣除各自固有偏差后的均值；
某个被试件的数据中只有一只有读数时就用这一只。两只表的固有偏差只能确定“相差多少”，按各占一半记。

标准实验台数据拟合模型（与被试件无关）：
- 各流量计固有偏差：读数/Q − 1 = f(ln Q, 油温)；
- P5、P6：ln P = f(ln Q, 油温, P1)（管路压降随流量约按 Q^0.8 变化，对数形式最自然）；
- P9 − P1：供油段压降 = f(ln Q, 油温)；
- 安装偏差：各被试件安装时管路、接头略有不同，P5、P6、P9 会整体差 1–3%。训练时与台架曲线交替估计
  （每个被试件一个偏差，向 0 收缩），台架曲线代表“平均安装”，各被试件的偏差 τ 作为新被试件的额外不确定度。

被试件模型（每个被试件一份）：
- 每转流量：ln(Q / 电传转速) = f(转速, 油温, P1)，与容积效率成正比，比直接拟合流量平稳得多；
- 温升：回油温度 − 供油温度 = f(转速, 油温)（数据中油温不稳定时误差大，超过 max_rise_error 不启用）；
- 安装偏差：该被试件的健康样本相对标准实验台数据拟合模型的中位残差（诊断时按当前标准实验台数据拟合模型重新计算）。
"""
import math
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from pump_test_bench.app.adaptive import regression as rg


# --------------------------------------------------------------------------- 样本 → 变量
def _tbin(t: Optional[float], width: float) -> int:
    return int(math.floor((t if t is not None else 0.0) / width))


def meter_bias(model: Optional[Dict], q: float, t: float) -> float:
    if not model:
        return 0.0
    return rg.predict(model, {"q": math.log(max(q, 1e-6)), "t": t})


def flow_reference(values: Dict[str, float], flows: Sequence[str], t: Optional[float], meters: Dict[str, Dict],
                   exclude: Iterable[str] = ()) -> Optional[float]:
    """扣除固有偏差后的多表中位数；没有可用的表时返回 None。"""
    skip = set(exclude)
    cols = [c for c in flows if c not in skip and values.get(c) is not None and values[c] > 0]
    if not cols:
        return None
    q = float(np.median([values[c] for c in cols]))
    if t is None:
        return q
    for _ in range(2):
        q = float(np.median([values[c] / (1 + meter_bias(meters.get(c), q, t)) for c in cols]))
    return q


def _cell_weights(keys: List[tuple], cap: float) -> np.ndarray:
    """同一工况格子里的样本总权重不超过 cap：现场反复测同一工况时，模型不会只在那一点准。"""
    counts: Dict[tuple, int] = {}
    for k in keys:
        counts[k] = counts.get(k, 0) + 1
    return np.array([min(1.0, cap / counts[k]) for k in keys])


def _output_y(sample: Dict, out: Dict) -> Optional[float]:
    if out["column"] in (sample.get("exclude_columns") or ()):
        return None
    v = sample["values"].get(out["column"])
    if v is None:
        return None
    if out["form"] == "log":
        return math.log(v) if v > 0 else None
    if out["form"] == "difference":
        m = sample["values"].get(out["minus"])
        return None if m is None else v - m
    return v


def output_value(out: Dict, y: float, sample_values: Dict[str, float]) -> Optional[float]:
    """模型输出（对数/差值）→ 测点读数。"""
    if out["form"] == "log":
        return math.exp(y)
    if out["form"] == "difference":
        m = sample_values.get(out["minus"])
        return None if m is None else m + y
    return y


# --------------------------------------------------------------------------- 标准实验台数据拟合模型
def _fit_with_offsets(candidates, variables: Dict[str, np.ndarray], y: np.ndarray, specs: List[str], w: np.ndarray,
                      groups: np.ndarray, ids: List, shrink: float) -> Tuple[Optional[Dict], Dict[str, float], float]:
    """台架曲线与各被试件（各次安装）的整体偏差交替估计。返回 (拟合结果, 各被试件偏差, 偏差的离散 τ)。
    拟合结果的 sigma 是扣除安装偏差后的离散（同一次安装内的正常波动）。"""
    offsets = {sp: 0.0 for sp in set(specs)}
    fit = None
    for _ in range(3):
        adj = y - np.array([offsets[sp] for sp in specs])
        result = rg.select_and_fit(candidates, variables, adj, w=w, groups=groups, sample_ids=ids)
        if result is None:
            return None, offsets, 0.0
        fit = result.as_dict()
        pred = np.array([rg.predict(fit, {k: v[i] for k, v in variables.items()}) for i in range(len(y))])
        r = y - pred
        for sp in offsets:
            m = np.array([sx == sp for sx in specs]) & np.isfinite(r)
            k = int(m.sum())
            offsets[sp] = float(np.median(r[m])) * k / (k + shrink) if k else 0.0
    vals = list(offsets.values())
    tau = float(np.std(vals)) if len(vals) >= 2 else 0.0
    return fit, offsets, tau


def build_bench(samples: List[Dict], acfg: Dict) -> Tuple[Optional[Dict], List[str]]:
    """samples：合格的健康样本（含 id、specimen_id）。返回 (模型, 说明)。"""
    bcfg, cov = acfg["bench"], acfg["coverage"]
    notes: List[str] = []
    samples = [s for s in samples if s.get("temperature") is not None and s.get("p1") is not None]
    if len(samples) < bcfg["min_samples"]:
        return None, [f"合格的健康样本只有 {len(samples)} 条，至少需要 {bcfg['min_samples']} 条"]
    T = np.array([s["temperature"] for s in samples])
    P1 = np.array([s["p1"] for s in samples])
    specs = [s.get("specimen_id") or "" for s in samples]
    ids = [s.get("id", i) for i, s in enumerate(samples)]
    groups = np.array([f"{sp}:{_tbin(t, cov['temperature_bin'])}" for sp, t in zip(specs, T)])
    Q = np.array([s["flow"] for s in samples], dtype=float)
    shrink = acfg["specimen"]["offset_shrink"]
    meters: Dict[str, Dict] = {}
    for _ in range(3):
        meters = {}
        for col in sorted({c for s in samples for c in s["flows"]}):
            # 只有两只表都有读数的样本能说明两只表之间差多少
            idx = [i for i, s in enumerate(samples) if col in s["flows"] and len(s["flows"]) >= 2 and s["values"].get(col)]
            if len(idx) < bcfg["min_samples"]:
                continue
            y = np.array([samples[i]["values"][col] / Q[i] - 1 for i in idx])
            fit, offsets, tau = _fit_with_offsets(bcfg["meter_candidates"], {"q": np.log(Q[idx]), "t": T[idx]}, y,
                                                  [specs[i] for i in idx], np.ones(len(idx)), groups[idx],
                                                  [ids[i] for i in idx], shrink)
            if fit:
                # 流量计的固有偏差取各次安装的平均；两次安装之间的变化（tau、train_offsets）是流量计漂移的迹象，
                # 只在标准实验台数据拟合模型摘要中显示，诊断时不扣除（扣除就看不出漂移了）
                meters[col] = {**fit, "tau": tau, "train_offsets": offsets}
        Q = np.array([flow_reference(s["values"], s["flows"], s["temperature"], meters) for s in samples], dtype=float)
    keys = [(sp, round(math.log(q) / 0.1), _tbin(t, cov["temperature_bin"]), round(p / 0.05))
            for sp, q, t, p in zip(specs, Q, T, P1)]
    w = _cell_weights(keys, cov["cell_cap"])
    variables = {"q": np.log(Q), "t": T, "p": P1}
    outputs: Dict[str, Dict] = {}
    for out in bcfg["outputs"]:
        y = np.array([_output_y(s, out) if _output_y(s, out) is not None else np.nan for s in samples], dtype=float)
        fit, offsets, tau = _fit_with_offsets(out["candidates"], variables, y, specs, w, groups, ids, shrink)
        if fit is None:
            notes.append(f"{out['column']}：数据不足，无法建立")
            continue
        outputs[out["column"]] = {**{k: v for k, v in out.items() if k != "candidates"},
                                  "fit": fit, "tau": tau, "train_offsets": offsets}
    if not outputs:
        return None, notes + ["没有可建立的台架输出"]
    model = {
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "samples": len(samples),
        "specimens": sorted(set(specs)),
        "sample_ids": ids,
        "ranges": {"flow": [float(Q.min()), float(Q.max())], "temperature": [float(T.min()), float(T.max())],
                   "p1": [float(P1.min()), float(P1.max())]},
        "meters": meters,
        "outputs": outputs,
    }
    return model, notes


def bench_predict(bench: Dict, column: str, q: float, t: float, p1: float) -> float:
    """台架输出（对数或差值形式，不含安装偏差）。"""
    return rg.predict(bench["outputs"][column]["fit"], {"q": math.log(max(q, 1e-6)), "t": t, "p": p1})


def bench_outside(bench: Dict, q: float, t: float, p1: float) -> List[Tuple]:
    out = []
    for col, o in bench["outputs"].items():
        for item in rg.outside(o["fit"], {"q": math.log(max(q, 1e-6)), "t": t, "p": p1}):
            if item[0] not in [x[0] for x in out]:
                out.append(item)
    return out


def elasticity(bench: Dict, column: str, q: float, t: float, p1: float) -> Optional[float]:
    """d ln(读数) / d ln(流量)（对数形式的压力输出）。"""
    o = bench["outputs"].get(column)
    if not o or o["form"] != "log":
        return None
    h = 0.01
    return (bench_predict(bench, column, q * math.exp(h), t, p1) - bench_predict(bench, column, q * math.exp(-h), t, p1)) / (2 * h)


def specimen_offsets(samples: List[Dict], bench: Dict, acfg: Dict) -> Dict[str, Dict]:
    """该被试件的健康样本相对标准实验台数据拟合模型的安装偏差 {输出列: {offset, n, sigma}}。
    sigma：扣除安装偏差后、该被试件自己的正常离散（逐个留出估计，样本外）；同一个被试件上的离散
    比所有被试件合在一起的小，样本够多后诊断用它。"""
    shrink = acfg["specimen"]["offset_shrink"]
    out = {}
    for col, o in bench["outputs"].items():
        r = []
        for s in samples:
            y = _output_y(s, o)
            q = flow_reference(s["values"], s["flows"], s.get("temperature"), bench["meters"])
            if y is None or q is None or s.get("temperature") is None or s.get("p1") is None:
                continue
            r.append(y - bench_predict(bench, col, q, s["temperature"], s["p1"]))
        k = len(r)
        r = np.asarray(r, dtype=float)
        sigma = None
        if k >= 4:
            loo = [r[i] - float(np.median(np.delete(r, i))) * (k - 1) / (k - 1 + shrink) for i in range(k)]
            sigma = rg.robust_rms(np.asarray(loo))
        out[col] = {"offset": float(np.median(r)) * k / (k + shrink) if k else 0.0, "n": k, "sigma": sigma}
    # 流量计：该被试件学习期内各表相对台架平均固有偏差的偏差（读数 / 实际流量 − 1 − 固有偏差）
    for col, m in bench["meters"].items():
        r = []
        for s in samples:
            v = s["values"].get(col)
            if v is None or col not in s["flows"] or s.get("temperature") is None:
                continue
            q = flow_reference(s["values"], s["flows"], s["temperature"], bench["meters"])
            if q:
                r.append(v / q - 1 - meter_bias(m, q, s["temperature"]))
        k = len(r)
        if not k:
            continue
        r = np.asarray(r, dtype=float)
        sigma = rg.robust_rms(np.asarray([r[i] - float(np.median(np.delete(r, i))) for i in range(k)])) if k >= 4 else None
        out[col] = {"offset": float(np.median(r)) * k / (k + shrink), "n": k, "sigma": sigma, "meter": True}
    return out


# --------------------------------------------------------------------------- 被试件模型
def specimen_rows(samples: List[Dict], bench: Dict) -> List[Dict]:
    rows = []
    for s in samples:
        if s.get("speed") is None or s.get("temperature") is None or s.get("p1") is None or s["speed"] <= 0:
            continue
        q = flow_reference(s["values"], s["flows"], s["temperature"], bench["meters"])
        if q is None:
            continue
        rows.append({"id": s.get("id"), "q": q, "n": s["speed"], "t": s["temperature"], "p": s["p1"],
                     "rise": (s["return_temperature"] - s["temperature"]) if s.get("return_temperature") is not None else None})
    return rows


def build_specimen(samples: List[Dict], bench: Dict, acfg: Dict) -> Tuple[Optional[Dict], List[str]]:
    scfg, cov, acc = acfg["specimen"], acfg["coverage"], acfg["acceptance"]
    rows = specimen_rows(samples, bench)
    notes: List[str] = []
    if len(rows) < cov["min_samples"]:
        return None, [f"合格样本只有 {len(rows)} 条，至少需要 {cov['min_samples']} 条"]
    n = np.array([r["n"] for r in rows])
    t = np.array([r["t"] for r in rows])
    p = np.array([r["p"] for r in rows])
    ids = [r["id"] for r in rows]
    groups = np.array([_tbin(x, cov["temperature_bin"]) for x in t])
    keys = [(round(a / cov["speed_bin"]), _tbin(b, cov["temperature_bin"]), round(c / 0.05)) for a, b, c in zip(n, t, p)]
    w = _cell_weights(keys, cov["cell_cap"])
    variables = {"n": n, "t": t, "p": p}
    y = np.log(np.array([r["q"] for r in rows]) / n)
    # 油温的影响只有在至少两个油温段各自测过几个转速后才能确定：否则不用含油温的结构
    by_band: Dict[int, set] = {}
    for a, b in zip(n, t):
        by_band.setdefault(_tbin(b, cov.get("band_width", cov["temperature_bin"])), set()).add(round(a / cov["speed_bin"]))
    bands = [k for k, v in by_band.items() if len(v) >= int(cov.get("band_min_speed_levels", 3))]
    flow_candidates = scfg["flow_candidates"] if len(bands) >= 2 else \
        [c for c in scfg["flow_candidates"] if not any("t" in term for term in c)]
    rise_candidates = scfg["rise_candidates"] if len(bands) >= 2 else \
        [c for c in scfg["rise_candidates"] if not any("t" in term for term in c)]
    flow = rg.select_and_fit(flow_candidates, variables, y, w=w, groups=groups, sample_ids=ids)
    if flow is None:
        return None, ["工况变化太少，无法建立每转流量模型"]
    model = {"created": datetime.now().strftime("%Y-%m-%d %H:%M"), "samples": len(rows), "sample_ids": ids,
             "ranges": {"speed": [float(n.min()), float(n.max())], "temperature": [float(t.min()), float(t.max())],
                        "p1": [float(p.min()), float(p.max())],
                        "flow": [float(min(r["q"] for r in rows)), float(max(r["q"] for r in rows))]},
             "flow": flow.as_dict(), "rise": None}
    rise_rows = [i for i, r in enumerate(rows) if r["rise"] is not None]
    if len(rise_rows) >= cov["min_samples"]:
        yr = np.array([rows[i]["rise"] for i in rise_rows])
        rise = rg.select_and_fit(rise_candidates, {k: v[rise_rows] for k, v in variables.items()}, yr,
                                 w=w[rise_rows], groups=groups[rise_rows], sample_ids=[ids[i] for i in rise_rows])
        if rise is not None:
            model["rise"] = rise.as_dict()
            model["rise_enabled"] = rise.sigma <= acc["max_rise_error"]
            if not model["rise_enabled"]:
                notes.append(f"温升模型误差 {rise.sigma:.1f} ℃，超过 {acc['max_rise_error']:.0f} ℃（学习数据中油温不稳定），"
                             "不启用温升检查")
    model["accepted"] = flow.sigma <= acc["max_flow_error"]
    if not model["accepted"]:
        notes.append(f"每转流量模型的交叉验证误差 {flow.sigma * 100:.2f}% 超过 {acc['max_flow_error'] * 100:.1f}%")
    return model, notes


def specimen_flow(model: Dict, speed: float, t: float, p1: float) -> float:
    """被试件健康基准下的实际流量（L/h）。"""
    return speed * math.exp(rg.predict(model["flow"], {"n": speed, "t": t, "p": p1}))


def specimen_outside(model: Dict, speed: float, t: float, p1: float) -> List[Tuple]:
    return rg.outside(model["flow"], {"n": speed, "t": t, "p": p1})


def specimen_rise(model: Dict, speed: float, t: float, p1: float) -> Optional[float]:
    if not model.get("rise") or not model.get("rise_enabled"):
        return None
    return rg.predict(model["rise"], {"n": speed, "t": t, "p": p1})


# --------------------------------------------------------------------------- 摘要（页面显示）
TERM_TEXT = {"q": "ln流量", "q2": "ln流量²", "t": "油温", "p": "P1", "qt": "ln流量×油温", "qp": "ln流量×P1",
             "n": "转速", "n2": "转速²", "n3": "转速³", "nt": "转速×油温", "np": "转速×P1", "tp": "油温×P1"}


def structure_text(fit: Dict) -> str:
    return " + ".join(["常数"] + [TERM_TEXT.get(t, t) for t in fit["terms"]])


def bench_summary(model: Dict) -> Dict:
    outs = []
    for col, o in model["outputs"].items():
        relative = o["form"] == "log"
        outs.append({"column": col, "form": o["form"], "structure": structure_text(o["fit"]),
                     "error": o["fit"]["sigma"], "noise": rg.noise(o["fit"]), "unit": "%" if relative else "MPa", "relative": relative,
                     "tau": o.get("tau", 0.0), "candidates": o["fit"]["candidates"],
                     "offsets": o.get("train_offsets", {})})
    meters = [{"column": col, "structure": structure_text(m), "error": m["sigma"], "noise": rg.noise(m), "bias_mean": m["coef"][0],
               "samples": m["n"], "tau": m.get("tau", 0.0), "offsets": m.get("train_offsets", {})}
              for col, m in model["meters"].items()]
    return {"created": model["created"], "samples": model["samples"], "specimens": model["specimens"],
            "ranges": model["ranges"], "outputs": outs, "meters": meters}


def specimen_summary(model: Dict) -> Dict:
    out = {"created": model["created"], "samples": model["samples"], "ranges": model["ranges"],
           "accepted": model.get("accepted", False),
           "flow": {"structure": structure_text(model["flow"]), "error": model["flow"]["sigma"],
                    "noise": rg.noise(model["flow"]),
                    "candidates": model["flow"]["candidates"], "outliers": model["flow"]["outliers"]}}
    if model.get("rise"):
        out["rise"] = {"structure": structure_text(model["rise"]), "error": model["rise"]["sigma"],
                       "enabled": bool(model.get("rise_enabled"))}
    return out


def curve(model: Dict, temperature: float, p1: float, points: int = 21) -> List[Dict]:
    """被试件基准曲线（页面画“转速-流量”图用）：在建模范围内取点。"""
    lo, hi = model["ranges"]["speed"]
    return [{"speed": round(float(n), 1), "flow": round(specimen_flow(model, float(n), temperature, p1), 2)}
            for n in np.linspace(lo, hi, points)]
