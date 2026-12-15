"""503 标准试验台诊断模型：一个模型，9 个输入信号 → 供油流量1-2、回油流量1-2 的预测值。

输入（config/model_503.json 的 variables）：油液密度、供油温度1-2、齿轮流量计、P9控制腔压力、P1进口压力、
回油温度1-1、回油质量流量、P5低压压力、P6定压压力。两只涡轮流量计（供油流量1-2、回油流量1-2）不作为输入：
它们是被诊断的对象，一只表坏了不应带偏另一只的预测。

输出：两只涡轮流量计的预测读数，以及预测值与采集值的偏差（采集值 ÷ 预测值 − 1）。

预测形式：涡轮流量计读数 = 齿轮流量计 × exp(f(输入))。齿轮流量计（容积式）给出实际流量，f 描述涡轮流量计相对它的
偏差随流量、油温、密度、压力的变化。f 的结构在配置的候选结构中按分组交叉验证选择，拟合用加权岭回归 + Huber 稳健迭代
（diagnosis/regression.py，全系统同一个拟合引擎）。一个稳定段只算一个样本；内容完全相同的数据文件只算一次。

诊断：偏差超过阈值 = max(工程阈值, 倍数 × 正常离散) 时判为该流量计偏差；两只表同时、同向偏差时，
更可能是参照（齿轮流量计、回油质量流量计）偏差或两只表同时偏差。
"""
import hashlib
import json
import logging
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from pump_test_bench.app.diagnosis import regression as rg
from pump_test_bench.app.diagnosis.bench_signals import SignalSet
from pump_test_bench.app.diagnosis.checks import ABNORMAL, INFO, NOTICE, WARNING, finding, grade
from pump_test_bench.app.diagnosis.expectation import Expected, ModelView
from pump_test_bench.app.diagnosis.signals import find_steady, time_axis

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
CONFIG_PATH = CONFIG_DIR / "model_503.json"
DEFAULT_MODEL = CONFIG_DIR / "model_503_default.json"
MODEL_ID = "model503"


# --------------------------------------------------------------------------- 配置与模型文件
def load_cfg() -> Dict:
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _store_dir() -> Optional[Path]:
    """训练出的模型保存在数据库所在目录的 model_503/ 下；没有服务配置时只用随代码提供的模型。"""
    from shared.config import get_settings
    try:
        return Path(get_settings().db_path).parent / "model_503"
    except Exception:
        return None


def versions() -> List[Dict]:
    """全部版本（新的在前）：随代码提供的默认模型 + 训练出的模型。"""
    out = []
    d = _store_dir()
    if d and d.is_dir():
        for p in d.glob("v*.json"):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                logger.warning("读取模型 %s 失败", p, exc_info=True)
    if DEFAULT_MODEL.exists():
        m = json.loads(DEFAULT_MODEL.read_text(encoding="utf-8"))
        m["builtin"] = True
        out.append(m)
    out.sort(key=lambda m: (m.get("builtin", False), -int(m.get("version", 0))))
    return out


def _active_version() -> Optional[int]:
    d = _store_dir()
    p = d / "active.json" if d else None
    if p and p.exists():
        try:
            return int(json.loads(p.read_text(encoding="utf-8"))["version"])
        except Exception:
            return None
    return None


def active_model() -> Optional[Dict]:
    """当前启用的模型：指定过的版本，否则最新训练的版本，否则随代码提供的默认模型。"""
    all_ = versions()
    if not all_:
        return None
    want = _active_version()
    if want is not None:
        hit = next((m for m in all_ if int(m.get("version", 0)) == want), None)
        if hit:
            return hit
    return all_[0]


def activate(version: int) -> Dict:
    m = next((x for x in versions() if int(x.get("version", 0)) == int(version)), None)
    if m is None:
        raise ValueError(f"没有版本 v{version}")
    d = _store_dir()
    if d is None:
        raise ValueError("没有数据库目录，无法保存设置")
    d.mkdir(parents=True, exist_ok=True)
    (d / "active.json").write_text(json.dumps({"version": int(version)}), encoding="utf-8")
    return m


def save(model: Dict, activate: bool = True) -> Dict:
    d = _store_dir()
    if d is None:
        raise ValueError("没有数据库目录，无法保存模型")
    d.mkdir(parents=True, exist_ok=True)
    if not activate and _active_version() is None:   # 没有指定过启用版本时，先固定住当前版本，免得新版本按“最新”被启用
        cur = active_model()
        if cur:
            (d / "active.json").write_text(json.dumps({"version": int(cur.get("version", 0))}), encoding="utf-8")
    model["version"] = max([int(m.get("version", 0)) for m in versions()] + [0]) + 1
    (d / f"v{model['version']}.json").write_text(json.dumps(model, ensure_ascii=False), encoding="utf-8")
    if activate:
        (d / "active.json").write_text(json.dumps({"version": model["version"]}), encoding="utf-8")
    return model


