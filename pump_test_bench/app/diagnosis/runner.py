"""执行一次诊断并保存报告（任务服务的接口和文件服务的自动诊断共用）。"""
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

from pump_test_bench.app.core.data_reader import read_table
from pump_test_bench.app.core.report import build_report, render_docx
from pump_test_bench.app.db import tasks as repo
from pump_test_bench.app.diagnosis import settings as diag_settings
from pump_test_bench.app.diagnosis.baseline import load_baseline
from pump_test_bench.app.diagnosis.config import load_config
from pump_test_bench.app.diagnosis.engine import diagnose_frame
from pump_test_bench.app.diagnosis.history import DEFAULTS as HISTORY_DEFAULTS, analyze_history, apply_history

logger = logging.getLogger(__name__)


def run_task_diagnosis(task: Dict, path: Path, operator: str, density: Optional[float] = None,
                       models: Optional[Dict] = None, scheme: Optional[Dict] = None) -> Dict:
    """诊断任务对应的文件，保存报告并返回；失败时把任务标记为 Failed 再抛出。

    density：当前燃油 20 ℃ 密度（kg/m³）；不传时用前端“诊断设置”里保存的值，仍没有则用健康基准的密度模型。
    models：单一模型的诊断方式（仿真模型页，旧版）{模型 id: {mode, ...}}；
    scheme：本次临时调整的诊断方案（diagnosis/scheme.py，用哪些模型、怎样参与结论），不传用保存的方案。
    """
    try:
        if density is None:
            density = diag_settings.fuel_density_20()
        _, df = read_table(path)
        body = diagnose_and_learn(task, df, density, models, scheme=scheme)
        _attach_history(task, body)
        report = build_report(task, body, operator=operator)
        repo.save_report(task["task_id"], report, render_docx(report))
        return report
    except ValueError as exc:
        repo.mark_failed(task["task_id"], str(exc))
        raise
    except Exception:
        logger.exception("诊断任务 %s 失败", task["task_id"])
        repo.mark_failed(task["task_id"], "诊断过程出现内部错误，请查看服务日志")
        raise


def diagnose_and_learn(task: Dict, df, density: Optional[float] = None, models: Optional[Dict] = None,
                       learn: bool = True, scheme: Optional[Dict] = None) -> Dict:
    """确定被试件（目录没有对应档案时按目录名新建）→ 诊断 → 样本入库与自主学习。
    学习出错不影响诊断结果。"""
    from pump_test_bench.app.adaptive import learning
    from pump_test_bench.app.diagnosis import scheme as scheme_mod
    specimen_id = task.get("specimen_id") or scheme_mod.pinned_specimen(scheme_mod.effective(scheme))
    try:
        specimen_id = learning.prepare(specimen_id, task.get("path"), task.get("file_name"), task.get("mode"))
    except ValueError:
        raise
    except Exception:
        logger.exception("确定被试件失败（按未指定被试件诊断）")
    # 任务没有指定被试件时不当作“指定”传入：诊断按同样的规则再识别一次，报告里写明是怎么识别的（目录 / 在台被试件）
    body = diagnose_frame(df, density, load_baseline(), profile=diag_settings.profile(models),
                          specimen=task.get("specimen_id") or None,
                          task_path=task.get("path"), file_name=task.get("file_name"), mode=task.get("mode"),
                          scheme=scheme)
    if specimen_id and task.get("task_id") and specimen_id != task.get("specimen_id"):
        try:
            repo.set_specimen(task["task_id"], specimen_id)
        except Exception:
            logger.exception("记录任务的被试件失败")
    if learn and specimen_id:
        try:
            file = f"{task.get('path', '')}/{task.get('file_name', '')}"
            body["learning"] = learning.ingest(df, load_config(), specimen_id, file, task.get("task_id"),
                                               body.get("result"), body=body)
        except Exception:
            logger.exception("样本入库/自主学习失败（不影响诊断结果）")
    return body


# 历史分为两类分别统计：试验台实时数据（自动诊断、实时诊断）与手动选择的文件（可能是旧数据或故障注入数据）
_LIVE_MODES = ("auto", "realtime")


def same_source(mode: str):
    return _LIVE_MODES if mode in _LIVE_MODES else (mode,)


def past_reports(task: Dict, days: float, specimen_id: Optional[str] = None) -> List[Dict]:
    """同类来源、同一被试件、时间窗内的历次报告（同一文件多次诊断只取最近一次），按时间从早到晚。
    被试泵出力只和该被试件自己的历史比；流量计等台架指标也按被试件分开（不同被试件的工况不同）。"""
    since = int((time.time() - days * 86400) * 1000)
    modes = same_source(task.get("mode", ""))
    latest: Dict[str, Dict] = {}
    for item in repo.list_reports(since=since, limit=300, exclude=task["task_id"]):
        if specimen_id and item.get("specimen_id") != specimen_id:
            continue
        if item["mode"] in modes and item["file_name"] != task.get("file_name"):
            latest[item["file_name"]] = item
    return [i["report"] for i in sorted(latest.values(), key=lambda i: i["updated_at"])]


def _attach_history(task: Dict, body: Dict) -> None:
    """长期漂移、质量流量计零点/标定拆分。失败不影响本次诊断。"""
    try:
        cfg = load_config()
        days = {**HISTORY_DEFAULTS, **cfg.get("history", {})}["window_days"]
        specimen_id = ((body.get("specimen") or {}).get("specimen") or {}).get("id")
        hist = analyze_history(body, past_reports(task, days, specimen_id), cfg)
    except Exception:
        logger.exception("历史趋势分析失败（不影响本次诊断）")
        return
    if hist:
        apply_history(body, hist)
