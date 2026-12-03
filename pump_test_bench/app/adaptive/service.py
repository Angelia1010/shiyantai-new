"""被试件管理与模型版本的服务层（任务服务 /adaptive/* 接口使用）：只做编排与校验。"""
import logging
import math
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from pump_test_bench.app.adaptive import learning, models as md, store
from pump_test_bench.app.adaptive.config import load_adaptive_config

logger = logging.getLogger(__name__)
VERDICTS = {"confirmed": "确认故障", "false_alarm": "误报（数据正常）", "healthy": "确认正常"}


# --------------------------------------------------------------------------- 摘要
def _model_brief(row: Optional[Dict]) -> Optional[Dict]:
    if not row:
        return None
    return {k: row.get(k) for k in ("id", "version", "status", "trigger", "created_at", "activated_at", "summary", "notes")}


def _specimen_brief(sp: Dict, acfg: Dict) -> Dict:
    samples = store.list_samples(sp["id"])
    since = sp.get("reset_at") or 0
    current = [s for s in samples if s["created_at"] >= since]
    trainable = [s for s in current if store.trainable(s)]
    active = store.active_model("specimen", sp["id"])
    pending = next((m for m in store.list_models("specimen", sp["id"]) if m["status"] == "candidate"), None)
    return {**sp, "state_text": {"learning": "学习中", "ready": "已启用"}.get(sp["state"], sp["state"]),
            "samples": len(samples), "trainable": len(trainable),
            "coverage": learning.coverage(trainable, acfg) if sp["state"] == "learning" else None,
            "active": _model_brief(active), "candidate": _model_brief(pending)}


def status() -> Dict:
    acfg = load_adaptive_config()
    bench = store.active_model("bench")
    pending = next((m for m in store.list_models("bench") if m["status"] == "candidate"), None)
    specimens = [_specimen_brief(sp, acfg) for sp in store.list_specimens()]
    return {"bench": _model_brief(bench), "bench_candidate": _model_brief(pending),
            "bench_versions": store.list_models("bench"),
            "specimens": specimens, "current_specimen": store.get_setting("current_specimen"),
            "channels": {k: v for k, v in (acfg.get("channels") or {}).items() if not k.startswith("_")},
            "job": job_status()}


def _sample_row(s: Dict) -> Dict:
    return {"id": s["id"], "file": s["file"], "task_id": s.get("task_id"), "created_at": s["created_at"],
            "segment": s.get("segment"), "duration": s.get("duration"), "speed": s.get("speed"),
            "temperature": s.get("temperature"), "temperature_drift": s.get("temperature_drift"), "p1": s.get("p1"),
            "flow": s.get("flow"), "quality_ok": s["quality_ok"], "reasons": (s.get("quality") or {}).get("reasons", []),
            "diag_result": s.get("diag_result"), "health": s.get("health"), "label": s.get("label"),
            "excluded": s["excluded"], "trainable": store.trainable(s)}


def specimen_detail(specimen_id: str) -> Dict:
    sp = store.get_specimen(specimen_id)
    if not sp:
        raise LookupError(f"被试件不存在：{specimen_id}")
    acfg = load_adaptive_config()
    brief = _specimen_brief(sp, acfg)
    samples = store.list_samples(specimen_id)
    active = store.active_model("specimen", specimen_id)
    bench = store.active_model("bench")
    used = set((active or {}).get("model", {}).get("sample_ids") or [])
    rows = []
    for s in samples:
        r = _sample_row(s)
        r["in_model"] = s["id"] in used
        r["before_reset"] = s["created_at"] < (sp.get("reset_at") or 0)
        if active and bench and s.get("speed") and s.get("temperature") is not None and s.get("p1") is not None:
            q = md.flow_reference(s["values"], s["flows"], s["temperature"], bench["model"]["meters"])
            base = md.specimen_flow(active["model"], s["speed"], s["temperature"], s["p1"])
            r["output_deviation"] = (q / base - 1) if q and base else None
        rows.append(r)
    out = {**brief, "sample_rows": rows, "versions": store.list_models("specimen", specimen_id)}
    if active:
        t = float(np.median([s["temperature"] for s in samples if s.get("temperature") is not None] or [30.0]))
        out["curves"] = {"temperature": round(t, 1),
                         "lines": [{"p1": p, "points": md.curve(active["model"], t, p)}
                                   for p in sorted({round(s["p1"], 2) for s in samples if s.get("p1")})[:3]]}
        if bench:
            out["offsets"] = md.specimen_offsets([s for s in samples if s["id"] in used], bench["model"], acfg)
    return out


