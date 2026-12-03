"""自主学习流程：样本入库、工况覆盖度、自动建立与验收被试件模型、台架模型候选版本。

每次诊断后（runner 调用 ingest）：
1. 从数据文件切出稳定段样本，按质量门槛与诊断结论标记（健康 / 可疑 / 未知），存入样本库；
2. 被试件在学习中、且覆盖度达标时：自动建立被试件模型，交叉验证合格即启用并冻结（之后不再随数据变化，
   被试泵磨损才能被发现）；不合格时记录原因，等更多数据；
3. 台架模型：自上一版本以来新增的健康样本达到 candidate_after_samples 条、或流量范围明显扩大时，
   建立候选版本，与当前版本对比后等用户确认（台架是所有诊断的参照，不自动替换）；
   还没有台架模型时，第一次达到条件即启用。
用户在“被试件管理”中可以：排除样本、确认/回滚模型版本、被试件维修后重新学习。
"""
import logging
import math
import threading
import uuid
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from pump_test_bench.app.adaptive import identify as idf, models as md, samples as sm, store
from pump_test_bench.app.adaptive.channels import resolve
from pump_test_bench.app.adaptive.config import load_adaptive_config
from pump_test_bench.app.adaptive.view import Layered

logger = logging.getLogger(__name__)
_cache_lock = threading.Lock()
_cache: Dict[Tuple, object] = {}
_build_lock = threading.Lock()


def _cached(key: Tuple, fn: Callable):
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    value = fn()
    with _cache_lock:
        if len(_cache) > 64:
            _cache.clear()
        _cache[key] = value
    return value


def setpoints(cfg: Dict) -> List[float]:
    item = next((s for s in cfg.get("signals") or [] if s.get("key") == "inlet_pressure"), {})
    return list(item.get("setpoints") or [])


# --------------------------------------------------------------------------- 覆盖度
def populated_bands(samples: List[Dict], cov: Dict) -> List[int]:
    """“完整测过”的油温段：该段内至少 band_min_speed_levels 个不同转速档。"""
    by_band: Dict[int, set] = {}
    width = cov.get("band_width", cov["temperature_bin"])
    for s in samples:
        if s.get("speed") and s.get("temperature") is not None:
            t = int(math.floor(s["temperature"] / width) * width)
            by_band.setdefault(t, set()).add(int(round(s["speed"] / cov["speed_bin"])))
    return sorted(t for t, n in by_band.items() if len(n) >= int(cov.get("band_min_speed_levels", 3)))


def coverage(samples: List[Dict], acfg: Dict) -> Dict:
    """合格健康样本的工况覆盖：转速档 × 油温段的样本数、P1 档位，以及距离自动建模还缺什么。"""
    cov = acfg["coverage"]
    ok = [s for s in samples if s.get("speed") and s.get("temperature") is not None]
    speeds = sorted({int(round(s["speed"] / cov["speed_bin"]) * cov["speed_bin"]) for s in ok})
    tbins = sorted({int(math.floor(s["temperature"] / cov["temperature_bin"]) * cov["temperature_bin"]) for s in ok})
    grid: Dict[str, Dict[str, int]] = {}
    for s in ok:
        n = str(int(round(s["speed"] / cov["speed_bin"]) * cov["speed_bin"]))
        t = str(int(math.floor(s["temperature"] / cov["temperature_bin"]) * cov["temperature_bin"]))
        grid.setdefault(n, {}).setdefault(t, 0)
        grid[n][t] += 1
    temps = [s["temperature"] for s in ok]
    span = (max(temps) - min(temps)) if temps else 0.0
    ratio = (max(s["speed"] for s in ok) / min(s["speed"] for s in ok)) if ok else 0.0
    p1 = sorted({round(s["p1"], 2) for s in ok if s.get("p1") is not None})
    bands = populated_bands(ok, cov)
    missing = []
    if len(ok) < cov["min_samples"]:
        missing.append(f"合格健康样本 {len(ok)}/{cov['min_samples']} 条")
    if len(speeds) < cov["min_speed_levels"]:
        missing.append(f"转速档 {len(speeds)}/{cov['min_speed_levels']} 个")
    if ratio < cov["min_speed_ratio"]:
        missing.append(f"转速范围（最高/最低）{ratio:.1f}/{cov['min_speed_ratio']:.1f}")
    need = int(cov.get("min_temperature_bands", 2))
    band_span = (max(bands) - min(bands)) if len(bands) > 1 else 0.0
    if len(bands) < need or band_span < cov["min_temperature_span"]:
        missing.append(f"完整测过的油温段 {len(bands)}/{need} 个（每个油温段至少 {cov.get('band_min_speed_levels', 3)} 个转速档，"
                       f"油温段之间相差 {cov['min_temperature_span']:.0f} ℃ 以上）")
    return {"samples": len(ok), "speeds": speeds, "temperature_bins": tbins, "temperature_span": round(span, 1),
            "bands": bands,
            "speed_ratio": round(ratio, 2), "p1_levels": p1, "grid": grid, "missing": missing, "ready": not missing,
            "speed_bin": cov["speed_bin"], "temperature_bin": cov["temperature_bin"]}