# --------------------------------------------------------------------------- 由数据得到模型输入
def _num(df: pd.DataFrame, col: str) -> Optional[np.ndarray]:
    if col not in df.columns:
        return None
    return pd.to_numeric(df[col], errors="coerce").to_numpy(dtype=float)


def _mean(x: Optional[np.ndarray]) -> Optional[float]:
    if x is None:
        return None
    v = x[np.isfinite(x)]
    return float(v.mean()) if len(v) else None


def density_of(values: Dict[str, Optional[float]], cfg: Dict) -> Tuple[Optional[float], bool]:
    """(油液密度 kg/m³, 是否由质量流量与齿轮流量计算出)。"""
    col = cfg["density"]["column"]
    if values.get(col):
        return values[col], False
    m, q = values.get("回油质量流量2"), values.get(cfg["reference"])
    if m and q:
        return m / q * 1000.0, True
    return None, False


def variables_of(values: Dict[str, Optional[float]], cfg: Dict) -> Dict[str, float]:
    """各列的均值 → 模型变量（字母）。缺少的变量不出现在结果中。"""
    rho, _ = density_of(values, cfg)
    vals = dict(values)
    vals[cfg["density"]["column"]] = rho
    out = {}
    for var, spec in cfg["variables"].items():
        v = vals.get(spec["column"])
        if v is None or not np.isfinite(v):
            continue
        tr = spec.get("transform")
        if tr == "log":
            if v <= 0:
                continue
            v = math.log(v)
        elif tr == "log_volume":
            if v <= 0 or not rho:
                continue
            v = math.log(v / rho * 1000.0)
        out[var] = float(v)
    return out


def steady_segment(df: pd.DataFrame, cfg: Dict, bench_cfg: Dict):
    """按参照流量（齿轮流量计；没有时用涡轮流量计）找稳定段。"""
    t = time_axis(df)
    for col in (cfg["reference"], *[o["column"] for o in cfg["outputs"]]):
        x = _num(df, col)
        if x is not None and np.nanmax(np.abs(x)) > 0:
            return find_steady(x, t, bench_cfg["steady"]), t
    return find_steady(np.zeros(len(df)), t, bench_cfg["steady"]), t


def segment_values(df: pd.DataFrame, cfg: Dict, bench_cfg: Dict) -> Tuple[object, Dict[str, Optional[float]], Dict]:
    seg, t = steady_segment(df, cfg, bench_cfg)
    part = df.iloc[seg.start:seg.end]
    cols = {s["column"] for s in cfg["signals"]}
    values = {c: _mean(_num(part, c)) for c in cols}
    temp = _num(part, "供油温度1-2")
    drift = float(np.nanmax(temp) - np.nanmin(temp)) if temp is not None and np.isfinite(temp).any() else 0.0
    return seg, values, {"duration": seg.duration, "temperature_drift": drift}


# --------------------------------------------------------------------------- 训练
def _content_key(df: pd.DataFrame, cfg: Dict) -> str:
    """数据内容的指纹：内容完全相同的文件（复制到不同目录的同一次测量）只算一次。"""
    cols = [cfg["reference"]] + [o["column"] for o in cfg["outputs"]]
    arr = np.column_stack([np.round(np.nan_to_num(_num(df, c) if _num(df, c) is not None else np.zeros(len(df))), 4)
                           for c in cols])
    return hashlib.md5(arr.tobytes()).hexdigest()


def _files(dirs: Iterable[Path]) -> List[Tuple[Path, Path]]:
    out = []
    for d in dirs:
        d = Path(d)
        for f in sorted(list(d.rglob("*.txt")) + list(d.rglob("*.xlsx")) + list(d.rglob("*.xls"))):
            out.append((d, f))
    return out


def _quality_reason(seg, values: Dict, quality: Dict, cfg: Dict) -> str:
    """训练样本的合格条件；不合格时返回原因。"""
    q = cfg["quality"]
    if not seg.found or quality["duration"] < q["min_duration_s"]:
        return f"稳定段不足 {q['min_duration_s']:.0f} 秒"
    if quality["temperature_drift"] > q["max_temperature_drift"]:
        return f"稳定段内油温变化超过 {q['max_temperature_drift']:.0f} ℃"
    if (values.get(cfg["reference"]) or 0) < q["min_flow"]:
        return "流量过小"
    if any(not values.get(o["column"]) for o in cfg["outputs"]):
        return "涡轮流量计没有读数"
    return ""