# --------------------------------------------------------------------------- 被试件档案
def _clean_list(value, what: str) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{what} 必须是字符串数组")
    return [v.strip() for v in value if v.strip()]


def _check_channels(value) -> Dict[str, str]:
    if not value:
        return {}
    if not isinstance(value, dict):
        raise ValueError("channel_map 必须是对象")
    channels = {k: v for k, v in (load_adaptive_config().get("channels") or {}).items() if not k.startswith("_")}
    out = {}
    for k, v in value.items():
        if not v:
            continue
        if k not in channels or v not in channels[k]:
            raise ValueError(f"通道设置无效：{k} = {v}（可选：{'、'.join(channels.get(k, []))}）")
        out[k] = v
    return out


def _check_unique(name: str, directories: List[str], exclude: Optional[str] = None) -> None:
    for sp in store.list_specimens():
        if sp["id"] == exclude:
            continue
        if sp["name"] == name:
            raise ValueError(f"已经有名为“{name}”的被试件")
        dup = set(directories) & set(sp.get("directories") or [])
        if dup:
            raise ValueError(f"数据目录“{'、'.join(dup)}”已对应被试件“{sp['name']}”")


def create_specimen(data: Dict) -> Dict:
    name = str(data.get("name") or "").strip()
    if not name:
        raise ValueError("请填写被试件名称（如型号-编号）")
    directories = _clean_list(data.get("directories"), "directories")
    _check_unique(name, directories)
    return store.create_specimen(learning.new_specimen_id(), name, str(data.get("model_code") or "").strip(),
                                 str(data.get("serial") or "").strip(), str(data.get("note") or "").strip(),
                                 directories, _check_channels(data.get("channel_map")))


def update_specimen(specimen_id: str, data: Dict) -> Dict:
    sp = store.get_specimen(specimen_id)
    if not sp:
        raise LookupError(f"被试件不存在：{specimen_id}")
    fields = {}
    for key in ("name", "model_code", "serial", "note"):
        if key in data:
            fields[key] = str(data[key] or "").strip()
    if "name" in fields and not fields["name"]:
        raise ValueError("被试件名称不能为空")
    if "directories" in data:
        fields["directories"] = _clean_list(data["directories"], "directories")
    if "channel_map" in data:
        fields["channel_map"] = _check_channels(data["channel_map"])
    _check_unique(fields.get("name", sp["name"]), fields.get("directories", []), exclude=specimen_id)
    return store.update_specimen(specimen_id, **fields)


def delete_specimen(specimen_id: str) -> None:
    if not store.get_specimen(specimen_id):
        raise LookupError(f"被试件不存在：{specimen_id}")
    if store.get_setting("current_specimen") == specimen_id:
        store.set_setting("current_specimen", None)
    store.delete_specimen(specimen_id)


def set_current(specimen_id: Optional[str]) -> Dict:
    if specimen_id and not store.get_specimen(specimen_id):
        raise LookupError(f"被试件不存在：{specimen_id}")
    store.set_setting("current_specimen", specimen_id or None)
    return {"current_specimen": specimen_id or None}


# --------------------------------------------------------------------------- 模型版本
def build_specimen(specimen_id: str) -> Dict:
    row, notes = learning.build_specimen_model(specimen_id, trigger="manual")
    if row is None:
        raise ValueError("模型未能建立：" + "；".join(notes))
    return {"model": _model_brief(row), "notes": notes}