def specimen_samples(specimen: Dict, only_trainable: bool = True) -> List[Dict]:
    return store.list_samples(specimen["id"], since=specimen.get("reset_at") or None, only_trainable=only_trainable)


# --------------------------------------------------------------------------- 诊断用的上下文
def _bench() -> Optional[Dict]:
    return store.active_model("bench")


def context(cfg: Dict, df: pd.DataFrame, explicit: Optional[str] = None, task_path: Optional[str] = None,
            file_name: Optional[str] = None, mode: Optional[str] = None) -> Optional[Tuple[Layered, Dict]]:
    """返回 (Layered, 通道切换后的诊断配置)；还没有台架模型时返回 None（沿用原来的单一仿真模型）。"""
    acfg = load_adaptive_config()
    rev = store.revision()
    bench_row = _cached(("bench", rev), _bench)
    if not bench_row:
        return None
    ident = idf.identify(acfg, df, explicit, task_path, file_name, mode)
    sp = ident["specimen"]
    resolved, notes, _ = resolve(df, cfg, acfg, (sp or {}).get("channel_map"))
    spec_row = None
    offsets: Dict = {}
    learning: Dict = {}
    if sp:
        if sp["state"] == "ready" and sp.get("active_model"):
            spec_row = _cached(("model", rev, sp["active_model"]), lambda: store.get_model(sp["active_model"]))
            train = _cached(("samples", rev, sp["id"], tuple(spec_row["model"].get("sample_ids") or [])),
                            lambda: [s for s in store.list_samples(sp["id"])
                                     if s["id"] in set(spec_row["model"].get("sample_ids") or [])])
        else:
            train = _cached(("trainable", rev, sp["id"]), lambda: specimen_samples(sp))
            learning = coverage(train, acfg)
        offsets = _cached(("offsets", rev, sp["id"], bench_row["id"], spec_row["id"] if spec_row else None),
                          lambda: md.specimen_offsets(train, bench_row["model"], acfg))
    L = Layered(acfg=acfg, bench=bench_row["model"],
                bench_meta={"id": bench_row["id"], "version": bench_row["version"],
                            "created": bench_row["model"].get("created")},
                specimen=sp, spec_model=spec_row["model"] if spec_row else None,
                spec_meta=({"id": spec_row["id"], "version": spec_row["version"],
                            "created": spec_row["model"].get("created")} if spec_row else None),
                offsets=offsets, identification={k: ident[k] for k in ("source", "text", "directory")},
                channels=notes, learning=learning)
    return L, resolved


# --------------------------------------------------------------------------- 写入：建档、入库、建模
def new_specimen_id() -> str:
    return "sp_" + uuid.uuid4().hex[:8]


def prepare(explicit: Optional[str], task_path: Optional[str], file_name: Optional[str], mode: Optional[str]) -> Optional[str]:
    """诊断前确定被试件；目录名没有对应档案时按目录名新建（学习中）。返回被试件 id（可能为 None）。"""
    acfg = load_adaptive_config()
    if not store.active_model("bench"):
        return explicit
    ident = idf.identify(acfg, None, explicit, task_path, file_name, mode)
    if ident["specimen"]:
        return ident["specimen"]["id"]
    if ident["source"] == "new" and ident["directory"]:
        sp = store.create_specimen(new_specimen_id(), ident["directory"], directories=[ident["directory"]],
                                   note="按数据目录自动建立")
        logger.info("按数据目录“%s”新建被试件 %s", ident["directory"], sp["id"])
        return sp["id"]
    return None


TRAINING_NEUTRAL = ("setpoint", "specimen", "channel", "temperature_rise", "reference")
# 只涉及某一只传感器的发现：样本仍可用，只是该传感器不参与训练（流量参照是多表中位数，不受一只表影响）
SINGLE_SENSOR = ("redundancy", "noise", "spike", "dropout", "frozen", "sensor", "pressure")