def _sample_row(df: pd.DataFrame, name: str, cfg: Dict, bench_cfg: Dict) -> Dict:
    seg, values, quality = segment_values(df, cfg, bench_cfg)
    reason = _quality_reason(seg, values, quality, cfg)
    rho, derived = density_of(values, cfg)
    row = {"file": name, "start_s": seg.start_s, "end_s": seg.end_s, "ok": not reason, "reason": reason,
           "density_derived": derived, **{k: v for k, v in values.items()}}
    row[cfg["density"]["column"]] = rho
    return row


def extract_samples(dirs: Iterable[Path], cfg: Optional[Dict] = None, bench_cfg: Optional[Dict] = None,
                    progress: Optional[Callable[[int, int], None]] = None) -> Tuple[pd.DataFrame, Dict]:
    """每个文件一个稳定段样本。返回 (样本表, 统计)。"""
    from pump_test_bench.app.core.data_reader import read_table
    from pump_test_bench.app.diagnosis.config import load_config
    cfg = cfg or load_cfg()
    bench_cfg = bench_cfg or load_config()
    files = _files(dirs)
    rows, seen, stats = [], {}, {"files": len(files), "unreadable": 0, "duplicates": 0, "rejected": 0, "reasons": {}}
    for i, (root, f) in enumerate(files, 1):
        if progress:
            progress(i, len(files))
        try:
            _, df = read_table(f)
        except Exception:
            stats["unreadable"] += 1
            continue
        if cfg["reference"] not in df.columns or not all(o["column"] in df.columns for o in cfg["outputs"]):
            stats["unreadable"] += 1
            continue
        key = _content_key(df, cfg)
        name = f"{root.name}/{f.relative_to(root).as_posix()}"
        has_density = cfg["density"]["column"] in df.columns
        if key in seen:
            stats["duplicates"] += 1
            if not has_density or seen[key][1]:
                continue
            rows = [r for r in rows if r["file"] != seen[key][0]]   # 同一次测量带燃油密度列的那份更完整
            if seen[key][2]:
                stats["rejected"] -= 1
                stats["reasons"][seen[key][2]] -= 1
        seen[key] = (name, has_density, "")
        row = _sample_row(df, name, cfg, bench_cfg)
        row["key"] = key
        reason = row["reason"]
        rows.append(row)
        seen[key] = (name, has_density, reason)
        if reason:
            stats["rejected"] += 1
            stats["reasons"][reason] = stats["reasons"].get(reason, 0) + 1
    stats["reasons"] = {k: v for k, v in stats["reasons"].items() if v}
    return pd.DataFrame(rows), stats


def fit(samples: pd.DataFrame, cfg: Optional[Dict] = None) -> Dict:
    """用合格样本拟合两个输出。"""
    cfg = cfg or load_cfg()
    tr = cfg["training"]
    ok = samples[samples["ok"]].reset_index(drop=True)
    if len(ok) < tr["min_samples"]:
        raise ValueError(f"合格样本只有 {len(ok)} 个，至少需要 {tr['min_samples']} 个")
    var_rows = [variables_of(r, cfg) for r in ok.to_dict("records")]
    names = list(cfg["variables"])
    V = {k: np.array([r.get(k, np.nan) for r in var_rows], dtype=float) for k in names}
    groups = np.floor(ok["供油温度1-2"].to_numpy(dtype=float) / tr["temperature_bin"]).astype(int)
    outputs = {}
    for out in cfg["outputs"]:
        y = np.log(ok[out["column"]].to_numpy(dtype=float) / ok[cfg["reference"]].to_numpy(dtype=float))
        used = rg.term_variables([t for c in out["candidates"] for t in c])
        f = rg.select_and_fit(out["candidates"], {k: V[k] for k in used}, y, groups=groups,
                              tolerance=tr["tolerance"], sample_ids=list(range(len(ok))))
        if f is None:
            raise ValueError(f"{out['column']}：样本不够拟合任何候选结构")
        d = f.as_dict() if hasattr(f, "as_dict") else dict(f.__dict__)
        d["outliers"] = [ok.loc[i, "file"] for i in d.get("outliers") or []]
        outputs[out["column"]] = d
    return {
        "id": MODEL_ID, "name": cfg["name"], "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "reference": cfg["reference"], "variables": cfg["variables"], "outputs": outputs,
        "samples": int(len(ok)), "sample_files": ok["file"].tolist(),
        "temperature_range": [float(ok["供油温度1-2"].min()), float(ok["供油温度1-2"].max())],
        "flow_range": [float(ok[cfg["reference"]].min()), float(ok[cfg["reference"]].max())],
        "density_derived": bool(ok["density_derived"].any()),
    }