def build_bench() -> Dict:
    row, notes = learning.build_bench_model("manual")
    if row is None:
        raise ValueError("台架模型未能建立：" + "；".join(notes))
    return {"model": _model_brief(row), "notes": notes}


def activate(model_id: int) -> Dict:
    m = store.get_model(model_id, with_model=False)
    if not m:
        raise LookupError(f"模型版本不存在：{model_id}")
    if m["status"] == "rejected" and not (m.get("summary") or {}).get("accepted", True):
        raise ValueError("该版本未通过验收，不能启用")
    return store.activate_model(model_id)


def reject(model_id: int) -> None:
    store.reject_model(model_id)


def reset_specimen(specimen_id: str) -> Dict:
    return learning.reset_specimen(specimen_id)


def update_sample(sample_id: int, data: Dict) -> Dict:
    store.update_sample(sample_id, excluded=data.get("excluded"), label=data.get("label"))
    return {"ok": True}


# --------------------------------------------------------------------------- 反馈
def feedback(task_id: str, verdict: str, note: str, operator: str) -> Dict:
    """用户对诊断报告的反馈：确认故障 → 该次数据标为故障（不参与训练，进入故障案例）；
    误报 / 确认正常 → 标为健康（参与训练）。之后检查一次是否可以建模。"""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict 只能是 {', '.join(VERDICTS)}")
    fb = store.set_feedback(task_id, verdict, (note or "")[:500], operator)
    n = store.label_task_samples(task_id, "fault" if verdict == "confirmed" else "healthy")
    events: List[str] = []
    from pump_test_bench.app.db import tasks as repo
    task = repo.get_task(task_id)
    if task and task.get("specimen_id") and verdict != "confirmed":
        events = learning.after_ingest(task["specimen_id"])
    return {**fb, "verdict_text": VERDICTS[verdict], "samples": n, "events": events}


# --------------------------------------------------------------------------- 批量导入（后台）
_job_lock = threading.Lock()
_job: Dict = {"state": "idle"}


def job_status() -> Dict:
    with _job_lock:
        return dict(_job)


def start_import(specimen_id: str, directory: Path, trusted: bool, operator: str) -> Dict:
    sp = store.get_specimen(specimen_id)
    if not sp:
        raise LookupError(f"被试件不存在：{specimen_id}")
    from pump_test_bench.app.core.data_reader import TABLE_SUFFIXES
    files = sorted(p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in TABLE_SUFFIXES)
    if not files:
        raise ValueError(f"目录中没有数据文件：{directory}")
    if not trusted and not store.active_model("bench"):
        raise ValueError("还没有台架模型，无法逐个诊断；请勾选“这些都是正常数据”导入")
    with _job_lock:
        if _job.get("state") == "running":
            raise RuntimeError("已有导入任务在进行，请等待完成")
        _job.clear()
        _job.update(state="running", specimen_id=specimen_id, specimen_name=sp["name"], directory=str(directory),
                    total=len(files), done=0, current="", started=time.time(), operator=operator)

    def progress(i, total, name):
        with _job_lock:
            _job.update(done=i - 1, current=name)

    def diagnose(df, sid):
        from pump_test_bench.app.diagnosis.baseline import load_baseline
        from pump_test_bench.app.diagnosis.engine import diagnose_frame
        return diagnose_frame(df, baseline=load_baseline(), specimen=sid)

    def work():
        try:
            result = learning.import_files(specimen_id, files, trusted, progress, diagnose)
            with _job_lock:
                _job.update(state="done", done=len(files), result=result, finished=time.time())
            logger.info("用户 %s 导入 %s 到被试件 %s：%s", operator, directory, specimen_id, result)
        except Exception as exc:
            logger.exception("导入失败")
            with _job_lock:
                _job.update(state="failed", error=str(exc), finished=time.time())

    threading.Thread(target=work, name="adaptive-import", daemon=True).start()
    return job_status()