def health_of(result: Optional[str], body: Optional[Dict] = None) -> Tuple[str, List[str]]:
    """样本的健康判断 → (健康 / 可疑 / 未知, 不参与训练的列)。
    诊断正常 → 健康；有预警/异常 → 可疑（不参与训练）。例外：只是 P1 偏离设定档位（由质量门槛把关）、
    温升（与流量、压力无关），或只涉及某一只传感器的，样本仍作为健康样本，那只传感器不参与训练。"""
    if result == "normal":
        return "healthy", []
    if result in ("warning", "abnormal"):
        if body is not None:
            decisive = [f for f in body.get("findings") or [] if f.get("severity") in ("warning", "abnormal")]
            if decisive and all(f.get("category") in TRAINING_NEUTRAL + SINGLE_SENSOR for f in decisive):
                cols = []
                for f in decisive:
                    if f.get("category") in SINGLE_SENSOR:
                        cols += list((f.get("fault") or {}).get("keys") or [f.get("target")])
                return "healthy", sorted({c for c in cols if c})
        return "suspect", []
    return "unknown", []


def ingest(df: pd.DataFrame, cfg: Dict, specimen_id: Optional[str], file: str, task_id: Optional[str] = None,
           result: Optional[str] = None, label: str = "", auto_build: bool = True, body: Optional[Dict] = None) -> Dict:
    """把一次诊断的数据加入样本库，必要时自动建模。返回 {samples, events, coverage}。"""
    if not specimen_id:
        return {"samples": [], "events": []}
    acfg = load_adaptive_config()
    sp = store.get_specimen(specimen_id)
    if not sp:
        return {"samples": [], "events": []}
    resolved, _, _ = resolve(df, cfg, acfg, sp.get("channel_map"))
    found = sm.extract(df, acfg, resolved, setpoints(cfg))
    health, excluded_cols = health_of(result, body)
    out = []
    for s in found:
        if excluded_cols:
            s["exclude_columns"] = excluded_cols
            s["flows"] = [c for c in s["flows"] if c not in excluded_cols]
        sid = store.upsert_sample(specimen_id, file, s, task_id, result, health, label)
        out.append({"id": sid, "quality": s["quality"], "health": health, "speed": s.get("speed"),
                    "temperature": s.get("temperature"), "flow": s.get("flow")})
    events = after_ingest(specimen_id) if auto_build else []
    sp = store.get_specimen(specimen_id)
    return {"samples": out, "events": events, "state": sp["state"],
            "coverage": coverage(specimen_samples(sp), acfg) if sp["state"] == "learning" else None}


def after_ingest(specimen_id: Optional[str]) -> List[str]:
    events: List[str] = []
    with _build_lock:
        try:
            events += maybe_build_bench()
            if specimen_id:
                events += maybe_build_specimen(specimen_id)
        except Exception:
            logger.exception("自动建模失败（不影响诊断结果）")
    return events


def _extension(sp: Dict, acfg: Dict) -> List[str]:
    """已启用的被试件：之后的合格样本新覆盖了一个油温段（原基准外推不可靠的工况）时，扩展基准。
    新模型在原范围内与原模型一致才自动启用（原范围的基准不变，磨损不会被吸收），否则作为候选版本。"""
    active = store.active_model("specimen", sp["id"])
    bench = store.active_model("bench")
    if not active or not bench:
        return []
    cov = acfg["coverage"]
    old = active["model"]
    used = set(old.get("sample_ids") or [])
    samples = specimen_samples(sp)
    new = [s for s in samples if s["id"] not in used]
    old_bands = set(populated_bands([s for s in samples if s["id"] in used], cov))
    new_bands = [b for b in populated_bands(new, cov) if b not in old_bands]
    if not new_bands:
        return []
    last = next(iter(store.list_models("specimen", sp["id"])), None)
    if last and last["status"] in ("candidate", "rejected") and (last["summary"] or {}).get("samples") == len(
            [s for s in samples if s.get("speed")]):
        return []
    model, notes = md.build_specimen(samples, bench["model"], acfg)
    if model is None or not model.get("accepted"):
        return []
    model["bench_id"] = bench["id"]
    old_rows = md.specimen_rows([s for s in samples if s["id"] in used], bench["model"])
    diff = max((abs(math.log(md.specimen_flow(model, r["n"], r["t"], r["p"]) / md.specimen_flow(old, r["n"], r["t"], r["p"])))
                for r in old_rows), default=0.0)
    tol = max(float(acfg["specimen"]["extension_tolerance"]) * old["flow"]["sigma"], 0.01)
    status = "active" if diff <= tol else "candidate"
    width = cov.get("band_width", cov["temperature_bin"])
    bands_text = "、".join(f"{b}–{b + width}" for b in new_bands)
    notes = notes + [f"扩展到油温段 {bands_text} ℃；"
                     f"原范围内与原基准最大相差 {diff * 100:.2f}%（允许 {tol * 100:.2f}%）"]
    row = store.add_model("specimen", model, md.specimen_summary(model), notes, status, "auto", sp["id"])
    if status == "active":
        return [f"被试件“{sp['name']}”的基准已扩展到新的油温段并启用（v{row['version']}；原范围内与原基准一致）"]
    return [f"被试件“{sp['name']}”的扩展基准 v{row['version']} 在原范围内与原基准相差 {diff * 100:.2f}%，"
            "可能是被试件状态有变化，请在“被试件与模型”中确认"]