def train(dirs: Iterable[Path], progress: Optional[Callable[[int, int], None]] = None,
          include_collected: bool = False, against: Optional[Dict] = None) -> Dict:
    """用数据目录（和自动收集的诊断正常数据）训练；against：用来对比的模型（默认当前启用的版本）。"""
    cfg = load_cfg()
    dirs = [Path(d) for d in dirs]
    t0 = time.time()
    samples, stats = extract_samples(dirs, cfg, progress=progress)
    if include_collected:
        keys = set(samples["key"]) if not samples.empty else set()
        extra = [r for r in collected() if r.get("key") not in keys]
        stats["collected"] = len(extra)
        stats["duplicates"] += len(collected()) - len(extra)
        if extra:
            samples = pd.concat([samples, pd.DataFrame(extra)], ignore_index=True)
    if samples.empty:
        raise ValueError("没有可用的数据：这些目录中没有数据文件，也没有收集到诊断正常的数据" if include_collected
                         else "这些目录中没有可用的数据文件")
    model = fit(samples, cfg)
    model["data_dirs"] = [str(d) for d in dirs] + (["诊断正常的数据（自动收集）"] if include_collected else [])
    model["data_stats"] = stats
    model["rejected"] = samples[~samples["ok"]][["file", "reason"]].to_dict("records")
    model["comparison"] = compare(model, samples[samples["ok"]], against if against is not None else active_model(), cfg)
    model["train_seconds"] = round(time.time() - t0, 1)
    return model


def compare(model: Dict, ok: pd.DataFrame, old: Optional[Dict], cfg: Dict) -> Optional[Dict]:
    """新旧版本在同一批样本（本次训练的全部合格样本）上的预测误差对比。"""
    if not old:
        return None
    rows, better = [], True
    limit = 1.0 + float(cfg.get("activation", {}).get("max_worse", 0.10))
    recs = ok.to_dict("records")

    def rms(m: Dict, col: str) -> Optional[float]:
        err = []
        for r in recs:
            p = predict(m, r, cfg).get(col) or {}
            if p.get("value") and r.get(col):
                err.append(math.log(r[col] / p["value"]))
        return float(np.sqrt(np.mean(np.square(err)))) if err else None

    for o in cfg["outputs"]:
        col = o["column"]
        old_err = rms(old, col)
        new_err = rms(model, col)
        if new_err is None:
            new_err = float(model["outputs"][col]["sigma"])
        ok_ = old_err is None or new_err <= old_err * limit
        better = better and ok_
        rows.append({"column": col, "new": new_err, "old": old_err, "ok": ok_})
    return {"against": int(old.get("version", 0)), "rows": rows, "better": better}


# --------------------------------------------------------------------------- 自动收集诊断正常的数据
def _collected_path() -> Optional[Path]:
    d = _store_dir()
    return d / "collected.jsonl" if d else None


def collected() -> List[Dict]:
    p = _collected_path()
    if not p or not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def clear_collected() -> int:
    n = len(collected())
    p = _collected_path()
    if p and p.exists():
        p.unlink()
    return n


def collect(df: pd.DataFrame, body: Dict, source: str) -> bool:
    """诊断结论为正常、两只流量计与预测值都很接近时，把这份数据的稳定段样本存下来供以后训练。"""
    cfg = load_cfg()
    cc = cfg.get("collect") or {}
    if not cc.get("enabled") or body.get("result") != "normal":
        return False
    m = next((x for x in body.get("models") or [] if x.get("id") == MODEL_ID), None)
    if not m or m.get("mode") != "decisive":
        return False
    rows = {r["column"]: r for r in m.get("rows") or []}
    for o in cfg["outputs"]:
        r = rows.get(o["column"]) or {}
        if not r.get("expected") or r.get("measured") is None:
            return False
        if abs(r["measured"] / r["expected"] - 1) > cc.get("max_deviation", 0.01):
            return False
    p = _collected_path()
    if p is None:
        return False
    from pump_test_bench.app.diagnosis.config import load_config
    key = _content_key(df, cfg)
    have = collected()
    if any(r.get("key") == key for r in have):
        return False
    row = _sample_row(df, f"诊断正常的数据/{source}", cfg, load_config())
    if not row["ok"]:
        return False
    row.update(key=key, collected=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    row = {k: (None if isinstance(v, float) and not np.isfinite(v) else v) for k, v in row.items()}
    have.append(row)
    have = have[-int(cc.get("max_samples", 3000)):]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in have), encoding="utf-8")
    return True


def collected_summary() -> Dict:
    rows = collected()
    t = [r.get("供油温度1-2") for r in rows if r.get("供油温度1-2") is not None]
    times = [r.get("collected") for r in rows if r.get("collected")]
    return {"count": len(rows), "enabled": bool((load_cfg().get("collect") or {}).get("enabled")),
            "temperature_range": [min(t), max(t)] if t else None,
            "first": min(times) if times else None, "last": max(times) if times else None}


