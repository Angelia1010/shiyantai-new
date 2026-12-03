"""带物理结构的回归：候选结构 + 稳健加权最小二乘 + 分组交叉验证选结构。

一个模型 = 一组“项”（如 q、q2、t、qt）的线性组合加截距。变量先标准化（减中心、除尺度），项由标准化后的
变量相乘得到：x2 = x²、x3 = x³、ab = a·b。候选结构由配置给出（config/adaptive.json），按物理关系排好，
算法只在这些候选中按交叉验证误差选择，不自由挑项：样本少（几十个工况）时自由挑项会把巧合当规律。

拟合：加权岭回归 + Huber 迭代重加权（个别异常样本不会把整条曲线拉偏）。
交叉验证：按组留出（组 = 被试件 × 油温段）；组少于 3 个时按样本留一。同一文件内的数据高度相关，
按行随机划分会严重高估精度，所以一个稳定段只算一个样本。
结构选择：取交叉验证误差最小的结构；更简单的结构误差不超过它的 (1 + tolerance) 倍时取更简单的。
两种误差：sigma = 按组留出的误差（预测没测过的油温段，偏保守），用于选结构与验收；
sigma_loo = 逐个样本留出的误差（建模范围内的插值误差），诊断时作为建模范围内的“正常离散”。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

HUBER_K = 2.0
MIN_SCALE = 1e-9


def _base(term: str) -> List[Tuple[str, int]]:
    """项 → [(变量, 次数)]：q → [(q,1)]；q2 → [(q,2)]；qt → [(q,1),(t,1)]。"""
    if len(term) == 2 and term[1].isdigit():
        return [(term[0], int(term[1]))]
    return [(ch, 1) for ch in term]


def term_variables(terms: Sequence[str]) -> List[str]:
    out: List[str] = []
    for term in terms:
        for v, _ in _base(term):
            if v not in out:
                out.append(v)
    return out


def design(terms: Sequence[str], z: Dict[str, np.ndarray], n: int) -> np.ndarray:
    cols = [np.ones(n)]
    for term in terms:
        col = np.ones(n)
        for v, power in _base(term):
            col = col * z[v] ** power
        cols.append(col)
    return np.column_stack(cols)


def standardize(variables: Dict[str, np.ndarray]) -> Tuple[Dict[str, float], Dict[str, float]]:
    center, scale = {}, {}
    for k, x in variables.items():
        x = np.asarray(x, dtype=float)
        center[k] = float(np.mean(x))
        s = float(np.std(x))
        scale[k] = s if s > MIN_SCALE else 1.0
    return center, scale


def _z(variables: Dict[str, np.ndarray], center: Dict[str, float], scale: Dict[str, float]) -> Dict[str, np.ndarray]:
    return {k: (np.asarray(variables[k], dtype=float) - center[k]) / scale[k] for k in center if k in variables}


def robust_scale(r: np.ndarray) -> float:
    r = np.asarray(r, dtype=float)
    r = r[np.isfinite(r)]
    if len(r) == 0:
        return 0.0
    mad = 1.4826 * float(np.median(np.abs(r - np.median(r))))
    return mad if mad > 0 else float(np.std(r))


def robust_rms(e: np.ndarray) -> float:
    """均方根，但把超过 4 倍稳健离散的个别大误差截断（一个坏样本不决定整体精度）。"""
    e = np.asarray(e, dtype=float)
    e = e[np.isfinite(e)]
    if len(e) == 0:
        return float("nan")
    s = robust_scale(e)
    cap = 4 * s if s > 0 else np.inf
    return float(np.sqrt(np.mean(np.minimum(e ** 2, cap ** 2))))


def weighted_fit(X: np.ndarray, y: np.ndarray, w: np.ndarray, ridge: float = 1e-6, iterations: int = 12) -> np.ndarray:
    """Huber 迭代重加权的加权岭回归（截距不加惩罚）。"""
    p = X.shape[1]
    penalty = ridge * np.eye(p)
    penalty[0, 0] = 0.0
    h = np.ones(len(y))
    coef = np.zeros(p)
    for _ in range(iterations):
        ww = w * h
        A = X.T @ (X * ww[:, None]) + penalty * max(float(ww.sum()), 1.0)
        coef = np.linalg.solve(A, X.T @ (ww * y))
        r = y - X @ coef
        s = robust_scale(r)
        if s <= 0:
            break
        new_h = np.minimum(1.0, HUBER_K * s / np.maximum(np.abs(r), 1e-12))
        if np.allclose(new_h, h, atol=1e-4):
            break
        h = new_h
    return coef


def cv_residuals(terms: Sequence[str], variables: Dict[str, np.ndarray], y: np.ndarray, w: np.ndarray,
                 groups: np.ndarray, ridge: float) -> np.ndarray:
    """按组留出的交叉验证残差（实测 − 预测）。每一折重新标准化，避免信息泄漏。"""
    n = len(y)
    keys = np.asarray(groups)
    unique = np.unique(keys)
    if len(unique) < 3:
        keys, unique = np.arange(n), np.arange(n)
    pred = np.full(n, np.nan)
    for g in unique:
        test = keys == g
        train = ~test
        if train.sum() < len(terms) + 2:
            continue
        sub = {k: v[train] for k, v in variables.items()}
        center, scale = standardize(sub)
        coef = weighted_fit(design(terms, _z(sub, center, scale), int(train.sum())), y[train], w[train], ridge)
        test_vars = {k: v[test] for k, v in variables.items()}
        pred[test] = design(terms, _z(test_vars, center, scale), int(test.sum())) @ coef
    return y - pred


@dataclass
class Fitted:
    terms: List[str]
    coef: List[float]
    center: Dict[str, float]
    scale: Dict[str, float]
    ranges: Dict[str, List[float]]
    sigma: float
    sigma_loo: float
    fit_rms: float
    n: int
    groups: int
    candidates: List[Dict]
    outliers: List[int]

    def as_dict(self) -> Dict:
        return dict(self.__dict__)


def select_and_fit(candidates: Sequence[Sequence[str]], variables: Dict[str, np.ndarray], y: np.ndarray,
                   w: Optional[np.ndarray] = None, groups: Optional[np.ndarray] = None, ridge: float = 1e-6,
                   tolerance: float = 0.05, sample_ids: Optional[Sequence[int]] = None) -> Optional[Fitted]:
    """在候选结构中按交叉验证选一个并用全部数据拟合。数据不够任何候选时返回 None。"""
    y = np.asarray(y, dtype=float)
    n = len(y)
    w = np.ones(n) if w is None else np.asarray(w, dtype=float)
    groups = np.arange(n) if groups is None else np.asarray(groups)
    ok = np.isfinite(y) & np.all([np.isfinite(np.asarray(v, dtype=float)) for v in variables.values()], axis=0) \
        if variables else np.isfinite(y)
    y, w, groups = y[ok], w[ok], groups[ok]
    variables = {k: np.asarray(v, dtype=float)[ok] for k, v in variables.items()}
    ids = list(np.asarray(sample_ids)[ok]) if sample_ids is not None else list(range(len(y)))
    n = len(y)
    tried = []
    for terms in candidates:
        terms = list(terms)
        p = len(terms) + 1
        if n < max(2 * p, p + 3):
            continue
        # 变量几乎不变（如只有一个油温段）时它的项无法估计
        if any(np.ptp(variables[v]) <= MIN_SCALE for v in term_variables(terms)):
            continue
        e = cv_residuals(terms, variables, y, w, groups, ridge)
        tried.append({"terms": terms, "cv": robust_rms(e), "params": p, "_e": e})
    tried = [t for t in tried if np.isfinite(t["cv"])]
    if not tried:
        return None
    best = min(t["cv"] for t in tried)
    chosen = min((t for t in tried if t["cv"] <= best * (1 + tolerance) + 1e-12), key=lambda t: t["params"])
    center, scale = standardize(variables)
    coef = weighted_fit(design(chosen["terms"], _z(variables, center, scale), n), y, w, ridge)
    fit_r = y - design(chosen["terms"], _z(variables, center, scale), n) @ coef
    e = chosen["_e"]
    loo = cv_residuals(chosen["terms"], variables, y, w, np.arange(n), ridge)
    s = robust_scale(e)
    outliers = [int(ids[i]) for i in np.flatnonzero(np.abs(e) > 4 * s)] if s > 0 else []
    return Fitted(
        terms=chosen["terms"], coef=[float(c) for c in coef], center=center, scale=scale,
        ranges={k: [float(np.min(v)), float(np.max(v))] for k, v in variables.items()},
        sigma=float(chosen["cv"]), sigma_loo=float(max(robust_rms(loo), robust_rms(fit_r))), fit_rms=robust_rms(fit_r), n=n, groups=int(len(np.unique(groups))),
        candidates=[{"terms": t["terms"], "cv": round(float(t["cv"]), 6)} for t in tried], outliers=outliers)


def noise(model: Dict) -> float:
    """诊断用的正常离散：建模范围内的插值误差（旧版本的模型没有时用按组留出的误差）。"""
    return float(model.get("sigma_loo") or model["sigma"])


def predict(model: Dict, values: Dict[str, float]) -> float:
    """values：变量 → 原始值（标量）。缺少模型用到的变量时抛 KeyError。"""
    z = {k: np.array([(float(values[k]) - model["center"][k]) / model["scale"][k]])
         for k in term_variables(model["terms"])}
    return float((design(model["terms"], z, 1) @ np.asarray(model["coef"]))[0])


def outside(model: Dict, values: Dict[str, float], margin: float = 0.02) -> List[Tuple[str, float, float, float, float]]:
    """超出建模数据范围的变量：[(变量, 值, 下限, 上限, 超出的相对距离)]。"""
    out = []
    for k in term_variables(model["terms"]):
        lo, hi = model["ranges"].get(k, [-np.inf, np.inf])
        span = max(hi - lo, abs(hi) * 0.05, 1e-9)
        v = float(values[k])
        if v < lo - margin * span:
            out.append((k, v, lo, hi, (lo - v) / span))
        elif v > hi + margin * span:
            out.append((k, v, lo, hi, (v - hi) / span))
    return out