def maybe_build_specimen(specimen_id: str) -> List[str]:
    sp = store.get_specimen(specimen_id)
    if not sp:
        return []
    acfg = load_adaptive_config()
    if sp["state"] == "ready":
        return _extension(sp, acfg)
    cov = coverage(specimen_samples(sp), acfg)
    if not cov["ready"]:
        return []
    # 同样的样本已经尝试过且没通过验收：不重复建立
    last = next(iter(store.list_models("specimen", specimen_id)), None)
    if last and last["status"] == "rejected" and (last["summary"] or {}).get("samples") == cov["samples"]:
        return []
    row, notes = build_specimen_model(specimen_id, trigger="auto")
    if row is None:
        return [f"被试件“{sp['name']}”覆盖度已达标，但模型未能建立：{'；'.join(notes)}"]
    if row["status"] == "active":
        return [f"被试件“{sp['name']}”的模型已自动建立并启用（v{row['version']}，"
                f"每转流量误差 {row['summary']['flow']['error'] * 100:.2f}%），之后与该基准比较"]
    return [f"被试件“{sp['name']}”的模型 v{row['version']} 未通过验收：{'；'.join(notes)}"]


def build_specimen_model(specimen_id: str, trigger: str = "manual") -> Tuple[Optional[Dict], List[str]]:
    """用该被试件（重新学习之后的）合格健康样本建立模型。首次建立且验收合格时直接启用，否则作为候选版本。"""
    sp = store.get_specimen(specimen_id)
    if not sp:
        raise ValueError(f"被试件不存在：{specimen_id}")
    bench = store.active_model("bench")
    if not bench:
        return None, ["还没有台架模型"]
    acfg = load_adaptive_config()
    model, notes = md.build_specimen(specimen_samples(sp), bench["model"], acfg)
    if model is None:
        return None, notes
    model["bench_id"] = bench["id"]
    summary = md.specimen_summary(model)
    if not model.get("accepted"):
        status = "rejected"
    elif sp["state"] == "learning" and trigger == "auto":
        status = "active"
    else:
        status = "candidate"
    return store.add_model("specimen", model, summary, notes, status, trigger, specimen_id), notes


def _bench_samples() -> List[Dict]:
    return store.list_samples(only_trainable=True)


def maybe_build_bench() -> List[str]:
    acfg = load_adaptive_config()
    bcfg = acfg["bench"]
    active = store.active_model("bench")
    samples = _bench_samples()
    if not active:
        if len(samples) < bcfg["min_samples"]:
            return []
        row, notes = build_bench_model("auto")
        return [f"台架模型已建立并启用（v{row['version']}）"] if row else []
    used = set(active["model"].get("sample_ids") or [])
    new = [s for s in samples if s["id"] not in used]
    lo, hi = active["model"]["ranges"]["flow"]
    ext = bcfg["candidate_range_extension"]
    extends = any(s["flow"] > hi * (1 + ext) or s["flow"] < lo * (1 - ext) for s in new)
    if len(new) < bcfg["candidate_after_samples"] and not extends:
        return []
    pending = next((m for m in store.list_models("bench") if m["status"] == "candidate"), None)
    if pending:
        # 已有待确认的候选版本：新增的样本足够多时才重建，避免每次诊断都生成一个新版本
        if len(samples) - int((pending["summary"] or {}).get("samples") or 0) < bcfg["candidate_after_samples"]:
            return []
    row, _ = build_bench_model("auto")
    if not row:
        return []
    why = "流量范围扩大" if extends else f"新增健康样本 {len(new)} 条"
    return [f"台架模型候选版本 v{row['version']} 已建立（{why}），请在“被试件管理”中对比后确认"]