# --------------------------------------------------------------------------- 预测
def predict(model: Dict, values: Dict[str, Optional[float]], cfg: Optional[Dict] = None) -> Dict[str, Dict]:
    """{输出列: {value, sigma, outside, missing}}；缺少输入时 value 为 None。"""
    cfg = cfg or load_cfg()
    V = variables_of(values, cfg)
    ref = values.get(model.get("reference", cfg["reference"]))
    out = {}
    for col, m in model["outputs"].items():
        need = rg.term_variables(m["terms"])
        missing = [cfg["variables"][k]["label"] for k in need if k not in V]
        if not ref or ref <= 0:
            missing.insert(0, cfg["reference"])
        if missing:
            out[col] = {"value": None, "missing": missing}
            continue
        f = rg.predict(m, V)
        far = rg.outside(m, V)
        dist = max([o[4] for o in far], default=0.0)
        sigma = max(rg.noise(m), float(cfg.get("sigma_floor", 0.0025))) * (1.0 + 2.0 * dist)
        out[col] = {"value": ref * math.exp(f), "sigma": sigma, "outside": dist,
                    "outside_vars": [cfg["variables"][o[0]]["label"] for o in far]}
    return out


# --------------------------------------------------------------------------- 诊断
def _signals(cfg: Dict, columns) -> SignalSet:
    return SignalSet.from_config({"signals": cfg["signals"]}).present(columns)


def _view(model: Dict, cfg: Dict, values: Dict, preds: Dict, signals: SignalSet, k: Tuple[float, float]) -> ModelView:
    expected = {}
    for out in cfg["outputs"]:
        p = preds.get(out["column"]) or {}
        if p.get("value") is None:
            continue
        s = signals.by_column(out["column"])
        expected[out["column"]] = Expected(out["column"], out["label"], p["value"], "relative", p["sigma"], "flow",
                                           "L/h", s.component if s else out.get("component"))
    notes = []
    for out in cfg["outputs"]:
        p = preds.get(out["column"]) or {}
        if p.get("missing"):
            notes.append(f"{out['column']}：缺少输入（{'、'.join(p['missing'])}），本次不预测")
        elif p.get("outside", 0) > 0.02:
            notes.append(f"{out['column']}：工况超出建模范围（{'、'.join(p['outside_vars'])}），正常范围按超出程度放宽")

    def frame(part: pd.DataFrame) -> Dict[str, float]:
        vals = {c: _mean(_num(part, c)) for c in {s["column"] for s in cfg["signals"]}}
        return {c: p["value"] for c, p in predict(model, vals, cfg).items() if p.get("value") is not None}

    cond = {"齿轮流量计": values.get(cfg["reference"]), "供油温度": values.get("供油温度1-2"),
            "回油温度": values.get("回油温度1-1"), "P1": values.get("P1进口压力")}
    return ModelView(bool(expected), MODEL_ID, cfg["name"], label=f"v{model.get('version', 0)}",
                     table_created=model.get("created"), condition={k: v for k, v in cond.items() if v is not None},
                     notes=notes, expected=expected, limit_k=k, anchor_kind="none", predict_frame=frame,
                     layer={})