def compare_bench(new: Dict, old: Dict, samples: List[Dict]) -> Dict:
    """候选版本与当前版本在全部健康样本上的误差对比，以及两者预测的差别。"""
    out = []
    for col in new["outputs"]:
        if col not in old["outputs"]:
            continue
        e_new, e_old, diff = [], [], []
        for s in samples:
            y = md._output_y(s, new["outputs"][col])
            if y is None or s.get("temperature") is None or s.get("p1") is None:
                continue
            q_new = md.flow_reference(s["values"], s["flows"], s["temperature"], new["meters"])
            q_old = md.flow_reference(s["values"], s["flows"], s["temperature"], old["meters"])
            if not q_new or not q_old:
                continue
            p_new = md.bench_predict(new, col, q_new, s["temperature"], s["p1"])
            p_old = md.bench_predict(old, col, q_old, s["temperature"], s["p1"])
            e_new.append(y - p_new)
            e_old.append(y - p_old)
            diff.append(p_new - p_old)
        if e_new:
            out.append({"column": col, "relative": new["outputs"][col]["form"] == "log",
                        "error_new": float(np.sqrt(np.mean(np.square(e_new)))),
                        "error_old": float(np.sqrt(np.mean(np.square(e_old)))),
                        "max_difference": float(np.max(np.abs(diff))), "samples": len(e_new)})
    return {"outputs": out, "flow_range_old": old["ranges"]["flow"], "flow_range_new": new["ranges"]["flow"]}


def build_bench_model(trigger: str = "manual") -> Tuple[Optional[Dict], List[str]]:
    acfg = load_adaptive_config()
    samples = _bench_samples()
    model, notes = md.build_bench(samples, acfg)
    if model is None:
        return None, notes
    summary = md.bench_summary(model)
    active = store.active_model("bench")
    if active:
        summary["comparison"] = compare_bench(model, active["model"], samples)
        status = "candidate"
    else:
        status = "active"
    return store.add_model("bench", model, summary, notes, status, trigger), notes


def reset_specimen(specimen_id: str) -> Dict:
    """被试件维修后重新学习：原模型归档，之后的数据重新积累。"""
    sp = store.get_specimen(specimen_id)
    if not sp:
        raise ValueError(f"被试件不存在：{specimen_id}")
    active = store.active_model("specimen", specimen_id)
    if active:
        with store.connect(write=True) as conn:
            conn.execute("UPDATE adaptive_models SET status='archived' WHERE id=?", (active["id"],))
    return store.update_specimen(specimen_id, state="learning", reset_at=store.now_ms(), active_model=None)


# --------------------------------------------------------------------------- 批量导入
def import_files(specimen_id: str, files: List[Path], trusted: bool, progress: Optional[Callable[[int, int, str], None]] = None,
                 diagnose: Optional[Callable] = None, build: bool = True) -> Dict:
    """把一批已有数据文件导入某个被试件的样本库。trusted=True：用户确认是正常数据，直接标为健康；
    否则逐个诊断，诊断正常的才作为健康样本。全部导入后再自动建模一次。"""
    from pump_test_bench.app.core.data_reader import read_table
    from pump_test_bench.app.diagnosis.config import load_config
    cfg = load_config()
    added, skipped = 0, []
    for i, path in enumerate(files, 1):
        if progress:
            progress(i, len(files), path.name)
        try:
            _, df = read_table(path)
        except Exception as exc:
            skipped.append(f"{path.name}：{exc}")
            continue
        result, body = None, None
        if not trusted and diagnose is not None:
            try:
                body = diagnose(df, specimen_id)
                result = body["result"]
            except Exception as exc:
                skipped.append(f"{path.name}：诊断失败（{exc}）")
                continue
        r = ingest(df, cfg, specimen_id, str(path), result=result, label="healthy" if trusted else "",
                   auto_build=False, body=body)
        added += len(r["samples"])
        if not r["samples"]:
            skipped.append(f"{path.name}：没有流量或没有稳定段")
    events = after_ingest(specimen_id) if build else []
    return {"files": len(files), "samples": added, "skipped": skipped, "events": events}