def _meter_findings(rows: List[Dict], cfg: Dict) -> List[Dict]:
    """两只流量计的偏差 → 发现（带原因）。"""
    th = cfg["thresholds"]
    out = []
    dev = {r["column"]: r for r in rows if r["kind"] == "flow"}
    bad = {c: r for c, r in dev.items() if r["severity"] in (WARNING, ABNORMAL)}
    ref = cfg["reference"]
    if len(dev) == 2 and len(bad) == 2:
        (c1, r1), (c2, r2) = list(dev.items())
        same = r1["residual"] * r2["residual"] > 0 and abs(r1["residual"] - r2["residual"]) < max(r1["warn"], r2["warn"])
        if same:
            common = (r1["residual"] + r2["residual"]) / 2
            warn = max(th["common"][0], max(r1["warn"], r2["warn"]))
            alarm = max(th["common"][1], max(r1["alarm"], r2["alarm"]))
            sev = grade(common, warn, alarm)
            if sev != INFO:
                word = "偏高" if common > 0 else "偏低"
                f = finding("model503", sev, "两只流量计同时偏离预测", (
                    f"{c1} {r1['residual'] * 100:+.2f}%、{c2} {r2['residual'] * 100:+.2f}%，两只表同向{word}约 "
                    f"{abs(common) * 100:.1f}%"), target=c1, label="供油、回油流量计", component="参照流量计",
                    value=common * 100, threshold=f"预警 ±{warn * 100:.1f}%，异常 ±{alarm * 100:.1f}%")
                f["cause"] = {
                    "name": f"参照流量计偏差或两只流量计同时{word}",
                    "explanation": f"两只涡轮流量计相对模型预测同向{word}、幅度相近，而预测以{ref}和回油质量流量为参照："
                                   f"更可能是参照流量计偏差，或两只涡轮流量计同时偏差（同批次、同样的油液污染）",
                    "advice": f"用标准表比对{ref}与回油质量流量计；检查两只涡轮流量计的叶轮与轴承。",
                    "alternatives": [f"{ref}计量偏差", "两只涡轮流量计同时计量偏差", "油液物性变化（密度、黏度）"]}
                return [f]
    for c, r in bad.items():
        word = "偏高" if r["residual"] > 0 else "偏低"
        other = next((x for x in dev if x != c), None)
        f = finding("model503", r["severity"], f"{c} 偏离预测",
                    f"实测 {r['measured']:.1f} L/h，模型预测 {r['expected']:.1f} L/h，偏差 {r['residual'] * 100:+.2f}%"
                    + (f"；{other} 偏差 {dev[other]['residual'] * 100:+.2f}%（正常）" if other else ""),
                    target=c, label=c, component=r.get("component"), value=r["residual"] * 100,
                    threshold=f"预警 ±{r['warn'] * 100:.1f}%，异常 ±{r['alarm'] * 100:.1f}%")
        f["cause"] = {
            "name": f"{c} 计量偏差（{word}）",
            "explanation": f"{c} 的读数比按{ref}、回油质量流量、油温、压力预测的值{word} {abs(r['residual']) * 100:.1f}%"
                           + (f"，而 {other} 与预测一致，说明实际流量正常，是这只表本身的问题" if other else ""),
            "advice": "检查该涡轮流量计：叶轮磨损或卡滞、轴承、前置放大器与 K 系数设置；必要时送检标定。",
            "alternatives": ["流量计前后有气泡或杂质", "该表的信号采集通道偏差"]}
        out.append(f)
    return out


def _condition503(values: Dict, speed: Optional[float], flow: Optional[float]) -> Dict:
    """报告中的试验工况（展示用）。"""
    cond, parts = {}, []
    t, p1 = values.get("供油温度1-2"), values.get("P1进口压力")
    if t is not None:
        cond["温度"] = round(t, 1)
        parts.append(f"油温 {cond['温度']}℃")
    if speed:
        cond["电传"] = int(round(speed / 500) * 500)
        parts.append(f"电传 {cond['电传']} rpm")
    if p1 is not None:
        cond["P1"] = round(p1, 3)
        parts.append(f"P1 {p1:.2f} MPa")
    if flow:
        cond["流量"] = round(flow, 1)
        parts.append(f"流量 {cond['流量']} L/h")
    cond["label"] = " · ".join(parts) or "未知工况"
    return cond


def analyze(df: pd.DataFrame, bench_cfg: Dict, baseline: Optional[Dict] = None, model: Optional[Dict] = None,
            k: Tuple[float, float] = None, mode: str = "decisive") -> Dict:
    """与 engine.analyze 返回同样结构的结果（供 build_report_body 生成报告）。"""
    from pump_test_bench.app.diagnosis import series
    from pump_test_bench.app.diagnosis.engine import _fault_limits, _segment_notice, _missing_notice
    from pump_test_bench.app.diagnosis.sensor_checks import check_signals
    cfg = load_cfg()
    if model is None:
        model = active_model()
    k = tuple(k or cfg["k"])
    signals = _signals(cfg, df.columns)
    outs = [o["column"] for o in cfg["outputs"]]
    if not any(signals.by_column(c) for c in outs):
        raise ValueError(f"文件中没有诊断用的流量计列（{'、'.join(outs)}）")
    # 整个文件都没有读数的信号不参与诊断
    dead = [s for s in signals if not np.nanmax(np.abs(np.nan_to_num(_num(df, s.column)))) > 0]
    signals = SignalSet([s for s in signals if s not in dead])
    findings = [finding("dead", NOTICE, "诊断信号没有读数", f"{s.column} 整个文件都没有读数，不参与诊断", target=s.column,
                        label=s.label) for s in dead]
    missing = [s["column"] for s in cfg["signals"] if s["column"] not in df.columns and s["column"] != cfg["density"]["column"]]
    findings += _missing_notice(missing)
    seg, t = steady_segment(df, cfg, bench_cfg)
    part, seg_t = df.iloc[seg.start:seg.end], t[seg.start:seg.end]
    level = _mean(_num(part, cfg["reference"]))
    if not level:   # 没有齿轮流量计时按涡轮流量计判断有没有流量
        meters = [v for v in (_mean(_num(part, c)) for c in outs) if v]
        level = float(np.mean(meters)) if meters else 0.0
    active = level > cfg["quality"]["min_flow"]
    check_cfg = {**bench_cfg, "signals": cfg["signals"]}
    status, sensor = check_signals(df, part, seg_t, seg.duration, signals, check_cfg, baseline, level,
                                   only=None if active else ("range",))
    findings += sensor
    values = {c: (st.mean if st.usable else None) for c, st in status.items()}
    rho, derived = density_of(values, cfg)
    if derived:
        findings.append(finding("density", NOTICE, "油液密度按质量流量计算",
                                f"数据中没有燃油密度列，按 回油质量流量 ÷ 齿轮流量计 计算为 {rho:.1f} kg/m³",
                                target=cfg["density"]["column"], label="油液密度"))
    if model is False:   # 诊断方案指定的版本不存在（diagnose_frame 已写明原因）
        view = ModelView(False, MODEL_ID, cfg["name"])
    elif not model:
        view = ModelView(False, MODEL_ID, cfg["name"], notes=["还没有训练诊断模型"])
    elif not active:
        view = ModelView(False, MODEL_ID, cfg["name"])
    else:
        inputs = {c: values.get(c) for c in values}
        preds = predict(model, inputs, cfg)
        view = _view(model, cfg, inputs, preds, signals, k)
        view.mode = mode
    rows = []
    for col, e in view.expected.items():
        st = status.get(col)
        if not st or not st.usable or st.mean is None:
            continue
        r = e.residual(st.mean)
        warn = max(cfg["thresholds"]["meter"][0], k[0] * e.sigma)
        alarm = max(cfg["thresholds"]["meter"][1], k[1] * e.sigma)
        rows.append({"column": col, "output": e.output, "kind": "flow", "unit": "L/h", "mode": "relative",
                     "measured": st.mean, "expected": e.value, "residual": r, "warn": warn, "alarm": alarm,
                     "severity": grade(r, warn, alarm), "component": e.component, "excluded": False})
    if active and view.available:
        meter = _meter_findings(rows, cfg)
        if mode == "reference":
            for f in meter:
                f["severity"], f["reference_only"] = NOTICE, True
        if mode != "off":
            findings += meter
    for note in view.notes:
        findings.append(finding("model", NOTICE, "诊断模型说明", note, label=view.name))
    findings += _segment_notice(seg, active)
    models = [{"id": MODEL_ID, "name": view.name or cfg["name"], "mode": mode, "model": view.label,
               "table_created": view.table_created, "condition": view.condition, "notes": view.notes,
               "outside": [], "available": view.available, "rows": rows}] if active else []
    meters = [{"column": r["column"], "label": r["column"], "group": "供油" if "供油" in r["column"] else "回油",
               "component": r.get("component"), "mean": r["measured"], "corrected": r["residual"],
               "warn": r["warn"], "alarm": r["alarm"], "severity": r["severity"]} for r in rows]
    loop = {"name": "主油路", "active": active, "checked": bool(rows), "meters": meters, "balance": None,
            "mass": None, "consensus": level if active else None}
    try:
        curves = series.build(df, t, seg, signals, status, view, check_cfg, [], None, findings, rows, None,
                              lambda col, kind, m: _fault_limits(bench_cfg, col, kind, m))
    except Exception:
        logger.warning("生成信号曲线失败（只影响结果页的曲线展示）", exc_info=True)
        curves = None
    return {"segment": seg, "loops": [loop], "findings": findings,
            "condition": _condition503(values, _mean(_num(part, "电传实际转速")), level if active else None),
            "models": models, "curves": curves, "signals": [st.as_dict() for st in status.values()],
            "view": view, "status": status, "observations": [], "change": None, "ignored": [], "layer": None}


def describe(model: Optional[Dict] = None) -> Dict:
    """页面显示用：输入、输出、结构、误差、训练数据。"""
    cfg = load_cfg()
    model = model or active_model()
    term_text = {"q2": "ln齿轮流量²", "s2": "供油温度²", "r2": "回油温度²"}
    labels = {k: v["label"] for k, v in cfg["variables"].items()}

    def term(t: str) -> str:
        if t in term_text:
            return term_text[t]
        return "×".join(labels.get(ch, ch) for ch in t)

    out = {"name": cfg["name"], "inputs": [{"column": v["column"], "label": v["label"]} for v in cfg["variables"].values()],
           "reference": cfg["reference"], "outputs": [], "model": None}
    if not model:
        return out
    out["model"] = {k: model.get(k) for k in ("version", "created", "samples", "data_dirs", "data_stats", "rejected",
                                             "temperature_range", "flow_range", "density_derived", "builtin")}
    for o in cfg["outputs"]:
        m = model["outputs"].get(o["column"])
        if not m:
            continue
        out["outputs"].append({
            "column": o["column"], "label": o["label"],
            "structure": f"ln({o['column']} ÷ {cfg['reference']}) = 常数 + " + " + ".join(term(t) for t in m["terms"]),
            "inputs_used": sorted({labels[v] for v in rg.term_variables(m["terms"])}),
            "cv_error": m["sigma"], "noise": rg.noise(m), "fit_rms": m.get("fit_rms"),
            "candidates": [{"structure": " + ".join(term(t) for t in c["terms"]), "cv": c["cv"]} for c in m.get("candidates") or []],
            "outliers": m.get("outliers") or [],
            "details": details(m, cfg)})
    return out


# --------------------------------------------------------------------------- 模型详情（权重与各输入的影响）
_UNITS = {"q": "L/h", "m": "L/h", "s": "℃", "r": "℃", "d": "kg/m³", "a": "MPa", "b": "MPa", "c": "MPa", "e": "MPa"}
_KIND = {"q": "flow", "m": "flow", "s": "temp", "r": "temp", "d": "density", "a": "pressure", "b": "pressure",
         "c": "pressure", "e": "pressure"}
_MEANING = {
    "flow": "流量计特性曲线的斜率：流量变化对读数比值的影响",
    "flow2": "特性曲线的弯曲：流量偏向两端时比值的变化",
    "temp": "油温（粘度）对读数的影响",
    "temp2": "油温影响的非线性部分",
    "density": "油品差异对读数的影响",
    "pressure": "系统压力对计量的影响",
    "cross_temp": "油温影响随流量大小的变化（粘温耦合）",
    "cross": "两个因素之间的交叉影响",
}


def _physical(var: str, value: float) -> float:
    """变量空间的值 → 物理量（流量取对数的还原）。"""
    return float(np.exp(value)) if var in ("q", "m") else float(value)


def _step_text(var: str, scale: float) -> str:
    if var in ("q", "m"):
        return f"流量 ×{np.exp(scale):.2f}"
    return f"±{scale:.3g} {_UNITS.get(var, '')}".strip()


def _term_meaning(term: str) -> str:
    parts = rg._base(term)
    if len(parts) == 1:
        v, power = parts[0]
        kind = _KIND.get(v, "")
        if power == 2:
            return _MEANING.get(kind + "2", "非线性部分")
        return _MEANING.get(kind, "")
    kinds = {_KIND.get(v, "") for v, _ in parts}
    return _MEANING["cross_temp"] if kinds == {"flow", "temp"} else _MEANING["cross"]


def details(m: Dict, cfg: Dict) -> Dict:
    """一个输出的权重表与各输入信号对预测值的影响（变化量为读数相对参照流量的比值变化，%）。"""
    names = {k: v["column"] for k, v in cfg["variables"].items()}
    term_name = lambda t: " × ".join(names.get(v, v) + ("²" if p == 2 else "") for v, p in rg._base(t))
    coef = list(m["coef"])
    weights = [{"term": "常数", "weight": coef[0] * 100, "step": "",
                "meaning": "平均工况下两只表之间的固有读数差"}]
    for t, c in zip(m["terms"], coef[1:]):
        steps = [_step_text(v, m["scale"][v]) for v, _ in rg._base(t)]
        weights.append({"term": term_name(t), "weight": c * 100, "step": "、".join(dict.fromkeys(steps)),
                        "meaning": _term_meaning(t)})

    used = rg.term_variables(m["terms"])
    base = dict(m["center"])

    def ratio(vals: Dict) -> float:
        return rg.predict(m, {**base, **vals})

    influence = []
    for var, spec in cfg["variables"].items():
        if var not in used:
            influence.append({"column": spec["column"], "used": False})
            continue
        lo, hi = m["ranges"][var]
        item = {"column": spec["column"], "used": True, "unit": _UNITS.get(var, ""),
                "range": [_physical(var, lo), _physical(var, hi)],
                "effect": (np.exp(ratio({var: hi}) - ratio({var: lo})) - 1) * 100}
        partners = sorted({v for t in m["terms"] for v, _ in rg._base(t) if var in t and v != var and len(t) > 1
                           and not t[1:].isdigit()})
        if "q" in partners:          # 与流量有交互：分别给出小流量、大流量时的影响
            qlo, qhi = m["ranges"]["q"]
            item["effect_low_flow"] = (np.exp(ratio({var: hi, "q": qlo}) - ratio({var: lo, "q": qlo})) - 1) * 100
            item["effect_high_flow"] = (np.exp(ratio({var: hi, "q": qhi}) - ratio({var: lo, "q": qhi})) - 1) * 100
            item["flow_range"] = [_physical("q", qlo), _physical("q", qhi)]
        influence.append(item)
    influence.sort(key=lambda x: (not x["used"], -abs(x.get("effect", 0))))
    return {"weights": weights, "influence": influence,
            "basis": {"flow": _physical("q", m["center"]["q"]),
                      **({"temperature": m["center"]["s"]} if "s" in m["center"] else {})}}
